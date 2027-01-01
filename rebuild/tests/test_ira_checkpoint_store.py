"""Restart the synthetic publisher with a real local filesystem and disposable PostgreSQL."""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import uuid4

import psycopg
import pytest

from aegis_backup import archive_store
from aegis_ira import checkpoint, checkpoint_store as store, execution as ex, vault
from test_ira_checkpoint import BINDING, MARKET, confirmed, drill, publish
from test_ira_roundtrip import STOCKS, account, invested


def pair(root):
    objects, pins = root / "objects", root / "pins"
    for folder in (objects, pins):
        folder.mkdir(mode=0o700, parents=True)
    return objects, pins


@pytest.fixture
def roots(tmp_path):
    paths = pair(tmp_path)
    store.initialize(*paths)
    return paths


def test_only_new_disjoint_private_directories_may_be_initialized(tmp_path):
    objects, pins = pair(tmp_path)
    pins.chmod(0o755)
    with pytest.raises(ValueError):
        store.initialize(objects, pins)
    pins.chmod(0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(objects)
    for paths in ((objects, objects), (objects, alias), (alias, pins)):
        with pytest.raises(ValueError):
            store.initialize(*paths)
    assert not list(objects.iterdir()) and not list(pins.iterdir())
    archive_store.role(objects, "shared", initialize=True)
    nested = pair(objects)
    for paths in ((objects, pins), (nested[0], pins), (pins, nested[1])):
        with pytest.raises(ValueError):
            store.initialize(*paths)
    assert not list(pins.iterdir())


def test_restart_cannot_cross_stores_or_infer_an_empty_pin(roots, tmp_path):
    objects, pins = roots
    other = pair(tmp_path / "different")
    store.initialize(*other)
    with pytest.raises(ValueError):
        store.initialize(*roots)
    for paths in ((pins, objects), (objects, other[1]), (other[0], pins)):
        with pytest.raises(ValueError):
            store.connect(*paths)
    handle = store.connect(*roots)["pins"]
    assert handle.latest() is None
    latest = pins / "latest"
    latest.rename(pins / "lost")
    with pytest.raises(FileNotFoundError):
        store.connect(*roots)["pins"].latest()
    latest.write_bytes(b"")
    latest.chmod(0o600)
    for bad in (b"", b"null", b"x" * 4097):
        latest.write_bytes(bad)
        with pytest.raises(ValueError):
            handle.latest()
    (other[1] / "roth-drill.role").replace(pins / "roth-drill.role")
    (pins / "lost").replace(latest)
    with pytest.raises(ValueError):
        handle.latest()
    for root, role in zip(roots, (b"objects/", b"pins/"), strict=True):
        (root / "roth-drill.role").write_bytes(role + b"z" * 32)
    with pytest.raises(ValueError):
        store.connect(*roots)


def test_object_bytes_are_private_bounded_and_never_repaired(roots, monkeypatch):
    objects = store.connect(*roots)["objects"]
    content = b"unchanged"
    digest = sha256(content).hexdigest()
    for wrong in ("../latest", "A" * 64, "0" * 64):
        with pytest.raises(ValueError):
            objects.put_if_absent(wrong, content)
    with pytest.raises(ValueError):
        objects.get("../latest")
    objects.put_if_absent(digest, content)
    path = roots[0] / digest
    info = path.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600 and objects.get(digest) == content
    objects.put_if_absent(digest, content)
    assert os.path.samestat(info, path.stat())
    with monkeypatch.context() as patch:
        patch.setattr(vault, "LIMIT", len(content) - 1)
        with pytest.raises(ValueError):
            objects.get(digest)
        with pytest.raises(ValueError):
            objects.put_if_absent(digest, content)
    path.write_bytes(b"substitut")
    with pytest.raises(ValueError):
        objects.get(digest)
    with pytest.raises(ValueError):
        objects.put_if_absent(digest, content)
    assert path.read_bytes() == b"substitut"
    path.write_bytes(content)
    path.chmod(0o644)
    with pytest.raises(ValueError):
        objects.get(digest)
    path.chmod(0o600)
    copy = roots[0] / "copy"
    copy.hardlink_to(path)
    with pytest.raises(ValueError):
        objects.get(digest)
    path.unlink()
    path.symlink_to(copy)
    with pytest.raises(ValueError):
        objects.get(digest)


def test_successor_must_win_under_lock_and_preserve_identity(roots, drill):
    source, empty, _ = drill
    initial, _ = vault.seal(source, BINDING, MARKET)
    pins = store.connect(*roots)["pins"]
    with pytest.raises(ValueError):
        pins.compare_and_swap(None, _change(initial, sequence=2))
    first = publish(source, empty(), store.connect(*roots))
    confirmed(source)
    next_anchor, _ = vault.seal(source, BINDING, MARKET, previous=(first, (roots[0] / first.digest).read_bytes()))
    for update in (dict(sequence=3), dict(prior="f" * 64), dict(account=uuid4()), dict(mandate="1" * 64)):
        with pytest.raises(ValueError):
            pins.compare_and_swap(first, _change(next_anchor, **update))
    fd = os.open(roots[1], os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            pins.compare_and_swap(first, next_anchor)
        with pytest.raises(BlockingIOError):
            pins.latest()
    finally:
        os.close(fd)
    assert pins.latest() == first
    assert publish(source, empty(), store.connect(*roots), first) == next_anchor
    assert not pins.compare_and_swap(first, next_anchor)
    assert pins.latest() == next_anchor
    latest = roots[1] / "latest"
    original = latest.read_bytes()
    assert publish(source, empty(), store.connect(*roots), next_anchor) == next_anchor
    latest.write_bytes(original + b" ")
    with pytest.raises(ValueError):
        pins.latest()


def _change(anchor, **update):
    return anchor.model_copy(update=dict(tip=anchor.tip.model_copy(update=update)))


def _publisher():
    # Only disposable test DSNs cross stdin. Exit abruptly while the writer and directory locks are held.
    source, target, roots, prior, crash = json.load(sys.stdin)
    stores = store.connect(*map(Path, roots))
    replace = os.replace

    def interrupt(pending, path):
        assert path == Path(roots[1]) / "latest"
        if crash == "before":
            os._exit(71)
        replace(pending, path)
        if crash == "after":
            os._exit(72)

    os.replace = interrupt
    with psycopg.connect(source, autocommit=True) as db, psycopg.connect(target, autocommit=True) as restored:
        publish(db, restored, stores, vault.Anchor.model_validate_json(prior))


@pytest.mark.parametrize("crash,status", [("before", 71), ("after", 72), ("complete", 0)])
def test_process_exit_at_commit_preserves_exact_recoverable_generation(roots, drill, disposable_databases, crash, status):
    source, empty, _ = drill
    first = publish(source, empty(), store.connect(*roots))
    original = (roots[0] / first.digest).read_bytes()
    confirmed(source)
    ex.halt(source, BINDING, "manual")
    second, data = vault.seal(source, BINDING, MARKET, previous=(first, original))
    # Derive both candidate anchors independently, before running the second publication.
    target = disposable_databases()
    with psycopg.connect(target, autocommit=True) as cold:
        ex.initialize(cold, BINDING)
    dsn = psycopg.conninfo.make_conninfo(os.environ["STOCKER_TEST_DATABASE_URL"], dbname=source.info.dbname)
    result = subprocess.run(
        [sys.executable, "-IB", "-c", "import sys; sys.path[:0] = ['.', 'tests']; "
         "from test_ira_checkpoint_store import _publisher; _publisher()"],
        cwd=Path(__file__).resolve().parents[1], timeout=45,
        input=json.dumps([dsn, target, list(map(str, roots)), first.model_dump_json(), crash]).encode(),
        env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
    assert result.returncode == status
    with psycopg.connect(target, autocommit=True) as cold:
        assert ex.capture(cold, BINDING) == ex.capture(source, BINDING)
        with pytest.raises(ValueError):
            ex.halt(cold, BINDING)
    stores = store.connect(*roots)
    assert stores["objects"].get(first.digest) == original
    assert stores["objects"].get(second.digest) == data
    expected, wrong = (first, second) if crash == "before" else (second, first)
    assert stores["pins"].latest() == expected
    with pytest.raises(ValueError):
        checkpoint.recover(empty(), BINDING, MARKET, expected=wrong, **stores)
    restored = empty()
    assert checkpoint.recover(restored, BINDING, MARKET, expected=expected, **stores) == {
        "restored": True, "held": True, "trading": False}
    assert sha256(ex.capture(restored, BINDING)).hexdigest() == expected.tip.journal
    assert ex.halted(restored, BINDING) == (None if crash == "before" else "manual")
    with pytest.raises(ValueError):
        ex.halt(restored, BINDING)


@pytest.mark.parametrize("failure", ["candidate", "directory"])
def test_pin_sync_failure_holds_without_rewinding(roots, drill, monkeypatch, failure):
    source, empty, _ = drill
    expected, data = vault.seal(source, BINDING, MARKET)
    sync = os.fsync
    stores = store.connect(*roots)
    stores["objects"].put_if_absent(expected.digest, data)

    def fault(fd):
        if ((failure == "candidate" and stat.S_ISREG(os.fstat(fd).st_mode))
                or (failure == "directory" and os.path.samestat(os.fstat(fd), roots[1].stat()))):
            raise OSError("pin sync")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fault)
        with pytest.raises(OSError, match="pin sync"):
            publish(source, empty(), stores)
    assert ex.halted(source, BINDING) == "checkpoint"
    assert store.connect(*roots)["pins"].latest() == (None if failure == "candidate" else expected)


def test_compound_rotation_reopens_all_three_generations_and_restores_the_last(roots, invested):
    run = invested
    for index, destination in ((1, {"BIL"}), (2, STOCKS)):
        run.stores = store.connect(*roots)
        run.opening(index)
        assert run.source.expected.tip.sequence == index
        run.stage("sell", len(run.positions))
        run.stage("buy", len(destination))
        run.confirmed(destination, 21)
    run._checkpoint()
    last = run.source.expected
    assert last.tip.sequence == 3
    with psycopg.connect(run.disposable_databases(), autocommit=True) as blank:
        ex.initialize(blank, run.binding)
        assert checkpoint.recover(blank, run.binding, run.market, expected=last, **store.connect(*roots)) == {
            "restored": True, "held": True, "trading": False}
        assert ex.capture(blank, run.binding) == ex.capture(run.db, run.binding)
        with pytest.raises(ValueError):
            ex.halt(blank, run.binding)
    assert len(run.orders) == run.calls.count("POST") == 62
