"""A quiet close is derived from replayed native facts and time-valid issuer evidence."""

from base64 import b64encode
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import gzip
import json
from pathlib import Path
from uuid import UUID

import pytest

from aegis_backup import archive_commit as commit, archive_store as store
from aegis_ira import guard, quiet_source as source, vault
from stocker_batch import aegis_books as books, aegis_journal as log, aegis_paper, figi
from stocker_batch.aegis_max import Reading
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from stocker_batch.rc1_issuer_reference import Snapshot
from stocker_batch.testudo_scaling import Mark
from stocker_batch.wealth_v3 import Market
from test_ira_capital import formation
from test_testudo import position
from test_wealth_v3 import row


CIK = "0000000018"
PRIOR = formation()[1]


def synthetic(previous):
    """The real model, issuer and allocation checks work on this tiny disconnected native tip."""
    day = previous.opening
    calendar = closing_calendar(day)
    opening = calendar.next_session(day).date()
    market = vault.Market(close=day, lineage="d"*64, shared_sha256="e"*64)
    weight = float(previous.exposure)
    reading = Reading(day, opening, 60, 40, True, True, True, weight, weight, 1., .2)
    portfolio = position("A")
    lot = portfolio.book.holdings[0].model_copy(update=dict(issuer_id="SEC_CIK:18"))
    history = tuple(h.model_copy(update=dict(session=str(d))) for h, d in zip(
        portfolio.book.history, calendar.sessions_window(day, -4).date, strict=True))
    book = portfolio.book.model_copy(update=dict(session=day, holdings=(lot,), history=history))
    portfolio = portfolio.model_copy(update=dict(book=book))
    marks = {sid: Mark(session=day, symbol=symbol, asset_id=UUID(int=i), raw_close=Decimal(105))
             for sid, symbol, i in (("A", "AAA", 101), ("BIL", "BIL", 103))}
    native = row("AAA", 1, raw=105).model_copy(update=dict(issuer_id=lot.issuer_id))
    asset = figi.Identity(asset_id=marks["A"].asset_id, ticker="AAA", exchange="NYSE")
    decision = figi.Decision(status="eligible", composite="BBG012345678", share_class="BBG012345679",
                             kind="Common Stock", broad="Common Stock")
    close = aegis_paper.Close(reading, portfolio, Market(session=day, securities={"A": native}), marks,
                              {"AAA": (asset, decision, previous.close)}, Decimal(1050),
                              market.lineage, previous.lineage, "b"*64)
    ref = Snapshot(observed=calendar.session_close(day).to_pydatetime(), source_sha256="b"*64,
                   adr_sha256=None, rows=(("AAA", "NYSE", CIK),), anchors=(("AAA", CIK),))
    raw = canonical_json(dict(snapshot=ref.model_dump(mode="json"), digest=ref.digest))
    _, inputs, _ = source._material(close, market, raw)
    return market, source.Verified(Path("offline"), market, (), close, raw, inputs)


def at(verified):
    reading = verified.close.reading
    return guard.opening_window(reading.session, reading.next_open)[1]


def repin(v, close, reference):
    _, digest, _ = source._material(close, v.market, reference)
    return replace(v, close=close, reference=reference, inputs=digest)


def test_rechecked_model_is_detached_and_does_not_trust_caller_idle_lines(monkeypatch):
    market, v = synthetic(PRIOR)
    monkeypatch.setattr(source, "current", lambda *_: None)
    model, inputs, issuers = source.check(v, market, PRIOR, at(v))
    assert model["target"] == "0.55" and model["marks"]["BIL"]["asset_id"] == str(UUID(int=103))
    assert len(inputs) == len(issuers) == 64 and inputs != issuers
    assert "SEC_CIK" not in repr(v)
    model["portfolio"].clear()
    model2, checked, bindings = source.check(v, market, PRIOR, at(v) + timedelta(seconds=1))
    assert model2["portfolio"] and (checked, bindings) == (inputs, issuers)
    v.close.marks["BIL"] = v.close.marks["BIL"].model_copy(update=dict(raw_close=Decimal(110)))
    with pytest.raises(ValueError):
        source.check(v, market, PRIOR, at(v))


@pytest.mark.parametrize("fault", ["early", "closed", "parent", "exposure", "resize", "voters", "bill", "equity",
                                   "exit", "entry", "pending", "claims", "band", "notices", "dividends",
                                   "supplements", "quarantined", "symbol", "asset", "listing", "raw"])
