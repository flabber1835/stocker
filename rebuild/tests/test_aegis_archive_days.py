"""Exercise the real native observation codec and isolated PostgreSQL row proof."""

from datetime import date, timedelta
from decimal import Decimal
import gzip
import json
from uuid import UUID

import psycopg
import pytest

from aegis_backup import archive_days as days, archive_store
from deploy import aegis_context as context
from stocker_batch import aegis_journal as log, testudo_evidence as evidence, testudo_repair
from test_aegis_context import _bar
from test_figi_cache import journal
from test_rc1_daily import DAY, START, daily, prices, provided, response
from test_testudo_evidence import archive


@pytest.fixture
def native(archive, provided, tmp_path):
    db, collector, _ = archive
    terms = dict(id=str(UUID(int=72)), process_date=str(DAY), ex_date=str(DAY),
                 symbol="A", rate=Decimal("0.1250001"))
    provided._get_json.side_effect = [response(terms), response()]
    daily.capture_day(collector, tmp_path, DAY, START, clock=lambda: START)
    receipt = log.digest(daily.receipt_path(tmp_path, DAY).read_bytes())
    evidence.append(db, collector, tmp_path, DAY, receipt_sha256=receipt)
    return db


def _supplement(tmp_path, record, monkeypatch):
    prior = DAY - timedelta(days=1)
    lag = DAY - timedelta(days=2)
    earlier = days.closing_calendar(DAY).session_offset(DAY, -128).date()
    bars = {s: [_bar(d, price) for d in (prior, DAY)] for s, price in (("SPY", 500), ("BIL", 10))}
    replies = iter([log.encode(dict(bars=bars, next_page_token=None))] * 2 + [
        b"Date,2 Yr\n12/23/2025,3.85\n",
        f"Date,2 Yr\n{earlier:%m/%d/%Y},4.10\n{lag:%m/%d/%Y},4.85\n".encode()])
    monkeypatch.setattr(context, "_clock", lambda: START + timedelta(hours=1))
    monkeypatch.setattr(context, "_headers", lambda _: {})
    monkeypatch.setattr(context, "_get", lambda *_: next(replies))
    return context.acquire(tmp_path, DAY, record)


@pytest.mark.parametrize("post_cutoff", [False, True])
def test_native_day_roundtrip_and_proof(native, disposable_databases, tmp_path, monkeypatch, post_cutoff):
    store = tmp_path / "shared"
    source = tmp_path / "context"
    for folder in (store, source):
        folder.mkdir(mode=0o700)
    archive_store.role(store, "shared", initialize=True)
    log.write(tmp_path / "mandate.json", b"private")
    due = days.daily.FIRST
    obs = evidence.read(native, DAY)
    if post_cutoff:
        monkeypatch.setattr(days.daily, "FIRST", DAY - timedelta(days=1))
        due = DAY
        with pytest.raises(ValueError):
            days.export_days(store, tmp_path, native, due)
        raw = _supplement(tmp_path, obs, monkeypatch)
        log.write(source / f"{DAY}.json", raw)
    market = days.export_days(store, tmp_path, native, due)
    with monkeypatch.context() as patch:
        patch.setattr(days.envelope, "seal", lambda *args: pytest.fail("resealed a verified day"))
        assert days.export_days(store, tmp_path, native, due) == market
    ref, = market["days"]
    assert ref["session"] == str(DAY) and ref.keys() == {"session", "sha256"}
    frame = tmp_path / "frame"
    archive_store.open_into(store, ref["sha256"], frame)
    names = {"day.json", "observation.gz"} | ({"context.json"} if post_cutoff else set())
    assert {p.name for p in frame.iterdir()} == names
    assert log.read(frame / "observation.gz") == native.execute(
        "SELECT observation FROM testudo_evidence.days").fetchone()[0]
    log.write(frame / "private.json", b"not a market field")
    with pytest.raises(ValueError):
        days._read(frame, DAY)

    with psycopg.connect(disposable_databases(), autocommit=True) as db:
        evidence.initialize(db)
        failed = tmp_path / "failed"
        failed.mkdir(mode=0o700)
        proof = market["tables"]["testudo_evidence.days"]
        changed = {"testudo_evidence.days": dict(proof, sha256="1" * 64)}
        with pytest.raises(ValueError), db.transaction():
            days.import_days(store, dict(market, tables=changed), failed, db, due)
        assert not evidence.sessions(db)
        dest = tmp_path / "new"
        dest.mkdir(mode=0o700)
        with db.transaction():
            days.import_days(store, market, dest, db, due)
        assert evidence.read(db, DAY) == obs
        assert {p.name: log.read(p) for p in dest.iterdir()} == {p.name: log.read(p) for p in source.iterdir()}


