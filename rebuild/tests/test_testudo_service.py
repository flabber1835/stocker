"""Testudo backup retries and recovery use private synthetic files only."""

import errno
import json
from shutil import copytree
from types import SimpleNamespace

import pytest

from deploy import testudo_service as service
from test_testudo_ops import DAYS, export, vault


@pytest.fixture
def host(vault, monkeypatch):
    work = vault.parent
    vault.rename(work / "vault")
    receipts, calls = {}, []

    def seal(folder, *, due, close, identity, **kwargs):
        calls.append(due)
        source, pin = export(folder.parent / "fake", due, close=close, identity=identity,
                             captured=f"daily/{due}.json" in receipts, extras=service.ops._MARKET,
                             inventory={k: v.sha256 for k, v in receipts.items()})
        source.rename(folder)
        return pin

    monkeypatch.setattr(service.archive, "export", seal)
    monkeypatch.setattr(service.archive, "_index", lambda captures: receipts)
    identity = "c" * 64

    def backup(day, close=None, **overrides):
        inputs = dict(due=day, close=close or day, identity=identity, history=b"h", links=b"l",
                      checkpoint=b"c", boundary=b"b", journal_dsn="", collector_dsn="",
                      captures=work / "captures", pg_dump=work / "pg_dump")
        return service.backup(work, **(inputs | overrides))

    def health(day):
        return service.health(work, due=day, seed=DAYS[0], identity=identity)

    def capture(day):
        receipts[f"daily/{day}.json"] = SimpleNamespace(sha256="d" * 64)

    return work, backup, health, capture, calls


def test_lost_history_cannot_displace_the_last_recovery_copy(host, monkeypatch):
    work, backup, health, capture, calls = host
    seed, second, third = DAYS[:3]
    capture(seed)
    backup(seed)
    capture(second)
    backup(second)
    capture(third)
    observed = service.archive._index(None)
    for previous in (None, SimpleNamespace(sha256="0"*64)):
        observed.pop(f"daily/{seed}.json", None)
        if previous:
            observed[f"daily/{seed}.json"] = previous
        with pytest.raises(ValueError):
            backup(third)
        assert not (work / service._PENDING).exists() and not health(second)
    assert calls == [seed, second]


def test_seed_only_exception_and_same_day_progress(host):
    work, backup, health, capture, calls = host
    seed, next_day = DAYS[:2]
    assert health(seed) == ("TESTUDO_BACKUP_MISSING",)
    first = backup(seed)
    assert backup(seed) == first and calls == [seed] and not health(seed)
    assert "TESTUDO_BACKUP_MISSING" in health(next_day)
    with pytest.raises(ValueError):
        backup(seed, history=b"other")
    stale = backup(next_day, seed)
    assert health(next_day) == ("TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE")
    capture(next_day)
    assert backup(next_day, seed) != stale and health(next_day) == ("TESTUDO_CLOSE_STALE",)
    final = backup(next_day)
    assert not health(next_day) and backup(next_day) == final
    assert len(calls) == 4 and len(list((work / "vault").iterdir())) == 4
    assert not service.ops.verify(work / "vault", due=next_day, pin=stale).captured
    with pytest.raises(ValueError):
        backup(next_day, seed)
    with pytest.raises(ValueError):
        backup(next_day, identity="b" * 64)


@pytest.mark.parametrize("interrupted", ["before", "after", "during"])
def test_interrupted_publication_retries_exact_export(host, interrupted, monkeypatch):
    work, backup, health, capture, calls = host
    seed, day = DAYS[:2]
    backup(seed)
    backup(day, seed)
    capture(day)
    original = service.ops.backup

    def interrupt(*args, **kwargs):
        if interrupted == "after":
            original(*args, **kwargs)
        if interrupted == "during":
            source, vault = args
            copytree(source, service.ops._generation(vault, day, kwargs["pin"]))
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service.ops, "backup", interrupt)
        with pytest.raises(OSError):
            backup(day)
    assert "TESTUDO_BACKUP_PENDING" in health(day)
    pin = backup(day)
    assert calls == [seed, day, day] and not health(day) and not (work / service._PENDING).exists()
    assert json.loads((work / service._PINS).read_bytes())[-1]["pin"] == pin


