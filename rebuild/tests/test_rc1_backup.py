"""Local RC1 rotation, failed publication, offline verification and clock boundaries."""

from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import rc1_backup as local, rc1_database as database, rc1_files as files, recovery


REV = "b" * 40
FIRST = date(2026, 12, 1)


def meta(root, day, *, book="a", evidence=True):
    tables = {}
    folder = root / "database"
    folder.mkdir(mode=0o700)
    for name, spec in database.TABLES.items():
        rows = {}
        for table in spec:
            part = folder / f"{name}.{table}.bin"
            part.write_bytes(b"synthetic")
            part.chmod(0o600)
            rows[table] = database.Table(rows=0, sha256=sha256(b"synthetic").hexdigest())
        tables[name] = database.Journal(last_value=1, is_called=False, tables=rows)
    state = database.Snapshot(version="rc1-pg16-v1", account=str(UUID(int=1)), session=str(day), journals=tables)
    cap = root / "captures"
    cap.mkdir(mode=0o700)
    for sub in files.SUBDIRS:
        (cap / sub).mkdir(mode=0o700)
    if evidence:
        batch = cap / ("a"*64 + ".gz")
        batch.write_bytes(b"synthetic")
        batch.chmod(0o600)
    return files.Manifest(revision=REV, due=day, database=state, publication=book*64,
                          captures=files.captures(cap, sealed=True))


def generation(folder, day, **kwargs):
    work = folder / "work"
    work.mkdir(mode=0o700)
    manifest = meta(work, day, **kwargs)
    path = folder / f"{day}-{files.seal(work, manifest)}"
    work.rename(path)
    return path, manifest


