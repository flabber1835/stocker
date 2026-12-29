"""Synthetic only. No connections, calendar downloads or private files."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from deploy import aegis_context as ctx


DAY = date(2026, 12, 28)
PRIOR = date(2026, 12, 24)
LAG = date(2026, 12, 23)
EARLIER = date(2026, 6, 25)
CLOSE = datetime(2026, 12, 28, 21, tzinfo=timezone.utc)
STAMP = CLOSE + timedelta(minutes=45)
FAKE_HEADERS = {"APCA-API-KEY-ID": "synthetic-id", "APCA-API-SECRET-KEY": "synthetic-secret"}


def _event(symbol, **updates):
    row = dict(id="c8624cdc-cf61-4637-98e8-a932916c4d34", symbol=symbol,
               ex_date=str(DAY), payable_date="2027-01-04", process_date="2027-01-04",
               rate=Decimal("0.32"), special=False, foreign=False, cusip=ctx._CUSIPS.get(symbol))
    return dict(row, **updates)


def _bar(d, value):
    return {"t": f"{d}T05:00:00Z", "v": 9000, "o": value, "c": value}


def _response():
    bars = {"SPY": [_bar(PRIOR, 600), _bar(DAY, 602)],
            "BIL": [_bar(PRIOR, 92), _bar(DAY, 91.68)]}
    return {"bars": bars, "next_page_token": None}


class Context(TestCase):
    def _patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        calendar = NS(is_session=lambda d: d == DAY, session_close=lambda d: NS(to_pydatetime=lambda: CLOSE),
                      session_offset=lambda d, n: NS(date=lambda: {-128: EARLIER}[n]),
                      previous_session=lambda d: NS(date=lambda: {DAY: PRIOR, PRIOR: LAG}[d]))
        self._patch(ctx, "closing_calendar", return_value=calendar)
        self.clock = self._patch(ctx, "_clock", return_value=STAMP)
        self.auth = self._patch(ctx, "_headers", return_value=FAKE_HEADERS)
        self.get = self._patch(ctx, "_get", side_effect=self._reply)
        self.raw, self.adjusted = _response(), _response()
        self.annual = {2025: b"Date,2 Yr\n12/23/2025,3.85\n",
                       2026: b"Date,2 Yr\n06/25/2026,4.10\n12/23/2026,4.85\n12/24/2026,4.86\n12/28/2026,4.99\n"}
        quote = NS(raw_open=Decimal("91.68"), bars=(NS(raw_close=Decimal("91.68"), volume=200, session=DAY),))
        self.groups = {"cash_dividends": [_event("OTHER")]}
        self.obs = NS(digest="3" * 64, receipt_sha256="b" * 64,
                      receipt=NS(session=DAY, version="rc1-daily-1", captured_at=CLOSE + timedelta(minutes=20)),
                      prices=NS(equities={"BIL": quote}, spy={PRIOR: 600., DAY: 602.}),
                      actions=NS(groups=self.groups, start=DAY - timedelta(days=7), end=DAY + timedelta(days=90)))

    def _reply(self, host, path, headers):
        if host == "data.alpaca.markets":
            self.assertEqual(headers, FAKE_HEADERS)
            self.assertTrue(path.startswith("/v2/stocks/bars?"))
            self.assertIn("feed=sip", path)
            self.assertIn("asof=-", path)
            self.assertIn("symbols=BIL%2CSPY", path)
            return json.dumps(self.raw if "adjustment=raw" in path else self.adjusted).encode()
        self.assertEqual(host, "home.treasury.gov")
        self.assertEqual(headers, {})
        self.assertIn("type=daily_treasury_yield_curve", path)
        return self.annual[int(path.split("/all?")[0][-4:])]

    def _acquire(self):
        return ctx.acquire(Path("synthetic"), DAY, self.obs)

    def _decode(self):
        return ctx.decode(self._acquire(), DAY, self.obs)

    def test_new_envelope_and_immutable_component_reader(self):
        from test_aegis_supplement import CODE, FEED, KEY, PAGE, _data

        with patch.object(ctx.extra, "acquire", return_value=dict(
                exchange={}, prices={}, reference=None, listings={})):
            envelope = json.loads(ctx.acquire(Path("synthetic"), DAY, self.obs, tracked={}))
        self.assertEqual(envelope["schema"], "aegis-context/5")
        ambiguous = PAGE + b"<p>Each holder also receives USD 2.00 per share.</p>"
        envelope["equity"]["exchange"] = dict(feed=_data(FEED), pages={KEY: _data(ambiguous)})
        before = dict(envelope, schema="aegis-context/3")
        self.get.side_effect = AssertionError("restore must not fetch")
        restored = ctx.decode(json.dumps(before).encode(), DAY, self.obs)[2]
        self.assertEqual(restored["entitlements"], {"ABC": (CODE, Decimal("32.40"), Decimal(0))})
        self.assertTrue(restored["legacy_schedule"])
        self.assertTrue(restored["legacy_model"])
        prior = ctx.decode(json.dumps(dict(envelope, schema="aegis-context/4")).encode(), DAY, self.obs)[2]
        current = ctx.decode(json.dumps(envelope).encode(), DAY, self.obs)[2]
        self.assertNotIn("legacy_model", current)
        self.assertEqual(prior, dict(current, legacy_model=True))
        self.assertEqual(current["entitlements"], {})
        self.assertNotIn("legacy_schedule", current)

    def test_replay_is_offline_and_rates_are_lagged(self):
        payload = self._acquire()
        self.assertEqual(self.get.call_count, 4)
        self.assertNotIn(b"synthetic", payload)
        self.get.side_effect = self.auth.side_effect = AssertionError("unexpected access")
        market, rates = ctx.decode(payload, DAY, self.obs)
        self.assertEqual(rates, {date(2025, 12, 23): 385, EARLIER: 410, LAG: 485})
        self.assertEqual((market.bil_open, market.bil_close, market.spy_close), (91.68, 91.68, 602.))
        self.assertEqual((market.prior_spy_close, market.prior_bil_close), (600., 92.))
        self.assertEqual((market.bil_ratio, market.spy_cash, market.bil_cash), (1., 0., 0.))
        self.obs.digest = "1" * 64
        self.assertRaises(ValueError, ctx.decode, payload, DAY, self.obs)

    def test_native_same_day_only_and_recheck_after_download(self):
        for stamp in (STAMP - timedelta(seconds=1), STAMP + timedelta(days=1)):
            self.clock.return_value = stamp
            self.assertRaises(ValueError, self._acquire)
        self.clock.return_value = STAMP
        self.obs.receipt.version = "rc1-daily-recovered-1"
        self.assertRaises(ValueError, self._acquire)
        self.auth.assert_not_called()
        self.obs.receipt.version = "rc1-daily-1"
        self.clock.side_effect = [STAMP, STAMP + timedelta(days=1), STAMP + timedelta(days=1)]
        self.assertRaises(ValueError, self._acquire)

    def test_simultaneous_distributions_use_ex_date(self):
        self.groups["cash_dividends"] = [_event("SPY", rate=Decimal("2.25")),
                                         _event("BIL", id="bbbadf4f-b139-4a79-aa89-3dd60f9b9604")]
        self.adjusted["bars"]["SPY"][0]["c"] = self.obs.prices.spy[PRIOR] = 597.75
        self.adjusted["bars"]["BIL"][0]["c"] = 91.68
        market, _ = self._decode()
        self.assertEqual((market.spy_cash, market.bil_cash), (2.25, 0.32))
        self.groups["cash_dividends"].pop()
        self.assertRaises(ValueError, self._acquire)

    def test_cash_chronology_even_when_adjusted_prices_confirm_the_amount(self):
        self.adjusted["bars"]["BIL"][0]["c"] = 91.68
        self.adjusted["bars"]["SPY"][0]["c"] = self.obs.prices.spy[PRIOR] = 599.68
        for symbol in ("BIL", "SPY"):
            good = {s: _event(s, declaration_date=str(PRIOR), record_date=str(DAY), payable_date=str(DAY))
                    for s in ("BIL", "SPY")}
            good["SPY"]["id"] = "bbbadf4f-b139-4a79-aa89-3dd60f9b9604"
            self.groups["cash_dividends"] = list(good.values())
            market, _ = self._decode()
            self.assertEqual((market.bil_cash, market.spy_cash), (.32, .32))
            for changes in (dict(declaration_date="2026-12-29"), dict(record_date=str(PRIOR)),
                            dict(record_date="2026-12-29"), dict(record_date="invalid")):
                with self.subTest(symbol=symbol, changes=changes):
                    self.groups["cash_dividends"] = [dict(row, **changes) if s == symbol else row
                                                     for s, row in good.items()]
                    self.assertRaises(ValueError, self._acquire)

    def test_split_requires_positive_confirmation_and_consistent_ratio(self):
        self.groups["forward_splits"] = [dict(symbol="BIL", cusip="78468R663", ex_date=str(DAY),
                                              new_rate=Decimal(2), old_rate=Decimal(1))]
        self.assertRaises(ValueError, self._acquire)
        self.adjusted["bars"]["BIL"][0]["c"] = 46
        self.assertEqual(self._decode()[0].bil_ratio, 2.)
        self.groups["forward_splits"][0]["new_rate"] = Decimal("0.5")
        self.assertRaises(ValueError, self._acquire)

    def test_conflicting_terms_and_empty_scope_block(self):
        self.adjusted["bars"]["BIL"][0]["c"] = 91.68
        for changes in ({"currency": "EUR"}, {"special": True}, {"foreign": True},
                        {"cusip": "78462F103"}, {"rate": Decimal("0.25")}, {"ex_date": "2026-12-27"}):
            self.groups["cash_dividends"] = [_event("BIL", **changes)]
            self.assertRaises(ValueError, self._acquire)
        self.groups["cash_dividends"] = [_event("BIL"), _event("BIL")]
        self.assertRaises(ValueError, self._acquire)
        self.groups.clear()
        self.adjusted = _response()
        self.assertRaises(ValueError, self._acquire)

    def test_reject_partial_or_wrong_session(self):
        self.raw["next_page_token"] = "more"
        self.assertRaises(ValueError, self._acquire)
        for changes in ({"c": 89}, {"t": "2026-12-24T05:00:00Z"}, {"v": 0}):
            self.raw = _response()
            self.raw["bars"]["BIL"][1].update(changes)
            self.assertRaises(ValueError, self._acquire)
        self.raw = _response()
        self.obs.prices.spy[DAY] += 1
        self.assertRaises(ValueError, self._acquire)

    def test_treasury_wrong_year_future_and_missing(self):
        original = self.annual[2026]
        for body in (b"12/29/2026,4.1", b"12/23/2025,4.1", b"12/23/2026,4.85"):
            self.annual[2026] = original + body
            self.assertRaises(ValueError, self._acquire)
        for body in (b"06/25/2026,4.10", b"12/23/2026,4.85", b""):
            self.annual[2026] = b"Date,2 Yr\n" + body
            self.assertRaises(ValueError, self._acquire)

    def test_reject_substituted_url_duplicate_keys_and_secret_echo(self):
        payload = self._acquire()
        for bad in (payload.replace(b"home.treasury.gov", b"example.org"), b'{"schema":"x",' + payload[1:]):
            self.assertRaises(ValueError, ctx.decode, bad, DAY, self.obs)
        self.raw["debug"] = "synthetic-secret"
        with self.assertRaises(ValueError) as error:
            self._acquire()
        self.assertNotIn("synthetic-secret", str(error.exception))


class Transport(TestCase):
    @patch.object(ctx.shadow_host, "private")
    @patch.object(ctx.shadow_host, "settings")
    @patch.object(Path, "lstat")
    def test_headers_come_from_private_file_only(self, info, settings, private):
        state = Path("synthetic")
        info.return_value = NS(st_nlink=1, st_size=113)
        settings.return_value = dict(STOCKER_ALPACA_PAPER_KEY_ID="synthetic-id",
                                     STOCKER_ALPACA_PAPER_SECRET_KEY="synthetic-secret",
                                     STOCKER_ALPACA_PAPER_ACCOUNT_ID="unused")
        self.assertEqual(ctx._headers(state), FAKE_HEADERS)
        settings.assert_called_once_with(state / "market.env")
        private.assert_called_once_with(state, ctx.stat.S_IFDIR | 0o700)
        settings.return_value["extra"] = "unused"
        self.assertRaises(ValueError, ctx._headers, state)
        del settings.return_value["extra"]
        settings.return_value["STOCKER_ALPACA_PAPER_SECRET_KEY"] = "bad\r\nheader"
        self.assertRaises(ValueError, ctx._headers, state)
        settings.return_value["STOCKER_ALPACA_PAPER_SECRET_KEY"] = "synthetic-secret"
        info.return_value.st_nlink = 2
        self.assertRaises(ValueError, ctx._headers, state)
        info.return_value.st_nlink = 1
        settings.side_effect = FileNotFoundError()
        self.assertRaises(FileNotFoundError, ctx._headers, state)

    @patch.object(ctx, "HTTPSConnection")
    def test_reject_empty_truncated_or_oversize(self, factory):
        response = factory.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "identity"
        for data, remaining in ((b"", 0), (b"a", 17), (b"b" * (ctx._LIMIT + 1), 0)):
            response.read.return_value, response.length = data, remaining
            self.assertRaises(ValueError, ctx._get, ctx._DATA, "/v2/stocks/bars?", FAKE_HEADERS)
        response.read.assert_called_with(ctx._LIMIT + 1)

    @patch.object(ctx, "HTTPSConnection")
    def test_no_redirect_or_credential_forwarding(self, factory):
        response = Mock(status=302)
        factory.return_value.getresponse.return_value = response
        self.assertRaises(ValueError, ctx._get, "example.org", "/v2/stocks/bars?", FAKE_HEADERS)
        self.assertRaises(ValueError, ctx._get, ctx._UST, "/resource-center/data-chart-center/", FAKE_HEADERS)
        factory.assert_not_called()
        self.assertRaises(ValueError, ctx._get, ctx._DATA, "/v2/stocks/bars?", FAKE_HEADERS)
        factory.assert_called_once_with(ctx._DATA, timeout=12)
        factory.return_value.request.assert_called_once_with("GET", "/v2/stocks/bars?", headers=FAKE_HEADERS)
        factory.return_value.close.assert_called_once()
