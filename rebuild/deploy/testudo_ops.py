"""Private daily copies of sealed Testudo exports, with local health reporting."""

from contextlib import contextmanager
from datetime import date, datetime, timezone
import errno
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import StrictBool

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import rc1_capacity, rc1_files as files, shadow_host
from deploy.rc1_files import Digest, require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import Contract, Session, closing_calendar, session_input

_REQUIRED = {"research.dump", "history.json.gz", "links.json", "checkpoint.json"}
INDEX = "capture-index.json"
_MARKET = {"collector.dump", "receipts.json.gz", "market.json.gz", INDEX}
_ALLOWED = _REQUIRED | _MARKET | {"account.json", "boundary.json.gz", "recovery.json"}
_GENERATION = re.compile(rf"testudo-({files.DAY})-([0-9a-f]{{64}})")
_INVALID = "TESTUDO_BACKUP_INVALID"
_ERRORS = (OSError, ValueError, RuntimeError, OverflowError)


def capacity(folder, needed, files=0):
    """The Dell VHDX shares space with Windows, independently of its guest capacity."""
    wsl = "microsoft" in os.uname().release.lower()
    return rc1_capacity.check(folder, needed, files, expected="c" if wsl else None)


class Manifest(Contract):
    format: Literal["testudo-backup/1"]
    identity: Digest
    due: Session
    close: Session
    captured: StrictBool
    files: dict[str, Digest]


@contextmanager
def _lock(vault, *, write):
    shadow_host.private(vault, files.DIRECTORY)
    fd = os.open(vault, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _read(folder, pin):
    shadow_host.private(folder, files.DIRECTORY)
    path = folder / "manifest.json"
    require(path.lstat().st_size <= 4096)
    manifest = files.fingerprint(path)
    data = path.read_bytes()
    require(sha256(data).hexdigest() == manifest.sha256 == pin)
    saved = Manifest.model_validate(json.loads(data, object_pairs_hook=unique_keys))
    require(_REQUIRED <= saved.files.keys() <= _ALLOWED)
    require(not saved.captured or _MARKET <= saved.files.keys())
    require(saved.close <= saved.due and closing_calendar(saved.close).is_session(saved.close))
    calendar = closing_calendar(saved.due)
    require(calendar.is_session(saved.due) and calendar.session_close(saved.due) <= datetime.now(timezone.utc))
    require({f.name for f in folder.iterdir()} == saved.files.keys() | {path.name})
    index = {path.name: manifest}
    for name, digest in saved.files.items():
        index[name] = files.fingerprint(folder / name)
        require(index[name].sha256 == digest)
    return saved, index


def _copy(source, target, pin, index):
    target.mkdir(mode=0o700)
    for name, original in index.items():
        files.copy_file(source / name, target / name, original)
    files.sync(target)
    require(_read(target, pin)[1] == index)


def _generation(vault, due, pin):
    name = f"testudo-{due}-{pin}"
    require(_GENERATION.fullmatch(name))
    return vault / name


def evidence(folder, manifest):
    if INDEX not in manifest.files:
        require(not _MARKET.intersection(manifest.files))
        return {}
    path = folder / INDEX
    require(files.fingerprint(path).sha256 == manifest.files[INDEX])
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == manifest.files[INDEX])
    result = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(result, dict))
    for name, digest in result.items():
        require(files.BATCH.fullmatch(name) or re.fullmatch(rf"daily/{files.DAY}\.json", name))
        require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest))
    return result