def test_accumulation_preserves_matching_private_pins_and_rejects_tampering(host):
    work, backup, health, capture, calls = host
    for day in DAYS:
        capture(day)
        pin = backup(day)
    path = work / service._PINS
    assert path.stat().st_mode == service.files.REGULAR
    assert [r["due"] for r in json.loads(path.read_bytes())] == list(map(str, DAYS))
    assert len(list((work / "vault").iterdir())) == len(DAYS) and not health(day)
    with pytest.raises(ValueError):
        backup(DAYS[1])
    damaged = service.ops._generation(work / "vault", day, pin) / "research.dump"
    damaged.write_bytes(b"damaged")
    assert health(day) == ("TESTUDO_BACKUP_INVALID",)
    with pytest.raises(ValueError):
        backup(day)
    path.unlink()
    with pytest.raises(ValueError):
        backup(day)
    assert calls == list(DAYS) and damaged.exists()


def test_growth_past_old_index_limit_and_interruption_after_pin_replace(host, monkeypatch):
    from stocker_batch.planning import closing_calendar

    work, backup, health, capture, calls = host
    days = closing_calendar(DAYS[0]).sessions_window(DAYS[0], 22).date
    for day in days[:-1]:
        capture(day)
        backup(day)
    assert (work / service._PINS).stat().st_size > 4096
    original = service.Path.rename

    def interrupt(path, destination):
        if path.name == service._PENDING:
            raise OSError("power loss")
        return original(path, destination)

    capture(days[-1])
    with monkeypatch.context() as patch:
        patch.setattr(service.Path, "rename", interrupt)
        with pytest.raises(OSError):
            backup(days[-1])
    backup(days[-1])
    assert not health(days[-1])
    assert len(list((work / "vault").iterdir())) == len(days) == len(calls)
    assert len(json.loads((work / service._PINS).read_bytes())) == len(days)


def test_pending_rotation_cannot_prune_or_adopt_unpinned_generations(host, monkeypatch):
    work, backup, health, capture, calls = host
    for day in DAYS[1:-1]:
        capture(day)
        backup(day)

    def fail(*args, **kwargs):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service.ops, "backup", fail)
        with pytest.raises(OSError):
            backup(DAYS[-1])
    source, pin = export(work / "vault", DAYS[0], identity="c"*64)
    extra = service.ops._generation(work / "vault", DAYS[0], pin)
    source.rename(extra)
    with pytest.raises(ValueError):
        backup(DAYS[-1])
    assert extra.exists() and (work / service._PENDING).exists()


def test_low_storage_is_reported_even_without_a_backup(host, monkeypatch):
    def low(*args):
        raise OSError(errno.ENOSPC, "private")

    monkeypatch.setattr(service.ops, "capacity", low)
    assert host[2](DAYS[0]) == ("TESTUDO_BACKUP_MISSING", "TESTUDO_STORAGE_LOW")


def test_concurrent_collection_does_not_seal_inconsistent_handoff(host, monkeypatch):
    work, backup, health, capture, calls = host
    seed, day = DAYS[:2]
    backup(seed)
    original = service.archive.export

    def complete_collection(folder, **kwargs):
        pin = original(folder, **kwargs)
        capture(day)
        return pin

    with monkeypatch.context() as patch:
        patch.setattr(service.archive, "export", complete_collection)
        with pytest.raises(ValueError):
            backup(day, seed)
    assert not (work / service._PENDING).exists() and not health(seed)
    backup(day, seed)
    assert calls == [seed, day, day] and health(day) == ("TESTUDO_CLOSE_STALE",)


def test_health_binds_identity_to_the_archived_manifest(host):
    work, backup, health, capture, calls = host
    backup(DAYS[0])
    path = work / service._PINS
    rows = json.loads(path.read_bytes())
    other = "a" * 64
    rows[0]["identity"] = other
    path.write_text(json.dumps(rows))
    assert service.health(work, due=DAYS[0], seed=DAYS[0], identity=other) == ("TESTUDO_BACKUP_INVALID",)


def test_contradictory_older_pin_blocks_retirement(host):
    work, backup, health, capture, calls = host
    for day in DAYS[:-1]:
        capture(day)
        backup(day)
    path = work / service._PINS
    rows = json.loads(path.read_bytes())
    rows[0]["captured"] = False
    path.write_text(json.dumps(rows))
    assert health(day) == ("TESTUDO_BACKUP_INVALID",)
    with pytest.raises(ValueError):
        backup(DAYS[-1])
    assert len(calls) == 7 and len(list((work / "vault").iterdir())) == 7


def test_health_and_backup_respect_the_work_directory_lock(host):
    work, backup, health, capture, calls = host
    with service.ops._lock(work, write=True):
        assert health(DAYS[0]) == ("TESTUDO_BACKUP_INVALID",)
        with pytest.raises(BlockingIOError):
            backup(DAYS[0])
    assert calls == []
