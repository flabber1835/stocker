"""Preserve or verify the pinned offline v7 research sources without running the adapter."""

import argparse
from importlib import util
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import sys
from zipfile import ZipFile


def _load(path):
    """Use only reviewed standard-library helpers from this checkout under python -IB."""
    spec = util.spec_from_file_location(path.stem, path)
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOLS = Path(__file__).resolve().parent
epoch = _load(TOOLS / "aegis_cold_epoch.py")
archive_lock = _load(TOOLS.parent / "aegis_backup/archive_lock.py")
require = epoch.require
TAGS = ("v5", "research")
SNAPSHOT = "research/" + epoch.ARCHIVE
RECEIPT = "verified.json"
# Keep the portable tool independent of the Linux deployment imports.
ACTIVE = Path("/home/stocker-testudo/testudo")
MARKERS = ("aegis-archive.role", "aegis-archive.role.shared.pending",
           "aegis-archive.role.private.pending", "HOLD", RECEIPT)


def _check(path, *, directory=False, private=False, absent=False):
    """Refuse links and Windows junctions anywhere along the path, including absent overrides."""
    require(path.is_absolute() and ".." not in path.parts, "use a direct path")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if absent:
                return
            raise
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "linked paths are not allowed")
    require(not absent, "unapproved override")
    require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode), "unexpected file type")
    if private:
        require(directory or info.st_nlink == 1, "linked archive file")
        if os.name != "nt":
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "use a private archive location")
    return info


def _source(roots, key):
    parts = key.split("/")
    require(len(parts) > 1 and parts[0] in TAGS and all(
        p and p.isascii() and p[-1] not in " ." and not PureWindowsPath(p).is_reserved()
        and not any(c in p for c in '\\:*?"<>|') for p in parts), "invalid source name")
    return roots[parts[0]].joinpath(*parts[1:])


def _destination(root, roots):
    _check(root.parent, directory=True, private=True)
    require(not os.path.lexists(root) and not any(root.is_relative_to(p) for p in roots.values()),
            "provide a new output directory outside the source roots")
    # A Windows UNC share can expose the active Linux tree under its own drive.
    require(not root.is_relative_to(Path(root.anchor) / ACTIVE), "active installation")
    for folder in root.parents:
        for name in MARKERS:
            try:
                (folder / name).lstat()
            except FileNotFoundError:
                continue
            raise ValueError("output inside an archive or recovery tree")


def _inspect(roots, *, private=False):
    for path in roots.values():
        _check(path, directory=True, private=private)
    snapshot = _source(roots, SNAPSHOT)
    info = _check(snapshot, private=private)
    require(epoch.digest(snapshot) == epoch.FROZEN, "wrong frozen portfolio archive")
    with ZipFile(snapshot) as package:
        sources = json.loads(package.read("sources.json"))
    files = sources["files"]
    sizes = {SNAPSHOT: info.st_size, **{key: item["bytes"] for key, item in files.items()}}
    require(len({key.casefold() for key in sizes}) == len(files) + 1, "duplicate source")
    for key in sources["must_remain_absent"]:
        _check(_source(roots, key), absent=True)
    for key, item in files.items():
        path = _source(roots, key)
        require(_check(path, private=private).st_size == item["bytes"] and epoch.digest(path) == item["sha256"],
                f"source mismatch {key}")
    receipt = dict(format="aegis-epoch-preservation/1", snapshot=epoch.FROZEN, revision=epoch.REVISION,
                   sources=len(files), source_bytes=sum(item["bytes"] for item in files.values()),
                   snapshot_bytes=info.st_size)
    return sizes, receipt


def _directories(keys):
    return {parent for key in keys for parent in Path(key).parents if parent != Path(".")}


def _sync(folder):
    if os.name != "nt":
        fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _create(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o600), "wb")


def _copy(source, target, size):
    before = _check(source)
    require(before.st_size == size, "source changed")
    _check(target.parent, directory=True, private=True)
    with source.open("rb") as stream, _create(target) as out:
        require(os.path.samestat(os.fstat(stream.fileno()), before), "source changed")
        while size:
            chunk = stream.read(min(size, 1 << 20))
            require(chunk and out.write(chunk) == len(chunk), "incomplete copy")
            size -= len(chunk)
        require(not stream.read(1), "source changed")
        out.flush()
        os.fsync(out.fileno())


def _readback(root, *, complete):
    _check(root, directory=True, private=True)
    keys, receipt = _inspect({tag: root / tag for tag in TAGS}, private=True)
    expected = {Path(k) for k in keys}
    if complete:
        expected.add(Path(RECEIPT))
    directories = _directories(keys)
    for folder in (Path("."), *directories):
        _check(root / folder, directory=True, private=True)
        require({p.name for p in (root / folder).iterdir()}
                == {p.name for p in expected | directories if p.parent == folder}, "unexpected archive inventory")
    if complete:
        marker = root / RECEIPT
        data = epoch.encode(receipt)
        require(_check(marker, private=True).st_size == len(data) and marker.read_bytes() == data,
                "invalid completion receipt")
    return receipt


def verify(archive: Path) -> dict:
    return _readback(archive.absolute(), complete=True)


def preserve(v5: Path, research: Path, output: Path) -> dict:
    roots = dict(v5=v5.absolute(), research=research.absolute())
    root = output.absolute()
    _destination(root, roots)
    sizes, receipt = _inspect(roots)
    data = epoch.encode(receipt)
    needed = sum(sizes.values()) + len(data) + (10 << 30)
    volumes = {root.parent}
    if os.name != "nt" and Path("/mnt/c").is_dir():
        volumes.add(Path("/mnt/c"))
    require(all(shutil.disk_usage(path).free >= needed for path in volumes), "insufficient preservation space")
    _destination(root, roots)  # The multi-GB source checks can take several minutes.
    root.mkdir(mode=0o700)
    _sync(root.parent)
    directories = sorted(_directories(sizes), key=lambda p: len(p.parts))
    for folder in directories:
        _check((root / folder).parent, directory=True, private=True)
        (root / folder).mkdir(mode=0o700)
    for key, size in sizes.items():
        _copy(_source(roots, key), root / key, size)
    for folder in reversed(directories):
        _sync(root / folder)
    require(_readback(root, complete=False) == receipt, "copy verification failed")
    _sync(root)
    marker = root / RECEIPT
    with _create(marker) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    _sync(root)
    require(marker.read_bytes() == data, "receipt verification failed")
    return receipt


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's normal diagnostics may echo private paths.
        raise ValueError("invalid arguments")


def _arguments(argv):
    parser = _Parser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    copy = commands.add_parser("preserve")
    for key in (*TAGS, "output"):
        copy.add_argument("--" + key, required=True, type=Path)
    commands.add_parser("verify").add_argument("--archive", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv):
    phase = "environment"
    try:
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode, "run with python -IB without -O")
        phase = "arguments"
        args = _arguments(argv)
        phase = "lock"
        with archive_lock.exclusive():
            phase = args.action
            result = verify(args.archive) if args.action == "verify" else preserve(args.v5, args.research, args.output)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(status="failed", trading_enabled=False, phase=phase), separators=(",", ":")))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