def test_no_backdating_rotation_or_incomplete_native_evidence(monkeypatch, fault):
    market, v = synthetic(PRIOR)
    monkeypatch.setattr(source, "current", lambda *_: None)
    close, previous, now = v.close, PRIOR, at(v)
    if fault == "early":
        now -= timedelta(microseconds=1)
    elif fault == "closed":
        now = closing_calendar(market.close).session_close(close.reading.next_open).to_pydatetime()
    elif fault == "parent":
        previous = previous.model_copy(update=dict(lineage="9"*64))
    elif fault == "exposure":
        previous = previous.model_copy(update=dict(exposure=Decimal(".50")))
    elif fault in ("resize", "voters"):
        close = replace(close, reading=replace(close.reading, **({"target": .5} if fault == "resize" else {"voters": 59})))
    elif fault in ("bill", "equity"):
        lines = list(previous.lines)
        index = int(fault == "bill")
        lines[index] = lines[index].model_copy(update=dict(asset=UUID(int=777)))
        previous = previous.model_copy(update=dict(lines=tuple(lines)))
    elif fault in ("exit", "entry", "pending", "claims"):
        book = close.portfolio.book
        lot, = book.holdings
        change = dict(holdings=(lot.model_copy(update=dict(exit_reason="stop")),)) if fault == "exit" else {
            "entries" if fault == "entry" else fault: (object(),)}
        close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book.model_copy(update=change))))
    elif fault == "band":
        close = replace(close, portfolio=close.portfolio.model_copy(update=dict(band=object())))
    elif fault in ("notices", "dividends", "supplements", "quarantined"):
        close = replace(close, **{fault: ("AAA",)})
    elif fault == "raw":
        close.market.securities["A"] = close.market.securities["A"].model_copy(update=dict(raw_close=Decimal(106)))
    else:
        asset, decision, since = close.instruments["AAA"]
        if fault == "symbol":
            asset = asset.model_copy(update=dict(ticker="BBB"))
        elif fault == "asset":
            asset = asset.model_copy(update=dict(asset_id=UUID(int=999)))
        else:
            decision = decision.model_copy(update=dict(status="excluded"))
        close.instruments["AAA"] = (asset, decision, since)
    with pytest.raises(ValueError):
        source.check(repin(v, close, v.reference), market, previous, now)


@pytest.mark.parametrize("fault", ["missing", "bad_digest", "stale", "predates", "unresolved", "wrong_issuer"])
def test_issuer_must_be_current_for_listing_and_decision_even_when_correctly_pinned(monkeypatch, fault):
    market, v = synthetic(PRIOR)
    monkeypatch.setattr(source, "current", lambda *_: None)
    saved = json.loads(v.reference)
    data = saved["snapshot"]
    now = at(v)
    if fault == "stale":
        data["observed"] = (now - timedelta(days=30) + timedelta(seconds=1)).isoformat()
        asset, decision, _ = v.close.instruments["AAA"]
        v.close.instruments["AAA"] = asset, decision, market.close - timedelta(days=33)
    if fault == "predates":
        data["observed"] = (now - timedelta(days=12)).isoformat()
    if fault == "unresolved":
        data["anchors"][0][1] = None
    if fault == "wrong_issuer":
        data["rows"][0][2] = data["anchors"][0][1] = "0000000099"
    snapshot = Snapshot.model_validate(data)
    saved = dict(snapshot=snapshot.model_dump(mode="json"), digest=snapshot.digest)
    if fault == "bad_digest":
        saved["digest"] = "f"*64
    verified = repin(v, v.close, canonical_json(None if fault == "missing" else saved))
    if fault == "stale":
        source.check(verified, market, PRIOR, now)
        now += timedelta(seconds=1)
    with pytest.raises(ValueError):
        source.check(verified, market, PRIOR, now)


