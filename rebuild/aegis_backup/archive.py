"""Split a verified invested snapshot and reproduce Max from its independent inputs."""

from datetime import date
from hashlib import file_digest
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from aegis_backup import archive_account, archive_days, archive_replay, archive_store as store
from aegis_backup import archive_commit as commit, capture, database, envelope, recovery
from deploy import aegis_daily as daily, rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json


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


def _publish(root, folder, shared, verified, shadow):
    # Always take strategy proofs from the reconstructed tree. The original
    # capture also contains reviews, account data and mixed Testudo vaults.
    strategy = archive_replay.proofs(root / "replay")
    due = date.fromisoformat(verified["close"])
    epoch = _epoch(shared, folder)
    market = archive_days.export_days(shared, folder, shadow, due)
    manifest = dict(format=commit.FORMAT, close=str(due), epoch=epoch, lineage=verified["lineage"],
                    market=market, strategy=strategy)
    with TemporaryDirectory(dir="/var/tmp") as stage:
        log.write(Path(stage) / "shared.json", canonical_json(manifest))
        return store.put(shared, Path(stage))


def _rebuild(root, shared, digest, lineage, binaries, size, destination):
    manifest = commit.manifest(root, shared, digest, lineage)
    due = date.fromisoformat(manifest["close"])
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


def _tools(binaries):
    tools = binaries or capture.BIN
    store.outside(tools)
    require(tools.is_dir() and not store.has_role(tools))
    return tools


def _held(root):
    require(log.read(root / "HOLD") == HOLD and not any(root.glob("pg-*")))


def _market_result(root, tip, digest):
    _held(root)
    return dict(status="verified", close=str(tip.reading.session), lineage=tip.lineage,
                shared_sha256=digest, recovery_hold=True, trading_enabled=False, books=len(tip.state["books"]),
                voters=tip.reading.voters, target=tip.reading.target)


def _invested(root, result, private, account, source, tip, tools, original=None):
    verified = archive_account.verify_account(root, private, account, result["shared_sha256"], tip,
                                              tools, source_sha256=source)
    _held(root)
    require(verified["trading_enabled"] is False and verified["lineage"] == result["lineage"]
            and verified["close"] == result["close"] and verified["status"] == "verified"
            and verified["newer_evidence"] is False)
    if original is not None:
        require(canonical_json(verified) == canonical_json(original))
    held, stale = verified.pop("held"), verified.pop("stale")
    require(type(held) is bool and type(stale) is bool)
    return dict(result, **verified, account_sha256=account, source_sha256=source,
                held_at_capture=held, stale_at_capture=stale, attention=held or stale)


def restore(shared: Path, digest: str, lineage: str, *, private: Path | None = None,
            account: str | None = None, source: str | None = None, retain: Path | None = None,
            binaries: Path | None = None) -> dict:
    """Select only committed generations by independently supplied pins."""
    require((private is None) == (account is None) == (source is None))
    _separate(*(p for p in (shared, private, retain) if p is not None))
    if retain is not None:
        envelope._private(retain.parent)
        require(not os.path.lexists(retain))
    tools = _tools(binaries)
    destination = retain.parent if retain is not None else Path("/var/tmp")
    size = store.size(shared, digest)
    commit.select(shared, digest, lineage)
    if private is not None:
        store.role(private, "private")
        size += store.size(private, account)
        commit.select(private, digest, lineage, source, account)
    _reserve(size, destination)
    with recovery._scratch() as root:
        tip = _rebuild(root, shared, digest, lineage, tools, size, destination)
        result = _market_result(root, tip, digest)
        commit.match(shared, digest, result)
        if private is not None:
            result = _invested(root, result, private, account, source, tip, tools)
            commit.match(private, source, result)
        if retain is not None:
            result["status"] = "retained"
            _retain(root, retain, result)
        return result


def _verified_shared(root, folder, shared, meta, reader, lineage, tools, detached):
    with reader("shadow") as shadow:
        tip, newer, _ = recovery.verified_market(root, folder, meta, shadow)
        require(not newer and tip.lineage == lineage and log.read(root / "HOLD") == HOLD)
        digest = _publish(root, folder, shared, meta, shadow)
    replay = _rebuild(detached, shared, digest, lineage, tools, store.size(shared, digest), shared)
    result = _market_result(detached, replay, digest)
    require(result["close"] == meta["close"] and result["lineage"] == lineage)
    store._record(commit.path(shared, digest), canonical_json(result))
    return tip, replay, result


def split(archive: Path, digest: str, lineage: str, shared: Path, private: Path | None = None,
          *, binaries: Path | None = None, progress=None) -> dict:
    """Commit the market replay before opening any account evidence."""
    _separate(archive, shared, *(() if private is None else (private,)))
    store.pin(lineage)
    tools = _tools(binaries)
    _reserve(archive.lstat().st_size, shared)
    with store.writer(shared), recovery._scratch() as root, recovery._scratch() as detached:
        folder = root / "source"
        envelope.open_into(archive, digest, folder)
        meta = recovery.market_metadata(folder)
        require(meta["lineage"] == lineage)
        if progress is not None:
            progress.update(phase="market-replay")
        with database.detached(folder / "database", tools, root) as reader:
            tip, replay, market = _verified_shared(root, folder, shared, meta, reader, lineage, tools, detached)
            if progress is not None:
                progress.update(phase="account-verification" if private else "shutdown",
                                shared_sha256=market["shared_sha256"], market_verified=True)
            if private is not None:
                _reserve(archive.lstat().st_size, private)
                store.role(private, "private", initialize=True)
                recovery._metadata(folder, meta)
                binding = recovery.journal.mandate(folder, meta["mandate"])
                with reader("paper") as paper:
                    original = recovery.verified_account(folder, meta, tip, False, paper, binding)
        _held(root)
        if private is None:
            return market
        account = archive_account.export_account(private, folder, digest, market["shared_sha256"])
        if progress is not None:
            progress.update(phase="account-replay")
        result = _invested(detached, market, private, account, digest, replay, tools, original)
        if progress is not None:
            progress.update(phase="account-receipt")
        store.receipt(private, digest, canonical_json(result))
        return result


def transfer(shared, digest, lineage, output, *, binaries=None):
    """Build one self-contained transfer. Verify the copy before publishing its receipt."""
    _separate(shared, output)
    envelope._private(output.parent)
    require(not os.path.lexists(output))
    tools = _tools(binaries)
    frames, days = commit.references(shared, digest, lineage)
    _reserve(sum(store.size(shared, frame) for frame in frames), output.parent)
    with TemporaryDirectory(dir=output.parent) as stage, recovery._scratch() as root:
        pending = Path(stage) / "shared"
        pending.mkdir(mode=0o700)
        with store.writer(pending):
            commit.copy_frames(shared, pending, frames, days)
            tip = _rebuild(root, pending, digest, lineage, tools, store.size(pending, digest), pending)
            result = _market_result(root, tip, digest)
            commit.match(shared, digest, result)
            store._record(commit.path(pending, digest), canonical_json(result))
        store._publish(pending, output, exclusive=True)
        return result
