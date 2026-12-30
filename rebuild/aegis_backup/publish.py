"""Offline Linux half of the Windows portable backup job. Run with python -IB."""

from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import resource
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive, archive_commit as commit, archive_lock, archive_store as store, envelope, portable
from deploy import aegis_daily as daily
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json
from tools import aegis_preserve_epoch as history


SHARED = "Shared"
PAPER = "Accounts/PAPER"


def _stage(name, *, empty=True):
    stage = Path(name)
    require(stage.parent == envelope.STAGE and re.fullmatch(r"r5-[0-9a-f]{32}", stage.name)
            and stage.resolve(strict=True) == stage and stage.is_dir())
    if empty:
        require(not any(stage.iterdir()))
    return stage


def _fetch(name):
    source = Path(name)
    require(source.parent == envelope.STAGE and re.fullmatch(r"fetch-[0-9a-f]{32}\.aegis", source.name))
    envelope._regular(source, envelope._LIMIT, private=False)
    return source


def _home():
    root = Path.home() / ".aegis-max-archive"
    envelope._private(root)
    store.outside(root)
    require(not store.has_role(root))
    return root


def _copy(source, target, files, *, area=None, sizes=None):
    """Cross the Windows ACL boundary with exclusive, verified, bounded copies."""
    exporting = area is not None
    require(source.resolve(strict=True) == source and target.resolve(strict=True) == target)
    infos = {name: envelope._regular(source / name, envelope._LIMIT if name.endswith(".aegis") else 1 << 20,
                                     private=exporting) for name in files}
    if sizes is not None:
        require({name: info.st_size for name, info in infos.items()} == sizes)
    archive._reserve(sum(info.st_size for info in infos.values()), target)
    entries = []
    for name, expected in files.items():
        saved = target / name
        require(saved.resolve() == saved)
        with envelope._create(saved) as out:
            digest = envelope._snapshot(source / name, infos[name], out)
            require(digest == expected or (not exporting and expected is None))
            out.flush()
            os.fsync(out.fileno())
        size = infos[name].st_size
        info = envelope._regular(saved, size, private=not exporting)
        require(info.st_size == size and envelope._snapshot(saved, info, None) == digest)
        entries.append(dict(area=area, name=name, sha256=digest, bytes=size))
    return entries


def _role(kind):
    return sha256(f"aegis-archive/1 {kind}\n".encode()).hexdigest()


def _files(kind, key, frames, days, receipt=None):
    # On import the receipt is verified against the actual detached replay.
    files = {store.ROLE: _role(kind)}
    for digest in sorted(frames):
        files[f"{store.pin(digest)}.aegis"] = digest
    for day, digest in sorted(days.items()):
        files[f"{day}.sha256"] = sha256((store.pin(digest) + "\n").encode()).hexdigest()
    files[f"{store.pin(key)}.verified.json"] = sha256(canonical_json(receipt)).hexdigest() if receipt else None
    return files


def _prepare(stage, source, sha, lineage, *, market_only, native=False):
    root = _home()
    shared, private = root / "shared", root / "paper"
    progress = {}
    try:
        result = archive.split(source, sha, lineage, shared, None if market_only else private, progress=progress)
    except Exception:
        # Release 4 reports this only after detached replay and durable market commit.
        if market_only or not progress.get("market_verified"):
            raise
        result = commit.select(shared, progress["shared_sha256"], lineage)
        market_only = True
    digest = result["shared_sha256"]
    market = commit.select(shared, digest, lineage)
    require(all(result[k] == v for k, v in market.items()))
    frames, days = commit.references(shared, digest, lineage)
    # Recheck the destination after the potentially long detached replay.
    if native:
        envelope._private(stage)
        require(not any(stage.iterdir()))
    else:
        _stage(stage)
    (stage / SHARED).mkdir(mode=0o700)
    files = _copy(shared, stage / SHARED, _files("shared", digest, frames, days, market), area=SHARED)
    report = dict(status="market", attention=True, trading_enabled=False, files=files, close=market["close"],
                  shared_sha256=digest, source_sha256=sha, lineage=lineage, account_sha256=None)
    if market_only:
        return report
    account = result["account_sha256"]
    store.role(private, "private")
    require(commit.select(private, digest, lineage, sha, account) == result)
    (stage / "Accounts").mkdir(mode=0o700)
    (stage / PAPER).mkdir(mode=0o700)
    files.extend(_copy(private, stage / PAPER, _files("private", sha, [account], {}, result), area=PAPER))
    report.update(status="attention" if result["attention"] else "verified", attention=result["attention"],
                  account_sha256=account, held_at_capture=result["held_at_capture"],
                  stale_at_capture=result["stale_at_capture"])
    return report


