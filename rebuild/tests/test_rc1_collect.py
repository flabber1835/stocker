from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_collect as capture, rc1_panel, v3_cycle
from stocker_batch.planning import PlanningRefused
from test_rc1_panel import start, following
from test_rc1_prices import NOW
from test_v3_history import initialize, mark
from test_v3_feed import listing, feed
from stocker_batch import execution, v3_posting


def test_collect_once_and_pin_prior_close_and_interval_evidence(disposable_database, tmp_path, monkeypatch):
    dsn = disposable_database
    catalog, prices, verified = start()
    day = catalog.session
    evidence = capture.Intervals(
        session=str(day), reference="dated listings",
        listings={key: dict(asset=v[0], first=str(v[1])) for key, v in verified.items()})
    panel = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, daily = following(panel)
    client = Mock()
    monkeypatch.setattr(capture, "MarketData", client)
    monkeypatch.setattr(capture.rc1_prices, "capture", Mock(side_effect=[prices, daily]))
    monkeypatch.setattr(capture.rc1_actions, "capture", Mock(return_value=Mock(groups={})))
    monkeypatch.setattr(capture.figi_cache, "read", lambda db, d: catalog if d == day else current)
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        capture.initialize(db)
        def collect(stamp=day, evidence=evidence):
            return capture.collect(dsn, tmp_path, stamp, NOW + timedelta(days=1), intervals=evidence)
        with pytest.raises(PlanningRefused) as short:
            collect(evidence=None)
        assert short.value.reason == "RC1_LISTING_HISTORY_REQUIRED"
        client.assert_not_called()
        assert collect()["status"] == "collected"
        assert collect()["status"] == "reused"
        with pytest.raises(PlanningRefused):
            collect(evidence=None)
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        client.assert_called_once()
        old, state = capture.restore(db, capture.latest(db))
        assert state.series == panel.series
        seed = panel.origin(Decimal("125000"), UUID(int=1))
        result = v3_cycle.project(db, seed.model_dump_json().encode())
        mark(db, result, "125000")
        db.execute("INSERT INTO stocker_sim.cash(balance) VALUES (125000)")
        directory = {sid: listing(current.session, asset_id=UUID(sid), ticker=ticker, issuer_id="SID:" + sid,
                                  cusip=ticker.zfill(9)) for sid, ticker in result["plan"]["action_tickers"].items()}
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,70)", [(s,) for s in directory])
        v3_posting.prepare(db, feed(), current.session, result["request_id"], result["plan_digest"], directory)
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        client.assert_called_once()
        opening = execution.run_simulated_open(dsn, current.session, v3_digest=result["plan_digest"])
        assert opening["status"] == "reconciled"
        assert collect(current.session, None)["status"] == "collected"
        assert collect(current.session, None)["status"] == "reused"
        assert client.call_count == 2
        db.execute("UPDATE stocker_rebuild.rc1_panel SET payload = 'bad'")
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        assert client.call_count == 2