def test_exact_dated_issuer_successor_and_unique_current_identity():
    _, v = synthetic(PRIOR)
    asset, decision, since = v.close.instruments["AAA"]
    fti = asset.model_copy(update=dict(ticker="FTI", asset_id=UUID("3da39dd1-747d-4b23-99ab-e59c22a69ab7")))
    eligible = decision.model_copy(update=dict(composite="BBG00DL8NMV2", share_class="BBG00DL8NMT5"))
    cik = "0001681459"
    obs = Snapshot(observed=at(v) - timedelta(days=1), source_sha256="a"*64, adr_sha256=None,
                   rows=(("AAA", "NYSE", cik), ("FTI", "NYSE", cik)), anchors=(("AAA", cik), ("FTI", cik)))
    raw = canonical_json(dict(snapshot=obs.model_dump(mode="json"), digest=obs.digest))
    owned = {"13303": (str(fti.asset_id), "FTI", "SEC_CIK:1135152", eligible.composite, eligible.share_class)}
    v.close.instruments["FTI"] = fti, eligible, since
    assert source._issuers(v.close, raw, owned, at(v))
    duplicate = dict(owned, A=(str(asset.asset_id), "AAA", "SEC_CIK:1681459", decision.composite, decision.share_class))
    with pytest.raises(ValueError):
        source._issuers(v.close, raw, duplicate, at(v))
    v.close.instruments["FTI"] = fti, decision, since
    with pytest.raises(ValueError):
        source._issuers(v.close, raw, owned, at(v))


def test_defensive_bill_has_no_invented_corporate_issuer(monkeypatch):
    previous = PRIOR.model_copy(update=dict(lines=(PRIOR.lines[1],), exposure=Decimal(0)))
    market, v = synthetic(previous)
    monkeypatch.setattr(source, "current", lambda *_: None)
    model, _, _ = source.check(repin(v, v.close, b"null"), market, previous, at(v))
    assert model["assets"] == [dict(id=str(previous.lines[0].asset), symbol="BIL")]


def generation(tmp_path, monkeypatch, fault=None, special=None):
    """Only replace the outer scratch reconstruction. Use an actual dated cache, receipt and file seals."""
    market, sample = synthetic(PRIOR)
    now = at(sample)
    shared, replay = tmp_path / "shared", tmp_path / "replay"
    shared.mkdir(mode=0o700)
    replay.mkdir(mode=0o700)
    (replay / "history").mkdir()
    (replay / "context").mkdir()
    store.role(shared, "shared", initialize=True)
    context = canonical_json(dict(equity=dict(reference=json.loads(sample.reference))))
    log.write(replay / "context" / f"{market.close}.json", context)
    asset, decision, _ = sample.close.instruments["AAA"]
    listing = dict(sid="A", ticker="AAA", issuer="SEC_CIK:18", figi=[decision.composite, decision.share_class])
    if fault == "prior_figi":
        listing["figi"][0] = "BBG999999999"
    if fault == "prior_ticker":
        listing["ticker"] = "X"
    if fault == "prior_issuer":
        listing["issuer"] = "SEC_CIK:2"
    old = sample.close.portfolio
    lot, = old.book.holdings
    # Today's AAA was an entry on yesterday's close.
    book = old.book.model_dump(mode="json")
    book.update(session=str(PRIOR.close), holdings=[], entries=[dict(
        slot=lot.slot, security_id="A", issuer_id=lot.issuer_id, intended="100")])
    state = dict(session=str(PRIOR.close), assets={str(asset.asset_id): listing},
                 books={books.MAIN: dict(old.model_dump(mode="json"), book=book)})
    if special is not None:
        market, close, plans = special_generation(replay, market, sample, state, context, special, fault)
        previous = plans[-1]
    else:
        raw = log.encode(state)
        history = log.encode(dict(session=str(PRIOR.close), decision=dict(target=.55), checkpoint=log.digest(raw)))
        parent = log.digest(history)
        previous = PRIOR.model_copy(update=dict(lineage=parent))
        close = replace(sample.close, parent=parent)
        log.write(replay / "history" / f"{PRIOR.close}.json", history + (b" " if fault == "history" else b""))
        log.write(replay / "previous.gz", parent.encode() + gzip.compress(raw + (b" " if fault == "cache" else b"")))
    frame = shared / f"{market.shared_sha256}.aegis"
    receipt = dict(status="verified", books=61, voters=60, target=.55, trading_enabled=False, recovery_hold=True,
                   **market.model_dump(mode="json"))
    log.write(frame, b"private scratch fixture")
    log.write(commit.path(shared, market.shared_sha256), canonical_json(receipt))
    store.pin_day(shared, market.close, "f"*64)

    def consume(folder, pins, callback):
        assert folder == shared and pins == market.model_dump(mode="json")
        if fault == "during":
            log.write(folder / "extra", b"late")
        payload = context + (b" " if fault == "context" else b"")
        return callback(replay, close, payload, market.shared_sha256)

    monkeypatch.setattr(source.projection, "_replay", consume)
    monkeypatch.setattr(source.aegis_context, "_clock", lambda: now)
    return shared, market, previous if special is None else plans, frame, now


