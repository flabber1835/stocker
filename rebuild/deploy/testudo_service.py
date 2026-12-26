"""Schedule-independent Testudo backup handoff under the host's exclusive writer lock."""

from datetime import date
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import StrictBool, TypeAdapter

from deploy import rc1_files as files, shadow_host, testudo_archive as archive, testudo_ops as ops
from deploy.rc1_files import Digest, require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import Contract, Session
from stocker_batch.postgres import canonical_json


class _Pin(Contract):
    identity: Digest
    due: Session
    close: Session
    captured: StrictBool
    pin: Digest
    inputs: Digest


_PINS = "testudo-pins.json"
_PENDING = "testudo-pending"


def _read(path, identity):
    require(path.lstat().st_size <= 32 * 1024**2)
    files.fingerprint(path)
    rows = TypeAdapter(list[_Pin]).validate_python(json.loads(path.read_bytes(), object_pairs_hook=unique_keys))
    require(rows and all(r.identity == identity and r.close <= r.due for r in rows)
            and len({r.pin for r in rows}) == len(rows))
    for prior, row in zip(rows, rows[1:]):
        require(prior.due <= row.due and prior.close <= row.close)
        if prior.due == row.due:
            require((not prior.captured or row.captured) and
                    (prior.close < row.close or (not prior.captured and row.captured)))
    return rows


def _load(work, identity):
    shadow_host.private(work / "vault", files.DIRECTORY)
    path = work / _PINS
    return _read(path, identity) if os.path.lexists(path) else []


def _known(work, *allowed):
    vault = work / "vault"
    entries = set(vault.iterdir())
    require(not any(p.name.startswith(".retired-") and
                    ops._GENERATION.fullmatch(p.name.removeprefix(".retired-")) for p in entries))
    found = {p for p in entries if ops._GENERATION.fullmatch(p.name)}
    for rows in allowed:
        expected = {ops._generation(vault, r.due, r.pin): r for r in rows}
        if found == expected.keys():
            for folder, row in expected.items():
                _manifest(folder, row)
            return
    raise ValueError("Unexpected Testudo backup inventory")


def _write(path, rows):
    with archive._file(path) as stream:
        stream.write(canonical_json([r.model_dump(mode="json") for r in rows]))


def _check(saved, row):
    require((saved.identity, saved.due, saved.close, saved.captured) ==
            (row.identity, row.due, row.close, row.captured))


def _manifest(folder, row):
    shadow_host.private(folder, files.DIRECTORY)
    path = folder / "manifest.json"
    require(path.lstat().st_size <= 4096 and files.fingerprint(path).sha256 == row.pin)
    saved = ops.Manifest.model_validate_json(path.read_bytes())
    _check(saved, row)
    return saved


def _inventory(captures):
    return {k: v.sha256 for k, v in archive._index(captures).items()}


def _finish(work, rows, due, identity):
    pending = work / _PENDING
    shadow_host.private(pending, files.DIRECTORY)
    require({f.name for f in pending.iterdir()} == {"source", _PINS})
    row, = _read(pending / _PINS, identity)
    require(row.due <= due and (not rows or rows[-1].due <= row.due))
    saved, _ = ops._read(pending / "source", row.pin)
    _check(saved, row)
    keep = rows if rows and rows[-1] == row else [*rows, row]
    _known(work, rows, keep)
    ops.backup(pending / "source", work / "vault", pin=row.pin)
    _known(work, keep)
    with TemporaryDirectory(dir=work) as scratch:
        fresh = Path(scratch) / _PINS
        _write(fresh, keep)
        fresh.replace(work / _PINS)
        files.sync(work)
        pending.rename(Path(scratch) / "done")
        files.sync(work)
    return keep


def backup(work: Path, *, due: date, close: date, identity: str, checkpoint: bytes,
           history: bytes, links: bytes, boundary: bytes, journal_dsn: str, collector_dsn: str,
           pg_dump: Path, captures: Path) -> str:
    """Finish any interrupted handoff first and keep the external pins synchronized."""
    with ops._lock(work, write=True):
        rows = _load(work, identity)
        pending = work / _PENDING
        if os.path.lexists(pending):
            rows = _finish(work, rows, due, identity)
        _known(work, rows)
        require(not rows or rows[-1].due <= due and rows[-1].close <= close)
        inventory = _inventory(captures)
        if rows:
            previous = ops._generation(work / "vault", rows[-1].due, rows[-1].pin)
            retained = ops.evidence(previous, _manifest(previous, rows[-1]))
            require(retained.items() <= inventory.items())
        captured = f"daily/{due}.json" in inventory
        hashes = [sha256(b).hexdigest() for b in (checkpoint, history, links, boundary)]
        inputs = sha256(canonical_json([hashes, inventory])).hexdigest()
        if rows and rows[-1].due == due:
            last = rows[-1]
            require(not last.captured or captured)
            if (close, captured) == (last.close, last.captured):
                require(last.inputs == inputs)
                saved = ops.verify(work / "vault", due=due, pin=last.pin)
                _check(saved, last)
                return last.pin
        with TemporaryDirectory(dir=work) as scratch:
            stage = Path(scratch) / "request"
            stage.mkdir(mode=0o700)
            pin = archive.export(stage / "source", due=due, close=close, identity=identity, checkpoint=checkpoint,
                                 history=history, links=links, boundary=boundary, journal_dsn=journal_dsn,
                                 collector_dsn=collector_dsn, pg_dump=pg_dump, captures=captures, work=work,
                                 previous=(previous, rows[-1].pin) if rows else None)
            require(_inventory(captures) == inventory)
            row = _Pin(identity=identity, due=str(due), close=str(close), pin=pin, inputs=inputs, captured=captured)
            sealed = _manifest(stage / "source", row)
            require(ops.evidence(stage / "source", sealed) == inventory)
            _write(stage / _PINS, [row])
            files.sync(stage)
            stage.rename(pending)
            files.sync(work)
        return _finish(work, rows, due, identity)[-1].pin


def health(work: Path, *, due: date, identity: str, seed: date) -> tuple[str, ...]:
    """Report only local status codes. The host supplies the independent calendar and seed."""
    alerts = []
    try:
        with ops._lock(work, write=False):
            rows = _load(work, identity)
            if os.path.lexists(work / _PENDING):
                alerts.append("TESTUDO_BACKUP_PENDING")
                if rows:
                    _manifest(ops._generation(work / "vault", rows[-1].due, rows[-1].pin), rows[-1])
            else:
                _known(work, rows)
            if not rows or rows[-1].due < due:
                alerts.append("TESTUDO_BACKUP_MISSING")
            if not rows:
                ops.capacity(work / "vault", 0)
            if rows:
                latest = rows[-1]
                require(seed <= latest.close <= latest.due <= due)
                for alert in ops.health(work / "vault", due=latest.due, pin=latest.pin):
                    if alert != "TESTUDO_CAPTURE_MISSING" or latest.due != due or due != seed:
                        alerts.append(alert)
    except OSError as error:
        alerts.append("TESTUDO_STORAGE_LOW" if error.errno == errno.ENOSPC else "TESTUDO_BACKUP_INVALID")
    except ops._ERRORS:
        alerts.append("TESTUDO_BACKUP_INVALID")
    return tuple(alerts)
