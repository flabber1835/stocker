"""Portable, immutable Testudo observations and their dated Max supplements."""

from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zlib

from aegis_backup import archive_store, database, envelope
from deploy import aegis_daily as daily
from stocker_batch import aegis_journal as log, rc1_actions, testudo_evidence as evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json

_LIMIT = 256 << 20


def _coverage(days, due):
    calendar = closing_calendar(due)
    require(due >= daily.FIRST and calendar.is_session(due)
            and days == sorted(set(days)) and all(calendar.is_session(d) for d in days))
    expected = [d.date() for d in calendar.sessions_in_range(daily.FIRST, due)][1:]
    require([d for d in days if d > daily.FIRST] == expected)
    return {f"{day}.json" for day in expected}


def _check(day, receipt, digest, packed, context):
    # One native gzip member, without optional filenames, comments or appended bytes.
    require(packed.startswith(b"\x1f\x8b\x08\x00") and len(packed) <= _LIMIT)
    stream = zlib.decompressobj(wbits=31)
    try:
        payload = stream.decompress(packed, _LIMIT + 1)
    except zlib.error:
        raise ValueError("Invalid Testudo observation compression") from None
    require(stream.eof and not stream.unused_data and len(payload) <= _LIMIT)
    record = evidence._decode(day, receipt, digest, payload)
    # The source also accepts reviewed recoveries. Their private evidence
    # must never enter a shared frame, even for a day before the epoch.
    require(record.receipt.version == "rc1-daily-1"
            and record.predecessor is None and record.approval_sha256 is None)
    # The native decoder checks all input hashes but ignores unknown wrapper
    # fields. Only export a lossless round trip through the reviewed row schema.
    body = dict(receipt=record.receipt_bytes.decode(),
                catalog=evidence._CATALOG.dump_python(record.catalog, mode="json", warnings="error"),
                prices=evidence._PRICES.dump_python(record.prices, mode="json", warnings="error"),
                actions=record.actions.groups, predecessor=record.predecessor, approval=record.approval_sha256)
    require(payload == json.dumps(body, default=rc1_actions._encode, sort_keys=True,
                                  separators=(",", ":"), allow_nan=False).encode())
    if day > daily.FIRST:
        daily.aegis_context.decode(context, day, record)


def export_days(store: Path, folder: Path, db, due: date) -> dict:
    """Read a previously verified, detached shadow. Publish no dump or vault files."""
    archive_store.role(store, "shared")
    contexts = folder / "context"
    envelope._private(contexts)
    receipts = evidence.sessions(db)
    require(_coverage(list(receipts), due) == {p.name for p in contexts.iterdir()})
    days = []
    for day, receipt in receipts.items():
        digest, packed = db.execute("""
            SELECT digest, observation FROM testudo_evidence.days WHERE session = %s
        """, (day,)).fetchone()
        context = log.read(contexts / f"{day}.json") if day > daily.FIRST else None
        _check(day, receipt, digest, packed, context)
        with TemporaryDirectory(dir="/var/tmp") as tmp:
            source = Path(tmp)
            row = dict(session=str(day), receipt_sha256=receipt, digest=digest)
            log.write(source / "day.json", canonical_json(row))
            log.write(source / "observation.gz", packed)
            if context is not None:
                log.write(source / "context.json", context)
            pin = archive_store.put(store, source, day=day)
        days.append(dict(session=str(day), sha256=pin))
    return dict(days=days, tables=database._proof(db, "shadow")["tables"])


def _read(source, day):
    expected = {"day.json", "observation.gz"}
    if day > daily.FIRST:
        expected.add("context.json")
    require({p.name for p in source.iterdir()} == expected)
    envelope._regular(source / "day.json", 1024)
    envelope._regular(source / "observation.gz", _LIMIT)
    raw = log.read(source / "day.json")
    row = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(row, dict) and row.keys() == {"session", "receipt_sha256", "digest"}
            and row["session"] == str(day) and canonical_json(row) == raw)
    packed = log.read(source / "observation.gz")
    context = None
    if day > daily.FIRST:
        envelope._regular(source / "context.json", 64 * daily.aegis_context._LIMIT)
        context = log.read(source / "context.json")
    _check(day, row["receipt_sha256"], row["digest"], packed, context)
    return (day, row["receipt_sha256"], row["digest"], packed), context


def import_days(store: Path, market: dict, contexts: Path, db, due: date) -> None:
    """Caller owns the transaction in an initialized, empty, disposable shadow."""
    archive_store.role(store, "shared")
    envelope._private(contexts)
    require(not any(contexts.iterdir()) and not evidence.sessions(db))
    days = market["days"]
    require(isinstance(days, list))
    dates = []
    for ref in days:
        require(isinstance(ref, dict) and ref.keys() == {"session", "sha256"}
                and isinstance(ref["session"], str) and isinstance(ref["sha256"], str))
        day = date.fromisoformat(ref["session"])
        require(str(day) == ref["session"])
        dates.append(day)
    _coverage(dates, due)
    for day, ref in zip(dates, days, strict=True):
        pin = ref["sha256"]
        archive_store.check_day(store, day, pin)
        with TemporaryDirectory(dir="/var/tmp") as tmp:
            source = Path(tmp) / "day"
            archive_store.open_into(store, pin, source)
            row, context = _read(source, day)
        db.execute("""
            INSERT INTO testudo_evidence.days (session, receipt_sha256, digest, observation)
            VALUES (%s, %s, %s, %s)
        """, row)
        if context is not None:
            log.write(contexts / f"{day}.json", context)
    require(canonical_json(database._proof(db, "shadow")["tables"]) == canonical_json(market["tables"]))
