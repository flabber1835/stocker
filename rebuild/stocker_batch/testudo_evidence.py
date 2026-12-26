"""Immutable, independently replayable Testudo market observations."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from psycopg.pq import TransactionStatus
from pydantic import TypeAdapter

from . import figi, figi_cache, rc1_actions, rc1_collect, rc1_daily, rc1_prices, testudo_repair
from .alpaca_data import action_window
from .json_fields import unique_keys
from .planning import PlanningRefused, closing_calendar
from .postgres import canonical_json
from .v3_allocation import BILL

_PRICES = TypeAdapter(rc1_prices.Prices)
_CATALOG = TypeAdapter(figi_cache.Catalog)


@dataclass(frozen=True, repr=False)
class Record:
    receipt: rc1_daily.Receipt
    receipt_bytes: bytes
    receipt_sha256: str
    input_digest: bytes
    catalog: figi_cache.Catalog
    prices: rc1_prices.Prices
    actions: rc1_actions.Capture
    predecessor: str | None
    approval_sha256: str | None
    digest: str

    @property
    def eligible(self):
        return {k: v for k, v in self.catalog.entries.items() if v.decision.status == "eligible"}


def _require(ok):
    if not ok:
        raise PlanningRefused("TESTUDO_EVIDENCE_CONFLICT", "Check the immutable Testudo observation")


def _isolated(db):
    _require(db.execute("""
        SELECT to_regnamespace('stocker_rebuild') IS NULL AND to_regnamespace('stocker_sim') IS NULL
    """).fetchone()[0])


def initialize(db):
    with db.transaction():
        _isolated(db)
        db.execute("SELECT pg_advisory_xact_lock(7833275104920)")
        if db.execute("SELECT to_regnamespace('testudo_evidence') IS NOT NULL").fetchone()[0]:
            _require(db.execute("""
                SELECT EXISTS (SELECT FROM pg_trigger
                 WHERE tgrelid = to_regclass('testudo_evidence.days') AND tgname='immutable'
                   AND tgenabled IN ('O','A') AND tgfoid=to_regprocedure('testudo_evidence.immutable()'))
            """).fetchone()[0])
            return
        db.execute("CREATE SCHEMA testudo_evidence")
        db.execute("""
            CREATE TABLE testudo_evidence.days (
                session date PRIMARY KEY, receipt_sha256 text NOT NULL UNIQUE,
                digest text NOT NULL, observation bytea NOT NULL
            )
        """)
        db.execute("""
            CREATE FUNCTION testudo_evidence.immutable() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'Immutable Testudo observation'; END $$
        """)
        db.execute("""
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON testudo_evidence.days
            FOR EACH STATEMENT EXECUTE FUNCTION testudo_evidence.immutable()
        """)


def _review(receipt, pin, predecessor, approval):
    if receipt.version == "rc1-daily-1":
        _require(predecessor is None and approval is None)
        return
    report = canonical_json(dict(schema="testudo-recovery-review/1", predecessor=predecessor,
                                 session=str(receipt.session), catalog=receipt.catalog_sha256, receipt=pin))
    if not (isinstance(predecessor, str) and re.fullmatch("[0-9a-f]{64}", predecessor)
            and sha256(report).hexdigest() == approval):
        raise PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "Review the recovered market observation")


def _symbols(catalog, receipt):
    day = receipt.session
    _require(catalog.session == day and not catalog.missing)
    rows = []
    for key, entry in sorted(catalog.entries.items()):
        _require(key == entry.asset.asset_id and entry.observed <= day and entry.since and entry.since <= day)
        rows.append(dict(asset=entry.asset.model_dump(mode="json"), observed=str(entry.observed),
                         since=str(entry.since), decision=entry.decision.model_dump(mode="json")))
    fingerprint = sha256(canonical_json(dict(session=str(day), policy=figi.POLICY, rows=rows))).hexdigest()
    _require(fingerprint == receipt.catalog_sha256
             and len({e.asset.ticker for e in catalog.entries.values()}) == len(rows))
    symbols = {e.asset.ticker for e in catalog.entries.values() if e.decision.status == "eligible"}
    _require(symbols)
    return symbols


def _quotes(prices, day, symbols):
    _require(prices.sessions == (day,) and prices.equities.keys() == symbols | {BILL}
             and set(prices.spy) == {day, closing_calendar(day).previous_session(day).date()})
    for ticker, quote in prices.equities.items():
        _require(len(quote.bars) == 1)
        bar, = quote.bars
        _require((bar.session == day) if bar else ticker != BILL)
        rc1_prices.check_opening(quote.raw_open, quote.signal_open, bar)


def _decode(day, pin, digest, payload):
    _require(sha256(b"testudo-evidence/1\0" + payload).hexdigest() == digest)
    body = json.loads(payload, object_pairs_hook=lambda fields: rc1_actions._decode(unique_keys(fields)))
    raw = body["receipt"].encode()
    _require(sha256(raw).hexdigest() == pin)
    receipt = rc1_daily._header(None, None, day, raw, None, datetime.now(timezone.utc))
    _review(receipt, pin, body["predecessor"], body["approval"])
    catalog = _CATALOG.validate_python(body["catalog"])
    prices = _PRICES.validate_python(body["prices"])
    _quotes(prices, day, _symbols(catalog, receipt))
    actions = rc1_actions.Capture(*action_window(day, day), body["actions"])
    rc1_actions._validate(actions.groups, actions.start, actions.end, set(), frozen=True)
    inputs = rc1_collect.input_digest(prices, actions)
    _require(inputs.hex() == receipt.input_sha256)
    if receipt.version == "rc1-daily-recovered-1":
        rc1_daily._basis(prices)
    return Record(receipt, raw, pin, inputs, catalog, prices, actions, body["predecessor"], body["approval"], digest)


def sessions(db) -> dict[date, str]:
    return dict(db.execute("SELECT session, receipt_sha256 FROM testudo_evidence.days ORDER BY session"))


def read(db, day: date, *, expected: str | None = None) -> Record:
    row = db.execute("""
        SELECT receipt_sha256, digest, observation FROM testudo_evidence.days WHERE session = %s
    """, (day,)).fetchone()
    _require(row and (expected is None or expected == row[1]))
    return _decode(day, row[0], row[1], gzip.decompress(row[2]))


def append(db, collector, captures: Path, day: date, *, receipt_sha256: str,
           predecessor: str | None = None, approval_sha256: str | None = None) -> str:
    """Commit the exact observation independently of any strategy transaction."""
    _require(db is not collector and db.autocommit and db.info.transaction_status == TransactionStatus.IDLE
             and collector.read_only is True and collector.autocommit
             and collector.info.transaction_status == TransactionStatus.IDLE)
    testudo_repair._guard(collector)
    with collector.transaction():
        collector.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        raw = rc1_daily._receipt_bytes(captures, day)
        _require(sha256(raw).hexdigest() == receipt_sha256)
        receipt = rc1_daily._header(collector, captures, day, raw, None, datetime.now(timezone.utc))
        _review(receipt, receipt_sha256, predecessor, approval_sha256)
        catalog, _ = rc1_collect.inventory(collector, day)
        prices, actions = rc1_daily._read(captures, day, receipt.captured_at, _symbols(catalog, receipt),
                                          bytes.fromhex(receipt.input_sha256))
        if receipt.version == "rc1-daily-recovered-1":
            rc1_daily._basis(prices)
    body = dict(receipt=raw.decode(), catalog=_CATALOG.dump_python(catalog, mode="json", warnings="error"),
                prices=_PRICES.dump_python(prices, mode="json", warnings="error"), actions=actions.groups,
                predecessor=predecessor, approval=approval_sha256)
    payload = json.dumps(body, default=rc1_actions._encode, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode()
    digest = sha256(b"testudo-evidence/1\0" + payload).hexdigest()
    with db.transaction():
        _isolated(db)
        db.execute("""
            INSERT INTO testudo_evidence.days (session, receipt_sha256, digest, observation)
            VALUES (%s, %s, %s, %s) ON CONFLICT (session) DO NOTHING
        """, (day, receipt_sha256, digest, gzip.compress(payload, compresslevel=1, mtime=0)))
        saved = read(db, day, expected=digest)
        _require(saved.receipt_sha256 == receipt_sha256 and saved.receipt_bytes == raw)
    return digest
