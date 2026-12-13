from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, postgres, simulator
from stocker_batch.planning import CloseInput, plan_close

from cli_helpers import crash_morning, run

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CASE = FIXTURES / "held-session.json"
EXPECTED = FIXTURES / "legacy-held-session.expected.json"
VARIANTS = json.loads((FIXTURES / "legacy-held-variants.expected.json").read_text())


@pytest.fixture
def database(disposable_database):
    run(disposable_database, "init-db")
    return disposable_database


def saved_rows(dsn: str) -> list:
    with psycopg.connect(dsn) as connection:
        return connection.execute("""
            SELECT target_session::text, frozen_input, result
            FROM stocker_rebuild.close_runs ORDER BY target_session NULLS LAST
        """).fetchall()


def save_payload(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, sort_keys=True, indent=4))
    return path


def plan(dsn: str, path: Path, *, blocked: bool = False) -> dict:
    process = run(dsn, "plan-close", str(path), exit_code=int(blocked))
    assert process.stdout.strip(), process.stderr
    return json.loads(process.stdout)


def wait_for_lock(dsn: str, application_name: str, *, lock_type: str = "advisory"):
    deadline = monotonic() + 10
    with psycopg.connect(dsn, autocommit=True) as connection:
        while monotonic() < deadline:
            waiting = connection.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_locks JOIN pg_stat_activity USING (pid)
                    WHERE application_name = %s AND locktype = %s AND NOT granted
                )
            """, (application_name, lock_type)).fetchone()[0]
            if waiting:
                return
            sleep(0.02)
    pytest.fail(f"{application_name} did not wait for a {lock_type} lock")


def assert_legacy_numeric(actual, expected):
    reference = Decimal(expected)
    tolerance = max(Decimal("0.000000001"), abs(reference) * Decimal("0.000000000000001"))
    assert abs(Decimal(actual) - reference) <= tolerance


@pytest.mark.parametrize("variant", VARIANTS)
def test_offline_variants_match_the_legacy_reference(variant):
    witness = VARIANTS[variant]
    payload = json.loads(CASE.read_text())
    for field, value in witness["overrides"].items():
        *parents, key = field.split(".")
        parent = payload
        for item in parents:
            parent = parent[item]
        parent[key] = value

    reference = witness["reference"]
    assert reference["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    assert reference["fixture_sha256"] == hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    expected = reference["plan"]
    actual = plan_close(CloseInput.model_validate(payload))
    for key in ("close_session", "target_session"):
        assert actual[key] == expected[key], key
    for key in ("shadow_cash", "shadow_nav", "target_core_exposure", "cash_weight"):
        assert_legacy_numeric(actual[key], expected[key])

    weights = actual["target_weights"]
    assert weights.keys() == expected["target_weights"].keys()
    nav = Decimal(actual["shadow_nav"])
    for security, value in weights.items():
        assert_legacy_numeric(value, expected["target_weights"][security])
        shares = Decimal(payload["prior"]["positions"][security]["shares"])
        mark = Decimal(payload["snapshot"]["closes"][security]["raw"])
        weight = Decimal(value)
        assert weight * nav <= shares * mark < (weight + Decimal("0.000000000001")) * nav
    assert Decimal(actual["cash_weight"]) + sum(map(Decimal, weights.values())) == 1

    assert actual["exits"].keys() == expected["exits"].keys()
    for security, quantity in expected["exits"].items():
        assert_legacy_numeric(actual["exits"][security], quantity)
        assert Decimal(actual["exits"][security]) == Decimal(payload["prior"]["positions"][security]["shares"])
    assert actual["holdings"].keys() == expected["holdings"].keys()
    for security, holding in expected["holdings"].items():
        new = actual["holdings"][security]
        assert new["sessions_held"] == holding["sessions_held"]
        for key in ("shares", "peak_signal_close"):
            assert_legacy_numeric(new[key], holding[key])


def test_saved_plan_matches_the_legacy_reference_and_is_idempotent(database, tmp_path):
    expected = json.loads(EXPECTED.read_text())
    assert expected["fixture_sha256"] == hashlib.sha256(CASE.read_bytes()).hexdigest()
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    baseline = plan(database, CASE)
    assert baseline["status"] == "planned"
    assert baseline["plan"] == expected["plan"]

    differently_formatted = save_payload(tmp_path / "same-case.json", json.loads(CASE.read_text()))
    assert plan(database, differently_formatted) == baseline
    assert saved_rows(database) == [
        (expected["plan"]["target_session"], json.loads(CASE.read_text()), baseline),
    ]


def test_incomplete_input_records_a_failure_without_publishing_a_plan(database, tmp_path):
    payload = json.loads(CASE.read_text())
    del payload["snapshot"]["closes"]["ALPHA"]
    path = save_payload(tmp_path / "incomplete.json", payload)

    failure = plan(database, path, blocked=True)
    assert failure["status"] == "blocked"
    assert failure["reason"] == "INPUT_COVERAGE"
    assert "plan" not in failure
    assert plan(database, path, blocked=True) == failure
    assert saved_rows(database) == [(None, None, failure)]


def test_missing_snapshot_is_recorded_and_can_recover(database, tmp_path):
    path = tmp_path / "closing.json"

    blocked = plan(database, path, blocked=True)
    assert blocked["status"] == "blocked"
    assert blocked["reason"] == "SNAPSHOT_MISSING"
    assert "plan" not in blocked
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert plan(read_only, path, blocked=True) == blocked
    assert saved_rows(database) == [(None, None, blocked)]

    path.write_bytes(CASE.read_bytes())
    ready = plan(database, path)
    assert ready["status"] == "planned"
    assert ready["plan"] == json.loads(EXPECTED.read_text())["plan"]
    assert [row[2] for row in saved_rows(database)] == [ready, blocked]


@pytest.mark.parametrize(
    ("isolation", "changed_input"),
    [pytest.param("read committed", False, id="read-committed"),
     pytest.param("repeatable read", False, id="repeatable-read"),
     pytest.param("serializable", False, id="serializable"),
     pytest.param("read committed", True, id="different-snapshot")],
)
def test_parallel_reruns_run_the_strategy_once(database, monkeypatch, isolation, changed_input):
    started = Event()
    release = Event()

    def run_strategy(inputs, *, target_session):
        started.set()
        assert release.wait(timeout=20)
        return plan_close(inputs, target_session=target_session)

    def close(dsn, raw):
        with psycopg.connect(dsn) as connection:
            result = postgres.run_close(connection, raw)
            assert connection.execute("SHOW transaction_isolation").fetchone() == (isolation,)
            return result

    strategy = Mock(side_effect=run_strategy)
    monkeypatch.setattr(postgres, "plan_close", strategy)
    setting = isolation.replace(" ", "\\ ")
    first_dsn = make_conninfo(database, options=f"-c default_transaction_isolation={setting}")
    second_dsn = make_conninfo(first_dsn, application_name="closing-retry")
    raw = alternate = CASE.read_bytes()
    if changed_input:
        payload = json.loads(raw)
        payload["snapshot"]["closes"]["BRAVO"]["raw"] = "13"
        alternate = json.dumps(payload).encode()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(close, first_dsn, raw)
        try:
            assert started.wait(timeout=10)
            second = pool.submit(close, second_dsn, alternate)
            wait_for_lock(database, "closing-retry")
        finally:
            release.set()
        published = first.result(timeout=15)
        retry = second.result(timeout=15)
    assert published["status"] == "planned"
    if changed_input:
        assert retry["reason"] == "SESSION_ALREADY_PLANNED"
    else:
        assert retry == published
    strategy.assert_called_once()
    assert len(saved_rows(database)) == (2 if changed_input else 1)


@pytest.mark.parametrize(
    ("case", "reason"),
    [("malformed", "INVALID_JSON"), ("directory", "SNAPSHOT_UNREADABLE"), ("calendar", "INVALID_SESSION")],
)
def test_closing_failure_is_saved_and_retry_is_read_only(database, tmp_path, case, reason):
    path = tmp_path / "snapshot.json"
    if case == "malformed":
        path.write_text("{")
    elif case == "directory":
        path.mkdir()
    else:
        payload = json.loads(CASE.read_text())
        payload["snapshot"]["session"] = "9999-12-31"
        save_payload(path, payload)

    blocked = plan(database, path, blocked=True)
    assert blocked["reason"] == reason
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert plan(read_only, path, blocked=True) == blocked
    assert saved_rows(database) == [(None, None, blocked)]


def test_changed_snapshot_cannot_replace_an_existing_session_plan(database, tmp_path):
    baseline = plan(database, CASE)
    payload = json.loads(CASE.read_text())
    payload["snapshot"]["closes"]["BRAVO"]["raw"] = "13"
    failure = plan(database, save_payload(tmp_path / "different.json", payload), blocked=True)

    assert failure["reason"] == "SESSION_ALREADY_PLANNED"
    assert [row[2] for row in saved_rows(database)] == [baseline, failure]


def test_a_prior_planner_version_keeps_its_committed_plan(database):
    payload = json.loads(CASE.read_text())
    prior_plan = json.loads(EXPECTED.read_text())["plan"]
    session = prior_plan["target_session"]
    content = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    old_id = hashlib.sha256(b"held-close-v1\0" + content).hexdigest()
    prior = {"status": "planned", "request_id": old_id, "planner_version": "held-close-v1", "plan": prior_plan}
    with psycopg.connect(database) as connection:
        connection.execute("""
            INSERT INTO stocker_rebuild.close_runs (request_id, target_session, frozen_input, result)
            VALUES (%s, %s, %s, %s)
        """, (old_id, session, Jsonb(payload), Jsonb(prior)))
        connection.execute("INSERT INTO stocker_sim.positions VALUES ('ALPHA', 4.5)")
        connection.execute("INSERT INTO stocker_sim.quotes VALUES ('ALPHA', 8)")

    conflict = plan(database, CASE, blocked=True)
    assert conflict["reason"] == "SESSION_ALREADY_PLANNED"
    assert saved_rows(database) == [(session, payload, prior), (None, None, conflict)]
    assert morning(database, exit_code=1)["reason"] == "PLAN_DISPUTED"
    run(database, "review-plan", old_id, conflict["request_id"], "confirm-original", "--evidence", "checked-v1")
    assert morning(database)["client_order_id"] == f"sim-{old_id}"


def test_a_stressed_controller_case_is_recorded_as_outside_this_slice(database, tmp_path):
    payload = json.loads(CASE.read_text())
    payload["prior"]["peak_nav"] = "1200"
    failure = plan(database, save_payload(tmp_path / "stress.json", payload), blocked=True)

    assert failure["reason"] == "UNSUPPORTED_EXPOSURE"
    assert saved_rows(database) == [(None, None, failure)]


def test_closed_exchange_session_is_blocked(database, tmp_path):
    payload = json.loads(CASE.read_text())
    payload["snapshot"]["session"] = "2026-11-26"
    failure = plan(database, save_payload(tmp_path / "thanksgiving.json", payload), blocked=True)

    assert failure["reason"] == "INVALID_SESSION"
    assert saved_rows(database) == [(None, None, failure)]


def seed_morning(database, exit_shares=Decimal("4.5"), *, prices=True):
    planned = plan(database, CASE)
    with psycopg.connect(database) as connection:
        connection.execute(
            "INSERT INTO stocker_sim.positions (security_id, shares) VALUES ('ALPHA', %s), ('BRAVO', 7.5)",
            (exit_shares,),
        )
        if prices:
            connection.execute("INSERT INTO stocker_sim.quotes VALUES ('ALPHA', 8), ('BRAVO', 12)")
    return planned


def morning(dsn, session="2026-11-27", *, exit_code=0):
    process = run(dsn, "simulate-open", session, exit_code=exit_code)
    assert process.stdout.strip(), process.stderr
    return json.loads(process.stdout)


def preflight_results(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute("""
            SELECT target_session::text, plan_request_id, result
            FROM stocker_rebuild.open_preflight
        """).fetchall()


def test_no_trade_is_saved_and_opening_skips_calendar_import(database, tmp_path):
    payload = json.loads(CASE.read_text())
    payload["snapshot"]["closes"]["ALPHA"]["signal"] = "7.01"
    payload["prior"]["positions"]["ALPHA"]["review_completed"] = True
    planned = plan(database, save_payload(tmp_path / "no-exits.json", payload))
    assert planned["plan"]["exits"] == {}
    outcome = morning(database)
    assert outcome == {"status": "no_trade", "target_session": "2026-11-27"}
    assert preflight_results(database) == [("2026-11-27", planned["request_id"], outcome)]

    check_imports = """
