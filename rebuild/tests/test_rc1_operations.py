from datetime import date
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from stocker_batch import execution, paper_coordination, postgres, rc1_operations


def test_unknown_survives_session_change_and_no_sensitive_keys(disposable_database):
    dsn = disposable_database
    day, next_day = date(2026, 12, 8), date(2026, 12, 9)
    with psycopg.connect(dsn, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        assert not rc1_operations.render(dsn, day)[1]
        paper_coordination.initialize(db)
        page, ok = rc1_operations.render(dsn, day)
        assert not ok and "Journal unavailable" in page
        with db.transaction():
            assert paper_coordination.reserve_rc1(db)
        db.execute("CREATE SCHEMA stocker_sim")
        page, ok = rc1_operations.render(dsn, day)
        assert not ok and "Journal unavailable" in page
        db.execute("DROP SCHEMA stocker_sim")
        empty, ok = rc1_operations.render(dsn, day)
        assert ok and "No matching order records" in empty and "Absent" in empty
        account = UUID(int=123)
        db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT}(account_id) VALUES (%s)", (account,))
        key = "f"*64
        postgres.save_result(db, key, dict(status="preview"), target=day, payload={})
        result = dict(target_session=str(day), status="unknown", client_order_id="private-token")
        db.execute(f"""
            INSERT INTO {execution.INTENTS} (client_order_id, plan_request_id, security_id, shares, result, kind)
            VALUES ('private-token', %s, 'ABC', 2, %s, 'paper_exit')
        """, (key, Jsonb(result)))
        page, ok = rc1_operations.render(dsn, next_day)
        assert not ok and "Unknown orders across the journal · 1" in page and "ABC" in page and str(day) in page
        assert str(account) not in page and "private-token" not in page and key not in page
        assert "default-src 'none'" in page and "<script" not in page
        partial = dict(result, status="partial", filled_shares="1", fill_price="101.5")
        db.execute(f"UPDATE {execution.INTENTS} SET result=%s", (Jsonb(partial),))
        page, ok = rc1_operations.render(dsn, day)
        assert not ok and "PARTIAL" in page and "Unknown orders across the journal · 0" in page
        settled = dict(result, status="reconciled", filled_shares="2", fill_price="101.5")
        db.execute(f"UPDATE {execution.INTENTS} SET result=%s", (Jsonb(settled),))
        assert "ABC" not in rc1_operations.render(dsn, next_day)[0]
        page, ok = rc1_operations.render(dsn, day)
        assert ok and "RECONCILED" in page and "101.5" in page
        execution.record_preflight(db, day, key, dict(status="blocked"))
        assert not rc1_operations.render(dsn, day)[1]


def test_missing_dsn_cannot_use_local_defaults():
    page, ok = rc1_operations.render("", date(2026, 12, 9))
    assert not ok and "Journal unavailable" in page
