from datetime import timedelta
import json
import shutil
from unittest.mock import Mock

import pytest

from stocker_batch import rc1_daily, rc1_repair, rc1_schedule
from stocker_batch.planning import PlanningRefused
from test_rc1_auto_review import ready
from test_rc1_deferred_review import behind, retain
from test_rc1_repair import run
from test_rc1_restart import sealed


def test_receipt_loss_before_preparation_requires_the_original(ready, monkeypatch, capsys):
    r = ready
    assert r.publish() == "published"
    path = rc1_daily.receipt_path(r.root, r.day)
    original = path.read_bytes()
    path.unlink()
    refresh = Mock(side_effect=AssertionError("no new inventory"))
    monkeypatch.setattr(rc1_repair.rc1_universe, "refresh_summary", refresh)
    assert run(r, monkeypatch)["status"] == "blocked"
    env = dict(STOCKER_RC1_DIRECTORY=str(r.root), STOCKER_PLANNING_DSN=r.dsn,
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    now = r.now().astimezone(rc1_schedule.MARKET_ZONE).replace(hour=16, minute=30)
    capsys.readouterr()
    for mode in (rc1_schedule.Mode.CAPTURE, rc1_schedule.Mode.AUTOMATIC):
        assert rc1_schedule.run_job(env, mode, clock=lambda: now) == 1
        assert json.loads(capsys.readouterr().err)["reason"] == "RC1_DAILY_INVALID"
    with pytest.raises(PlanningRefused):
        rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    receipt = rc1_daily.Receipt.model_validate_json(original)
    changed = receipt.model_copy(update={"captured_at": receipt.captured_at - timedelta(seconds=1)})
    with pytest.raises(PlanningRefused):
        rc1_daily.restore_receipt(r.db, r.root, r.day, changed.encode(), None, r.now())
    assert not path.exists()
    rc1_daily.restore_receipt(r.db, r.root, r.day, original, None, r.now())
    assert path.read_bytes() == original and r.publish() == "existing"
    refresh.assert_not_called()


@pytest.mark.parametrize("offset", [-1, -2])
def test_deferred_observation_binds_both_receipts(behind, offset):
    r = behind
    retain(r)
    day = r.days[offset]
    path = rc1_daily.receipt_path(r.root, day)
    original = path.read_bytes()
    path.unlink()
    method = rc1_daily.capture_day if day == r.day else rc1_daily.recover_day
    with pytest.raises(PlanningRefused):
        method(r.db, r.root, day, r.now(), clock=r.now)
    assert not path.exists()
    rc1_daily.restore_receipt(r.db, r.root, day, original, None, r.now())
    assert path.read_bytes() == original


def test_moved_completed_close_still_collects_while_behind(behind):
    r = behind
    r.root = shutil.copytree(r.root, r.root.with_name("moved"))
    prior = r.root / "reviews" / f"{r.days[-3]}.json"
    saved = prior.read_bytes()
    prior.write_text(json.dumps(dict(json.loads(saved), reference="altered")))
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=Mock(side_effect=AssertionError))
    prior.write_bytes(saved)
    assert retain(r).exists()
