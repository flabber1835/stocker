"""Bounded, authenticated, code-free recovery files for Aegis Max on Linux."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory

_HEADER = b"AEGIS-BACKUP/1\n"
_COUNT = 100_000
_PAYLOAD = 16 << 30
_INDEX = 32 << 20
_PLAIN = len(_HEADER) + _PAYLOAD + _INDEX + 8
_CIPHER = _PLAIN + (16 << 20)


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
        _check(block and writer.write(block) == len(block))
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


def _pack(folder, destination):
    tree = _tree(folder)
    rows, remaining = [], _PAYLOAD
    with _create(destination) as stream:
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


def _unpack(source, target):
    with _read(source, _regular(source, _PLAIN)) as stream:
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


def _crypt(home, source, result, key, *, decrypt):
    _private(key.parent)
    with _read(key, _regular(key, 65)) as stream:
        phrase = stream.read(66)
    _check(re.fullmatch(rb"[a-fA-F0-9]{64}\n", phrase))
    operation = (["--decrypt"] if decrypt else [
        "--cipher-algo", "AES256", "--force-aead", "--aead-algo", "OCB", "--compress-algo", "none",
        "--s2k-digest-algo", "SHA256", "--s2k-mode", "3", "--s2k-count", "65011712", "--symmetric"])
    command = ["/usr/bin/gpg", "--no-options", "--homedir", str(home), "--no-keyring", "--no-autostart",
               "--no-random-seed-file", "--no-symkey-cache", "--batch", "--no-tty", "--pinentry-mode", "loopback",
               "--passphrase-fd", "0", "--status-fd", "1", "--max-output", str(_PLAIN if decrypt else _CIPHER),
               "--output", str(result), *operation, str(source)]
    run = subprocess.run(command, cwd=home, env={"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C"},
                         input=phrase, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800, umask=0o077)
    status = run.stdout.splitlines()
    required = (["BEGIN_DECRYPTION", "DECRYPTION_INFO 0 9 2", "DECRYPTION_OKAY", "END_DECRYPTION"]
                if decrypt else ["BEGIN_ENCRYPTION 0 9 2", "END_ENCRYPTION"])
    _check(run.returncode == 0 and all(status.count(b"[GNUPG:] " + s.encode()) == 1
                                       for s in ["NEED_PASSPHRASE_SYM 9 3 8", *required]))


def seal(folder: Path, output: Path, key: Path) -> str:
    """Publish only ciphertext to a fresh name. Return its SHA-256."""
    _check(output.resolve() == output and not output.is_relative_to(folder)
           and not key.resolve(strict=True).is_relative_to(folder))
    with TemporaryDirectory(dir="/var/tmp") as temp:
        home = Path(temp)
        plain, cipher = home / "plain", home / "cipher"
        _pack(folder, plain)
        _crypt(home, plain, cipher, key, decrypt=False)
        with TemporaryDirectory(dir=output.parent) as stage:
            pending = Path(stage) / "cipher"
            with _create(pending) as stream:
                digest = _snapshot(cipher, _regular(cipher, _CIPHER), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(pending, output, follow_symlinks=False)
    return digest


def open_into(archive: Path, expected: str, key: Path, target: Path) -> None:
    """Create a new private recovery tree only after GnuPG confirms authentication."""
    _private(target.parent)
    _check(re.fullmatch("[a-f0-9]{64}", expected) and target.resolve() == target)
    with TemporaryDirectory(dir="/var/tmp") as temp:
        home = Path(temp)
        plain, cipher = home / "plain", home / "cipher"
        with _create(cipher) as stream:
            _check(_snapshot(archive, _regular(archive, _CIPHER, private=False), stream) == expected)
        _crypt(home, cipher, plain, key, decrypt=True)
        target.mkdir(mode=0o700)
        try:
            _unpack(plain, target)
        except BaseException:
            shutil.rmtree(target)
            raise
