"""A verified RC1 generation can still require a missing predecessor review."""

from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from deploy import rc1_backup as local, rc1_files as files, recovery
from stocker_batch import rc1_daily
from test_rc1_auto_review import ready as ready
from test_rc1_backup import REV
from test_rc1_receipt_history import installation as installation
from test_rc1_restart import recover


@pytest.fixture
def sealed(installation):
    return installation[2]


def test_missing_automatic_review_alerts_on_source_drill_and_restore(installation, ready):
    pg, state, r = installation
    assert r is ready and r.publish() == "published"
    assert recover(r, True)["replayed"] == 1
    original = r.path.read_bytes()
    r.path.unlink()
    warning = local.backup(pg, state, REV, r.day)
    assert warning["status"] == "attention" and warning["backup_verified"]
    assert warning["reason"] == "RC1_PUBLISHED_REVIEW_MISSING" and warning["review_session"] == str(r.day)
    assert warning["captured"] and warning["published"] == str(r.day)
    assert local.backup(pg, state, REV, r.day) == warning
    path = state / "backups" / f"{r.day}-{warning['sha256']}"
    assert files.verify(path, REV, warning["sha256"]).result()["status"] == "verified"
    target = state.parent / "trial"
    target.mkdir(mode=0o700)
    assert local.drill(pg, path, REV, warning["sha256"], target) == warning
    stopped = target / "copy"
    assert local.restore(pg, path, REV, warning["sha256"], stopped) == warning | {"restored_stopped": True}
    assert not (stopped / "data/postmaster.pid").exists()
    assert not (stopped / "captures/reviews" / r.path.name).exists()
    r.path.write_bytes(original)
    good = local.backup(pg, state, REV, r.day)
    assert good["status"] == "verified" and not path.exists()
    path = state / "backups" / f"{r.day}-{good['sha256']}"
    assert local.drill(pg, path, REV, good["sha256"], target) == good
    r.path.unlink()
    with pytest.raises(ValueError):  # A previously retained review still cannot disappear.
        local.backup(pg, state, REV, r.day)
    assert path.is_dir()


def test_conflicting_automatic_review_blocks_first_backup(installation, ready):
    pg, state, r = installation
    assert r is ready and r.publish() == "published"
    assert recover(r, True)["replayed"] == 1
    original = r.path.read_bytes()
    inventory = files.captures(r.root, sealed=False)
    with r.db.transaction(force_rollback=True):
        r.db.execute("""UPDATE stocker_sim.opening_actions SET evidence =
                        jsonb_set(evidence, '{distributions,reference}', '"manual"') WHERE session=%s""", (r.day,))
        with pytest.raises(local.ReviewConflict):
            local._review_issue(r.db, r.root, r.day, inventory)
    with r.db.transaction(force_rollback=True):
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks='{\"test\": 1}' WHERE session=%s", (r.day,))
        assert local._review_issue(r.db, r.root, r.day, inventory) == "RC1_RELOCATION_REVIEW_REQUIRED"
    r.path.write_text(json.dumps(dict(json.loads(original), reference="replacement")))
    with pytest.raises(local.ReviewConflict):
        local.backup(pg, state, REV, r.day)
    r.path.write_bytes(original)
    path = rc1_daily.receipt_path(r.root, r.day)
    receipt = rc1_daily.Receipt.model_validate_json(path.read_bytes())
    path.write_bytes(receipt.model_copy(update={"captured_at": r.now() - timedelta(seconds=1)}).encode())
    with pytest.raises(local.ReviewConflict):
        local.backup(pg, state, REV, r.day)
    assert not list((state / "backups").iterdir())


def test_published_review_conflict_reports_only_reason(monkeypatch, capsys):
    monkeypatch.setattr(recovery, "command", Mock(side_effect=local.ReviewConflict("private")))
    assert recovery.main(["backup", REV, "/state", "pin", "--scheduled"]) == 1
    assert json.loads(capsys.readouterr().err) == dict(status="blocked", reason="RC1_PUBLISHED_REVIEW_CONFLICT")
