from datetime import date, datetime
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import health_probe as probe, opening_watch, paper_host
from stocker_batch import rc1_auto_open
from test_rc1_restart import recover, sealed as sealed


REV = "b" * 40


def _report(monkeypatch, tmp_path, stamp, *, opening=False):
    observed = {name: (True, "scheduled") for name in ("manager", "database", "timers", "services", "opening")}
    monkeypatch.setattr(probe.health_units, "check", lambda *_: observed)
    values = {"STOCKER_RC1_SHADOW_ACCOUNT": "private"}
    monkeypatch.setattr(probe.shadow_host, "local_settings", lambda *_: values)
    now = datetime.fromisoformat(stamp).replace(tzinfo=probe.MARKET_ZONE)
    rows = probe.report(tmp_path, REV, opening, now)
    assert tuple(r["name"] for r in rows) == probe.NAMES
    assert all(r.keys() == {"name", "ok", "detail"} and type(r["ok"]) is bool for r in rows)
    assert "private" not in json.dumps(rows)
    return {r["name"]: r["ok"] for r in rows}


@pytest.mark.parametrize("stamp,day,current,close,backup", [
    ("2026-12-18T16:00", "2026-12-18", False, False, False),
    ("2026-12-18T16:30", "2026-12-18", True, True, True),
    ("2026-12-18T17:09", "2026-12-17", False, True, True),
    ("2026-12-18T17:10", "2026-12-17", False, False, True),
    ("2026-12-18T19:25", "2026-12-18", False, True, False),
    ("2026-12-20T12:00", "2026-12-18", True, True, True),
    ("2026-12-25T16:30", "2026-12-24", True, True, True),
    ("2026-12-25T17:09", "2026-12-23", False, False, False),
])
def test_deadlines_without_opening_access(monkeypatch, tmp_path, stamp, day, current, close, backup):
    check = Mock(return_value=current)
    monkeypatch.setattr(probe.backup_status, "current", check)
    monkeypatch.setattr(probe, "_latest", lambda shadow: date.fromisoformat(day))
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(probe, "_opening", forbidden)
    result = _report(monkeypatch, tmp_path, stamp)
    assert result["close"] == close and result["backup"] == backup
    assert check.call_args.kwargs == {"bounded": True}
    forbidden.assert_not_called()


def test_issuer_warning_reaches_probe_and_clears_after_refresh(monkeypatch, tmp_path):
    tmp_path.chmod(0o700)
    def status():
        return _report(monkeypatch, tmp_path, "2026-12-20T12:00")["issuers"]

    assert status()
    probe.shadow_host._issuer_marker(tmp_path, active=True)
    assert not status()
    probe.shadow_host._issuer_marker(tmp_path, active=False)
    assert status()
    monkeypatch.setattr(type(tmp_path), "lstat", Mock(side_effect=PermissionError))
    assert not status()


def test_matching_simulated_close_only(sealed):
    r = sealed
    assert recover(r, True)["replayed"] == 4
    shadow = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    assert probe._latest(shadow) == r.day
    assert probe._latest(shadow | {"STOCKER_RC1_SHADOW_ACCOUNT": str(UUID(int=12))}) is None
    r.db.execute("UPDATE stocker_rebuild.rc1_publication SET capture=%s WHERE session=%s", (bytes(32), r.day))
    assert probe._latest(shadow) is None


def test_failure_report_has_no_raw_errors(monkeypatch, tmp_path, capsys):
    failure = Mock(side_effect=OSError("private path"))
    monkeypatch.setattr(probe.health_units, "check", failure)
    monkeypatch.setattr(probe.shadow_host, "local_settings", failure)
    assert probe.main([REV, str(tmp_path)]) == 0
    output = capsys.readouterr()
    assert not output.err and "private" not in output.out and str(tmp_path) not in output.out
    assert [r["name"] for r in json.loads(output.out) if not r["ok"]] == list(probe.NAMES)


def test_explicit_opening_only_checks_latest_due_day(monkeypatch, tmp_path):
    day = date(2026, 12, 18)
    policy = rc1_auto_open.Mandate(UUID(int=1), UUID(int=2), UUID(int=3), date(2026, 12, 14), day)
    monkeypatch.setattr(probe.shadow_host, "inspect", lambda *_: ({}, "pin"))
    monkeypatch.setattr(paper_host, "_policy", lambda *_: policy)
    monkeypatch.setattr(probe, "_latest", lambda _: day)
    check = Mock(return_value=None)
    monkeypatch.setattr(opening_watch, "check", check)
    stamp = "2026-12-18T09:46"
    assert _report(monkeypatch, tmp_path, stamp, opening=True)["opening"]
    selected = check.call_args.args[1]
    assert selected.first == selected.last == day
    for missing in day, opening_watch.RestartRequired(day):
        check.return_value = missing
        assert not _report(monkeypatch, tmp_path, stamp, opening=True)["opening"]
    check.reset_mock()
    assert not _report(monkeypatch, tmp_path, "2026-12-21T10:00", opening=True)["opening"]
    check.assert_not_called()


def test_check_needs_matching_marker_and_receipt(tmp_path):
    from deploy import rc1_files
    from test_rc1_backup import FIRST, REV as revision, meta

    state = tmp_path
    folder = state / "backups"
    folder.mkdir(mode=0o700)
    work = folder / "stage"
    work.mkdir(mode=0o700)
    header = meta(work, FIRST)
    receipt = work / "captures/daily" / f"{FIRST}.json"
    receipt.write_bytes(b"daily")
    receipt.chmod(0o600)
    header.captures[f"daily/{FIRST}.json"] = rc1_files.fingerprint(receipt)
    digest = rc1_files.seal(work, header)
    sealed = work.rename(folder / f"{FIRST}-{digest}")

    def check():
        return probe.backup_status.current(state, revision, header.database.account, FIRST, bounded=True)

    assert not check()
    marker = state / probe.backup_status.MARKER
    marker.write_text(digest)
    marker.chmod(0o600)
    assert check()
    (sealed / receipt.relative_to(work)).write_bytes(b"changed")
    assert not check()