@pytest.mark.parametrize("fault", ["prior_figi", "prior_ticker", "prior_issuer", "cache", "context", "history", "during"])
def test_require_previous_intended_ownership_from_same_replay(tmp_path, monkeypatch, fault):
    shared, market, *_ = generation(tmp_path, monkeypatch, fault)
    with pytest.raises(ValueError, match="Unverified quiet source"):
        source.load(shared, market)


@pytest.mark.parametrize("fault", ["receipt", "day", "extra", "removed", "same_size", "replaced", "expired", "pin"])
def test_rechecked_private_generation_rejects_replacement_during_read(tmp_path, monkeypatch, fault):
    shared, market, previous, frame, now = generation(tmp_path, monkeypatch)
    v = source.load(shared, market)
    model, _, _ = source.check(v, market, previous, now)
    assert model["close"] == str(previous.opening)
    if fault == "receipt":
        commit.path(shared, market.shared_sha256).unlink()
    elif fault == "day":
        (shared / f"{market.close}.sha256").unlink()
    elif fault == "extra":
        log.write(shared / "other", b"conflict")
    elif fault == "removed":
        frame.unlink()
    elif fault == "same_size":
        frame.write_bytes(b"x"*frame.stat().st_size)
    elif fault == "replaced":
        data = frame.read_bytes()
        frame.unlink()
        log.write(frame, data)
    elif fault == "expired":
        monkeypatch.setattr(source.aegis_context, "_clock", lambda: now + timedelta(days=1))
    else:
        market = market.model_copy(update=dict(shared_sha256="c"*64))
    with pytest.raises(ValueError, match="Changed quiet source"):
        source.current(v, market)


def special_generation(replay, market, sample, state, context, special, fault):
    """OLD was sold before the most recent plan. A right could still be outstanding."""
    def write(day, prev, raw, payload):
        if day != market.close:
            log.write(replay / "context" / f"{day}.json", payload)
        decision = dict(target=.55, next_open=str(closing_calendar(day).next_session(day).date()))
        entry = log.encode(dict(session=str(day), previous=prev, decision=decision,
                                checkpoint=log.digest(raw), supplement=log.digest(payload)))
        log.write(replay / "history" / f"{day}.json", entry)
        return log.digest(entry)

    a, b = date(2026, 12, 28), date(2026, 12, 29)
    old_id = UUID(int=104)
    key = str(old_id)
    aaa = str(PRIOR.lines[0].asset)
    state["assets"][aaa]["cusip"] = "037833100"
    state["assets"][key] = dict(sid="O", ticker="OLD", cusip="594918104", issuer="SEC_CIK:19",
                                figi=["BBG012345670", "BBG012345671"])
    state["assets"][str(UUID(int=105))] = dict(sid="X", ticker="XXX", cusip="02079K305", issuer="SEC_CIK:20",
                                               figi=["BBG012345672", "BBG012345673"])

    def receipt(identifier):
        asset = state["assets"][identifier]
        return b64encode(log.encode(dict(id=identifier, symbol=asset["ticker"]))).decode()

    old = {"594918104": receipt(key)} if fault != "missing_old" else {}
    current = {"037833100": receipt(aaa)}
    if fault == "alias":
        current["78462F103"] = receipt(key)
    x = write(a, "a"*64, b"prior", log.encode(dict(equity=dict(listings=old))))
    y = write(b, x, b"prior", log.encode(dict(equity=dict(listings=current))))
    state["books"][books.MAIN]["book"] = dict(sample.close.portfolio.book.model_dump(mode="json"),
                                             session=str(PRIOR.close))
    prior = log.encode(state)
    parent = write(PRIOR.close, y, prior, b"{}")
    log.write(replay / "previous.gz", parent.encode() + gzip.compress(prior))
    if fault == "missing_now":
        del state["assets"][key]
    elif fault == "new_code":
        state["assets"][key]["cusip"] = "78462F103"
    elif fault == "no_code":
        del state["assets"][key]["cusip"]
    elif fault == "changed_issuer":
        state["assets"][key]["issuer"] = "SEC_CIK:99"
    raw = log.encode(dict(state, session=str(market.close)))
    lineage = write(market.close, parent, raw, context)
    log.write(replay / "latest.gz", lineage.encode() + gzip.compress(raw))
    close = replace(sample.close, parent=parent, lineage=lineage, supplements=special)
    old_line = PRIOR.lines[0].model_copy(update=dict(asset=old_id, symbol="OLD"))
    exit_line = old_line.model_copy(update=dict(start=Decimal(54), sell=Decimal(54), buy=Decimal(0)))
    held = tuple(line.model_copy(update=dict(start=Decimal(qty), buy=Decimal(0)))
                 for line, qty in zip(PRIOR.lines, ("54.99", "44.99"), strict=True))
    plans = (PRIOR.model_copy(update=dict(close=a, opening=b, lineage=x, lines=(old_line,))),
             PRIOR.model_copy(update=dict(close=b, opening=PRIOR.close, lineage=y, lines=(*PRIOR.lines, exit_line))),
             PRIOR.model_copy(update=dict(lineage=parent, lines=held)))
    return market.model_copy(update=dict(lineage=lineage)), close, plans


