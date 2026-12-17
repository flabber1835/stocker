from datetime import datetime, timedelta
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_schedule as job


DAY = "2026-12-16"
START = datetime.fromisoformat(f"{DAY}T21:16:00Z")
ENV = dict(STOCKER_RC1_DIRECTORY="/private/captures", STOCKER_RC1_SHADOW_ACCOUNT=str(UUID(int=1)),
           STOCKER_PLANNING_DSN="postgresql://rc1_shadow@/planning?host=/private/socket")
DONE = dict(status="projected", session=DAY, account="never log this")


def blocked(reason):
    return dict(session=DAY, status="blocked", reason=reason)


@pytest.mark.parametrize("options", [
    dict(inventory_only=True, capture_only=True), dict(review_mode="late", capture_only=True),
    dict(inventory_only=True, review_mode="automatic"), dict(review_mode="run"),
    dict(capture_only="yes"),
])
def test_no_implicit_job_on_ambiguous_selection(monkeypatch, capsys, options):
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", forbidden)
    monkeypatch.setattr(job, "_review", forbidden)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", forbidden)
    monkeypatch.setattr(job.rc1_daily, "run", forbidden)
    assert job.supervise(ENV, clock=lambda: START, **options) == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "RC1_SHADOW_CONFIGURATION_INVALID"
    forbidden.assert_not_called()


def run(monkeypatch, capsys, outcomes, *, now=START, env=ENV, interval=300):
    current = now
    sleeps = []

    def wait(seconds):
        nonlocal current
        sleeps.append(seconds)
        current += timedelta(seconds=interval)

    evening = Mock(side_effect=outcomes)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", evening)
    inventory = Mock(return_value=dict(status="classified", session=DAY))
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", inventory)
    code = job.supervise(env, clock=lambda: current, wait=wait)
    assert inventory.called == evening.called
    output = capsys.readouterr()
    assert "never log" not in output.out + output.err
    assert "postgresql" not in output.out + output.err
    assert bool(output.err) == bool(code)
    result = json.loads((output.err or output.out).splitlines()[-1])
    assert code == int(result["status"] == "alert")
    return result, evening, sleeps


@pytest.mark.parametrize("reason", ["RC1_DISTRIBUTION_REVIEW_REQUIRED", "PAPER_BROKER_UNAVAILABLE",
                                    "ALPACA_DATA_UNAVAILABLE"])
def test_late_review_or_read_outage(monkeypatch, capsys, reason):
    out, job_call, waits = run(monkeypatch, capsys, [blocked(reason), DONE])
    assert out["status"] == "projected" and out["attempt"] == 2
    assert waits == [300]
    assert job_call.call_args.args == (ENV["STOCKER_PLANNING_DSN"], ENV)
    assert job_call.call_args.kwargs["now"] == START + timedelta(minutes=5)


@pytest.mark.parametrize("failure, reason", [
    (blocked("RC1_DISTRIBUTION_DISCREPANCY"), "RC1_DISTRIBUTION_DISCREPANCY"),
    (blocked("PAPER_ACCOUNT_MISMATCH"), "PAPER_ACCOUNT_MISMATCH"),
    (blocked("RC1_OPENING_UNRESOLVED"), "RC1_OPENING_UNRESOLVED"),
    (blocked("never log this"), "RC1_REVIEW_REQUIRED"),
    (RuntimeError("never log this"), "RC1_JOB_FAILED"),
    (dict(DONE, session="2026-12-17"), "RC1_SESSION_MISMATCH"),
    (dict(blocked("ALPACA_DATA_UNAVAILABLE"), status="unknown"), "ALPACA_DATA_UNAVAILABLE"),
])
def test_fail_closed(monkeypatch, capsys, failure, reason):
    out, call, waits = run(monkeypatch, capsys, [failure, DONE])
    assert out["status"] == "alert" and out["reason"] == reason
    assert not waits and call.call_count == 1


@pytest.mark.parametrize("fields", [
    dict(STOCKER_PAPER_DSN="paper"), dict(STOCKER_PAPER_COORDINATOR_DSN="paper"),
    dict(STOCKER_PLANNING_DSN="postgresql://remote/db"), dict(STOCKER_RC1_DIRECTORY="captures"),
    dict(STOCKER_RC1_SHADOW_ACCOUNT="invalid"), dict(PGHOSTADDR="127.0.0.1"),
    dict(STOCKER_RC1_DIRECTORY="/a&host=remote/captures",
         STOCKER_PLANNING_DSN="postgresql://rc1_shadow@/planning?host=/a&host=remote/socket"),
])
def test_bindings(monkeypatch, capsys, fields):
    out, call, waits = run(monkeypatch, capsys, [DONE], env=ENV | fields)
    assert out["reason"] == "RC1_SHADOW_CONFIGURATION_INVALID"
    assert not waits and not call.called


def test_attempt_limit_and_clock_guards(monkeypatch, capsys):
    late = blocked("RC1_DISTRIBUTION_REVIEW_REQUIRED")
    out, call, waits = run(monkeypatch, capsys, [late] * 10)
    assert out["status"] == "alert" and out["reason"] == late["reason"]
    assert call.call_count == 9 and waits == [300] * 8
    for shift, expected in [(86400, "RC1_OUTSIDE_WINDOW"), (-60, "RC1_CLOCK_INVALID")]:
        out, call, waits = run(monkeypatch, capsys, [late, DONE], interval=shift)
        assert out["reason"] == expected and call.call_count == 1
    out, call, waits = run(monkeypatch, capsys, [late, DONE], now=START + timedelta(minutes=39))
    assert not waits and call.call_count == 1 and out["status"] == "alert"


@pytest.mark.parametrize("stamp, status", [
    ("2026-12-16T21:15:59Z", "alert"), ("2026-12-16T22:00:00Z", "alert"),
    ("2026-12-16T16:20:00", "alert"), ("2026-12-25T21:16:00Z", "skipped"),
    ("2026-12-19T21:16:00Z", "skipped"),
])
def test_no_work_outside_window(monkeypatch, capsys, stamp, status):
    out, call, waits = run(monkeypatch, capsys, [DONE], now=datetime.fromisoformat(stamp))
    assert out["status"] == status and not call.called and not waits
