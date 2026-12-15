import json
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import psycopg

from stocker_batch import rc1_collect, rc1_project, rc1_report
from test_rc1_panel import start
from test_rc1_prices import NOW
from test_v3_history import initialize


def test_native_snapshot_is_read_only_and_refuses_missing_or_changed_evidence(
        disposable_database, tmp_path, monkeypatch):
    dsn = disposable_database
    catalog, prices, verified = start()
    day = catalog.session
    account = UUID(int=1234)
    prices.equities["BIL"] = prices.equities["A0"]
    proof = rc1_collect.Intervals(
        session=str(day), reference="private proof",
        listings={key: dict(asset=v[0], first=str(v[1])) for key, v in verified.items()})
    monkeypatch.setattr(rc1_collect, "MarketData", Mock())
    monkeypatch.setattr(rc1_collect.rc1_prices, "capture", Mock(return_value=prices))
    monkeypatch.setattr(rc1_collect.rc1_actions, "capture", Mock(return_value=Mock(groups={})))
    monkeypatch.setattr(rc1_collect.figi_cache, "read", lambda db, d: catalog)
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        rc1_collect.initialize(db)
        rc1_collect.figi_cache.initialize(db)
        assert rc1_report.report("", day)["status"] == "blocked"
        assert rc1_report.report(dsn, day)["reason"] == "RC1_PANEL_NOT_CURRENT"
        rc1_collect.collect(dsn, tmp_path, day, NOW, intervals=proof)
        assert rc1_report.report(dsn, day)["reason"] == "RC1_PUBLICATION_UNAVAILABLE"
        published = rc1_project.project(db, day, account, Decimal("125000"))
        original = rc1_report._snapshot

        def snapshot(reader, session):
            assert reader.execute("SHOW transaction_read_only").fetchone() == ("on",)
            return original(reader, session)

        monkeypatch.setattr(rc1_report, "_snapshot", snapshot)
        data = rc1_report.report(dsn, day)
        assert data["status"] == "observed", data
        assert len(data["entries"]) == 20 and not data["holdings"]
        assert data["plan_digest"] == published["plan_digest"]
        assert str(account) not in json.dumps(data) and "private proof" not in json.dumps(data)
        assert data == rc1_report.report(dsn, day)
        db.execute("UPDATE stocker_rebuild.rc1_publication SET capture='broken'")
        assert rc1_report.report(dsn, day)["reason"] == "RC1_PUBLICATION_UNAVAILABLE"
