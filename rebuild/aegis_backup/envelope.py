"""Bounded, unencrypted, code-free recovery files for Aegis Max on Linux."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory

_HEADER = b"AEGIS-BACKUP/1\n"
_COUNT = 100_000
_PAYLOAD = 16 << 30
_INDEX = 32 << 20
_LIMIT = len(_HEADER) + _PAYLOAD + _INDEX + 8


def _check(condition):
    if not condition:
        raise ValueError("Invalid Aegis backup envelope")


def _private(folder):
    info = folder.lstat()
    _check(folder.resolve(strict=True) == folder and not folder.is_relative_to("/mnt")
           and info.st_uid == os.getuid() and info.st_mode == stat.S_IFDIR | 0o700)


def _regular(path, limit, *, private=True):
    info = path.lstat()
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit
           and path.resolve(strict=True) == path)
    if private:
        _check(info.st_uid == os.getuid() and info.st_mode == stat.S_IFREG | 0o600)
    return info


def _installed_stage(source: str) -> Path | None:
    """Only the installed Windows package may substitute its private ACLs for Linux modes."""
    installation = re.fullmatch(
        r"/mnt/c/Users/([A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9_-])?)/AppData/Local/"
        r"AegisMaxBackup/app-[a-f0-9]{40}/rebuild/aegis_backup/envelope\.py", source)
    if not installation or re.match(r"(?:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\.|$)", installation[1], re.I):
        return None
    module = Path(source)
    try:
        _regular(module, _LIMIT, private=False)
    except (OSError, RuntimeError, ValueError):
        return None
    return module.parents[3] / "stage"


STAGE = _installed_stage(__file__)


def _read(path, info):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    if not os.path.samestat(info, os.fstat(fd)):
        stream.close()
        raise ValueError("Changed backup input")
    return stream


def _create(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _copy(reader, writer, size):
    digest = sha256()
    while size:
        block = reader.read(min(size, 1 << 20))
        _check(block and (writer is None or writer.write(block) == len(block)))
        size -= len(block)
        digest.update(block)
    return digest.hexdigest()


def _snapshot(path, info, output):
    with _read(path, info) as stream:
        digest = _copy(stream, output, info.st_size)
        end = os.fstat(stream.fileno())
        _check(not stream.read(1) and end.st_ctime_ns == info.st_ctime_ns and os.path.samestat(end, path.lstat()))
        return digest


def _path(name):
    _check(isinstance(name, str) and 0 < len(name) <= 512 and name.count("/") < 32
           and all(re.fullmatch(r"[A-Za-z0-9_.@+-]{1,255}", part) and part not in (".", "..")
                   for part in name.split("/")))
    return name


def _tree(folder):
    entries = {}

    def scan(base):
        _private(base)
        for path in base.iterdir():
            _check(len(entries) < _COUNT)
            name = _path(str(path.relative_to(folder)))
            info = path.lstat()
            directory = stat.S_ISDIR(info.st_mode)
            if not directory:
                _regular(path, _PAYLOAD)
            entries[name] = (directory, info.st_dev, info.st_ino, info.st_ctime_ns)
            if directory:
                scan(path)

    scan(folder)
    return entries


def _encode(rows):
    return json.dumps(rows, separators=(",", ":")).encode("ascii")


def _write_frame(folder, stream):
    tree = _tree(folder)
    rows, remaining = [], _PAYLOAD
    stream.write(_HEADER)
    for name in sorted(tree):
        if tree[name][0]:
            rows.append([name, None, None])
            continue
        path = folder / name
        info = _regular(path, remaining)
        remaining -= info.st_size
        rows.append([name, info.st_size, _snapshot(path, info, stream)])
    index = _encode(rows)
    _check(0 < len(index) <= _INDEX and tree == _tree(folder))
    stream.write(index)
    stream.write(len(index).to_bytes(8))


class _FrameHash:
    def __init__(self):
        self.digest = sha256()

    def write(self, data):
        self.digest.update(data)
        return len(data)


def frame_digest(folder: Path) -> str:
    """Compute the exact sealed digest without creating a second frame."""
    stream = _FrameHash()
    _write_frame(folder, stream)
    return stream.digest.hexdigest()


def _unpack(source, target):
    with _read(source, _regular(source, _LIMIT)) as stream:
        _check(stream.read(len(_HEADER)) == _HEADER)
        end = stream.seek(-8, os.SEEK_END)
        length = int.from_bytes(stream.read(8))
        _check(0 < length <= _INDEX and len(_HEADER) <= end - length <= len(_HEADER) + _PAYLOAD)
        stream.seek(end - length)
        index = stream.read(length)
        rows = json.loads(index)
        _check(isinstance(rows, list) and len(rows) <= _COUNT and _encode(rows) == index)
        stream.seek(len(_HEADER))
        previous = ""
        for row in rows:
            _check(isinstance(row, list) and len(row) == 3)
            name, size, digest = row
            _check(_path(name) > previous)
            previous = name
            path = target / name
            if size is None:
                _check(digest is None)
                path.mkdir(mode=0o700)
            else:
                _check(type(size) is int and 0 <= size <= end - length - stream.tell())
                with _create(path) as output:
                    _check(_copy(stream, output, size) == digest)
        _check(stream.tell() == end - length)


def _archive(path):
    _check(path.resolve() == path and path.suffix == ".aegis")
    if path.parent != STAGE:
        _private(path.parent)


def seal(folder: Path, output: Path) -> str:
    """Publish the completed frame under an exclusive name and return its SHA-256."""
    _archive(output)
    _check(not output.is_relative_to(folder))
    with TemporaryDirectory(dir="/var/tmp") as temp:
        frame = Path(temp) / "frame"
        with _create(frame) as stream:
            _write_frame(folder, stream)
        with TemporaryDirectory(dir=output.parent) as stage:
            pending = Path(stage) / "pending"
            with _create(pending) as stream:
                digest = _snapshot(frame, _regular(frame, _LIMIT), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(pending, output, follow_symlinks=False)
    return digest


def open_into(archive: Path, expected: str, target: Path) -> None:
    """Only unpack the private copy whose bytes match the independent receipt."""
    _archive(archive)
    _private(target.parent)
    _check(re.fullmatch("[a-f0-9]{64}", expected) and target.resolve() == target)
    with TemporaryDirectory(dir="/var/tmp") as temp:
        frame = Path(temp) / "frame"
        info = _regular(archive, _LIMIT, private=archive.parent != STAGE)
        with _create(frame) as stream:
            _check(_snapshot(archive, info, stream) == expected)
        target.mkdir(mode=0o700)
        try:
            _unpack(frame, target)
        except BaseException:
            shutil.rmtree(target)
            raise