import sys
from stocker_batch.__main__ import main

code = main()
assert 'exchange_calendars' not in sys.modules
assert 'pandas' not in sys.modules
raise SystemExit(code)
"""
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    rerun = run(read_only, "simulate-open", "2026-11-27", entrypoint=("-c", check_imports))
    assert json.loads(rerun.stdout) == outcome


def test_morning_saves_missing_plan_and_accepts_the_late_plan(database):
    blocked = morning(database, exit_code=1)
    assert blocked["reason"] == "NO_SAVED_PLAN"
    assert preflight_results(database) == [("2026-11-27", None, blocked)]
    readonly = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert morning(readonly, exit_code=1) == blocked

    planned = seed_morning(database)
    ready = morning(database)
    assert ready["status"] == "reconciled"
    assert ready["plan_request_id"] == planned["request_id"]
    assert preflight_results(database) == [("2026-11-27", None, blocked)]
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (1,)


def test_morning_saves_unsupported_plan_once_without_creating_an_intent(database, tmp_path):
    payload = json.loads(CASE.read_text())
    payload["prior"]["positions"]["BRAVO"]["peak_signal_close"] = "20"
    planned = plan(database, save_payload(tmp_path / "two-exits.json", payload))
    assert set(planned["plan"]["exits"]) == {"ALPHA", "BRAVO"}

    blocked = morning(database, exit_code=1)
    assert blocked["reason"] == "EXPECTED_SINGLE_EXIT"
    readonly = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert morning(readonly, exit_code=1) == blocked
    assert preflight_results(database) == [("2026-11-27", planned["request_id"], blocked)]
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_rebuild.open_intents").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (0,)


def test_simulated_exit_uses_a_committed_intent_and_reuses_the_result(database):
    planned = seed_morning(database)
    with psycopg.connect(database) as connection:
        connection.execute("""
            CREATE FUNCTION stocker_sim.require_committed_intent() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM stocker_rebuild.open_intents AS i
                    WHERE i.client_order_id = NEW.client_order_id
                      AND i.security_id = NEW.security_id
                      AND i.shares = NEW.shares AND i.result->>'status' = 'unknown'
                      AND pg_xact_status(i.xmin::text::xid8) = 'committed'
                ) THEN
                    RAISE EXCEPTION 'Simulation requires a committed intent before fill';
                END IF;
                RETURN NEW;
            END
            $$
        """)
        connection.execute("""
            CREATE TRIGGER committed_intent BEFORE INSERT ON stocker_sim.fills
            FOR EACH ROW EXECUTE FUNCTION stocker_sim.require_committed_intent()
        """)

    wrong_session = morning(database, "2026-11-30", exit_code=1)
    assert wrong_session["reason"] == "NO_SAVED_PLAN"
    outcome = morning(database)
    assert outcome == {
        "status": "reconciled", "target_session": "2026-11-27",
        "plan_request_id": planned["request_id"],
        "client_order_id": f"sim-{planned['request_id']}", "security_id": "ALPHA",
        "shares": "4.5", "filled_shares": "4.5", "remaining_shares": "0", "filled_proceeds": "36",
    }
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert morning(read_only) == outcome
    with psycopg.connect(database) as connection:
        holdings = dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions"))
        assert holdings == {"ALPHA": Decimal(0), "BRAVO": Decimal("7.5")}
        assert connection.execute("SELECT client_order_id, security_id, shares FROM stocker_sim.fills").fetchall() == [
            (outcome["client_order_id"], "ALPHA", Decimal("4.5")),
        ]
        assert connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [(outcome,)]


@pytest.mark.parametrize(
    ("commit_outcome", "holding", "expected_status"),
    [
        pytest.param(True, "4.5", "reconciled", id="after-fill"),
        pytest.param(False, "4.5", "unknown", id="before-submission"),
        pytest.param(True, "4.25", "blocked", id="after-rejection"),
    ],
)
def test_morning_recovers_by_original_order_id_after_crash(
    database, monkeypatch, commit_outcome, holding, expected_status,
):
    planned = seed_morning(database, exit_shares=Decimal(holding))
    order_id = f"sim-{planned['request_id']}"
    session = date.fromisoformat("2026-11-27")
    crash_morning(database, session, "sell_full_position", commit_outcome=commit_outcome)

    with psycopg.connect(database) as connection:
        pending, = connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchone()
        assert pending["status"] == "unknown"
        assert pending["client_order_id"] == order_id
        order_evidence = [(order_id, "ALPHA", Decimal("4.5"))]
        original_fills = order_evidence if expected_status == "reconciled" else []
        original_rejections = order_evidence if expected_status == "blocked" else []
        fills_sql = "SELECT client_order_id, security_id, shares FROM stocker_sim.fills"
        rejections_sql = "SELECT client_order_id, security_id, shares FROM stocker_sim.rejections"
        assert connection.execute(fills_sql).fetchall() == original_fills
        assert connection.execute(rejections_sql).fetchall() == original_rejections

    lookup = Mock(wraps=execution.find_outcome)
    submit = Mock(side_effect=AssertionError("Recovery tried to submit an order"))
    monkeypatch.setattr(execution, "find_outcome", lookup)
    monkeypatch.setattr(execution, "sell_full_position", submit)
    recovered = execution.run_simulated_open(database, session)
    lookup.assert_called_once()
    assert lookup.call_args.args[1] == order_id
    submit.assert_not_called()

    assert recovered["client_order_id"] == order_id
    assert recovered["status"] == expected_status
    if expected_status == "reconciled":
        assert recovered["filled_shares"] == "4.5"
        assert recovered["remaining_shares"] == "0"
    elif expected_status == "blocked":
        assert recovered["reason"] == "POSITION_MISMATCH"
    else:
        assert recovered == pending

    if expected_status != "unknown":
        read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
        assert execution.run_simulated_open(read_only, session) == recovered
        lookup.assert_called_once()
        submit.assert_not_called()

    with psycopg.connect(database) as connection:
        assert connection.execute(fills_sql).fetchall() == original_fills
        assert connection.execute(rejections_sql).fetchall() == original_rejections
        assert connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [(recovered,)]


@pytest.mark.parametrize(
    ("fill_order_id", "security_id", "filled_shares", "remaining_shares"),
    [
        pytest.param("another-order", "ALPHA", "4.5", "0", id="wrong-order"),
        pytest.param(None, "BRAVO", "4.5", "0", id="wrong-security"),
        pytest.param(None, "ALPHA", "4.25", "0", id="wrong-quantity"),
        pytest.param(None, "ALPHA", "4.5", "0.25", id="nonzero-position"),
    ],
)
def test_morning_keeps_unknown_when_fill_evidence_does_not_match(
    database, monkeypatch, fill_order_id, security_id, filled_shares, remaining_shares,
):
    planned = seed_morning(database)
    order_id = f"sim-{planned['request_id']}"
    session = date.fromisoformat("2026-11-27")
    with monkeypatch.context() as initial_run:
        initial_run.setattr(execution, "sell_full_position", Mock(side_effect=InterruptedError))
        with pytest.raises(InterruptedError):
            execution.run_simulated_open(database, session)

    with psycopg.connect(database) as connection:
        pending, = connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchone()
        assert pending["status"] == "unknown"
        assert pending["client_order_id"] == order_id
        connection.execute(
            "UPDATE stocker_sim.positions SET shares = %s WHERE security_id = %s",
            (Decimal(remaining_shares), security_id),
        )
        connection.execute(
            "INSERT INTO stocker_sim.fills (client_order_id, security_id, shares) VALUES (%s, %s, %s)",
            (fill_order_id or order_id, security_id, Decimal(filled_shares)),
        )

    submit = Mock(side_effect=AssertionError("Recovery tried to submit an order"))
    monkeypatch.setattr(execution, "sell_full_position", submit)
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert execution.run_simulated_open(read_only, session) == pending
    submit.assert_not_called()


def test_morning_refuses_a_full_exit_when_the_broker_quantity_differs(database):
    seed_morning(database, exit_shares=Decimal("4.25"))
    outcome = morning(database, exit_code=1)
    assert outcome["status"] == "blocked" and outcome["reason"] == "POSITION_MISMATCH"
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (0,)
        assert dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions")) == {
            "ALPHA": Decimal("4.25"), "BRAVO": Decimal("7.5"),
        }
        assert connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [(outcome,)]


def test_competing_morning_jobs_submit_only_one_sell(database):
    seed_morning(database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [
            pool.submit(run, database, "simulate-open", "2026-11-27", exit_code=None)
            for _ in range(2)
        ]
        processes = [first.result(), second.result()]
    for process in processes:
        assert process.stdout.strip(), process.stderr
    outcomes = [json.loads(process.stdout) for process in processes]
    assert {item["status"] for item in outcomes} <= {"reconciled", "unknown"}
    assert any(item["status"] == "reconciled" for item in outcomes)
    assert len({item["client_order_id"] for item in outcomes}) == 1
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM stocker_rebuild.open_intents").fetchone() == (1,)


def plan_later_session(database, tmp_path, *, exit_security):
    payload = json.loads(CASE.read_text())
    payload["prior"]["session"] = "2026-11-25"
    payload["snapshot"]["session"] = "2026-11-27"
    if exit_security == "BRAVO":
        payload["prior"]["positions"]["ALPHA"]["review_completed"] = True
        payload["snapshot"]["closes"]["ALPHA"]["signal"] = "7.01"
        payload["snapshot"]["closes"]["BRAVO"]["signal"] = "7"
    planned = plan(database, save_payload(tmp_path / "later.json", payload))
    assert list(planned["plan"]["exits"]) == [exit_security]
    return planned


def test_open_uses_one_execution_writer_across_sessions(database, tmp_path, monkeypatch):
    seed_morning(database)
    plan_later_session(database, tmp_path, exit_security="BRAVO")
    first_session, later_session = date(2026, 11, 27), date(2026, 11, 30)
    submitted = Event()
    release = Event()

    def hold_first_submission(connection, order_id, security, shares):
        if security == "ALPHA":
            submitted.set()
            assert release.wait(timeout=20)
        return simulator.sell_full_position(connection, order_id, security, shares)

    submit = Mock(side_effect=hold_first_submission)
    monkeypatch.setattr(execution, "sell_full_position", submit)
    later_dsn = make_conninfo(database, application_name="later-open")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(execution.run_simulated_open, database, first_session)
        try:
            assert submitted.wait(timeout=10)
            later = pool.submit(execution.run_simulated_open, later_dsn, later_session)
            wait_for_lock(database, "later-open")
        finally:
            release.set()
        assert first.result(timeout=15)["status"] == later.result(timeout=15)["status"] == "reconciled"
    assert [call.args[2] for call in submit.call_args_list] == ["ALPHA", "BRAVO"]


def test_later_open_waits_for_original_order_to_resolve(database, tmp_path, monkeypatch):
    first_plan = seed_morning(database, exit_shares=Decimal("4.25"))
    later_plan = plan_later_session(database, tmp_path, exit_security="ALPHA")
    first_session, later_session = date(2026, 11, 27), date(2026, 11, 30)
    original_id = f"sim-{first_plan['request_id']}"
    crash_morning(database, first_session, "sell_full_position")
    with psycopg.connect(database) as connection:
        connection.execute("UPDATE stocker_sim.rejections SET shares = 4.25 WHERE client_order_id = %s", (original_id,))
    submit = Mock(side_effect=AssertionError("Submitted despite inconsistent broker evidence"))
    with monkeypatch.context() as handling:
        handling.setattr(execution, "sell_full_position", submit)
        blocked = execution.run_simulated_open(database, later_session)
        assert blocked == {"target_session": "2026-11-30", "status": "blocked",
                           "reason": "OUTSTANDING_ORDER_UNKNOWN", "outstanding_client_order_id": original_id}
        assert preflight_results(database) == [("2026-11-30", later_plan["request_id"], blocked)]
        read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
        assert execution.run_simulated_open(read_only, later_session) == blocked
    submit.assert_not_called()

    # Restore the original broker evidence and correct the holding before replaying the later plan.
    with psycopg.connect(database) as connection:
        connection.execute("UPDATE stocker_sim.rejections SET shares = 4.5 WHERE client_order_id = %s", (original_id,))
        connection.execute("UPDATE stocker_sim.positions SET shares = 4.5 WHERE security_id = 'ALPHA'")
    result = execution.run_simulated_open(database, later_session)
    assert result["status"] == "reconciled"
    assert result["client_order_id"] == f"sim-{later_plan['request_id']}"
    assert execution.run_simulated_open(database, first_session)["reason"] == "POSITION_MISMATCH"


def save_simulated_plan(database, session, plan_fields, *, status="planned"):
    saved_plan = {"target_session": session.isoformat(), **plan_fields}
    raw = json.dumps(saved_plan, sort_keys=True).encode()
    plan_id = postgres.request_id(raw, namespace=b"simulated-buy-fixture\0")
    result = {"status": status, "request_id": plan_id, "plan": saved_plan}
    with psycopg.connect(database) as connection:
        assert postgres.save_result(connection, plan_id, result, target=session, payload=saved_plan) == result
    return f"sim-{plan_id}"


def seed_buy(database, *, cash="150", quote="80"):
    fixture = json.loads((FIXTURES / "simulated-buy-plan.json").read_bytes())
    session = date.fromisoformat(fixture["target_session"])
    order_id = save_simulated_plan(database, session, fixture)
    with psycopg.connect(database) as connection:
        connection.execute("INSERT INTO stocker_sim.cash (balance) VALUES (%s)", (Decimal(cash),))
        if quote is not None:
            connection.execute("INSERT INTO stocker_sim.quotes VALUES ('CHARLIE', %s)", (Decimal(quote),))
    return order_id, session


def buy_state(database):
    with psycopg.connect(database) as connection:
        balance, = connection.execute("SELECT balance FROM stocker_sim.cash").fetchone()
        holdings = dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions"))
        fills = connection.execute("""
            SELECT client_order_id, security_id, shares, notional, price FROM stocker_sim.fills
        """).fetchall()
        return balance, holdings, fills


@pytest.mark.parametrize(
    ("fields", "publication", "reason"),
    [
        pytest.param({"target_session": "2026-11-30", "exits": {}, "buys": {"CHARLIE": "100"}},
                     "planned", "PLAN_SESSION_MISMATCH", id="wrong-session"),
        pytest.param({"exits": {}, "buys": None}, "planned", "INVALID_SAVED_PLAN", id="null-buy-map"),
        pytest.param({"exits": {}, "buys": ["100"]}, "planned", "INVALID_SAVED_PLAN", id="list-buy-map"),
        pytest.param({"exits": {"CHARLIE": "-1"}}, "planned", "INVALID_SAVED_PLAN", id="negative-shares"),
        pytest.param({"exits": {}, "buys": {"CHARLIE": "100"}}, "blocked", "INVALID_SAVED_PLAN",
                     id="unpublished-plan"),
    ],
)
def test_open_rejects_invalid_saved_plans_before_claiming_an_order(database, fields, publication, reason):
    session = date(2026, 11, 27)
    order_id = save_simulated_plan(database, session, fields, status=publication)
    with psycopg.connect(database) as connection:
        connection.execute("INSERT INTO stocker_sim.cash (balance) VALUES (150)")
        connection.execute("INSERT INTO stocker_sim.quotes VALUES ('CHARLIE', 80)")
    result = morning(database, session.isoformat(), exit_code=1)
    assert result == {"status": "blocked", "reason": reason, "target_session": session.isoformat()}
    assert preflight_results(database) == [(session.isoformat(), order_id.removeprefix("sim-"), result)]
    assert buy_state(database) == (Decimal(150), {}, [])
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.open_intents").fetchone() == (0,)


@pytest.mark.parametrize("has_plan", [False, True], ids=["missing-plan", "no-trade"])
def test_quiet_open_reconciles_an_earlier_committed_fill(database, has_plan):
    order_id, first_session = seed_buy(database)
    crash_morning(database, first_session, "buy_by_notional")
    later = date(2026, 11, 30)
    if has_plan:
        save_simulated_plan(database, later, {"exits": {}})
    quiet = morning(database, later.isoformat(), exit_code=int(not has_plan))
    assert quiet["status"] == ("no_trade" if has_plan else "blocked")
    with psycopg.connect(database) as connection:
        assert connection.execute("""
            SELECT result->>'status' FROM stocker_rebuild.open_intents WHERE client_order_id = %s
        """, (order_id,)).fetchone() == ("reconciled",)
    assert buy_state(database) == (
        Decimal(50), {"CHARLIE": Decimal("1.25")},
        [(order_id, "CHARLIE", Decimal("1.25"), Decimal(100), Decimal(80))],
    )


def test_later_open_expires_an_undelivered_order_and_fences_late_delivery(database):
    original, first_session = seed_buy(database, cash="250")
    crash_morning(database, first_session, "buy_by_notional", commit_outcome=False)
    assert morning(database, first_session.isoformat(), exit_code=1)["status"] == "unknown"

    later = date(2026, 11, 30)
    new_order = save_simulated_plan(database, later, {"exits": {}, "buys": {"CHARLIE": "100"}})
    filled = morning(database, later.isoformat())
    assert filled["status"] == "reconciled" and filled["client_order_id"] == new_order
    expired = morning(database, first_session.isoformat(), exit_code=1)
    assert expired["status"] == "blocked" and expired["reason"] == "SIMULATED_ORDER_EXPIRED"

    with psycopg.connect(database) as connection:
        simulator.buy_by_notional(connection, original, "CHARLIE", Decimal(100))
    assert buy_state(database) == (
        Decimal(150), {"CHARLIE": Decimal("1.25")},
        [(new_order, "CHARLIE", Decimal("1.25"), Decimal(100), Decimal(80))],
    )


def test_later_open_keeps_conflicting_receipts_unknown(database):
    order_id, first_session = seed_buy(database, cash="250")
    crash_morning(database, first_session, "buy_by_notional")
    with psycopg.connect(database) as connection:
        connection.execute("DELETE FROM stocker_sim.order_ids WHERE client_order_id = %s", (order_id,))
        connection.execute("""
            INSERT INTO stocker_sim.rejections (client_order_id, security_id, notional, reason)
            VALUES (%s, 'CHARLIE', 100, 'INSUFFICIENT_CASH')
        """, (order_id,))
    later = date(2026, 11, 30)
    save_simulated_plan(database, later, {"exits": {}, "buys": {"CHARLIE": "100"}})
    outcome = morning(database, later.isoformat(), exit_code=1)
    assert outcome["reason"] == "OUTSTANDING_ORDER_UNKNOWN" and outcome["outstanding_client_order_id"] == order_id
    assert morning(database, first_session.isoformat(), exit_code=1)["status"] == "unknown"
    assert buy_state(database)[:2] == (Decimal(150), {"CHARLIE": Decimal("1.25")})


def test_sell_proceeds_fund_a_later_buy_on_the_same_account(database):
    _, first_session = seed_buy(database, cash="100")
    assert morning(database, first_session.isoformat())["filled_shares"] == "1.25"
    assert buy_state(database)[:2] == (Decimal(0), {"CHARLIE": Decimal("1.25")})

    sale_session = date(2026, 11, 30)
    sale = save_simulated_plan(database, sale_session, {"exits": {"CHARLIE": "1.25"}})
    with psycopg.connect(database) as connection:
        connection.execute("UPDATE stocker_sim.quotes SET price = 88 WHERE security_id = 'CHARLIE'")
    crash_morning(database, sale_session, "sell_full_position")
    assert buy_state(database)[:2] == (Decimal(110), {"CHARLIE": Decimal(0)})
    sell = morning(database, sale_session.isoformat())
    assert sell["client_order_id"] == sale and sell["filled_proceeds"] == "110"
    with psycopg.connect(database) as connection:
        simulator.sell_full_position(connection, sale, "CHARLIE", Decimal("1.25"))
        connection.execute("UPDATE stocker_sim.quotes SET price = 80 WHERE security_id = 'CHARLIE'")

    last_session = date(2026, 12, 1)
    save_simulated_plan(database, last_session, {"exits": {}, "buys": {"CHARLIE": "100"}})
    assert morning(database, last_session.isoformat())["filled_shares"] == "1.25"
    balance, positions, fills = buy_state(database)
    assert (balance, positions, len(fills)) == (Decimal(10), {"CHARLIE": Decimal("1.25")}, 3)


def test_sell_without_a_quote_preserves_holdings(database):
    seed_morning(database, prices=False)
    assert morning(database, exit_code=1)["reason"] == "SIMULATED_QUOTE_MISSING"
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT shares FROM stocker_sim.positions WHERE security_id = 'ALPHA'").fetchone() == (
            Decimal("4.5"),
        )
        assert connection.execute("SELECT count(*) FROM stocker_sim.cash").fetchone() == (0,)


def test_sell_rolls_back_proceeds_and_shares_when_the_fill_cannot_commit(database):
    seed_morning(database)
    with psycopg.connect(database) as connection:
        connection.execute("ALTER TABLE stocker_sim.fills ADD CHECK (proceeds IS NULL)")
    with pytest.raises(psycopg.errors.CheckViolation):
        execution.run_simulated_open(database, date(2026, 11, 27))
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT shares FROM stocker_sim.positions WHERE security_id = 'ALPHA'").fetchone() == (
            Decimal("4.5"),
        )
        assert connection.execute("SELECT count(*) FROM stocker_sim.cash").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM stocker_sim.order_ids").fetchone() == (0,)


def test_saved_dollar_buy_debits_cash_and_credits_fractional_shares(database):
    order_id, session = seed_buy(database, cash="100")
    outcome = morning(database, session.isoformat())
    assert outcome == {
        "status": "reconciled", "target_session": session.isoformat(), "client_order_id": order_id,
        "plan_request_id": order_id.removeprefix("sim-"), "security_id": "CHARLIE", "notional": "100",
        "filled_notional": "100", "fill_price": "80", "filled_shares": "1.25", "position_shares": "1.25",
    }
    assert buy_state(database) == (
        Decimal(0), {"CHARLIE": Decimal("1.25")},
        [(order_id, "CHARLIE", Decimal("1.25"), Decimal(100), Decimal(80))],
    )
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT shares, notional, result FROM stocker_rebuild.open_intents").fetchall() == [
            (None, Decimal(100), outcome),
        ]


@pytest.mark.parametrize(
    ("cash", "quote", "reason"),
    [
        pytest.param("99.99", "80", "INSUFFICIENT_CASH", id="insufficient-cash"),
        pytest.param("150", None, "SIMULATED_QUOTE_MISSING", id="missing-quote"),
        pytest.param("150", "3", "UNREPRESENTABLE_BUY_SHARES", id="unrepresentable-shares"),
    ],
)
def test_dollar_buy_rejections_leave_cash_and_positions_intact(database, cash, quote, reason):
    order_id, session = seed_buy(database, cash=cash, quote=quote)
    rejected = morning(database, session.isoformat(), exit_code=1)
    assert (rejected["status"], rejected["reason"], rejected["client_order_id"]) == ("blocked", reason, order_id)
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert morning(read_only, session.isoformat(), exit_code=1) == rejected
    assert buy_state(database) == (Decimal(cash), {}, [])
    with psycopg.connect(database) as connection:
        assert connection.execute("""
            SELECT client_order_id, security_id, notional, reason FROM stocker_sim.rejections
        """).fetchall() == [(order_id, "CHARLIE", Decimal(100), reason)]


def test_dollar_buy_recovers_original_fill_without_submitting_again(database, monkeypatch):
    order_id, session = seed_buy(database)
    crash_morning(database, session, "buy_by_notional")
    committed = (
        Decimal(50), {"CHARLIE": Decimal("1.25")},
        [(order_id, "CHARLIE", Decimal("1.25"), Decimal(100), Decimal(80))],
    )
    assert buy_state(database) == committed
    with psycopg.connect(database) as connection:
        assert connection.execute("""
            SELECT client_order_id, shares, notional, result->>'status' FROM stocker_rebuild.open_intents
        """).fetchall() == [(order_id, None, Decimal(100), "unknown")]

    lookup = Mock(wraps=execution.find_outcome)
    submit = Mock(side_effect=AssertionError("Recovery tried to submit an order"))
    monkeypatch.setattr(execution, "find_outcome", lookup)
    monkeypatch.setattr(execution, "buy_by_notional", submit)
    monkeypatch.setattr(execution, "sell_full_position", submit)
    recovered = execution.run_simulated_open(database, session)
    assert recovered["status"] == "reconciled"
    assert recovered["client_order_id"] == order_id
    assert recovered["filled_shares"] == "1.25"
    assert lookup.call_args.args[1] == order_id
    read_only = make_conninfo(database, options="-c default_transaction_read_only=on")
    assert execution.run_simulated_open(read_only, session) == recovered
    lookup.assert_called_once()
    submit.assert_not_called()
    assert buy_state(database) == committed


@pytest.mark.parametrize(
    ("cash", "reason"),
    [pytest.param("150", None, id="after-fill"), pytest.param("99.99", "INSUFFICIENT_CASH", id="after-rejection")],
)
def test_duplicate_dollar_buy_preserves_the_first_outcome(database, cash, reason):
    order_id, session = seed_buy(database, cash=cash)
    crash_morning(database, session, "buy_by_notional")
    with psycopg.connect(database) as connection:
        first = simulator.find_outcome(connection, order_id)
        assert first is not None and first.rejection == reason
        if reason:
            connection.execute("UPDATE stocker_sim.cash SET balance = 150")

    before = buy_state(database)
    with psycopg.connect(database) as connection:
        simulator.buy_by_notional(connection, order_id, "CHARLIE", Decimal(100))
        assert simulator.find_outcome(connection, order_id) == first
    assert buy_state(database) == before

    outcome = morning(database, session.isoformat(), exit_code=int(reason is not None))
    assert outcome["client_order_id"] == order_id
    if reason:
        assert outcome["status"] == "blocked" and outcome["reason"] == reason
    else:
        assert outcome["status"] == "reconciled" and outcome["filled_shares"] == "1.25"


def test_concurrent_duplicate_dollar_buy_keeps_one_outcome(database):
    order_id, _ = seed_buy(database)
    duplicate_dsn = make_conninfo(
        database, application_name="duplicate-buy", options="-c default_transaction_isolation=serializable",
    )

    def duplicate_buy():
        with psycopg.connect(duplicate_dsn) as connection:
            simulator.buy_by_notional(connection, order_id, "CHARLIE", Decimal(100))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(database) as connection, connection.transaction():
            simulator.buy_by_notional(connection, order_id, "CHARLIE", Decimal(100))
            first = simulator.find_outcome(connection, order_id)
            assert first is not None and first.rejection is None
            duplicate = pool.submit(duplicate_buy)
            wait_for_lock(database, "duplicate-buy", lock_type="transactionid")
        duplicate.result(timeout=15)

    with psycopg.connect(database) as connection:
        assert simulator.find_outcome(connection, order_id) == first
    assert buy_state(database) == (
        Decimal(50), {"CHARLIE": Decimal("1.25")},
        [(order_id, "CHARLIE", Decimal("1.25"), Decimal(100), Decimal(80))],
    )


def test_dollar_buy_rolls_back_cash_and_shares_when_the_fill_cannot_commit(database):
    order_id, session = seed_buy(database)
    with psycopg.connect(database) as connection:
        connection.execute("ALTER TABLE stocker_sim.fills ADD CHECK (notional IS NULL)")
    with pytest.raises(psycopg.errors.CheckViolation):
        execution.run_simulated_open(database, session)
    assert buy_state(database) == (Decimal(150), {}, [])
    with psycopg.connect(database) as connection:
        assert connection.execute(
            "SELECT 1 FROM stocker_sim.order_ids WHERE client_order_id = %s", (order_id,),
        ).fetchone() is None
    assert morning(database, session.isoformat(), exit_code=1)["status"] == "unknown"


def test_initialization_preserves_a_saved_share_only_fill(database):
    planned = seed_morning(database)
    session = date.fromisoformat(planned["plan"]["target_session"])
    order_id = f"sim-{planned['request_id']}"
    crash_morning(database, session, "sell_full_position")
    with psycopg.connect(database) as connection:
        connection.execute("""
            ALTER TABLE stocker_rebuild.open_intents DROP COLUMN notional, ALTER COLUMN shares SET NOT NULL;
            ALTER TABLE stocker_sim.fills DROP COLUMN notional, DROP COLUMN price, DROP COLUMN proceeds;
            ALTER TABLE stocker_sim.rejections
                DROP COLUMN notional, DROP COLUMN reason, ALTER COLUMN shares SET NOT NULL;
            DROP TABLE stocker_sim.cash, stocker_sim.quotes, stocker_sim.order_ids;
        """)
    run(database, "init-db")
    with psycopg.connect(database) as connection:
        simulator.sell_full_position(connection, order_id, "ALPHA", Decimal("4.5"))
    outcome = morning(database, session.isoformat())
    assert outcome["status"] == "reconciled" and outcome["filled_shares"] == "4.5"
    assert outcome["client_order_id"] == order_id
    assert "filled_proceeds" not in outcome


def test_conflict_holds_saved_exit_across_restart_until_exact_review(database, tmp_path):
    saved = seed_morning(database)
    plan_id = saved["request_id"]
    payload = json.loads(CASE.read_text())
    payload["prior"]["positions"]["ALPHA"]["sessions_held"] = 20
    def conflict(signal):
        payload["snapshot"]["closes"]["ALPHA"]["signal"] = signal
        assert not plan_close(CloseInput.model_validate(payload))["exits"]
        return plan(database, save_payload(tmp_path / "alternate.json", payload), blocked=True)

    first = conflict("8")
    assert first["reason"] == "SESSION_ALREADY_PLANNED"
    assert plan(database, CASE) == saved
    assert morning(database, exit_code=1)["reason"] == "PLAN_DISPUTED"
    assert preflight_results(database) == []
    with psycopg.connect(database) as connection:
        for table in (execution.INTENTS, "stocker_sim.fills"):
            assert connection.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    second = conflict("9")
    assert first == conflict("8")
    def review(dispute, code=0):
        return json.loads(run(database, "review-plan", plan_id, dispute["request_id"], "confirm-original",
                              "--evidence", "source-42", exit_code=code).stdout)
    assert review(first, 1)["reason"] == "STALE_DISPUTE"
    assert review(second)["status"] == "reviewed"
    assert morning(database, exit_code=1)["reason"] == "PLAN_DISPUTED"
    assert review(first)["status"] == "reviewed"
    assert first == conflict("8")
    result = morning(database)
    assert result["client_order_id"] == f"sim-{plan_id}" and result["status"] == "reconciled"
    assert morning(database) == result


def test_upgrade_holds_a_conflict_that_predates_the_dispute_table(database):
    saved = seed_morning(database)
    with psycopg.connect(database) as connection:
        connection.execute("DROP TABLE stocker_rebuild.plan_disputes, stocker_rebuild.unreported_disputes")
        postgres.block(connection, "a" * 64, "SESSION_ALREADY_PLANNED", "A different plan already exists for 2026-11-27")
    run(database, "init-db")
    assert morning(database, exit_code=1)["reason"] == "PLAN_DISPUTED"
    run(database, "review-plan", saved["request_id"], "a" * 64, "confirm-original", "--evidence", "archive")
    run(database, "init-db")
    assert morning(database)["status"] == "reconciled"


def test_disputed_buy_reconciles_only_an_existing_attempt(database, monkeypatch):
    order_id, session = seed_buy(database)
    crash_morning(database, session, "buy_by_notional")
    before = buy_state(database)
    with psycopg.connect(database) as connection:
        assert postgres.run_close(connection, CASE.read_bytes())["reason"] == "SESSION_ALREADY_PLANNED"
    monkeypatch.setattr(execution, "buy_by_notional", Mock(side_effect=AssertionError("Duplicate buy")))
    result = execution.run_simulated_open(database, session)
    assert result["status"] == "reconciled" and result["client_order_id"] == order_id
    assert execution.run_simulated_open(database, session) == result
    assert buy_state(database) == before
