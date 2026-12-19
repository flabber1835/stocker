"""Normal and late review attempts using the existing simulator and synthetic provider."""

from dataclasses import replace
from datetime import timedelta
from functools import partial
import json
from unittest.mock import MagicMock, Mock

import pytest

from stocker_batch import rc1_auto_review, rc1_daily, rc1_repair, rc1_review_evidence, rc1_schedule as job
from stocker_batch.planning import PlanningRefused
from test_rc1_auto_review import ready as ready, review_source
from test_rc1_restart import counts, sealed as sealed
from test_rc1_schedule import DAY, ENV, START


def environment(r, monkeypatch):
    # Substitute the disposable cluster and the synthetic asset, action and price reads.
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    monkeypatch.setattr(job, "_configured", lambda supplied: supplied == env)
    monkeypatch.setattr(rc1_auto_review, "publish", partial(rc1_auto_review.publish, source_factory=lambda: r.source))
    monkeypatch.setattr(job.rc1_universe, "refresh_summary",
                        Mock(return_value=dict(status="classified", session=str(r.day))))
    return env


def test_delayed_receipt_then_one_review_and_projection(ready, monkeypatch, capsys):
    r = ready
    env = environment(r, monkeypatch)
    now = r.now() - timedelta(minutes=44)  # 16:16 New York
    path = rc1_daily.receipt_path(r.root, r.day)
    receipt = rc1_daily.Receipt.model_validate_json(path.read_bytes())
    path.unlink()
    initial = counts(r)

    def wait(seconds):
        nonlocal now
        assert seconds == 300 and not r.path.exists() and counts(r) == initial
        r.source._get_json.assert_not_called()
        now += timedelta(seconds=seconds)
        path.write_bytes(receipt.model_copy(update={"captured_at": now}).encode())

    assert job.supervise(env, clock=lambda: now, wait=wait, review_mode="automatic") == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["status"] for e in events] == ["waiting", "projected"]
    assert json.loads(r.path.read_bytes())["reference"].startswith("auto:")
    assert counts(r) == (initial[0] + 1, initial[1] + 1, initial[2])
    assert r.source._get_json.call_count == len(r.directory) + 1


@pytest.mark.parametrize("damaged", [False, True])
def test_manual_review_uses_only_current_seal_and_validates_inventory(ready, monkeypatch, damaged):
    r = ready
    env = environment(r, monkeypatch)
    stamp = r.now() - timedelta(minutes=10)
    manual = json.dumps(r.review)
    r.path.write_text(manual)
    rc1_daily.receipt_path(r.root, r.days[-2]).unlink()
    path = rc1_daily.receipt_path(r.root, r.day)
    receipt = rc1_daily.Receipt.model_validate_json(path.read_bytes())
    path.write_bytes(receipt.model_copy(update={"captured_at": stamp}).encode())
    if damaged:
        r.catalogs[r.day] = replace(r.catalogs[r.day], entries={})
    initial = counts(r)
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", forbidden)
    assert job.supervise(env, clock=lambda: stamp, wait=forbidden, review_mode="automatic") == int(damaged)
    assert counts(r)[0] == initial[0] + int(not damaged)
    assert r.path.read_text() == manual
    forbidden.assert_not_called()
    r.source._get_json.assert_not_called()


def test_late_collection_with_an_older_gap_keeps_deferred_evidence(sealed, monkeypatch):
    r = review_source(sealed, through=sealed.days[0])
    env = environment(r, monkeypatch)
    before = counts(r)
    late = r.now() + timedelta(minutes=40)
    older = r.days[1]
    for day in (older, r.day):
        rc1_daily.receipt_path(r.root, day).unlink()
    r.catalogs[older] = replace(r.catalogs[older], entries={})
    result = rc1_repair.repair(env, clock=lambda: late)
    assert result["status"] == "blocked" and result["session"] == str(older)
    assert result["recovered"] == [str(r.day)]
    assert job.run_job(env, job.Mode.LATE_REVIEW, clock=lambda: late) == 1
    observation, digest = rc1_review_evidence.read(r.root, r.day)
    assert observation.observed == late and observation.account == r.account
    assert counts(r) == before and not r.path.exists()
    r.source.historical_rows.reset_mock()
    assert job.run_job(env, job.Mode.LATE_REVIEW, clock=lambda: late) == 1
    assert rc1_review_evidence.read(r.root, r.day)[1] == digest
    r.source.historical_rows.assert_not_called()


