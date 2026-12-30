"""Split a verified invested snapshot and reproduce Max from its independent inputs."""

from datetime import date
from hashlib import file_digest
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from aegis_backup import archive_account, archive_days, archive_replay, archive_store as store
from aegis_backup import capture, database, envelope, recovery
from deploy import aegis_daily as daily, rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json


FORMAT = "aegis-shared/1"
HOLD = b"OFFLINE RECOVERY ONLY\n"


def _separate(*paths):
    for i, path in enumerate(paths):
        store.outside(path)
        require(not path.is_relative_to(daily.BASE))
        for other in paths[:i]:
            require(not path.is_relative_to(other) and not other.is_relative_to(path))


def _reserve(size, *destinations):
    # Same working margin as the installed backup. A blank Linux host has no
    # Windows mount, while the WSL disk and Windows stage may share a volume.
    paths = {Path("/var/tmp"), *destinations}
    if Path("/mnt/c").is_dir():
        paths.add(Path("/mnt/c"))
    require(all(shutil.disk_usage(p).free >= (10 << 30) + 6 * size for p in paths))


def _epoch(shared, folder):
    with TemporaryDirectory(dir="/var/tmp") as temp:
        boundary = Path(temp)
        for name, (_, digest) in capture.BOUNDARY.items():
            capture._copy(folder / name, boundary / name, digest)
        return store.put(shared, boundary)


def _publish(root, folder, shared, verified):
    # Always take strategy proofs from the reconstructed tree. The original
    # capture also contains reviews, account data and mixed Testudo vaults.
    strategy = archive_replay.proofs(root / "replay")
    due = date.fromisoformat(verified["close"])
    epoch = _epoch(shared, folder)
    with database.restored(folder / "database", capture.BIN, scratch=root) as (shadow, _):
        market = archive_days.export_days(shared, folder, shadow, due)
    manifest = dict(format=FORMAT, close=str(due), epoch=epoch, lineage=verified["lineage"],
                    market=market, strategy=strategy)
    with TemporaryDirectory(dir="/var/tmp") as stage:
        log.write(Path(stage) / "shared.json", canonical_json(manifest))
        return store.put(shared, Path(stage))


def _rebuild(root, shared, digest, lineage, binaries, size, destination):
    store.role(shared, "shared")
    folder = root / "manifest"
    store.open_into(shared, digest, folder)
    require([p.name for p in folder.iterdir()] == ["shared.json"])
    path = folder / "shared.json"
    envelope._regular(path, 32 << 20)
    manifest = capture.read_json(path)
    require(manifest.keys() == {"format", "close", "epoch", "lineage", "market", "strategy"}
            and manifest["format"] == FORMAT and manifest["lineage"] == store.pin(lineage)
            and manifest["market"].keys() == {"days", "tables"}
            and canonical_json(manifest) == log.read(path))
    due = date.fromisoformat(manifest["close"])
    require(str(due) == manifest["close"])
    size += store.size(shared, manifest["epoch"])
    size += sum(store.size(shared, row["sha256"]) for row in manifest["market"]["days"])
    _reserve(size, destination)
    epoch = root / "epoch"
    store.open_into(shared, manifest["epoch"], epoch)
    return archive_replay.replay(root, shared, epoch, manifest["market"], due, manifest["strategy"],
                                 lineage, binaries)


def _retain(root, destination, result):
    """Reserve an unused recovery tree. Completion is the final durable write."""
    envelope._private(destination.parent)
    destination.mkdir(mode=0o700)
    envelope._private(destination)
    log.write(destination / "HOLD", HOLD)
    rc1_files.sync(destination.parent)
    # Cross-device recovery is allowed. Copy only qualified files after both
    # temporary database servers have stopped, leaving the source untouched.
    for name in ("epoch", "manifest", "replay", "account"):
        if name == "account" and "account_sha256" not in result:
            continue
        source, target = root / name, destination / name
        target.mkdir(mode=0o700)
        for relative, (directory, *_) in sorted(envelope._tree(source).items()):
            path = target / relative
            if directory:
                path.mkdir(mode=0o700)
            else:
                info = envelope._regular(source / relative, envelope._PAYLOAD)
                with envelope._create(path) as output:
                    digest = envelope._snapshot(source / relative, info, output)
                    output.flush()
                    os.fsync(output.fileno())
                # The cold journal contains a legitimate empty writer lock.
                with envelope._read(path, envelope._regular(path, info.st_size)) as saved:
                    require(file_digest(saved, "sha256").hexdigest() == digest)
            rc1_files.sync(path.parent)
        rc1_files.sync(target)
    require(log.read(destination / "HOLD") == HOLD)
    log.write(destination / "verified.json", canonical_json(result))


def restore(shared: Path, digest: str, lineage: str, *, private: Path | None = None,
            account: str | None = None, retain: Path | None = None, binaries: Path | None = None) -> dict:
    """The shared path requires no provisioned account or original host."""
    require((private is None) == (account is None))
    _separate(*(p for p in (shared, private, retain) if p is not None))
    if retain is not None:
        envelope._private(retain.parent)
        require(not os.path.lexists(retain))
    destination = retain.parent if retain is not None else Path("/var/tmp")
    size = store.size(shared, digest)
    if private is not None:
        store.role(private, "private")
        size += store.size(private, account)
    _reserve(size, destination)
    with recovery._scratch() as root:
        tools = binaries or capture.BIN
        store.outside(tools)
        require(tools.is_dir() and not os.path.lexists(tools / store.ROLE))
        tip = _rebuild(root, shared, digest, lineage, tools, size, destination)
        result = dict(status="verified", close=str(tip.reading.session), lineage=tip.lineage,
                      shared_sha256=digest, trading_enabled=False, books=len(tip.state["books"]),
                      voters=tip.reading.voters, target=tip.reading.target)
        if private is not None:
            invested = archive_account.verify_account(root, private, account, digest, tip, tools)
            require(invested["trading_enabled"] is False and invested["lineage"] == lineage
                    and invested["close"] == result["close"])
            result.update(invested, account_sha256=account)
        require(log.read(root / "HOLD") == HOLD and not any(root.glob("pg-*")))
        if retain is not None:
            result["status"] = "retained"
            _retain(root, retain, result)
        return result


def split(archive: Path, digest: str, lineage: str, shared: Path, private: Path) -> dict:
    """Return a receipt only after full and split invested drills agree."""
    _separate(archive, shared, private)
    store.pin(lineage)
    _reserve(archive.lstat().st_size, shared, private)
    with store.writer(shared, private):
        with recovery._scratch() as root:
            folder = root / "source"
            envelope.open_into(archive, digest, folder)
            original = recovery._verify(root, folder, False)
            require(original["status"] == "verified" and original["lineage"] == lineage
                    and original["trading_enabled"] is False and original["newer_evidence"] is False)
            manifest = _publish(root, folder, shared, original)
            account = archive_account.export_account(private, folder, digest, manifest)
        # No original tree or database is available to this second recovery.
        result = restore(shared, manifest, lineage, private=private, account=account)
        require(canonical_json({k: result[k] for k in original}) == canonical_json(original))
        receipt = dict(result, source_sha256=digest)
        store.receipt(private, digest, canonical_json(receipt))
        return receipt
