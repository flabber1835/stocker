"""Independent acquisition with real SIP, FIGI, context and portable frame decoders."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import gzip
import json
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import UUID

import pytest

from aegis_backup import archive_days, envelope
from aegis_roth import collect as job, provider as https
from deploy import aegis_context as context
from stocker_batch import figi, figi_cache, testudo_evidence as evidence
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json


DAY = date(2026, 12, 29)
PRIOR = date(2026, 12, 28)
START = datetime(2026, 12, 29, 21, 45, tzinfo=timezone.utc)


def _asset(n, ticker):
    return {"id": str(UUID(int=n)), "symbol": ticker, "exchange": "NASDAQ", "class": "us_equity", "status": "active"}


def _unheld(*args):
    pytest.fail("Unexpected historical ownership lookup")


class Feed:
    def __init__(self):
        self.assets = [_asset(1, "ABC")]
        self.mapped = []

    def listings(self):
        return canonical_json(self.assets)

    def mapping(self, payload):
        answers = []
        for query in json.loads(payload):
            name = query["idValue"]
            self.mapped.append(name)
            answers.append(dict(data=[dict(ticker=name, compositeFIGI="BBG000000001", shareClassFIGI="BBG000000002",
                                           securityType="Common Stock", securityType2="Common Stock",
                                           marketSector="Equity", exchCode="US")]))
        return canonical_json(answers)

    def market(self, path):
        route, query = path.split("?")
        q = {k: v for k, (v,) in parse_qs(query).items()}
        if route == "/v1/corporate-actions":
            rows = []
            if q["start"] <= str(PRIOR) <= q["end"]:
                rows.append(dict(id=str(UUID(int=55)), symbol="XYZ", process_date=str(PRIOR), ex_date=str(PRIOR)))
            return canonical_json(dict(corporate_actions=dict(cash_dividends=rows), next_page_token=None))
        assert route == "/v2/stocks/bars" and q["feed"] == "sip"
        days = closing_calendar(DAY).sessions_in_range(q["start"][:10], q["end"][:10])
        bars = {}
        for symbol in q["symbols"].split(","):
            value = {"SPY": 600, "BIL": 90}.get(symbol, 30)
            bars[symbol] = [dict(t=f"{d.date()}T05:00:00Z", o=value, c=value, v=10000) for d in days]
        return canonical_json(dict(bars=bars, next_page_token=None))

    def public(self, host, path):
        if host == "www.nasdaqtrader.com":
            return b"<rss><channel><title>NASDAQTrader.com</title></channel></rss>"
        assert host == "home.treasury.gov"
        if "csv/2025/" in path:
            return b"Date,2 Yr\n12/23/2025,3.85\n"
        cal = closing_calendar(DAY)
        days = [cal.session_offset(DAY, n).date() for n in (-128, -2)]
        return ("Date,2 Yr\n" + "".join(f"{day:%m/%d/%Y},4.51\n" for day in days)).encode()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return START.astimezone(tz)

    monkeypatch.setattr(evidence, "datetime", Clock)
    feed = Feed()
    prior_start = START - timedelta(days=1)
    monkeypatch.setattr(context, "_clock", lambda: prior_start)
    catalog = job._catalog(figi_cache.Catalog(date(2026, 12, 24), {}), PRIOR, feed)
    previous, _ = job._native(tmp_path / "initial", catalog, feed, prior_start)
    feed.mapped.clear()
    monkeypatch.setattr(context, "_clock", lambda: START)
    state = dict(session=str(PRIOR), books={}, prices={}, assets={},
                 context=dict(session=str(PRIOR), spy_close=600.0, bil_close=90.0,
                              levels=[float(n) for n in range(100, 120)]))
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    return previous, state, stage, feed


def test_next_native_session_and_supplement_round_trip(setup):
    previous, state, stage, feed = setup
    feed.assets.append(_asset(2, "NEW"))
    digest = job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert digest == envelope.frame_digest(stage) and feed.mapped == ["NEW"]
    (session, pin, identity, packed), payload = archive_days._read(stage, DAY)
    obs = evidence._decode(session, pin, identity, gzip.decompress(packed))
    assert obs.receipt.version == "rc1-daily-1" and obs.receipt.session == DAY
    assert obs.catalog.entries[UUID(int=1)] == previous.catalog.entries[UUID(int=1)]
    new = obs.catalog.entries[UUID(int=2)]
    assert new.observed == new.since == DAY and new.decision.status == "eligible"
    assert json.loads(payload)["schema"] == "aegis-context/5"
    assert len(context.decode(payload, DAY, obs)) == 3
    with pytest.raises(ValueError):
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert feed.mapped == ["NEW"] and digest == envelope.frame_digest(stage)


@pytest.mark.parametrize("fault", ["missing_mark", "changed_action"])
def test_incomplete_equity_evidence_can_retry_before_pending(setup, monkeypatch, fault):
    previous, state, stage, feed = setup
    asset_id, = previous.eligible
    sid = str(asset_id)
    state["assets"][sid] = job.log.aegis_panel._new(sid, previous.eligible[asset_id])
    book = SimpleNamespace(holdings=(SimpleNamespace(security_id=sid),), entries=(), claims=())
    state["books"]["main"] = SimpleNamespace(book=book)
    market = feed.market

    def incomplete(path):
        data = json.loads(market(path))
        if fault == "missing_mark" and "bars" in data:
            # The batch still has BIL and the raw and split responses agree on the omission.
            data["bars"].pop("ABC", None)
        if fault == "changed_action" and "corporate_actions" in data:
            for row in data["corporate_actions"]["cash_dividends"]:
                row["symbol"] = "ABC"
        return canonical_json(data)

    with monkeypatch.context() as patch:
        patch.setattr(feed, "market", incomplete)
        with pytest.raises(ValueError):
            job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert not list(stage.iterdir())
    digest = job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert digest == envelope.frame_digest(stage)


def test_rename_and_unresolved_identity_have_distinct_continuity(setup):
    previous, _, _, feed = setup
    origin = previous.catalog
    key = UUID(int=1)
    feed.assets[0]["symbol"] = "CHANGED"
    changed = job._catalog(origin, DAY, feed).entries[key]
    assert changed.since == changed.observed == DAY
    feed.assets[0]["symbol"] = "ABC"
    origin.entries[key] = replace(origin.entries[key], decision=figi.Decision(status="unresolved"))
    fresh = job._catalog(origin, DAY, feed).entries[key]
    assert fresh.since == PRIOR and fresh.observed == DAY and feed.mapped == ["CHANGED", "ABC"]


@pytest.mark.parametrize("fault", ["early", "late", "gap", "wrong_state", "wrong_market", "recovered",
                                   "receipt_pin", "stale_native", "duplicate",
                                   "truncated_mapping", "prior_price", "cross_midnight"])
def test_invalid_input_cannot_publish_a_frame(setup, monkeypatch, fault):
    previous, state, stage, feed = setup
    if fault in ("early", "late"):
        delta = timedelta(seconds=-1) if fault == "early" else timedelta(days=1)
        monkeypatch.setattr(context, "_clock", lambda: START + delta)
    if fault == "gap":
        previous = replace(previous, receipt=previous.receipt.model_copy(update={"session": date(2026, 12, 24)}))
    if fault == "wrong_state":
        state["session"] = str(DAY)
    if fault == "wrong_market":
        state["context"]["session"] = str(DAY)
    if fault == "receipt_pin":
        previous = replace(previous, receipt_sha256="1" * 64)
    if fault == "stale_native":
        receipt = previous.receipt.model_copy(update={"captured_at": START})
        previous = replace(previous, receipt=receipt, receipt_bytes=receipt.encode(),
                           receipt_sha256=job.log.digest(receipt.encode()))
    if fault == "recovered":
        previous = replace(previous, receipt=previous.receipt.model_copy(update={"version": "rc1-daily-recovered-1"}))
    if fault in ("early", "late", "gap", "wrong_state", "wrong_market", "recovered", "receipt_pin", "stale_native"):
        feed.listings = lambda: pytest.fail("access before eligibility")
    if fault == "duplicate":
        feed.assets.append(_asset(2, "ABC"))
    if fault == "truncated_mapping":
        feed.assets.append(_asset(2, "NEW"))
        feed.mapping = lambda payload: b"[]"
    if fault == "prior_price":
        state["context"]["bil_close"] += 1
    if fault == "cross_midnight":
        ticks = iter([START, START + timedelta(days=1)])
        monkeypatch.setattr(context, "_clock", lambda: next(ticks))
    with pytest.raises(ValueError):
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert not list(stage.iterdir())


@pytest.fixture
def transport(monkeypatch):
    calls = []

    class Response:
        status = 200
        raw = b"{}"
        length = 0

        def __init__(self, host, timeout):
            assert timeout == 12
            self.host = host

        def request(self, method, path, *, headers, body):
            calls.append((self.host, method, path, headers, body))

        def getresponse(self):
            return self

        def getheader(self, key, default):
            return default

        def read(self, size):
            return self.raw[:size]

        def close(self):
            pass

    monkeypatch.setattr(https, "HTTPSConnection", Response)
    monkeypatch.setattr(https, "sleep", lambda _: None)
    return https.MarketProvider("market-only-id", "synthetic-market-secret"), calls, Response


def test_market_credentials_never_reach_public_sources(transport):
    source, calls, _ = transport
    source.listings()
    source.listing("78462F103")
    for host, path in context._targets(PRIOR, date(2026, 12, 24), START):
        source.market(path) if host == context._DATA else source.public(host, path)
    source.public(https.exchange.HOST, https.exchange.FEED)
    source.mapping(b"[]")
    assert len(calls) == 8
    for i, (host, method, path, headers, body) in enumerate(calls):
        if i < 4:
            assert host == ("api.alpaca.markets" if i < 2 else "data.alpaca.markets")
            assert headers["APCA-API-SECRET-KEY"] == "synthetic-market-secret"
        else:
            assert not any(key.startswith("APCA-") for key in headers)
        assert method == ("POST" if host == "api.openfigi.com" else "GET")


def test_denied_routes_cannot_open_a_connection(transport):
    source, calls, _ = transport
    for route in (https._INVENTORY, "/v2/assets/78462F103"):
        with pytest.raises(ValueError):
            source._request("paper-api.alpaca.markets", route)
    for path in ("/v2/account", "/v2/positions", "/v2/orders", "/v2/assets/ABC", "/v2/assets/78462F104",
                 "/v2/assets/../account", "/v2/assets?status=active", "//foreign.invalid/"):
        for host in ("api.alpaca.markets", "paper-api.alpaca.markets", "data.alpaca.markets"):
            with pytest.raises(ValueError):
                source._request(host, path)
    with pytest.raises(ValueError):
        source.public("paper-api.alpaca.markets", https._INVENTORY)
    assert calls == []


def test_only_sip_and_complete_action_queries(transport):
    source, calls, _ = transport
    path = "/v1/corporate-actions?start=2026-12-22&end=2026-12-31&data_quality=all&limit=1000"
    source.market(path)
    for bad in (path + "&start=2025-02-02", path + "&symbol=ABC", path.replace("all", "other"),
                "/v2/stocks/bars?symbols=ABC", "/v2/stocks/bars?feed=sip#fragment"):
        with pytest.raises(ValueError):
            source.market(bad)
    assert len(calls) == 1


@pytest.mark.parametrize("updates", [dict(status=302), dict(length=1), dict(raw=b"synthetic-market-secret"),
                                     dict(raw=b"x" * (context._LIMIT + 1))])
def test_reject_redirect_truncation_and_secret_echo(transport, updates):
    source, _, response = transport
    for key, value in updates.items():
        setattr(response, key, value)
    with pytest.raises(context.SourceUnavailable) as exc:
        source.listing("78462F103")
    assert "synthetic" not in str(exc.value)
