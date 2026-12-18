"""Measure pending-session work and exercise independent evidence on disposable journals."""

from datetime import date, timedelta
from unittest.mock import Mock

from psycopg.types.json import Jsonb
import pytest

from deploy import rc1_database
from stocker_batch import execution, paper_coordination as coord, postgres, rc1_approval, rc1_reconcile
from test_rc1_approval import journal
from test_rc1_journal_separation import command, counts


START = date(2020, 1, 1)


def _history(db, sessions):
    """One approval per date, four legs each and occasional reviewed exclusions."""
    db.execute(f"""
        INSERT INTO {postgres.TABLE} (request_id, target_session, frozen_input, result)
        SELECT 'plan-' || n, %s::date + n, '{{}}', '{{"status":"rc1_supervised"}}'
        FROM generate_series(1, %s) n
    """, (START, sessions))
    db.execute(f"""
        INSERT INTO {coord.APPROVALS}
            (approval_id, plan_request_id, account_id, target_session, nonce, rc1_verified_at, rc1_review)
        SELECT 'approval-' || n, 'plan-' || n, '00000000-0000-0000-0000-000000000001', %s::date + n,
               gen_random_uuid(), now(), CASE WHEN n %% 20 = 0 THEN
                   jsonb_build_object('unattempted', jsonb_build_object('excluded-' || n, 'Z')) END
        FROM generate_series(1, %s) n
    """, (START, sessions))
    db.execute(f"""
        INSERT INTO {execution.INTENTS} (client_order_id, plan_request_id, security_id, shares, result, kind)
        SELECT 'intent-' || n || '-' || leg, 'plan-' || n, 'S' || leg, 1, '{{"status":"reconciled"}}', 'paper_exit'
        FROM generate_series(1, %s) n CROSS JOIN generate_series(1, 4) leg
    """, (sessions,))
    db.execute(f"""
        INSERT INTO {coord.CLAIMS}
        SELECT client_order_id, approval_id, gen_random_uuid()
        FROM {execution.INTENTS} JOIN {coord.APPROVALS} USING (plan_request_id)
    """)
    db.execute(f"""
        INSERT INTO {execution.PREFLIGHT}
        SELECT target_session, request_id, '{{}}' FROM {postgres.TABLE}
    """)


def _visits(node, tables):
    own = 0
    if node.get("Relation Name") in tables:
        own = node["Actual Loops"] * (node["Actual Rows"] + node.get("Rows Removed by Filter", 0))
    return own + sum(_visits(child, tables) for child in node.get("Plans", ()))


