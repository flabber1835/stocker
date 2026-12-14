"""Dated RC1 inventory and immutable, reusable OpenFIGI observations."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from . import figi, sentinel_checkpoints
from .planning import PlanningRefused

LOCK = 0x46494749


@dataclass(frozen=True)
class Entry:
    asset: figi.Identity
    observed: date
    decision: figi.Decision | None


@dataclass(frozen=True)
class Catalog:
    session: date
    entries: dict[UUID, Entry]

    @property
    def missing(self):
        return tuple(v.asset for v in self.entries.values() if v.decision is None)


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.figi_inventory (
            session date PRIMARY KEY, policy text NOT NULL, listings jsonb NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.figi_answers (
            observed date REFERENCES stocker_rebuild.figi_inventory(session),
            asset_id uuid, decision jsonb NOT NULL,
            PRIMARY KEY (observed, asset_id)
        )
    """)


def read(db, session: date) -> Catalog | None:
    rows = db.execute("""
        SELECT i.policy, r.asset_id, r.ticker, r.exchange, r.observed, a.decision
        FROM stocker_rebuild.figi_inventory i
        CROSS JOIN LATERAL jsonb_to_recordset(i.listings)
            AS r(asset_id uuid, ticker text, exchange text, observed date)
        LEFT JOIN stocker_rebuild.figi_answers a USING (asset_id, observed)
        WHERE i.session = %s ORDER BY r.ticker
    """, (session,))
    entries = {}
    for policy, key, ticker, exchange, observed, decision in rows:
        if policy != figi.POLICY or observed > session or (decision is None and observed != session):
            raise PlanningRefused("RC1_FIGI_HISTORY_INVALID", "Check the saved classification references")
        asset = figi.Identity(asset_id=key, ticker=ticker, exchange=exchange)
        entries[key] = Entry(asset, observed, figi.Decision.model_validate(decision) if decision else None)
    return Catalog(session, entries) if entries else None


def _start(db, session, assets, latest):
    previous = read(db, latest).entries if latest else {}
    entries = {}
    listings = []
    for asset in assets:
        old = previous.get(asset.asset_id)
        if old and old.asset == asset and old.decision and old.decision.status != "unresolved":
            item = old
        else:
            item = Entry(asset, session, None)
        entries[asset.asset_id] = item
        listings.append(asset.model_dump(mode="json") | {"observed": str(item.observed)})
    db.execute("INSERT INTO stocker_rebuild.figi_inventory VALUES (%s, %s, %s)",
               (session, figi.POLICY, Jsonb(listings)))
    return Catalog(session, entries)


def refresh(dsn: str, session: date, fetch_assets: Callable[[], list[dict]], mapper: figi.Mapper,
            *, today: Callable[[], date]) -> Catalog:
    """Use a dedicated session lock, released even if a provider or the process fails."""
    with psycopg.connect(dsn, autocommit=True) as db:
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            raise PlanningRefused("RC1_FIGI_BUSY", "An inventory observation is already running")
        with db.transaction():
            sentinel_checkpoints.lock_offline(db)
        last = db.execute("SELECT session, policy FROM stocker_rebuild.figi_inventory "
                          "ORDER BY session DESC LIMIT 1").fetchone()
        latest, policy = last or (None, None)
        catalog = read(db, session) if latest and latest >= session else None
        if catalog is None:
            if session != today() or (latest and session < latest):
                raise PlanningRefused("RC1_FIGI_DATE_INVALID", "Cannot backdate a listing observation")
            assets = figi.inventory(fetch_assets())
            if session != today():
                raise PlanningRefused("RC1_FIGI_DATE_INVALID", "Inventory crossed the observation day")
            catalog = _start(db, session, assets, latest if policy == figi.POLICY else None)
        missing = catalog.missing
        for start in range(0, len(missing), mapper.batch_size):
            if session != today() or (latest and latest > session):
                raise PlanningRefused("RC1_FIGI_DATE_INVALID", "Cannot backdate an OpenFIGI observation")
            batch = missing[start:start + mapper.batch_size]
            answers = mapper.lookup(batch)
            if today() != session or len(answers) != len(batch):
                raise figi.unavailable()
            with db.transaction():
                db.cursor().executemany("INSERT INTO stocker_rebuild.figi_answers VALUES (%s, %s, %s)",
                                        [(session, a.asset_id, Jsonb(v.model_dump()))
                                         for a, v in zip(batch, answers, strict=True)])
            for asset, answer in zip(batch, answers, strict=True):
                catalog.entries[asset.asset_id] = Entry(asset, session, answer)
        return catalog