def test_collection_checks_requested_receipts_independently_of_export_health(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir(mode=0o700)
    saved, header = generation(folder, FIRST)
    today = FIRST + timedelta(days=1)
    args = tmp_path, UUID(int=1), FIRST, today, [today]
    damaged = next((saved / "database").iterdir())
    damaged.write_bytes(b"broken")
    assert local.retained_receipts(*args) == {}
    with pytest.raises(ValueError):
        files.verify(saved, REV, header.result()["sha256"])
    unlisted = saved / "captures" / "daily" / f"{today}.json"
    unlisted.write_bytes(b"unexpected")
    with pytest.raises(ValueError):
        local.retained_receipts(*args)
    unlisted.unlink()
    (saved / "manifest.json").write_bytes(b"broken")
    with pytest.raises(ValueError):
        local.retained_receipts(*args)


def test_receipt_lookup_rejects_publication_newer_than_backup_date(tmp_path):
    folder = tmp_path / "backups"
    work = folder / "work"
    folder.mkdir(mode=0o700)
    work.mkdir(mode=0o700)
    tomorrow = FIRST + timedelta(days=1)
    header = meta(work, tomorrow).model_copy(update={"due": FIRST})
    work.rename(folder / f"{FIRST}-{files.seal(work, header)}")
    with pytest.raises(ValueError):
        local.retained_receipts(tmp_path, UUID(int=1), tomorrow, tomorrow, [tomorrow])


def test_verified_rotation_retains_seven_distinct_days(tmp_path):
    unrelated = tmp_path / "keep"
    unrelated.mkdir()
    dates = [FIRST + timedelta(days=i) for i in (0, 1, 2, 3, 6, 7, 8, 9, 10)]
    items = [generation(tmp_path, d) for d in dates]
    local._prune(tmp_path, items[-1][1])
    assert [path.exists() for path, _ in items] == [False, False] + [True]*7
    assert unrelated.exists()
    local._prune(tmp_path, items[-1][1])
    assert len(list(tmp_path.iterdir())) == 8


@pytest.mark.parametrize("change", ["evidence", "book", "corrupt", "clock"])
def test_keep_previous_when_history_changes(tmp_path, change):
    old, _ = generation(tmp_path, FIRST)
    nxt = FIRST if change in {"book", "evidence"} else FIRST + timedelta(days=-1 if change == "clock" else 1)
    new, second = generation(tmp_path, nxt, book="b" if change == "book" else "a",
                             evidence=change != "evidence")
    if change == "corrupt":
        (old / "manifest.json").write_bytes(b"incomplete")
    with pytest.raises(ValueError):
        local._prune(tmp_path, second)
    assert new.exists() and old.exists()


@pytest.mark.parametrize("bad", ["revision", "sha", "table", "capture", "extra", "manifest", "mode", "symlink"])
def test_verify_before_any_provision_or_restore(tmp_path, monkeypatch, bad):
    store = tmp_path / "store"
    store.mkdir(mode=0o700)
    path, snap = generation(store, FIRST)
    digest = snap.result()["sha256"]
    rev = REV
    assert files.verify(path, REV, digest) == snap
    if bad == "sha":
        digest = "c"*64
    elif bad == "revision":
        rev = "e"*40
    elif bad == "table":
        next((path / "database").iterdir()).write_bytes(b"truncated")
    elif bad == "capture":
        next((path / "captures").glob("*.gz")).unlink()
    elif bad == "extra":
        (path / "captures" / "market.env").write_bytes(b"never include this")
    elif bad == "manifest":
        (path / "manifest.json").write_bytes(b"{}")
    elif bad == "mode":
        (path / "captures").chmod(0o755)
    else:
        (path / "captures" / "reviews").rmdir()
        (path / "captures" / "reviews").symlink_to(tmp_path)
    monkeypatch.setattr(database, "restore", Mock(side_effect=AssertionError("must verify first")))
    with pytest.raises(ValueError):
        local.restore(Path("/unused"), path, rev, digest, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_no_rotation_when_drill_fails_and_retry_is_idempotent(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    store = state / "backups"
    store.mkdir(mode=0o700)
    old = [generation(store, FIRST + timedelta(days=d))[0] for d in (0, 1, 2, 3, 6, 7, 8)]
    day = FIRST + timedelta(days=9)
    monkeypatch.setattr(local, "_prepare", lambda pg, root, rev, date, staging, dsn: (meta(staging, date), [], None))
    monkeypatch.setattr(local, "_drill", Mock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        local.backup(Path("/unused"), state, REV, day)
    assert set(store.iterdir()) == set(old)
    drill = Mock(side_effect=lambda pg, src, rev, digest, parent: (files.verify(src, rev, digest), None))
    monkeypatch.setattr(local, "_drill", drill)
    result = local.backup(Path("/unused"), state, REV, day)
    assert local.backup(Path("/unused"), state, REV, day) == result
    assert result["status"] == "verified" and not old[0].exists()
    assert len(list(store.iterdir())) == 7 and drill.call_count == 1
    with local._exclusive(state), pytest.raises(BlockingIOError):
        local.backup(Path("/unused"), state, REV, day)


def test_low_space_and_unsafe_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(local.shutil, "disk_usage", lambda p: SimpleNamespace(free=local.RESERVE + 1))
    with pytest.raises(OSError):
        local._space(tmp_path, 2)
    source = tmp_path / "source"
    source.mkdir()
    private = tmp_path / "private"
    private.write_text("secret")
    link = source / ("a"*64 + ".gz")
    link.hardlink_to(private)
    with pytest.raises(ValueError):
        files.captures(source, sealed=False)
    link.unlink()
    link.symlink_to(private)
    with pytest.raises(ValueError):
        files.captures(source, sealed=False)
    link.unlink()
    (source / "market.env").write_text("secret")
    with pytest.raises(ValueError):
        files.captures(source, sealed=False)


@pytest.mark.parametrize("clock, expected", [
    ("2026-11-27T18:14:59Z", "2026-11-25"),
    ("2026-11-27T18:15:00Z", "2026-11-27"),
    ("2026-11-30T02:00:00Z", "2026-11-27"),
    ("2026-12-16T21:15:00Z", "2026-12-16"),
    ("2026-03-09T20:14:59Z", "2026-03-06"),
    ("2026-03-09T20:15:00Z", "2026-03-09"),
    ("2026-11-02T21:14:59Z", "2026-10-30"),
    ("2026-11-02T21:15:00Z", "2026-11-02"),
    ("2026-11-26T22:00:00Z", "2026-11-25"),
    ("2026-11-28T03:15:00+09:00", "2026-11-27"),
])
def test_restart_uses_completed_exchange_session(clock, expected):
    instant = datetime.fromisoformat(clock)
    calendar, session = recovery.rc1_daily.completed_session(instant)
    assert calendar.is_session(session)
    assert str(recovery.due(instant)) == str(session) == expected


def test_naive_clock_cannot_choose_a_recovery_date():
    with pytest.raises(ValueError, match="aware clock"):
        recovery.due(datetime(2026, 12, 16, 21, 15))


def test_no_execution_dependency_or_private_error(tmp_path, monkeypatch, capsys):
    templates = Path(__file__).parents[1] / "deploy/rc1-shadow"
    for command, at in [("capture", "16:17"), ("replay", "17:01"), ("backup", "17:05")]:
        text = (templates / f"stocker-rc1-{command}.service").read_text()
        assert "Requires=stocker-rc1-db.service\n" in text and "OnFailure=stocker-rc1-alert.service" in text
        assert f".py {command} @SHA@ @STATE@ @PIN@" in text
        assert "paper" not in text.lower() and "market.env" not in text
        if command != "capture":
            assert "RestrictAddressFamilies=AF_UNIX" in text
        timer = (templates / f"stocker-rc1-{command}.timer").read_text()
        assert f"{at}:00 America/New_York" in timer and "Persistent=true" in timer
    monkeypatch.setattr(recovery, "command", Mock(side_effect=Exception("private details")))
    assert recovery.main(["backup", REV, str(tmp_path), "secret"]) == 1
    result = capsys.readouterr()
    assert not result.out and "private" not in result.err and "secret" not in result.err


def test_backup_marks_stale_close_or_collection_and_keeps_manifest(tmp_path, monkeypatch):
    service = SimpleNamespace(command="backup", state=tmp_path, revision=REV, pin="verified")
    clock = datetime.fromisoformat("2026-12-16T22:05:00Z")
    monkeypatch.setattr(recovery.shadow_host, "inspect", Mock(return_value=({}, "verified")))
    result = dict(status="verified", sha256="e"*64)
    for captured, day in [(False, "2026-12-16"), (True, "2026-12-15")]:
        monkeypatch.setattr(local, "backup", Mock(return_value=dict(result, captured=captured, published=day)))
        report = recovery.command(service, clock)
        assert report["status"] == "attention" and report["backup_verified"]
        assert report["sha256"] == "e"*64
    service.pin = "changed"
    with pytest.raises(ValueError):
        recovery.command(service, clock)
    local.backup.assert_called_once()