def _old(vault, current, newest, captured):
    generations = {}
    prior_days = set()
    for path in vault.iterdir():
        if path.name.startswith(".retired-"):
            require(not _GENERATION.fullmatch(path.name.removeprefix(".retired-")))
        match = _GENERATION.fullmatch(path.name)
        if not match or path == newest:
            continue
        prior, _ = _read(path, match[2])
        require(str(prior.due) == match[1] and prior.identity == current.identity)
        require(prior.due <= current.due and prior.close <= current.close)
        require(prior.files.keys() <= current.files.keys())
        require(evidence(path, prior).items() <= captured.items())
        if prior.due == current.due:
            require(not prior.captured or current.captured)
            require(prior.close < current.close or (not prior.captured and current.captured))
        else:
            require(prior.due not in prior_days)
            prior_days.add(prior.due)
        generations[path] = prior
    keep = sorted({m.due for m in generations.values()} | {current.due})[-7:]
    return [(p, m) for p, m in generations.items() if m.due not in keep or m.due == current.due]


def backup(source: Path, vault: Path, *, pin: str) -> str:
    """Publish only after a byte-exact private restore. Rotate only our own verified generations."""
    require(not source.is_relative_to(vault) and not vault.is_relative_to(source))
    with _lock(vault, write=True):
        current, index = _read(source, pin)
        newest = _generation(vault, current.due, pin)
        reuse = os.path.lexists(newest)
        size = sum(item.size for item in index.values())
        capacity(vault, 0 if reuse else 2 * size, 2 * len(index) + 3)
        expired = _old(vault, current, newest, evidence(source, current))
        if not reuse:
            with TemporaryDirectory(dir=vault) as scratch:
                stage = Path(scratch) / "stage"
                _copy(source, stage, pin, index)
                _copy(stage, Path(scratch) / "drill", pin, index)
                require(_read(source, pin)[1] == index and not os.path.lexists(newest))
                stage.rename(newest)
                files.sync(vault)
        require(_read(newest, pin)[1] == index)
        for path, retired in expired:
            require(_read(path, path.name[-64:])[0] == retired)
            require(path.resolve(strict=True) == path and path.parent == vault)
            retiring = vault / (".retired-" + path.name)
            require(not os.path.lexists(retiring))
            path.rename(retiring)
            files.sync(vault)
            for name in (*retired.files, "manifest.json"):
                (retiring / name).unlink()
            retiring.rmdir()
        files.sync(vault)
    return pin


def verify(vault: Path, *, due: date, pin: str, restore: Path | None = None) -> Manifest:
    with _lock(vault, write=False):
        source = _generation(vault, due, pin)
        saved, index = _read(source, pin)
        require(saved.due == due)
        if restore is not None:
            shadow_host.private(restore.parent, files.DIRECTORY)
            require(not restore.is_relative_to(vault) and not os.path.lexists(restore))
            capacity(restore.parent, sum(item.size for item in index.values()), len(index) + 2)
            with TemporaryDirectory(dir=restore.parent) as scratch:
                stage = Path(scratch) / "restore"
                _copy(source, stage, pin, index)
                require(not os.path.lexists(restore))
                stage.rename(restore)
                files.sync(restore.parent)
        return saved


def health(vault: Path, *, due: date, pin: str) -> tuple[str, ...]:
    try:
        saved = verify(vault, due=due, pin=pin)
        capacity(vault, 0)
    except _ERRORS as error:
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            return ("TESTUDO_STORAGE_LOW",)
        return (_INVALID,)
    return tuple(code for condition, code in (
        (not saved.captured, "TESTUDO_CAPTURE_MISSING"),
        (saved.close != due, "TESTUDO_CLOSE_STALE"),
    ) if condition)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    alerts = ()
    try:
        match args:
            case ["backup", source, vault, pin]:
                backup(Path(source), Path(vault), pin=pin)
            case ["check", vault, due, pin]:
                alerts = health(Path(vault), due=session_input(due), pin=pin)
            case ["restore", vault, due, pin, dest]:
                verify(Path(vault), due=session_input(due), pin=pin, restore=Path(dest))
            case _:
                raise ValueError
    except _ERRORS:
        alerts = (_INVALID,)
    print(json.dumps(dict(status="alert" if alerts else "ok", alerts=alerts)))
    return int(bool(alerts))


if __name__ == "__main__":
    raise SystemExit(main())
