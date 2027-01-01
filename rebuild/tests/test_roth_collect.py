"""Independent acquisition with real SIP, FIGI, context and portable frame decoders."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
import gzip
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import UUID

import pytest

from aegis_backup import archive_days, envelope
from aegis_roth import collect as job, guest, provider as https
from deploy import aegis_context as context
from stocker_batch import figi, figi_cache, testudo_evidence as evidence
from stocker_batch import rc1_issuer_cache, rc1_issuer_reference
from stocker_batch.planning import PlanningRefused, closing_calendar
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


class Captured(BytesIO):
    def __init__(self):
        super().__init__()
        self.flushes = []

    def flush(self):
        self.flushes.append(self.tell())
        super().flush()

    def read_packets(self):
        self.seek(0)
        packets = {}
        identity = {}
        for stage, boundary in zip(("native", "context"), self.flushes, strict=True):
            size = int.from_bytes(self.read(4))
            assert 0 < size <= 1024
            raw = self.read(size)
            header = json.loads(raw.decode("ascii"))
            if not identity:
                identity = {k: header[k] for k in ("session", "receipt_sha256", "digest")}
            body = self.read(header["size"])
            expected = dict(stage=stage, **identity, size=len(body), sha256=sha256(body).hexdigest())
            assert raw == json.dumps(expected, separators=(",", ":")).encode("ascii")
            assert self.tell() == boundary
            packets[stage] = body
        assert not self.read()
        return identity, packets


@pytest.mark.parametrize("failure", ["issuer", "supplement", "native_pipe", "context_pipe"])
def test_checkpoints_precede_review_and_pipe_failure_aborts(setup, monkeypatch, failure):
    previous, state, stage, feed = setup
    output = Captured()

    def fail(*args):
        raise OSError("synthetic interruption")

    if failure in ("issuer", "supplement"):
        monkeypatch.setattr(job, "_reference" if failure == "issuer" else "_supplement", fail)
    else:
        def flush():
            if failure == "native_pipe" or output.flushes:
                fail()
            Captured.flush(output)
        monkeypatch.setattr(output, "flush", flush)
    with pytest.raises(OSError, match="synthetic interruption"):
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld,
                    retain=partial(guest.checkpoint, output))
    assert not list(stage.iterdir())
    assert len(output.flushes) == (0 if failure == "native_pipe" else 1)
    if failure in ("issuer", "supplement"):
        assert output.tell() == output.flushes[0]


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

    output = Captured()
    with monkeypatch.context() as patch:
        patch.setattr(feed, "market", incomplete)
        with pytest.raises(ValueError):
            job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld,
                        retain=partial(guest.checkpoint, output))
    identity, saved = output.read_packets()
    assert identity["session"] == str(DAY)
    observation = evidence._decode(DAY, identity["receipt_sha256"], identity["digest"],
                                   gzip.decompress(saved["native"]))
    context.decode(saved["context"], DAY, observation)
    assert not list(stage.iterdir())
    digest = job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert digest == envelope.frame_digest(stage)
    assert saved["native"] != (stage / "observation.gz").read_bytes()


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


@pytest.mark.parametrize("change", [dict(), dict(status="inactive", id=str(UUID(int=9))),
                                    dict(status="inactive", symbol="OTHER"), dict(status="unknown"),
                                    dict(status="inactive", exchange="")])
def test_partial_active_directory_stops_before_publication(setup, change):
    previous, state, stage, feed = setup
    feed.assets = [_asset(2, "NEW")]
    calls = []

    def check(key):
        calls.append(key)
        return canonical_json(dict(_asset(1, "ABC"), **change))

    feed.retirement = check
    with pytest.raises(PlanningRefused) as error:
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert error.value.reason == "ROTH_DIRECTORY_INCOMPLETE"
    assert calls == [UUID(int=1)] and not feed.mapped and not list(stage.iterdir())
    feed.assets.insert(0, _asset(1, "ABC"))
    job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert feed.mapped == ["NEW"] and calls == [UUID(int=1)]


@pytest.mark.parametrize("change", [dict(status="inactive"), dict(exchange="OTC")])
def test_departed_listing_must_be_confirmed_and_never_carried(setup, change):
    previous, state, stage, feed = setup
    feed.assets = [_asset(2, "NEW")]
    feed.retirement = lambda key: canonical_json(dict(_asset(1, "ABC"), **change))
    job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    (day, pin, digest, packed), _ = archive_days._read(stage, DAY)
    obs = evidence._decode(day, pin, digest, gzip.decompress(packed))
    assert obs.eligible.keys() == {UUID(int=2)}


def test_unexpected_mass_directory_loss_stops_before_individual_queries(setup):
    previous, _, _, feed = setup
    catalog = figi_cache.Catalog(PRIOR, {UUID(int=n): None for n in range(1, 103)})
    feed.retirement = lambda key: pytest.fail("Unexpected query storm")
    with pytest.raises(PlanningRefused, match="broad"):
        job._catalog(catalog, DAY, feed)


def _reference(*, stamp=START, cik="0000000001", anchor="0000000001"):
    return rc1_issuer_reference.Snapshot(observed=stamp, rows=(("ABC", "Nasdaq", cik),),
                                          source_sha256="a" * 64, adr_sha256=None, anchors=(("ABC", anchor),))


def _review(folder, value):
    path = folder / "issuer-reference.json"
    job.log.write(path, rc1_issuer_cache._encode(value, value.observed))
    return path


def test_dated_issuer_survives_frame_and_public_labels_are_separate(setup, tmp_path):
    previous, state, stage, feed = setup
    fixture = _reference()
    feed.assets[0]["name"] = "Example company"
    feed.assets.append(dict(_asset(2, "NEW"), name="<malformed>"))
    warnings, labels = {}, {}
    job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld,
                issuer=_review(tmp_path, fixture), warnings=warnings, labels=labels)
    assert labels == {str(UUID(int=1)): ["ABC", "Example company"]}
    assert warnings == dict(issuer="current", near=0, unresolved=1, conflicts=0)
    (day, pin, digest, packed), payload = archive_days._read(stage, DAY)
    obs = evidence._decode(day, pin, digest, gzip.decompress(packed))
    assert b"Example company" not in gzip.decompress(packed) + payload
    terms = context.decode(payload, day, obs)[2]
    assert terms["reference"].digest == fixture.digest
    cross, _, _ = job.log.aegis_amendments.screen(state, obs, previous.actions, terms, unheld=_unheld)
    assert cross.assets[str(UUID(int=1))]["issuer"] == "SEC_CIK:1"
    assert cross.assets[str(UUID(int=2))]["issuer"].startswith("UNRESOLVED:")
    assert job._reference(None, terms["reference"], START + timedelta(days=1)) == (fixture, "current")


@pytest.mark.parametrize("failure", ["future", "older", "changed", "unquarantine", "corrupt"])
def test_reference_cannot_move_backwards_or_erase_conflicts(tmp_path, failure):
    old = _reference(stamp=START - timedelta(days=1), anchor=None if failure == "unquarantine" else "0000000001")
    sample = _reference()
    if failure in ("future", "older"):
        sample = _reference(stamp=START + timedelta(days=1 if failure == "future" else -2))
    if failure == "changed":
        sample = _reference(cik="0000000002", anchor="0000000002")
    path = _review(tmp_path, sample)
    if failure == "corrupt":
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        job._reference(path, old, START)


def test_expired_or_absent_evidence_cannot_resolve_a_listing(tmp_path):
    assert job._reference(None, None, START) == (None, "missing")
    stale = _reference(stamp=START - rc1_issuer_reference.MAX_AGE)
    assert job._reference(_review(tmp_path, stale), None, START) == (None, "expired")


@pytest.mark.parametrize("fault", ["clear_quarantine", "drop_reservation", "older", "valid"])
def test_reference_after_an_expired_gap_preserves_history_on_acquisition_and_replay(tmp_path, fault):
    from aegis_roth import advance

    def encoded(value):
        pair = None if value is None else dict(snapshot=value.model_dump(mode="json"), digest=value.digest)
        return canonical_json(dict(equity=dict(reference=pair)))

    contexts = tmp_path / "context"
    contexts.mkdir(mode=0o700)
    old = _reference(stamp=START - rc1_issuer_reference.MAX_AGE, anchor=None)
    old = old.model_copy(update={"reserved": ("0000000002",)})
    job.log.write(contexts / "2026-12-23.json", encoded(old))
    job.log.write(contexts / "2026-12-24.json", encoded(None))
    job.log.write(contexts / "2026-12-28.json", b'{"schema":"aegis-context/1"}')
    prior = job.previous_reference(contexts)
    assert prior.digest == old.digest and not prior.valid_at(START)
    new = _reference(stamp=old.observed - timedelta(days=1) if fault == "older" else START,
                     anchor="0000000001" if fault == "clear_quarantine" else None)
    if fault != "drop_reservation":
        new = new.model_copy(update={"reserved": old.reserved})
    path = _review(tmp_path, new)
    if fault == "valid":
        assert job._reference(path, prior, START) == (new, "current")
        advance._issuer_continuity(contexts, encoded(new))
        return
    with pytest.raises(ValueError):
        job._reference(path, prior, START)
    with pytest.raises(ValueError):
        advance._issuer_continuity(contexts, encoded(new))


def test_issuer_review_warning_and_last_day_repair_before_pending(setup, tmp_path, monkeypatch):
    previous, state, stage, feed = setup
    feed.assets += [_asset(n, f"T{n}") for n in range(2, 27)]
    catalog = job._catalog(previous.catalog, PRIOR, feed)
    with monkeypatch.context() as patch:
        patch.setattr(context, "_clock", lambda: START - timedelta(days=1))
        previous, _ = job._native(tmp_path / "universe", catalog, feed, context._clock())
    for key, item in previous.eligible.items():
        label = str(key)
        asset = job.log.aegis_panel._new(label, item)
        if key != UUID(int=1):
            asset["issuer"] = f"SEC_CIK:{key.int}"
        asset.update(closes=[20 + .05 * i + i % 3 for i in range(253)] + [30.0],
                     raw=30., dollars=[30e6] * 20)
        state["assets"][label] = asset
    original = feed.market

    def liquid(path):
        data = json.loads(original(path))
        for bars in data.get("bars", {}).values():
            for bar in bars:
                bar["v"] = 1_000_000
        return canonical_json(data)

    feed.market = liquid
    sid = str(UUID(int=1))
    prices = state["assets"][sid]["closes"]
    state["assets"][sid]["closes"] = [None] * 148 + prices[-106:]
    warnings = {}
    earlier = tmp_path / "early"
    earlier.mkdir(mode=0o700)
    job.collect(previous, state, DAY, earlier, provider=feed, unheld=_unheld, warnings=warnings)
    assert warnings == dict(issuer="missing", unresolved=1, near=1, conflicts=0)
    state["assets"][sid]["closes"] = prices
    with pytest.raises(ValueError):
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert not list(stage.iterdir())
    job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld, warnings=warnings,
                issuer=_review(tmp_path, _reference()))
    assert warnings == dict(issuer="current", unresolved=0, near=0, conflicts=0)


def _owned(previous, state):
    key = UUID(int=1)
    sid = str(key)
    asset = job.log.aegis_panel._new(sid, previous.eligible[key])
    asset.update(raw=30., issuer="SEC_CIK:1", cusip="037833100")
    state["assets"][sid] = asset
    book = SimpleNamespace(holdings=(SimpleNamespace(security_id=sid),), entries=(), claims=())
    state["books"]["main"] = SimpleNamespace(book=book)


@pytest.mark.parametrize("fault", ["split", "dividend", "raw", "missing_prior", "wrong_split", "large_loss",
                                    "verified_split"])
def test_adjacent_basis_can_distinguish_a_missing_event_from_a_genuine_move(setup, fault):
    previous, state, stage, feed = setup
    _owned(previous, state)
    original = feed.market

    def bars(path):
        data = json.loads(original(path))
        if "corporate_actions" in data and fault in ("verified_split", "wrong_split"):
            q = parse_qs(path.split("?")[1])
            if q["start"][0] <= str(DAY) <= q["end"][0]:
                data["corporate_actions"]["forward_splits"] = [
                    dict(id=str(UUID(int=99)), symbol="ABC", ex_date=str(DAY), process_date=str(DAY),
                         old_rate=1, new_rate=2, cusip="037833100")]
        series = data.get("bars", {}).get("ABC", [])
        if series:
            assert len(series) == 2
            series[1].update(o=15, c=15)
            if fault == "missing_prior":
                series.pop(0)
            if fault in ("split", "verified_split") and "adjustment=split" in path:
                series[0]["c"] = 15
            if fault == "dividend" and "adjustment=dividend" in path:
                series[0]["c"] = 29
            if fault == "raw":
                series[0]["c"] = 31
        return canonical_json(data)

    feed.market = bars
    if fault in ("large_loss", "verified_split"):
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
        (day, pin, digest, packed), payload = archive_days._read(stage, DAY)
        obs = evidence._decode(day, pin, digest, gzip.decompress(packed))
        terms = context.decode(payload, day, obs)[2]
        cross, _, _ = job.log.aegis_amendments.screen(state, obs, previous.actions, terms, unheld=_unheld)
        assert cross.assets[str(UUID(int=1))]["closes"][-1] == (15 if fault == "large_loss" else 30)
        return
    with pytest.raises(PlanningRefused) as error:
        job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    assert error.value.reason == "ROTH_EQUITY_BASIS" and not list(stage.iterdir())


@pytest.mark.parametrize("name", ["ABC", "CHANGED"])
def test_unreplayed_current_mark_must_be_on_raw_basis_even_after_a_rename(setup, name):
    previous, _, stage, feed = setup
    original = feed.market
    feed.assets[0]["symbol"] = name

    def bars(path):
        data = json.loads(original(path))
        if "adjustment=split" in path and name in data.get("bars", {}):
            data["bars"][name][-1].update(o=15, c=15)
        return canonical_json(data)

    feed.market = bars
    with pytest.raises(PlanningRefused) as error:
        job.collect(previous, None, DAY, stage, provider=feed, unheld=None)
    assert error.value.reason == "ROTH_EQUITY_BASIS" and not list(stage.iterdir())


@pytest.mark.parametrize("names,codes", [(256, 101), (257, 100)])
def test_overfull_delayed_supplement_reports_recovery_requirement(monkeypatch, names, codes):
    tracked = {str(i): None for i in range(names)}
    identifiers = dict.fromkeys(tracked, set())
    identifiers["0"] = set(map(str, range(codes)))
    monkeypatch.setattr(job.extra, "_scope", lambda *_: (identifiers, tracked.keys(), set(), {"0": {"0"}}))
    with pytest.raises(PlanningRefused) as error:
        job._queued_scope(SimpleNamespace(receipt=SimpleNamespace(session=DAY)), tracked)
    assert error.value.reason == "ROTH_PENDING_SCOPE"


def test_held_backlog_captures_by_the_adjacent_native_catalog_without_inventing_book_state(setup):
    previous, _, stage, feed = setup
    warnings = {}
    digest = job.collect(previous, None, DAY, stage, provider=feed, unheld=None, warnings=warnings)
    assert digest == envelope.frame_digest(stage)
    assert warnings == dict(issuer="missing", near=None, unresolved=None, conflicts=None)
    assert archive_days._read(stage, DAY)[0][0] == DAY


def test_queued_guest_reads_only_the_immediately_previous_native_frame(setup, tmp_path, monkeypatch):
    from aegis_roth import provider

    previous, state, stage, feed = setup
    job.collect(previous, state, DAY, stage, provider=feed, unheld=_unheld)
    today = DAY + timedelta(days=1)
    stamp = START + timedelta(days=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return stamp.astimezone(tz)

    monkeypatch.setattr(evidence, "datetime", Clock)
    monkeypatch.setattr(context, "_clock", lambda: stamp)
    monkeypatch.setattr(provider, "MarketProvider", lambda *args: feed)
    monkeypatch.setattr(guest.sys, "addaudithook", lambda _hook: None)
    public = feed.public
    rates = [closing_calendar(today).session_offset(today, n).date() for n in (-128, -2)]

    def next_public(host, path):
        body = public(host, path)
        if "csv/2026/" in path:
            body += "".join(f"{d:%m/%d/%Y},4.50\n" for d in rates).encode()
        return body

    feed.public = next_public
    feed.assets[0]["name"] = "ABC example"
    target = tmp_path / "queued"
    target.mkdir(mode=0o700)
    args = (tmp_path, tmp_path / "not-a-selected-archive", {"close": str(PRIOR)}, target)
    auth = dict(key="test", secret="test")
    with pytest.raises(ValueError):
        guest.acquire(*args, today + timedelta(days=1), auth, pending=stage)
    assert not list(target.iterdir())
    output = Captured()
    result, labels = guest.acquire(*args, today, auth, pending=stage, retain=partial(guest.checkpoint, output))
    identity, saved = output.read_packets()
    assert canonical_json(identity) == (target / "day.json").read_bytes()
    assert saved == {"native": (target / "observation.gz").read_bytes(),
                     "context": (target / "context.json").read_bytes()}
    assert result["captured"] == str(today) and result["after"] == "2026-12-31"
    assert result["digest"] == envelope.frame_digest(target)
    assert json.loads(labels) == {str(UUID(int=1)): ["ABC", "ABC example"]}
    assert archive_days._read(target, today)[0][0] == today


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
        chunked = False
        headers = {"Content-Length": "2"}

        def __init__(self, host, timeout):
            assert timeout == 12
            self.host = host

        def request(self, method, path, *, headers, body):
            calls.append((self.host, method, path, headers, body))

        def getresponse(self):
            return self

        def getheader(self, key, default):
            return self.headers.get(key, default)

        def read(self, size):
            return self.raw[:size]

        def close(self):
            pass

    monkeypatch.setattr(https, "HTTPSConnection", Response)
    monkeypatch.setattr(https, "sleep", lambda _: None)
    return https.MarketProvider("market-only-id", "synthetic-market-secret"), calls, Response


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "3"}, {"Content-Length": "2, 2"},
                                     {"Content-Length": "2", "Transfer-Encoding": "chunked"},
                                     {"Content-Length": "2", "Content-Range": "bytes 0-1/16"},
                                     {"Content-Length": "2", "Link": "next"},
                                     {"Content-Length": "2", "X-Next-Page-Token": "2"}])
def test_directory_transport_requires_complete_framing_even_on_http_200(transport, headers):
    source, _, response = transport
    response.headers = headers
    for call in (source.listings, lambda: source.retirement(UUID(int=1))):
        with pytest.raises(context.SourceUnavailable):
            call()
    response.headers = {"Transfer-Encoding": "chunked"}
    response.chunked = True
    assert source.listings() == b"{}"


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


def test_omission_probe_only_allows_a_nonzero_canonical_asset_id(transport):
    source, calls, _ = transport
    key = UUID(int=12)
    for bad in (str(key).upper(), str(key) + "?anything", key.hex, str(UUID(int=0))):
        with pytest.raises(ValueError):
            source._request(https._DIRECTORY, "/v2/assets/" + bad)
    with pytest.raises(ValueError):
        source.retirement(str(key))
    with pytest.raises(ValueError):
        source.listing(str(key))
    source.retirement(key)
    assert len(calls) == 1 and calls[0][:3] == (https._DIRECTORY, "GET", "/v2/assets/" + str(key))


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
