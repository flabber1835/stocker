"""The isolated Roth host may retain a shared replay, never an account."""

from datetime import date
import gzip
import json
from pathlib import Path
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import roth_guest as guest
from stocker_batch import aegis_journal as log
from stocker_batch.postgres import canonical_json


DAY = "2026-12-30"


def _dir(folder):
    folder.mkdir(mode=0o700)
    return folder


def test_post_close_roster_tracks_monthly_launch_and_maturity():
    expected = {"2026-12-30": 63, "2027-01-04": 64, "2027-01-27": 64, "2027-01-28": 63}
    for day, count in expected.items():
        assert guest._book_count(date.fromisoformat(day)) == count
    with pytest.raises(ValueError):
        guest._book_count(date(2027, 1, 1))


def _replay(root):
    pins = guest.archive_replay.pins
    boundary = guest.capture.BOUNDARY
    identity = dict(app=pins._APP, revision=pins._REVISION, seed=boundary["seed.json.gz"][1],
                    actions=boundary["initial-actions.json"][1])
    log.write(root / "identity.json", log.encode(identity))
    log.write(root / ".writer.lock", b"")
    _dir(root / "reviews")
    log.write(_dir(root / "context") / f"{DAY}.json", b"context")
    decision = dict(session=DAY, next_open="2026-12-31", voters=60, target=0.55)
    row = log.encode(dict(version=log.VERSION, session=DAY, previous=pins._ANCHOR,
                          supplement=log.digest(b"context"), checkpoint=log.digest(b"state"), decision=decision))
    log.write(_dir(root / "history") / f"{DAY}.json", row)
    lineage = log.digest(row)
    for name in ("pending.gz", "latest.gz"):
        log.write(root / name, lineage.encode() + gzip.compress(b"state", mtime=1))
    log.write(root / "status.json", log.encode(dict(profile=log.VERSION, trading_enabled=False,
                                                    days=1, lineage=lineage, **decision)))
    return lineage