def test_late_review_only_never_collects_or_attempts_an_opening(ready, monkeypatch, capsys):
    r = ready
    env = environment(r, monkeypatch)
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", forbidden)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", forbidden)
    monkeypatch.setattr(rc1_daily, "run", forbidden)
    initial = counts(r)
    late = r.now() + timedelta(minutes=40)
    assert job.supervise(env, clock=lambda: late, wait=forbidden, review_mode="late") == 0
    assert r.path.is_file() and initial == counts(r)
    assert json.loads(capsys.readouterr().out)["status"] == "reviewed"
    forbidden.assert_not_called()


@pytest.mark.parametrize("when", [START - timedelta(hours=4), START + timedelta(minutes=83),
                                  START + timedelta(days=3, hours=2)])
def test_no_retrospective_review(when, monkeypatch, capsys):
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job, "_review", forbidden)
    assert job.supervise(ENV, clock=lambda: when, review_mode="late") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
    forbidden.assert_not_called()


@pytest.mark.parametrize("failure,expected", [
    ("RC1_AUTO_REVIEW_REQUIRED", "RC1_AUTO_REVIEW_REQUIRED"),
    (RuntimeError("private response"), "RC1_JOB_FAILED"),
    (None, "RC1_OUTSIDE_WINDOW"),
])
def test_review_conflict_or_overrun_cannot_start_evening(monkeypatch, capsys, failure, expected):
    now = START

    def review(*_):
        nonlocal now
        if isinstance(failure, Exception):
            raise failure
        if failure is None:
            now += timedelta(minutes=44)
        return failure

    monkeypatch.setattr(job, "_review", review)
    monkeypatch.setattr(job, "_pinned_inventory", Mock(return_value=False))
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", Mock(return_value=dict(status="classified", session=DAY)))
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", forbidden)
    assert job.supervise(ENV, clock=lambda: now, wait=forbidden, review_mode="automatic") == 1
    err = capsys.readouterr().err
    assert "private" not in err and json.loads(err)["reason"] == expected
    forbidden.assert_not_called()


def test_automatic_inventory_check_retries_a_busy_rehearsal(monkeypatch, capsys):
    check = Mock(side_effect=[PlanningRefused("RC1_SHADOW_BUSY", "busy"), True])
    refresh = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job, "_pinned_inventory", check)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", refresh)
    monkeypatch.setattr(job, "_review", Mock(return_value=None))
    monkeypatch.setattr(job.rc1_rehearsal, "evening", Mock(return_value=dict(session=DAY, status="projected")))
    now = START

    def wait(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    assert job.run_job(ENV, job.Mode.AUTOMATIC, clock=lambda: now, wait=wait) == 0
    assert now == START + timedelta(minutes=5) and check.call_count == 2
    assert "RC1_SHADOW_BUSY" in capsys.readouterr().out
    refresh.assert_not_called()


def test_clock_reversal_after_review_cannot_reopen_evening(monkeypatch, capsys):
    def publish(*args, clock):
        clock()
        clock()
        return "published"

    monkeypatch.setattr(job.psycopg, "connect", MagicMock())
    monkeypatch.setattr(job, "_pinned_inventory", Mock(return_value=False))
    monkeypatch.setattr(rc1_auto_review, "publish", publish)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", Mock(return_value=dict(status="classified", session=DAY)))
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", forbidden)
    stamps = iter(START + timedelta(minutes=delta) for delta in (0, 0, 10, 45, 39))
    assert job.supervise(ENV, clock=stamps.__next__, wait=forbidden, review_mode="automatic") == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "RC1_CLOCK_INVALID"
    forbidden.assert_not_called()