def test_conflicting_date_never_publishes_an_unreferenced_frame(native, tmp_path):
    store = tmp_path / "shared"
    store.mkdir(mode=0o700)
    (tmp_path / "context").mkdir(mode=0o700)
    with archive_store.writer(store):
        archive_store.pin_day(store, DAY, "1" * 64)
        with pytest.raises(ValueError):
            days.export_days(store, tmp_path, native, days.daily.FIRST)
        archive_store.check_day(store, DAY, "1" * 64)
        assert not list(store.glob("*.aegis"))


@pytest.mark.parametrize("relative", ["before", "at", "after"])
def test_recovered_observation_cannot_cross_shared_boundary(
        archive, provided, disposable_databases, tmp_path, monkeypatch, relative):
    db, source, _ = archive
    now = START + timedelta(days=1)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    daily.recover_day(source, tmp_path, DAY, now, clock=lambda: now)
    receipt = log.digest(daily.receipt_path(tmp_path, DAY).read_bytes())
    report = testudo_repair.prepare_review(source, tmp_path, close=DAY - timedelta(days=1),
                                           predecessor="a" * 64, retained={}, now=now)
    digest = evidence.append(db, source, tmp_path, DAY, receipt_sha256=receipt,
                             predecessor="a" * 64, approval_sha256=log.digest(report))
    record = evidence.read(db, DAY, expected=digest)
    assert record.receipt.version == "rc1-daily-recovered-1" and record.approval_sha256 == log.digest(report)
    if relative != "before":
        monkeypatch.setattr(days.daily, "FIRST", DAY if relative == "at" else DAY - timedelta(days=1))
    due = max(DAY, days.daily.FIRST)
    store, contexts, frame = tmp_path / "shared", tmp_path / "context", tmp_path / "frame"
    for folder in (store, contexts, frame):
        folder.mkdir(mode=0o700)
    if relative == "after":
        # A recovered record cannot obtain a native supplement. Its receipt
        # must fail before even trying to interpret the supplied bytes.
        monkeypatch.setattr(context, "decode", lambda *a: pytest.fail("accepted recovered observation"))
        raw = b"untrusted context"
        log.write(contexts / f"{DAY}.json", raw)
        log.write(frame / "context.json", raw)
    with archive_store.writer(store):
        with pytest.raises(ValueError):
            days.export_days(store, tmp_path, db, due)
        assert {p.name for p in store.iterdir()} == {archive_store.ROLE}
        # Bypass export to present an older frame with a valid table proof
        # and a valid owner review to the independent import boundary.
        row = dict(session=str(DAY), receipt_sha256=receipt, digest=digest)
        log.write(frame / "day.json", days.canonical_json(row))
        packed, = db.execute("SELECT observation FROM testudo_evidence.days").fetchone()
        log.write(frame / "observation.gz", packed)
        pin = archive_store.put(store, frame, day=DAY)
    market = dict(days=[dict(session=str(DAY), sha256=pin)], tables=days.database._proof(db, "shadow")["tables"])
    imported = tmp_path / "imported"
    imported.mkdir(mode=0o700)
    with psycopg.connect(disposable_databases(), autocommit=True) as target:
        evidence.initialize(target)
        with pytest.raises(ValueError), target.transaction():
            days.import_days(store, market, imported, target, due)
        assert not evidence.sessions(target) and not any(imported.iterdir())


def test_ignored_private_fields_and_concatenated_gzip_blocked(native):
    receipt, digest, packed = native.execute(
        "SELECT receipt_sha256, digest, observation FROM testudo_evidence.days").fetchone()
    for scope in (None, "catalog", "prices"):
        body = json.loads(gzip.decompress(packed))
        target = body if scope is None else body[scope]
        target["private"] = "unknown field"
        payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        pin = log.digest(b"testudo-evidence/1\0" + payload)
        # The native checksums are consistent. A shared archive additionally
        # requires exact field coverage before the row can be published.
        evidence._decode(DAY, receipt, pin, payload)
        with pytest.raises(ValueError):
            days._check(DAY, receipt, pin, gzip.compress(payload, mtime=0), None)
    with pytest.raises(ValueError):
        days._check(DAY, receipt, digest, packed + gzip.compress(b""), None)
    with pytest.raises(ValueError, match="compression"):
        days._check(DAY, receipt, digest, packed[:10] + b"\xff" * 30, None)


def test_calendar_requires_ordered_full_post_boundary_prefix():
    first = date(2026, 12, 24)
    opening, close = date(2026, 12, 28), date(2026, 12, 29)
    expected = {f"{opening}.json", f"{close}.json"}
    assert days._coverage([first, opening, close], close) == days._coverage([opening, close], close) == expected
    for dates in ([first, close], [opening], [close, opening], [opening, opening, close],
                  [first - timedelta(days=4), opening, close], [opening, close, close + timedelta(days=1)]):
        with pytest.raises(ValueError):
            days._coverage(dates, close)
