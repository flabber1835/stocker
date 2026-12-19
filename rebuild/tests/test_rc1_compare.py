from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import psycopg

from stocker_batch import postgres, rc1_actions, rc1_collect, rc1_compare, rc1_formation, rc1_handover
from stocker_batch import rc1_panel, rc1_project, rc1_rehearsal, sentinel_checkpoints, v3_feed
from test_rc1_formation import CASH, DAYS, panel
from test_rc1_panel import start, following
from test_rc1_prices import NOW
from test_v3_feed import listing, feed
from test_v3_history import initialize


def test_warm_comparison_ignores_account_ids_and_detects_economic_drift(disposable_databases, monkeypatch):
    day = DAYS[-1]
    a, b, c = (disposable_databases() for _ in range(3))
    for crash, targets in [(0, (a, b)), (1, (c,))]:
        source = replace(panel(crash=crash), bill=Decimal("91.53"))
        result = rc1_formation.replay(source, CASH) | dict(action_scope=rc1_actions.DELIVERY_SCOPE)
        digest = sha256(postgres.canonical_json(result)).hexdigest()
        replay = dict(sha256=digest), result, source
        monkeypatch.setattr(rc1_handover.rc1_cold_start, "_calculate", Mock(return_value=replay))
        for index, dsn in enumerate(targets):
            with psycopg.connect(dsn, autocommit=True) as db:
                initialize(db)
                rc1_collect.initialize(db)
                rc1_collect.figi_cache.initialize(db)
                rc1_handover.publish(db, None, day, CASH, UUID(int=901 + index), digest)
    match = rc1_compare.compare(a, b, day, day)
    assert match["status"] == "matched" and match["sessions"] == 1, match
    drift = rc1_compare.compare(a, c, day, day)
    assert drift["status"] == "different", drift
    changed = drift["first_difference"]
    assert {"panel", "market", "signals", "measurements", "checkpoint", "shadow_nav"} <= changed.keys()
    assert set(changed.values()) == {str(day)} and "equity" not in changed

    with psycopg.connect(b, autocommit=True) as db:
        def blocked():
            assert rc1_compare.compare(a, b, day, day)["status"] == "blocked"

        db.execute("UPDATE stocker_rebuild.rc1_publication SET seed=seed+1")
        blocked()
        db.execute("UPDATE stocker_rebuild.rc1_publication SET seed=seed-1")
        db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+1")
        blocked()
        db.execute("UPDATE stocker_sim.closing_equity SET equity=equity-1")
        db.execute("UPDATE stocker_rebuild.rc1_publication SET capture=%s", (bytes(32),))
        blocked()
        db.execute("UPDATE stocker_rebuild.rc1_publication SET capture=(SELECT digest FROM stocker_rebuild.rc1_panel)")
        db.execute("UPDATE stocker_rebuild.rc1_panel SET payload=payload || 'x'::bytea")
        blocked()
        db.execute("UPDATE stocker_rebuild.rc1_panel SET payload=substring(payload FOR length(payload)-1)")
        for session in (day, DAYS[-127]):
            assert rc1_compare.compare(a, b, day, day) == match
            db.execute(f"UPDATE {sentinel_checkpoints.TABLE} SET payload=payload || 'x'::bytea WHERE session=%s",
                       (session,))
            blocked()
            db.execute(f"UPDATE {sentinel_checkpoints.TABLE} SET payload=substring(payload FOR length(payload)-1) "
                       "WHERE session=%s", (session,))


def test_first_affected_session_and_incomplete_chains(disposable_databases, tmp_path, monkeypatch):
    a, b = disposable_databases(), disposable_databases()
    catalog, prices, verified = start()
    day = catalog.session
    current, daily = following(rc1_panel.assemble(catalog, prices, {}, verified=verified))
    last = current.session
    for source in (prices, daily):
        source.equities["BIL"] = source.equities["A0"]
    proof = rc1_collect.Intervals(reference="test", session=str(day),
                                  listings={k: dict(asset=x, first=str(d)) for k, (x, d, _) in verified.items()})
    monkeypatch.setattr(rc1_collect, "MarketData", Mock())
    monkeypatch.setattr(rc1_rehearsal, "MarketData", Mock())
    monkeypatch.setattr(rc1_rehearsal.rc1_universe, "observe", Mock(return_value=current))
    monkeypatch.setattr(rc1_collect.figi_cache, "read", lambda db, d: catalog if d == day else current)
    monkeypatch.setattr(rc1_collect.rc1_prices, "capture", Mock(side_effect=[prices, daily, prices, daily]))
    actions = feed()
    actions.groups = {}
    monkeypatch.setattr(rc1_collect.rc1_actions, "capture", Mock(return_value=actions))

    for index, dsn in enumerate((a, b)):
        with psycopg.connect(dsn, autocommit=True) as db:
            initialize(db)
            rc1_collect.initialize(db)
            rc1_collect.figi_cache.initialize(db)
            rc1_collect.collect(dsn, tmp_path, day, NOW, intervals=proof)
            account = UUID(int=901 + index)
            saved = rc1_project.project(db, day, account, Decimal("125000"))
            directory = {s: listing(last, ticker=t, asset_id=UUID(s), issuer_id="SID:" + s, cusip=t.zfill(9))
                         for s, t in saved["plan"]["action_tickers"].items()}
            review = v3_feed.DistributionReview(reference="dated", session=str(last), listings=directory,
                                                 ordinary={}, unresolved=())
            rc1_rehearsal.rehearse(dsn, last, account, tmp_path, review, NOW + timedelta(days=1))
    assert rc1_compare.compare(a, a, day, last)["status"] == "blocked"
    assert rc1_compare.compare(a, b, last, last)["status"] == "blocked"
    match = rc1_compare.compare(a, b, day, last)
    assert match["status"] == "matched" and match["sessions"] == 2, match
    with psycopg.connect(b, autocommit=True) as db:
        db.execute("UPDATE stocker_sim.closing_equity SET equity=equity-0.01 WHERE session=%s", (last,))
        drift = rc1_compare.compare(a, b, day, last)
        assert drift["status"] == "different" and drift["first_difference"] == {"equity": str(last)}
        db.execute("UPDATE stocker_rebuild.rc1_publication SET seed=1 WHERE session=%s", (day,))
        assert rc1_compare.compare(a, b, day, last)["status"] == "blocked"
        db.execute("UPDATE stocker_rebuild.rc1_publication SET seed=125000 WHERE session=%s", (day,))
        db.execute("DELETE FROM stocker_rebuild.rc1_publication WHERE session=%s", (last,))
        assert rc1_compare.compare(a, b, day, last)["status"] == "blocked"