def _verify(stage, sha, lineage, digest, account):
    """Read only the fetched generation. No original store is needed for commissioning."""
    require({p.name for p in stage.iterdir()} == {SHARED, "Accounts"}
            and (stage / "Accounts").resolve(strict=True) == stage / "Accounts"
            and {p.name for p in (stage / "Accounts").iterdir()} == {"PAPER"})
    with TemporaryDirectory(dir="/var/tmp") as tmp:
        root = Path(tmp)
        shared, private = root / "shared", root / "paper"
        shared.mkdir(mode=0o700)
        private.mkdir(mode=0o700)
        # Authenticate the selected manifest before deriving any other filenames.
        first = {store.ROLE: _role("shared"), f"{store.pin(digest)}.aegis": digest}
        _copy(stage / SHARED, shared, first)
        manifest = commit.manifest(root, shared, digest, lineage)
        days = {date.fromisoformat(r["session"]): store.pin(r["sha256"]) for r in manifest["market"]["days"]}
        frames = {digest, store.pin(manifest["epoch"]), *days.values()}
        market = _files("shared", digest, frames, days)
        paper = _files("private", sha, [account], {})
        require({p.name for p in (stage / SHARED).iterdir()} == market.keys()
                and (stage / PAPER).resolve(strict=True) == stage / PAPER
                and {p.name for p in (stage / PAPER).iterdir()} == paper.keys())
        _copy(stage / SHARED, shared, {k: v for k, v in market.items() if k not in first})
        _copy(stage / PAPER, private, paper)
        require(commit.references(shared, digest, lineage) == (frames, days))
        result = archive.restore(shared, digest, lineage, private=private, account=account, source=sha)
        require(result["status"] == "verified" and result["trading_enabled"] is False
                and result["recovery_hold"] is True)
        return dict(status="verified", trading_enabled=False, recovery_hold=True, close=result["close"],
                    source_sha256=sha, lineage=lineage, shared_sha256=digest, account_sha256=account,
                    attention=result["attention"])


def _historical(stage):
    source = _home() / "historical-v7"
    tree = envelope._tree(source)
    receipt = history.verify(source)
    archive._reserve(receipt["source_bytes"] + receipt["snapshot_bytes"] + envelope._INDEX, stage)
    with TemporaryDirectory(dir="/var/tmp") as tmp:
        folder = Path(tmp)
        frame = folder / "history.aegis"
        digest = envelope.seal(source, frame)
        require(tree == envelope._tree(source))
        name = f"{store.pin(digest)}.aegis"
        frame.rename(folder / name)
        _stage(stage)
        (stage / "Historical").mkdir(mode=0o700)
        files = _copy(folder, stage / "Historical", {name: digest}, area="Historical")
    return dict(status="verified", trading_enabled=False, files=files)


def _verify_history(source, digest):
    archive._reserve(source.lstat().st_size, envelope.STAGE)
    with TemporaryDirectory(dir="/var/tmp") as tmp:
        restored = Path(tmp) / "originals"
        envelope.open_into(source, digest, restored)
        receipt = history.verify(restored)
    return dict(status="verified", trading_enabled=False, sha256=digest, sources=receipt["sources"])


def execute(args):
    if len(args) == 5 and args[0] in ("prepare", "prepare-market"):
        return _prepare(_stage(args[1]), _fetch(args[2]), store.pin(args[3]), store.pin(args[4]),
                        market_only=args[0] == "prepare-market")
    if len(args) == 6 and args[0] == "verify":
        return _verify(_stage(args[1], empty=False), *map(store.pin, args[2:]))
    if len(args) == 2 and args[0] == "historical":
        return _historical(_stage(args[1]))
    require(len(args) == 3 and args[0] == "verify-history")
    return _verify_history(_fetch(args[1]), store.pin(args[2]))


def main(args):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
                and Path(sys.executable) == daily.RUNTIME and os.getuid() == os.geteuid() == 1002
                and Path.home() == daily.BASE.parent
                and not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
        sys.addaudithook(portable._offline)
        with archive_lock.exclusive():
            result = execute(args)
    except (Exception, KeyboardInterrupt):
        print('{"status":"failed","trading_enabled":false}')
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 2 if result["status"] in ("market", "attention") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
