from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

REBUILD = Path(__file__).resolve().parents[1]
FIXTURES = REBUILD / "tests" / "fixtures"
CASE = FIXTURES / "held-session.json"
EXPECTED = FIXTURES / "legacy-held-session.expected.json"


def run(dsn: str, *args: str, exit_code: int = 0) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "stocker_batch", *args],
        cwd=REBUILD,
        env={**os.environ, "STOCKER_PLANNING_DSN": dsn},
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == exit_code, (result.stdout, result.stderr)
    return result


@pytest.fixture
def database():
    with psycopg.connect(os.environ["STOCKER_TEST_DATABASE_URL"], autocommit=True) as server:
        name = f"stocker_offline_test_{uuid4().hex}"
        identifier = sql.Identifier(name)
        server.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            dsn = make_conninfo(os.environ["STOCKER_TEST_DATABASE_URL"], dbname=name)
            run(dsn, "init-db")
            yield dsn
        finally:
            server.execute(sql.SQL("DROP DATABASE {}").format(identifier))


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


def test_parallel_reruns_share_one_published_plan(database):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(plan, database, CASE)
        second = pool.submit(plan, database, CASE)
        assert first.result() == second.result()
    assert len(saved_rows(database)) == 1


def test_changed_snapshot_cannot_replace_an_existing_session_plan(database, tmp_path):
    baseline = plan(database, CASE)
    payload = json.loads(CASE.read_text())
    payload["snapshot"]["closes"]["BRAVO"]["raw"] = "13"
    failure = plan(database, save_payload(tmp_path / "different.json", payload), blocked=True)

    assert failure["reason"] == "SESSION_ALREADY_PLANNED"
    assert [row[2] for row in saved_rows(database)] == [baseline, failure]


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
