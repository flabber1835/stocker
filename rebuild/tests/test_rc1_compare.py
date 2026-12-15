from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import psycopg

from stocker_batch import rc1_collect, rc1_compare, rc1_panel, rc1_project, rc1_rehearsal, v3_feed
from test_rc1_panel import start, following
from test_rc1_prices import NOW
from test_v3_feed import listing, feed
from test_v3_history import initialize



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