def special_row(**change):
    row = dict(symbol="XXX", cusip="02079K305", special=True, rate=Decimal("1.25"), foreign=False,
               ex_date="2026-12-30", process_date="2026-12-30", payable_date="2027-01-08", id=str(UUID(int=5)))
    return dict(row, **change)


def test_market_wide_special_requires_disjoint_proven_history_and_binds_every_row(tmp_path, monkeypatch):
    shared, market, plans, _, now = generation(tmp_path, monkeypatch, special=(special_row(),))
    v = source.load(shared, market)
    history = (plans[0].opening, plans)
    _, inputs, _ = source.check(v, market, plans[-1], now, history=history)
    assert inputs != v.inputs
    assert source.check(v, market, plans[-1], now + timedelta(seconds=1), history=history)[1] == inputs
    v.close.supplements[0]["rate"] = Decimal(2)
    with pytest.raises(ValueError, match="Unproven quiet continuation"):
        source.check(v, market, plans[-1], now, history=history)


@pytest.mark.parametrize("fault", ["missing_old", "missing_now", "new_code", "no_code", "changed_issuer",
                                   "alias", "no_history",
                                   "omitted", "gap", "lineage", "wrong_account", "missing_sale", "held", "former",
                                   "former_code", "former_symbol", "bill", "extra", "malformed", "unresolved",
                                   "duplicate", "future", "not_special"])
def test_exits_and_ambiguous_specials_do_not_clear_a_right(tmp_path, monkeypatch, fault):
    bad = {"held": dict(symbol="AAA", cusip="037833100"), "former": dict(symbol="OLD", cusip="594918104"),
           "former_code": dict(cusip="594918104"), "former_symbol": dict(symbol="OLD"),
           "bill": dict(symbol="BIL", cusip="78468R663"), "extra": dict(new_symbol="OLD"),
           "malformed": dict(cusip=None), "unresolved": dict(symbol="ZZZ", cusip="78462F103"),
           "future": dict(ex_date="2027-01-04"), "not_special": dict(special=False)}
    rows = (special_row(**bad.get(fault, {})), special_row(id=str(UUID(int=5 if fault == "duplicate" else 6))))
    shared, market, plans, _, now = generation(tmp_path, monkeypatch, fault, rows)
    v = source.load(shared, market)
    first, sale, previous = plans
    if fault == "omitted":
        plans = (sale, previous)
    elif fault == "gap":
        plans = (first, previous)
    elif fault == "lineage":
        plans = (first.model_copy(update=dict(lineage="1"*64)), sale, previous)
    elif fault == "wrong_account":
        plans = (first.model_copy(update=dict(account=UUID(int=42))), sale, previous)
    elif fault == "missing_sale":
        plans = (first, sale.model_copy(update=dict(lines=PRIOR.lines)), previous)
    history = None if fault == "no_history" else (first.opening, plans)
    with pytest.raises(ValueError, match="Unproven quiet continuation"):
        source.check(v, market, previous, now, history=history)
