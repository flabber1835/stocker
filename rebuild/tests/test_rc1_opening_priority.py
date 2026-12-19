"""Startup backup catch-up must leave the automated opening available."""

from datetime import datetime, timedelta
import json
import os
from unittest.mock import Mock, patch

import psycopg
import pytest

from deploy import paper_host, recovery, shadow_host
from stocker_batch import paper_morning, paper_orders
from test_rc1_paper_host import NOW, OWNER, PIN, SHA, authority


def verified_host(monkeypatch):
    shadow = dict(STOCKER_RC1_SHADOW_ACCOUNT=str(OWNER), STOCKER_PLANNING_DSN="planning",
                  STOCKER_RC1_DIRECTORY="/captures")
    monkeypatch.setattr(shadow_host, "inspect", lambda *_: (shadow, PIN))


def test_automatic_opening_refuses_shared_backup_lock_immediately(tmp_path, monkeypatch, disposable_database):
    verified_host(monkeypatch)
    authority(tmp_path)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    # The test-only timeout also makes a return to a blocking lock fail promptly.
    journal = psycopg.conninfo.make_conninfo(disposable_database, options="-c lock_timeout=500ms")
    monkeypatch.setattr(paper_host, "_settings", lambda *_: (journal, {}))
    monkeypatch.setattr(paper_orders, "client_from_environment", Mock(return_value=object()))
    opening = Mock()
    monkeypatch.setattr(paper_host.rc1_auto_open, "opening", opening)
    with psycopg.connect(disposable_database) as owner, patch.dict(os.environ):
        owner.execute("SELECT pg_advisory_lock_shared(%s, %s)", paper_orders.ACCOUNT_LOCK)
        assert paper_host.run(tmp_path, tmp_path, SHA, PIN) == dict(status="blocked", reason="RC1_OPENING_BUSY")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            paper_orders.run_paper_session(journal, opening, supervised=True)
    opening.assert_not_called()


@pytest.mark.parametrize("stamp,mode,deferred", [
    ("2026-12-10T12:59:59Z", "active", False),
    ("2026-12-10T13:00:00Z", "active", True),
    ("2026-12-10T14:45:59Z", "active", True),
    ("2026-12-10T14:46:00Z", "active", False),
    ("2026-12-10T14:32:00Z", "manual", False),
    ("2026-12-10T14:32:00Z", "shadow", False),
    ("2026-12-10T14:32:00Z", "invalid", False),
    ("2026-12-11T14:32:00Z", "expired", False),
    ("2026-12-12T14:32:00Z", "weekend", False),
    ("2026-07-09T12:00:00Z", "active", True),
])
def test_only_scheduled_active_backup_defers(tmp_path, monkeypatch, capsys, stamp, mode, deferred):
    verified_host(monkeypatch)
    if mode != "shadow":
        path, data = authority(tmp_path, pin="c" * 64 if mode == "invalid" else PIN)
        path.write_text(json.dumps(data | {"first": "2026-07-01", "last": "2026-12-12" if mode == "weekend"
                                           else data["last"]}))
    now = datetime.fromisoformat(stamp)
    monkeypatch.setattr(recovery, "datetime", Mock(now=Mock(return_value=now)))
    due = str(recovery.due(now))
    backup = Mock(return_value=dict(status="verified", published=due, captured=True, sha256="b" * 64))
    monkeypatch.setattr(recovery.rc1_backup, "backup", backup)
    argv = ["backup", SHA, str(tmp_path), PIN]
    assert recovery.main(argv if mode == "manual" else argv + ["--scheduled"]) == 0
    report = json.loads(capsys.readouterr().out)
    if deferred:
        assert report == dict(status="deferred", reason="RC1_OPENING_RESERVED", session=due)
        backup.assert_not_called()
    else:
        assert report == backup.return_value
        backup.assert_called_once()


def test_retry_rechecks_the_opening_window(tmp_path, monkeypatch, capsys):
    verified_host(monkeypatch)
    authority(tmp_path)
    start = datetime.fromisoformat("2026-12-10T12:59:00Z")
    monkeypatch.setattr(recovery, "datetime", Mock(now=Mock(side_effect=[start, start + timedelta(minutes=2)])))
    monkeypatch.setattr(recovery, "sleep", Mock())
    backup = Mock(side_effect=recovery.rc1_database.SnapshotBusy())
    monkeypatch.setattr(recovery.rc1_backup, "backup", backup)
    assert recovery.main(["backup", SHA, str(tmp_path), PIN, "--scheduled"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "deferred"
    backup.assert_called_once()