@pytest.fixture
def guest_home(tmp_path, monkeypatch):
    home = _dir(tmp_path / "guest")
    inputs = _dir(home / "inputs")
    shared = _dir(inputs / "shared")
    _dir(_dir(home / "testudo") / guest.RELEASE)
    log.write(home / "kit.tar.gz", b"runtime")
    before = _dir(tmp_path / "original")
    epoch, manifest = _dir(before / "epoch"), _dir(before / "manifest")
    log.write(epoch / "epoch", b"synthetic")
    log.write(before / "HOLD", guest.archive.HOLD)
    lineage = _replay(_dir(before / "replay"))
    observation = _dir(tmp_path / "day")
    log.write(observation / "prices", b"synthetic")
    with guest.store.writer(shared):
        day = guest.store.put(shared, observation, day=date.fromisoformat(DAY))
        epoch_digest = guest.store.put(shared, epoch)
        market = dict(days=[dict(session=DAY, sha256=day)], tables={})
        item = dict(format=guest.commit.FORMAT, close=DAY, epoch=epoch_digest, lineage=lineage,
                    market=market, strategy=guest.archive_replay.proofs(before / "replay"))
        log.write(manifest / "shared.json", canonical_json(item))
        digest = guest.store.put(shared, manifest)
        pins = dict(shared_sha256=digest, lineage=lineage, close=DAY)
        receipt = dict(status="verified", trading_enabled=False, recovery_hold=True,
                       books=63, voters=60, target=0.55, **pins)
        guest.store._record(guest.commit.path(shared, digest), canonical_json(receipt))
    log.write(before / "verified.json", canonical_json(dict(receipt, status="retained")))
    log.write(inputs / "pins.json", canonical_json(pins))
    monkeypatch.setattr(guest, "PINS", tmp_path / "expected")
    monkeypatch.setattr(guest, "SEAL", tmp_path / "seal")
    log.write(guest.PINS, canonical_json(pins))
    monkeypatch.setattr(guest, "_anchor", guest.store._match)
    monkeypatch.setattr(guest, "_environment", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    calls = []

    def restore(source, key, parent, *, retain):
        # This signature rejects any account, private store or journal argument.
        assert source == shared and (key, parent) == (digest, lineage)
        assert retain == home / guest.RETAINED
        calls.append(key)
        shutil.copytree(before, retain)
        return dict(receipt, status="retained")

    monkeypatch.setattr(guest.archive, "restore", restore)
    return NS(home=home, shared=shared, pins=pins, root=home / guest.RETAINED, receipt=receipt,
              original=before, daily=shared / (day + ".aegis"), calls=calls)


def _initialized(g):
    result = guest.run("initialize", {})
    log.write(guest.SEAL, log.read(g.home / guest.CHECKSUM))
    return result


def test_cold_replay_verifies_without_reinitializing_or_changing_retained_data(guest_home):
    g = guest_home
    expected = dict(status="verified", step="initialize", books=63, voters=60, recovery_hold=True,
                    trading_enabled=False, account_bound=False, **g.pins)
    assert _initialized(g) == expected
    before = guest.envelope._tree(g.home)
    for _ in range(2):
        assert guest.run("verify", {}) == dict(expected, step="verify")
    with pytest.raises(ValueError):
        guest.run("initialize", {})
    assert g.calls == [g.pins["shared_sha256"]] and guest.envelope._tree(g.home) == before


@pytest.mark.parametrize("path", ["inputs/private", "inputs/full.aegis", "inputs/shared/other.aegis",
                                  "inputs/shared/2026-12-29.sha256", "testudo/paper-state", "credentials",
                                  "roth-market", ".roth-market.sha256"])
def test_rejects_extra_or_existing_data_before_restore(guest_home, path):
    g = guest_home
    (g.home / path).touch()
    with pytest.raises(ValueError):
        guest.run("initialize", {})
    assert not g.calls


@pytest.mark.parametrize("fault", ["close", "lineage", "shared_sha256", "account", "duplicate", "anchor",
                                   "role", "frame", "day"])
def test_bad_independent_inputs_cannot_reach_the_restore(guest_home, fault):
    g = guest_home
    path = g.home / "inputs/pins.json"
    if fault == "role":
        (g.shared / guest.store.ROLE).write_bytes(b"aegis-archive/1 private\n")
    elif fault == "frame":
        g.daily.write_bytes(b"changed")
    elif fault == "day":
        (g.shared / f"{DAY}.sha256").write_bytes(b"b" * 64 + b"\n")
    elif fault == "anchor":
        guest.PINS.write_bytes(b"{}")
    else:
        changed = dict(g.pins)
        changed[fault] = "2026-12-29" if fault == "close" else "b" * 64
        raw = canonical_json(changed) if fault != "duplicate" else b'{"close":"2026-12-29",' + path.read_bytes()[1:]
        path.write_bytes(raw)
        guest.PINS.write_bytes(raw)
    with pytest.raises((ValueError, OSError)):
        guest.run("initialize", {})
    assert not g.calls


@pytest.mark.parametrize("change", [dict(books=62), dict(books=64), dict(voters=59), dict(recovery_hold=False),
                                     dict(trading_enabled=True), dict(target=2), dict(account="unexpected")])
def test_claimed_success_is_insufficient(guest_home, change):
    g = guest_home
    path = guest.commit.path(g.shared, g.pins["shared_sha256"])
    path.write_bytes(canonical_json(g.receipt | change))
    with pytest.raises(ValueError):
        guest.run("initialize", {})
    assert not g.calls


@pytest.mark.parametrize("path", ["HOLD", "account", "manifest/shared.json", "replay/latest.gz",
                                  "replay/.writer.lock", "epoch/epoch", "verified.json"])
def test_rechecks_retained_strategy_even_during_initialization(guest_home, path):
    g = guest_home
    log.write(g.original / path, b"unverified", cache=True)
    with pytest.raises((ValueError, OSError)):
        guest.run("initialize", {})
    assert not (g.home / guest.CHECKSUM).exists()
    with pytest.raises(ValueError):
        guest.run("initialize", {})


def test_detects_byte_drift_even_if_recompressed_checkpoint_and_owner_digest_agree(guest_home):
    g = guest_home
    _initialized(g)
    cache = g.root / "replay/latest.gz"
    cache.write_bytes(cache.read_bytes()[:64] + gzip.compress(b"state", mtime=2))
    assert guest.archive_replay.proofs(g.root / "replay") == guest.archive_replay.proofs(g.original / "replay")
    (g.home / guest.CHECKSUM).write_text(guest.envelope.frame_digest(g.root) + "\n")
    with pytest.raises(ValueError):
        guest.run("verify", {})


def test_verify_never_repairs_an_interrupted_boot(guest_home):
    g = guest_home
    with pytest.raises(FileNotFoundError):
        guest.run("verify", {})
    assert not (g.home / guest.LOCK).exists()
    guest.run("initialize", {})
    with pytest.raises(FileNotFoundError):
        guest.run("verify", {})
    (g.root / "HOLD").unlink()
    log.write(guest.SEAL, log.read(g.home / guest.CHECKSUM))
    with pytest.raises((OSError, ValueError)):
        guest.run("verify", {})
    assert not (g.root / "HOLD").exists() and len(g.calls) == 1


def test_independent_pin_is_read_only_root_owned_regular_file(tmp_path):
    path = tmp_path / "pin"
    log.write(path, b"evidence")
    with pytest.raises(ValueError):
        guest._anchor(path, b"evidence")
    link = tmp_path / "alias"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        guest._anchor(link, b"evidence")


def test_rejects_extra_drives_network_or_inherited_provider_settings(tmp_path, monkeypatch):
    home = tmp_path / "isolated"
    base = home / "testudo"
    script = base / guest.RELEASE / "rebuild/aegis_backup/roth_guest.py"
    script.parent.mkdir(parents=True)
    script.touch()
    monkeypatch.setattr(guest, "__file__", str(script))
    runtime = base / guest.RELEASE / ".venv/bin/python"
    monkeypatch.setattr(guest, "daily", NS(BASE=base, RUNTIME=runtime))
    monkeypatch.setattr(guest, "sys", NS(flags=NS(isolated=1, dont_write_bytecode=1), executable=str(runtime)))
    monkeypatch.setenv("HOME", str(home))
    env = dict(HOME=str(home), PATH="/usr/bin:/bin")
    mounted = set()
    monkeypatch.setattr(guest, "os", NS(getuid=lambda: 1002, geteuid=lambda: 1002,
                                       getgid=lambda: 1003, getegid=lambda: 1003, environ=env,
                                       path=NS(lexists=lambda path: path in mounted)))
    monkeypatch.setattr(guest, "pwd", NS(getpwuid=lambda _: NS(pw_name="stocker-testudo")))
    devices = ["header", "header", " lo: 0"]
    monkeypatch.setattr(Path, "read_text", lambda path: "\n".join(devices))
    assert guest._environment() == home
    env["STOCKER_PAPER_DSN"] = "forbidden"
    with pytest.raises(ValueError):
        guest._environment()
    del env["STOCKER_PAPER_DSN"]
    for target in ("/mnt/c/Windows", "/run/systemd/system", "/proc/sys/fs/binfmt_misc/WSLInterop"):
        mounted.add(target)
        with pytest.raises(ValueError):
            guest._environment()
        mounted.clear()
    devices.append("eth0: 0")
    with pytest.raises(ValueError):
        guest._environment()


def test_abort_if_restore_result_is_inconsistent_with_market(guest_home, monkeypatch):
    g = guest_home
    original = guest.archive.restore

    def changed(*args, **kwargs):
        return dict(original(*args, **kwargs), trading_enabled=True)

    monkeypatch.setattr(guest.archive, "restore", changed)
    with pytest.raises(ValueError):
        guest.run("initialize", {})
    assert not (g.home / guest.CHECKSUM).exists()
    with pytest.raises(ValueError):
        guest.run("initialize", {})
    assert len(g.calls) == 1


def test_invalid_operation_is_inert(guest_home):
    g = guest_home
    for step in ("recover", "release", "open", "submit"):
        with pytest.raises(ValueError):
            guest.run(step, {})
    assert not (g.home / guest.LOCK).exists() and not g.calls


def test_cli_reports_only_failure_phase(monkeypatch, capsys):
    def fail(step, progress):
        progress.update(stage="retained")
        raise OSError("sensitive detail")

    monkeypatch.setattr(guest, "run", fail)
    monkeypatch.setattr(guest.sys, "addaudithook", lambda *_: None)
    monkeypatch.setattr(guest.resource, "setrlimit", lambda *_: None)
    monkeypatch.setattr(guest.os, "umask", lambda *_: None)
    assert guest.main(["initialize"]) == 1
    streams = capsys.readouterr()
    assert json.loads(streams.out) == {"status": "blocked", "stage": "retained"} and not streams.err
