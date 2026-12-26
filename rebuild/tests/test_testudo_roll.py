"""The close, its receipt and the next day's rolling inputs commit together."""

from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import psycopg
import pytest

from stocker_batch import figi_cache, rc1_actions, rc1_collect, rc1_daily, testudo_roll as roll
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from stocker_batch.postgres import canonical_json
from test_testudo_collection import history
from test_testudo_daily import frames, tape


@pytest.fixture
def start(history, frames, tmp_path, monkeypatch):
    prior, expected, old, panel, links = history
    previous = replace(old, catalog=None)
    prev, day = prior.signals.session, panel.catalog.session
    fresh = {k: replace(v, since=day, observed=day) for k, v in panel.catalog.entries.items()}
    boundary = rc1_actions.Capture(*action_window(prev, prev), {})
    receipt = rc1_daily.receipt_path(tmp_path, day)
    receipt.parent.mkdir(mode=0o700)
    current = rc1_daily.Receipt(version="rc1-daily-1", session=str(day), captured_at=f"{day}T23:00:00Z",
                                catalog_sha256="a"*64, input_sha256="b"*64).encode()
    received = sha256(current).digest()

    def read(conn, root, session, **kwargs):
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        assert session == day
        return (panel.prices, rc1_actions.Capture(*action_window(day, day), {})), received

    monkeypatch.setattr(rc1_daily, "verified_receipt", read)
    monkeypatch.setattr(rc1_collect, "inventory", lambda *_: (figi_cache.Catalog(day, fresh), fresh))
    market = tape(frames[1])

    def init(db, *, snapshot=prior, pin=None):
        checkpoint = snapshot.model_dump_json().encode()
        review = canonical_json(dict(session=str(prev), expected_sha256=sha256(checkpoint).hexdigest(),
                                     history_sha256=roll.batch.history_digest(previous),
                                     links_sha256=roll.source.link_digest(links),
                                     boundary_sha256=roll.source.boundary_digest(prev, boundary)))
        proof = canonical_json(dict(schema="testudo-candidate/1", snapshot=sha256(checkpoint).hexdigest(),
                                    market=sha256(market).hexdigest(), trading_authorized=False,
                                    comparison=sha256(review).hexdigest(), session=str(prev)))
        digest = pin or sha256(proof).hexdigest()
        saved = roll.initialize(db, checkpoint, market, previous, links, boundary, proof, review, candidate=digest)
        return dict(origin=saved.tip.key, candidate=digest)

    return init, prior, expected, receipt, current, fresh, links


def test_close_restart_and_gap(start, disposable_database, monkeypatch):
    init, prior, expected, path, current, _, _ = start
    day = expected.signals.session
    with psycopg.connect(disposable_database, autocommit=True) as db, \
            psycopg.connect(disposable_database, autocommit=True) as collector:
        pins = init(db)
        old = roll.read(db, **pins)
        assert old.tip.state == prior

        def run(due=day):
            return roll.advance(db, collector, path.parents[1], due=due, **pins)

        with pytest.raises(ValueError):
            run()
        collector.read_only = True
        with pytest.raises(PlanningRefused):
            run(expected.decision.next_open)
        path.write_bytes(b"X"*1025)
        with pytest.raises(PlanningRefused):
            run(expected.decision.next_open)
        path.write_bytes(current)
        with monkeypatch.context() as m:
            m.setattr(roll, "_save", lambda *args: (_ for _ in ()).throw(RuntimeError("interrupted")))
            with pytest.raises(RuntimeError):
                run()
        assert roll.read(db, **pins) == old
        assert run(expected.decision.next_open) == day
        assert run() == day
    with psycopg.connect(disposable_database, autocommit=True) as db:
        result = roll.read(db, **pins)
        assert result.tip.state == expected
        assert json.loads(result.checkpoint) == dict(identity=old.tip.key, tip=result.tip.key, close=str(day))
        assert roll.batch._HISTORY.validate_json(result.history).catalog.session == day
        assert roll._LINKS.validate_json(result.links)
        assert db.execute("SELECT count(*) FROM testudo_research.closes").fetchone() == (2,)
        path.write_bytes(b"changed")
        with pytest.raises(ValueError):
            roll._prior(result, path.parents[1])
        with pytest.raises(ValueError):
            roll.read(db, origin=old.tip.key, candidate="0"*64)
        db.execute("UPDATE testudo_research.daily_inputs SET links='{}'")
        with pytest.raises(ValueError):
            roll.read(db, **pins)


def test_status_proves_packed_history_and_rechecks_legacy(start, disposable_database, monkeypatch):
    init, *_ = start
    with psycopg.connect(disposable_database, autocommit=True) as db:
        pins = init(db)
        full = roll.read(db, **pins)
        roll.verify_export(db, pins["candidate"], full)
        with pytest.raises(ValueError):
            roll.verify_export(db, pins["candidate"], replace(full, history=b"changed export"))
        with monkeypatch.context() as m:
            m.setattr(roll.gzip, "decompress", lambda data: pytest.fail("inflated during status"))
            assert roll.read(db, compact=True, **pins) == replace(full, history=None)
            for change in ("history=history||'x'::bytea", "links='{}'", "boundary='{}'",
                           "digest=set_byte(digest,56,255-get_byte(digest,56))", "digest=digest||'x'::bytea"):
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE testudo_research.daily_inputs SET " + change)
                    with pytest.raises(ValueError):
                        roll.read(db, compact=True, **pins)
        db.execute("UPDATE testudo_research.daily_inputs SET digest=substring(digest FROM 1 FOR 32)")
        assert roll.read(db, compact=True, **pins) == full
        db.execute("UPDATE testudo_research.daily_inputs SET history=%s", (roll.gzip.compress(b"altered"),))
        with pytest.raises(ValueError):
            roll.read(db, compact=True, **pins)