@pytest.mark.parametrize("sessions", [252, 1260])
def test_pending_work_does_not_multiply_approvals_by_orders(journal, sessions):
    _history(journal, sessions)
    journal.execute(f"ANALYZE {postgres.TABLE}, {coord.APPROVALS}, {coord.CLAIMS}, "
                    f"{execution.INTENTS}, {execution.PREFLIGHT}")
    capture = Mock()
    capture.execute.return_value = ()
    rc1_approval.pending(capture)
    query, params = capture.execute.call_args.args
    report = journal.execute("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + query, params).fetchone()[0][0]
    plan = report["Plan"]
    visits = _visits(plan, {"open_intents", "paper_submission_claims", "open_preflight"})
    print(f"{sessions} sessions, {visits} order/claim/preflight rows, "
          f"{plan['Shared Hit Blocks'] + plan['Shared Read Blocks']} blocks, {report['Execution Time']} ms")
    assert plan["Actual Rows"] == 0
    # Allow global hash scans or indexed probes, but never a complete scan per approval.
    assert visits < 32 * sessions
    assert _visits(plan, {"paper_plan_approvals"}) < 4 * sessions


def test_repeated_terminal_checks_include_conflicts_without_scanning_history(journal):
    _history(journal, 1260)
    journal.execute(f"""
        UPDATE {execution.INTENTS} i SET result=i.result || jsonb_build_object('target_session', a.target_session)
        FROM {coord.APPROVALS} a WHERE a.plan_request_id=i.plan_request_id
    """)
    day = START + timedelta(days=20)
    journal.execute(f"""
        UPDATE {execution.INTENTS} SET result=result || jsonb_build_object('target_session', %s::date)
        WHERE client_order_id='intent-1-1'
    """, (day,))
    journal.execute(f"ANALYZE {execution.INTENTS}")
    rows = rc1_reconcile._session_intents(journal, "plan-20", day)
    assert len(rows) == 5 and {r[4] for r in rows} == {"plan-1", "plan-20"}
    assert len(rc1_reconcile._session_intents(journal, "plan-1", START + timedelta(days=1))) == 4
    # One review every 20 sessions. Measure only the receipt query, independently of validation.
    capture = Mock()
    visits = 0
    for n in range(20, 1261, 20):
        rc1_reconcile._session_intents(capture, f"plan-{n}", START + timedelta(days=n))
        query, params = capture.execute.call_args.args
        report = journal.execute("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + query, params).fetchone()[0][0]
        visits += _visits(report["Plan"], {"open_intents"})
    print(f"63 reviewed dates, {visits} receipt rows")
    assert visits < 63 * 16


def test_exclusions_check_global_keys_and_handle_malformed_maps(journal):
    _history(journal, 4)
    exclusions = ({"missing": "X", "claim-only": "Y"}, {"intent-only": "Z"}, {}, {"unmatched": "intent-only"})
    for n, excluded in enumerate(exclusions, 1):
        journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=%s WHERE approval_id=%s",
                        (Jsonb(dict(unattempted=excluded)), f"approval-{n}"))
    assert rc1_approval.pending(journal) == []
    journal.execute(f"INSERT INTO {coord.CLAIMS} VALUES ('claim-only', 'approval-4', gen_random_uuid())")
    journal.execute(f"""
        INSERT INTO {execution.INTENTS} (client_order_id, plan_request_id, security_id, shares, result, kind)
        VALUES ('intent-only', 'plan-3', 'Y', 1, '{{"status":"unknown"}}', 'paper_exit')
    """)
    days = [START + timedelta(days=i) for i in range(1, 5)]
    assert rc1_approval.pending(journal) == days[:2]
    assert rc1_approval.pending(journal, resume="approval-1") == [days[1]]
    for malformed in (None, ["intent-only"], "other", 0):
        journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=%s WHERE approval_id='approval-3'",
                        (Jsonb(dict(unattempted=malformed)),))
        assert rc1_approval.pending(journal) == days[:3]
    journal.execute(f"UPDATE {postgres.TABLE} SET result='{{}}' WHERE request_id='plan-1'")
    assert rc1_approval.pending(journal) == days[1:3]


def test_pending_before_and_after_repeated_initialization(journal, disposable_database, monkeypatch):
    _history(journal, 4)
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=NULL")
    journal.execute(f"DELETE FROM {execution.INTENTS} WHERE plan_request_id!='plan-1'")
    journal.execute(f"DELETE FROM {coord.CLAIMS} WHERE approval_id!='approval-2'")
    journal.execute(f"DELETE FROM {execution.PREFLIGHT} WHERE plan_request_id!='plan-3'")
    before = counts(journal)
    expected = [START + timedelta(days=i) for i in range(1, 4)]
    indexes = {"open_intents_session": "open_intents USING btree (((result ->> 'target_session'::text)))",
               "open_preflight_plan": "open_preflight USING btree (plan_request_id)",
               "paper_submission_claims_approval": "paper_submission_claims USING btree (approval_id)"}
    for name in indexes:
        journal.execute(f"DROP INDEX stocker_rebuild.{name}")
    assert rc1_approval.pending(journal) == expected
    for _ in range(2):
        assert command(monkeypatch, disposable_database, "init-paper-db", "--rc1") == 0
        rc1_database._schema(journal, "paper")
        definitions = dict(journal.execute("""
            SELECT indexname, indexdef FROM pg_indexes WHERE schemaname='stocker_rebuild'
        """))
        assert all(definitions[name].endswith(spec) for name, spec in indexes.items())
        assert counts(journal) == before
        assert rc1_approval.pending(journal) == expected
