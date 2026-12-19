"""Bridge the real formation and simulated evening journals with synthetic providers."""

from datetime import datetime, time, timedelta, timezone
from functools import partial
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import figi, figi_cache, rc1_auto_review, rc1_daily, rc1_evidence, rc1_handover
from stocker_batch import rc1_project, rc1_rehearsal, rc1_restart, rc1_schedule, v3_feed
from stocker_batch.alpaca_data import PAPER_ORIGIN
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_allocation import BILL
from test_figi import asset
from test_figi_cache import NO, YES
from test_rc1_auto_review import _bar
from test_rc1_handover import CASH, DAY, OPEN, SIM, database, environment, prepare
from test_v3_feed import feed


def _code(key):
    return next(c for i in range(10) if rc1_evidence.valid_cusip(c := f"{key.int:08d}{i}"))


def _provider(monkeypatch, data):
    entries = {s.asset.asset_id: figi_cache.Entry(s.asset, OPEN, YES, OPEN) for s in data.stocks.values()}
    bill, = figi.inventory([asset(BILL, 999)])
    entries[bill.asset_id] = figi_cache.Entry(bill, OPEN, NO, OPEN)
    records = {"/v2/assets/" + _code(key): asset(entry.asset.ticker, key.int) for key, entry in entries.items()}
    source = feed()
    source._get_json.side_effect = lambda origin, path, params: (
        records[path] if origin == PAPER_ORIGIN else dict(corporate_actions={}, next_page_token=None))
    values = {BILL: data.bill, "SPY": data.spy[DAY]}
    source.historical_rows = Mock(side_effect=lambda symbols, days, adjustment, close: {
        t: {d: _bar(values.get(t, 420)) for d in days} for t in symbols})
    monkeypatch.setattr(figi_cache, "read", lambda db, day: figi_cache.Catalog(day, entries) if day >= OPEN else None)
    monkeypatch.setattr(rc1_daily, "MarketData", lambda: source)
    factory = Mock(return_value=source)
    monkeypatch.setattr(rc1_auto_review, "publish", partial(rc1_auto_review.publish, source_factory=factory))
    return factory


def _manual(db, day, prior, path):
    plan = rc1_project.project(db, prior, SIM, CASH if prior == DAY else None)["plan"]
    ids = {sid: (UUID(sid), ticker) for sid, ticker in plan["action_tickers"].items()}
    if day != OPEN:
        ids[BILL] = UUID(int=999), BILL
    listings = {sid: v3_feed.Listing(session=str(day), asset_id=key, ticker=ticker,
                                      issuer_id="SID:" + sid, cusip=_code(key))
                for sid, (key, ticker) in ids.items()}
    review = v3_feed.DistributionReview(session=str(day), reference="fixture", listings=listings,
                                       ordinary={}, unresolved=())
    path.write_text(review.model_dump_json())


def _check_readiness(dsn, root, day, stamp, path, run, capsys, reason):
    saved = path.read_bytes()
    listings = json.loads(saved)["listings"]
    sid = BILL if BILL in listings else next(iter(listings))
    code = listings[sid]["cusip"]
    changes = [{"cusip": code[:8] + str((int(code[-1]) + 1) % 10)}]
    if sid == BILL:
        changes.append({"asset_id": str(UUID(int=998))})
    for change in changes:
        candidate = json.loads(saved)
        candidate["listings"][sid].update(change)
        path.write_text(json.dumps(candidate))
        report = rc1_restart.recover(dsn, root, SIM, day, now=stamp)
        assert report["status"] == "blocked" and report["reason"] == reason
        assert run() == 1
        assert json.loads(capsys.readouterr().err)["reason"] == reason
    path.write_bytes(saved)
    report = rc1_restart.recover(dsn, root, SIM, day, now=stamp)
    assert report["status"] == "ready" and report["evidence_only"]


@pytest.mark.parametrize("decision", [YES, NO.model_copy(update={"share_class": None})])
def test_bill_requires_complete_excluded_classification(decision):
    bill, = figi.inventory([asset(BILL, 999)])
    catalog = figi_cache.Catalog(OPEN, {bill.asset_id: figi_cache.Entry(bill, OPEN, decision, OPEN)})
    listing = v3_feed.Listing(session=str(OPEN), asset_id=bill.asset_id, ticker=BILL,
                              issuer_id="fixture", cusip=_code(bill.asset_id))
    review = v3_feed.DistributionReview(session=str(OPEN), reference="fixture", listings={BILL: listing},
                                       ordinary={}, unresolved=())
    with pytest.raises(PlanningRefused) as blocked:
        rc1_rehearsal.check_review_identity(None, {}, review, catalog)
    assert blocked.value.reason == "RC1_BILL_REVIEW_REQUIRED"


def test_seed_then_first_held_bill_then_automatic(database, disposable_database, environment, monkeypatch, capsys):
    db, dsn = database, disposable_database
    formation, data, digest = prepare(environment, monkeypatch, crash=6)
    rc1_handover.publish(db, formation, DAY, CASH, SIM, digest)
    factory = _provider(monkeypatch, data)
    root = formation.parent / "captures"
    (root / "reviews").mkdir(parents=True)
    env = dict(STOCKER_RC1_DIRECTORY=str(root), STOCKER_RC1_SHADOW_ACCOUNT=str(SIM), STOCKER_PLANNING_DSN=dsn)
    monkeypatch.setattr(rc1_schedule, "_configured", lambda env: True)

    def run():
        return rc1_schedule.run_job(env, rc1_schedule.Mode.AUTOMATIC, clock=lambda: stamp,
                                    wait=lambda _: pytest.fail("a missing independent review cannot be retried"))

    for i, reason in enumerate(("RC1_SEED_REVIEW_REQUIRED", "RC1_BILL_REVIEW_REQUIRED", None)):
        day = OPEN + timedelta(days=i)
        stamp = datetime.combine(day, time(21, 35), timezone.utc)
        path = root / "reviews" / f"{day}.json"
        rc1_daily.capture_day(db, root, day, stamp, clock=lambda: stamp)
        if reason:
            assert run() == 1
            alert = json.loads(capsys.readouterr().err)
            assert alert["reason"] == reason and alert["attempt"] == 1
            assert not path.exists()
            factory.assert_not_called()
            assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_rehearsal").fetchone() == (i,)
            _manual(db, day, day - timedelta(days=1), path)
            _check_readiness(dsn, root, day, stamp, path, run, capsys, reason)
            assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_rehearsal").fetchone() == (i,)
        assert run() == 0
        assert json.loads(capsys.readouterr().out)["status"] == "projected"
        assert json.loads(path.read_bytes())["reference"].startswith("auto:") == (reason is None)
        result = rc1_restart.recover(dsn, root, SIM, day, apply=True, now=stamp, scheduled=True)
        assert result["status"] == "ready" and result["replayed"] == 0
        assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_rehearsal").fetchone() == (i + 1,)
    factory.assert_called_once_with()