def test_start_checks_original_rank_and_pin(start, disposable_database):
    init, prior, *_ = start
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises(ValueError):
            init(db, pin="a"*64)
        book = prior.portfolio.book
        reverse = book.history[-1].model_copy(update={"order": book.history[-1].order[::-1]})
        altered = book.model_copy(update={"history": (*book.history[:-1], reverse)})
        modified = prior.portfolio.model_copy(update={"book": altered})
        with pytest.raises(ValueError):
            init(db, snapshot=prior.model_copy(update={"portfolio": modified}))
        assert init(db)["origin"]


def test_timer_cannot_advance_through_recovered_receipt(start, disposable_database):
    init, _, expected, path, current, *_ = start
    day = expected.signals.session
    changed = json.loads(current)
    changed.update(version="rc1-daily-recovered-1", captured_at=f"{expected.decision.next_open}T23:00:00Z")
    path.write_bytes(rc1_daily.Receipt.model_validate(changed).encode())
    with psycopg.connect(disposable_database, autocommit=True) as db, \
            psycopg.connect(disposable_database, autocommit=True) as collector:
        collector.read_only = True
        pins = init(db)
        with pytest.raises(PlanningRefused) as error:
            roll.advance(db, collector, path.parents[1], due=day, **pins)
        assert error.value.reason == "TESTUDO_OWNER_REVIEW_REQUIRED"
        assert roll.read(db, **pins).tip.key == pins["origin"]
        path.write_bytes(current)
        with pytest.raises(ValueError, match="unexpected Testudo review"):
            roll.advance(db, collector, path.parents[1], due=day, **pins, recovery_sha256="a"*64)
        assert roll.advance(db, collector, path.parents[1], due=day, **pins) == day


def test_unreviewed_issuer_cannot_enter_ranks(start, history):
    _, _, _, _, _, fresh, links = start
    key = next(iter(links))
    changed = links[key].model_copy(update={"asset": links[key].asset.model_copy(update={"ticker": "CHANGED"})})
    with pytest.raises(ValueError):
        roll._current(links | {key: changed}, fresh)
    new = roll._current({}, fresh)
    assert all(link.issuer_id.startswith("UNRESOLVED:") for link in new.values())
    market = SimpleNamespace(securities={str(key): object()})
    data = roll.source.Retained(history[3], SimpleNamespace(market=market), None, None)
    with pytest.raises(ValueError):
        roll._update(data, new)


def test_dormant_identity_survives_but_prices_do_not(start):
    _, _, _, _, _, fresh, links = start
    key = next(iter(links))
    active = roll._current(links, fresh)
    prior = active[key]
    dormant = roll._update(None, {}, active)
    saved = roll._LINKS.validate_json(roll._LINKS.dump_json(dormant))
    assert saved[key].previous_signal is None
    assert roll._current(saved, fresh)[key] == prior.model_copy(update={"previous_signal": None})
    decision = fresh[key].decision.model_copy(update={"share_class": "Z"*12})
    with pytest.raises(ValueError):
        roll._current(saved, {key: replace(fresh[key], decision=decision)})


def test_pinned_dated_identity_only_fills_missing_facts(start, history):
    _, _, _, _, _, fresh, _ = start
    key = next(iter(fresh))
    today = history[3].catalog.session
    active = roll._current({}, {key: fresh[key]})
    initial = active[key]
    data = roll.source.Retained(history[3], SimpleNamespace(market=SimpleNamespace(securities={})), None, None)
    changed = roll._update(data, active.copy(), {})
    state = SimpleNamespace(links=roll._LINKS.dump_json(changed))
    assert roll.identity_warnings(state) == ("TESTUDO_ISSUER_UNRESOLVED",)
    entry = dict(asset=initial.asset.model_dump(mode="json"), security_id=initial.security_id,
                 issuer_id="known", figi=initial.figi, cusip="000000002", reference="dated-reviewed-source")
    check = dict(predecessor="a"*64, session=str(today), additions=[entry])

    def supplement(links=active, rows=check, pin=None):
        raw = canonical_json(rows)
        return roll.registry.supplement(links, links, "a"*64, today, raw, pin or sha256(raw).hexdigest())

    updated = supplement()
    assert active[key].issuer_id.startswith("UNRESOLVED:")
    assert updated[key].issuer_id == "known" and updated[key].review[:2] == (today, entry["reference"])
    for invalid in (dict(predecessor="b"*64), dict(session="2001-01-02"), dict(additions=[entry, entry]),
                    dict(additions=[dict(entry, figi=["Z"*12, "Y"*12])]),
                    dict(additions=[dict(entry, security_id="other")])):
        with pytest.raises(ValueError):
            supplement(rows=check | invalid)
    with pytest.raises(ValueError):
        supplement(pin="0"*64)
    with pytest.raises(ValueError):
        supplement(updated, dict(check, additions=[dict(entry, issuer_id="changed")]))
    partial = updated[key].model_copy(update=dict(cusip=None))
    assert supplement({key: partial}) == updated
    announcement = roll.source.Announcement(event=key, due=today, processed=today, fingerprint="a"*64)
    incomplete = partial.model_copy(update=dict(outstanding=(announcement,)))
    state = SimpleNamespace(links=roll._LINKS.dump_json({key: incomplete}))
    assert roll.identity_warnings(state) == ("TESTUDO_DIVIDEND_IDENTITY_MISSING",)
