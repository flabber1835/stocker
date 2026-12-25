"""Collect inputs in the offline planning journal. No order transport."""

from contextlib import nullcontext
from datetime import date, datetime, timezone
import gzip
import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import psycopg
from pydantic import Field, TypeAdapter, field_validator, model_validator

from . import figi_cache, postgres, rc1_actions, rc1_leaders, rc1_panel, rc1_prices, rc1_universe, sentinel_checkpoints
from . import rc1_action_versions, rc1_exit_marks, v3_open, v3_posting
from .alpaca_data import MarketData, SIP_DELAY
from .alpaca_paper import PaperReadBlocked
from .figi import Decision, Identity
from .paper_orders import valid_paper_symbol
from .planning import Contract, PlanningRefused, Positive, Session, closing_calendar
from .ranking import MINIMUM_LEADERS, Name
from .rc1_universe import Series
from .v3_cycle import approved
from .v3_allocation import BILL
from .v3_pending import Digest
from .ranking_window import LOOKBACK

FORMATION = "rc1-formation:"


class Interval(Contract):
    asset: Identity
    first: Session


class ListingObservation(Contract):
    session: Session
    asset_id: UUID
    ticker: Name
    exchange: Name | None = None


class Intervals(Contract):
    session: Session
    reference: Name
    listings: dict[UUID, Interval]
    observations: tuple[ListingObservation, ...] = ()

    @field_validator("listings", mode="wrap")
    @classmethod
    def distinct_keys(cls, value, handler):
        listings = handler(value)
        if len(listings) != len(value):
            raise ValueError("duplicate listing UUID")
        return listings


class Rolling(Contract):
    distribution: tuple[Digest, str] | None = Field(default=None, exclude_if=lambda value: value is None)
    series: dict[UUID, Series]
    spy: dict[date, float]
    opens: dict[str, tuple[Positive, Positive]]
    bill: Positive
    previous_bill: tuple[str, Positive] | None = Field(default=None, exclude_if=lambda value: value is None)
    formation_types: dict[UUID, Decision] = Field(default_factory=dict, exclude_if=lambda value: not value)
    exit_marks: dict[UUID, rc1_exit_marks.ExitMark] = Field(default_factory=dict, exclude_if=lambda value: not value)
    origin_history: dict[UUID, rc1_panel.OriginHistory] = Field(default_factory=dict, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def formation_coverage(self):
        if self.distribution is not None:
            digest, data = self.distribution
            if sha256(data.encode()).hexdigest() != digest:
                raise ValueError("distribution record mismatch")
        if self.formation_types and (self.formation_types.keys() != self.series.keys()
                or any(self.series[key].asset.asset_id != key or decision.status != "eligible"
                       for key, decision in self.formation_types.items())):
            raise ValueError("formation classifications must cover the eligible listings")
        if self.exit_marks:
            if not self.formation_types or not self.spy:
                raise ValueError("exit marks require a classified formation")
            rc1_exit_marks.validate(self.exit_marks, self.series, max(self.spy))
        return self


_ROLLING = TypeAdapter(Rolling)


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.rc1_rehearsal (
            session date PRIMARY KEY, account uuid NOT NULL, review bytea NOT NULL,
            request_id text NOT NULL REFERENCES stocker_rebuild.close_runs, plan_digest text NOT NULL,
            quotes jsonb NOT NULL
        )
    """)
    db.execute("""
        ALTER TABLE stocker_rebuild.rc1_rehearsal ADD COLUMN IF NOT EXISTS leader_marks jsonb,
            ADD COLUMN IF NOT EXISTS leader_confirmation jsonb,
            ADD COLUMN IF NOT EXISTS input_digest bytea
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.rc1_publication (
            session date PRIMARY KEY, capture bytea NOT NULL, account uuid NOT NULL,
            seed numeric, request_id text UNIQUE NOT NULL REFERENCES stocker_rebuild.close_runs,
            plan_digest text NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.rc1_panel (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            session date NOT NULL, initial boolean NOT NULL, evidence text NOT NULL,
            digest bytea NOT NULL, payload bytea NOT NULL
        )
    """)


def _invalid():
    return PlanningRefused("RC1_COLLECTION_CONFLICT", "Verify the saved RC1 collection and preceding close")


def current_symbols(plan, opening):
    tickers = plan["action_tickers"].copy()
    for rename in opening.get("renames", ()):
        sid = rename["security_id"]
        if tickers.get(sid) != rename["previous"]:
            raise _invalid()
        tickers[sid] = opening["listings"][sid]["ticker"]
    return tickers


def latest(db):
    return db.execute("""
        SELECT session, initial, evidence, digest, payload FROM stocker_rebuild.rc1_panel
    """, binary=True).fetchone()


def _digest(day, initial, evidence, data):
    digest = sha256(f"{day}|{initial}|{evidence}".encode())
    digest.update(data)
    return digest.digest()


def verify_capture(row):
    day, initial, evidence, digest, data = row
    if _digest(day, initial, evidence, data) != bytes(digest):
        raise _invalid()


def restore(db, row):
    verify_capture(row)
    return _decode(db, row)


def _decode(db, row):
    day, initial, evidence, _, data = row
    # A retrospective formation cannot backdate a provider observation.
    catalog = None
    if not (initial and evidence.startswith(FORMATION)):
        catalog = figi_cache.read(db, day)
        if not catalog or catalog.missing:
            raise _invalid()
    state = Rolling.model_validate_json(gzip.decompress(data))
    if (day not in state.spy or len(state.spy) != 300 or (catalog is not None and state.formation_types)
            or state.exit_marks and max(state.spy) != day):
        raise _invalid()
    if state.origin_history and (not initial or catalog is None):
        raise _invalid()
    return catalog, state


def encode(day, initial, evidence, state):
    data = gzip.compress(_ROLLING.dump_json(state), compresslevel=1, mtime=0)
    return _digest(day, initial, evidence, data), data


class CurrentPanel:
    """One verified row, decoded only for BIL in the same read-only snapshot."""

    def __init__(self, db, session):
        self._db = db
        self._row = latest(db)
        if not self._row or self._row[0] != session:
            raise PlanningRefused("RC1_PANEL_NOT_CURRENT", "Check the requested exchange close")
        verify_capture(self._row)

    @property
    def digest(self):
        return self._row[3]

    def bill(self, db, session, capture):
        if db is not self._db or session != self._row[0] or capture != self.digest:
            raise _invalid()
        return _decode(db, self._row)[1].bill


def read_intervals(path: Path | None):
    if path is None:
        return None
    return Intervals.model_validate(json.loads(path.read_bytes(), object_pairs_hook=postgres.unique_keys))


def interval_claims(day, intervals):
    key = ""
    verified = {}
    if intervals is not None:
        if (intervals.session != day or not intervals.reference.strip() or not intervals.listings
                or any(k != v.asset.asset_id or v.first > day for k, v in intervals.listings.items())):
            raise _invalid()
        key = sha256(postgres.canonical_json(intervals.model_dump(mode="json", exclude_defaults=True))).hexdigest()
        verified = {k: (v.asset, v.first, day) for k, v in intervals.listings.items()}
    return key, verified, intervals.observations if intervals else ()


def confirm_observations(day, eligible, dates, observations):
    if not observations:
        return
    tickers = {item.asset.ticker: key for key, item in eligible.items()}
    for row in observations:
        if (row.session > day or not row.asset_id.int or not valid_paper_symbol(row.ticker)
                or row.exchange is not None and not row.exchange.strip()):
            raise _invalid()
        for key in {row.asset_id, tickers.get(row.ticker)}:
            start = dates.get(key)
            if start is None or row.session < start:
                continue
            asset = eligible[key].asset
            if (row.asset_id != key or row.ticker != asset.ticker
                    or row.exchange is not None and row.exchange != asset.exchange):
                raise PlanningRefused("RC1_LISTING_CONFLICT", "Check the dated listing observation")


def coverage(db, day, calendar, eligible, catalog, verified, observations):
    if any(k not in eligible or eligible[k].asset != value[0] for k, value in verified.items()):
        raise _invalid()
    figi_cache.confirm_extensions(db, catalog, {k: v[1] for k, v in verified.items()})
    earliest = calendar.sessions_window(day, -(LOOKBACK + 41)).date[0]
    dates = {k: verified[k][1] if k in verified else v.since for k, v in eligible.items()}
    confirm_observations(day, eligible, dates, observations)
    short = {k: d for k, d in dates.items() if d is None or d > earliest}
    return earliest, short


def inventory(db, day):
    catalog = figi_cache.read(db, day)
    if not catalog or catalog.missing:
        raise PlanningRefused("RC1_COLLECTION_INVENTORY_REQUIRED", "Refresh this session's listings")
    return catalog, {k: v for k, v in catalog.entries.items() if v.decision.status == "eligible"}


def input_digest(prices, actions):
    """Bind the one-session quotes and action terms without storing another copy."""
    data = dict(days=list(map(str, prices.sessions)),
                spy={str(k): v for k, v in prices.spy.items()},
                equities={k: v.model_dump(mode="json") for k, v in prices.equities.items()},
                actions=rc1_actions.fingerprint("groups", actions.groups))
    return sha256(postgres.canonical_json(data)).digest()


def recover_inputs(root, day, now, symbols, expected):
    """A prepared opening can only be resumed from the original files."""
    if not expected:
        raise _invalid()
    prices = rc1_prices.capture(root, None, day, symbols, now, initial=False)
    actions = rc1_actions.capture(root, None, day, day)
    if input_digest(prices, actions) != expected:
        raise PlanningRefused("RC1_CAPTURE_CHANGED", "Restore the original prepared files")
    return prices, actions


def closing_inputs(panel, plan, opening, events, terminal):
    market, signals = panel.closing_inputs(current_symbols(plan, opening), events, terminal=terminal)
    if not plan["measurement_state"]["prices"].keys() <= signals.prices.keys():
        raise _invalid()
    return market, signals


def collect(dsn, root, day, now, *, intervals=None, captured=None, import_panel: str | None = None,
            connection=None, publish=None, proof=None):
    if publish is None:
        if proof is not None:
            raise _invalid()
        return _stage(dsn, root, day, now, intervals, captured, import_panel, connection, publishing=False)
    if connection is None or captured is None:
        raise _invalid()
    with postgres.read_committed_transaction(connection):
        staged = _stage(dsn, root, day, now, intervals, captured, import_panel, connection, publishing=True,
                        proof=proof)
        if staged["status"] != "collected":
            return staged
        # Only the verified projection ranks the staged panel. Never commit it alone.
        result = publish()
        if result["status"] != "projected" or not connection.execute("""
            SELECT 1 FROM stocker_rebuild.rc1_publication p
            JOIN stocker_rebuild.rc1_panel c ON c.session=p.session AND c.digest=p.capture
            WHERE p.session=%s AND p.request_id=%s AND p.plan_digest=%s
        """, (day, result["request_id"], result["plan_digest"])).fetchone():
            raise _invalid()
        return result


def _stage(dsn, root, day, now, intervals, captured, import_panel, connection, *, publishing, proof=None):
    if import_panel is not None and captured is not None:
        raise _invalid()
    calendar = closing_calendar(day)
    if (not calendar.is_session(day) or not now.tzinfo
            or now < calendar.session_close(day).to_pydatetime() + SIP_DELAY):
        raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Require a completed session after the SIP delay")
    key, verified, observations = interval_claims(day, intervals)
    session = psycopg.connect(dsn, autocommit=True) if connection is None else nullcontext(connection)
    with session as db, postgres.read_committed_transaction(db):
        sentinel_checkpoints.lock_offline(db)
        row = latest(db)
        if row and import_panel is not None:
            if row[0] != day or not row[1] or row[3].hex() != import_panel:
                raise _invalid()
        previous = None
        opening = None
        if row:
            if row[0] == day:
                if key != row[2]:
                    raise _invalid()
                verify_capture(row)
                return dict(session=str(day), status="reused")
            if intervals or row[0] != calendar.previous_session(day).date():
                raise _invalid()
            saved = db.execute(f"SELECT result FROM {postgres.TABLE} WHERE target_session=%s", (day,)).fetchone()
            if not saved or saved[0].get("status") != "projected":
                raise _invalid()
            plan = approved(db, day, saved[0]["request_id"], saved[0]["plan_digest"])
            if not plan.get("measurement_state") or plan["close_session"] != str(row[0]):
                raise _invalid()
            bound = db.execute("""
                SELECT p.capture, p.account, p.request_id, p.plan_digest, a.evidence
                FROM stocker_rebuild.rc1_publication p
                LEFT JOIN stocker_sim.opening_actions a ON a.plan_request_id=p.request_id
                WHERE p.session=%s
            """, (row[0],)).fetchone()
            if (not bound or bound[0] != row[3] or str(bound[1]) != plan.get("action_account")
                    or bound[2:4] != (saved[0]["request_id"], saved[0]["plan_digest"])):
                raise _invalid()
            prior = saved[0]["request_id"]
            v3_open.require_opening(db, day, prior, plan, saved[0]["plan_digest"], None)
            opening = bound[4]
        elif not postgres.planning_journal_empty(db):
            raise _invalid()
        catalog, eligible = inventory(db, day)
        previous_bill = None
        if row:
            old_catalog, state = restore(db, row)
            previous_bill = (row[3].hex(), str(state.bill))
            previous = rc1_panel.History(old_catalog, state.series, state.spy)
        if not row:
            _, short = coverage(db, day, calendar, eligible, catalog, verified, observations)
            if len(eligible) - len(short) < MINIMUM_LEADERS:
                raise PlanningRefused("RC1_LISTING_HISTORY_REQUIRED", "Require dated listing coverage for warm-up")
        symbols = {item.asset.ticker for item in eligible.values()}
        if previous and captured is None:
            staged = db.execute("SELECT input_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                                (day,)).fetchone()
            if staged:
                captured = recover_inputs(root, day, now, symbols, staged[0])
        if captured is None:
            source = MarketData() if import_panel is None else None
            prices = rc1_prices.capture(root, source, day, symbols, now, initial=not previous)
            actions = rc1_actions.capture(root, source, prices.sessions[0], day)
        else:
            prices, actions = captured
            if not previous or prices.sessions != (day,) or prices.equities.keys() != symbols | {BILL}:
                raise _invalid()
        terminal, leaders = {}, {}
        if previous:
            rc1_action_versions.verify(db, day, actions)
            terminal = rc1_leaders.prepared_marks(db, day, *bound[1:4], opening)
            required = plan["measurement_state"]["prices"]
            leaders = {sid: value for sid, value in required.items()
                       if sid not in plan["action_tickers"] and sid not in terminal}
        distribution = state.distribution if previous else None
        if proof is not None:
            from . import rc1_late_distribution

            if not publishing or not previous or distribution is not None:
                raise _invalid()
            previous = rc1_late_distribution.correct(db, root, day, proof, row, previous, plan, opening, captured)
            distribution = (proof.review.evidence, proof.evidence.decode())

        def assemble(history):
            return rc1_panel.assemble(catalog, prices, actions.groups, previous=history, verified=verified,
                                      opening=opening, leaders=leaders)

        try:
            panel = assemble(previous)
        except PlanningRefused as error:
            if (error.reason != "RC1_PRIOR_ACTION_CONFLICT" or not previous or row[1]
                    or not publishing or proof is not None or captured is None
                    or not actions.groups.get("stock_dividends")):
                raise
            from . import rc1_prior_distribution

            screened = rc1_prior_distribution.rescreen(db, root, row, previous, catalog, captured, bound[1], plan)
            panel = assemble(screened)
        if proof is not None:
            for party in (proof.review.parent, proof.review.distributed):
                rolled = panel.series.get(party.asset)
                if not rolled or rolled.bars[:-1] != previous.series[party.asset].bars[1:]:
                    raise _invalid()
        if previous and not publishing:
            events = v3_posting.require_prepared(db, prior, plan)
            closing_inputs(panel, plan, opening, events, terminal)
        opens = {s: (str(q.raw_open), str(q.signal_open)) for s, q in prices.equities.items()
                 if q.raw_open and q.signal_open}
        state = Rolling(series=panel.series, spy=panel.spy, opens=opens, origin_history=panel.origin_history,
                        distribution=distribution,
                        bill=str(prices.equities[BILL].bars[-1].raw_close), previous_bill=previous_bill)
        digest, data = encode(day, not previous, key, state)
        if import_panel is not None:
            if import_panel == "inspect":
                return dict(session=str(day), status="inspected", symbols=len(panel.series),
                            start=str(prices.sessions[0]), sessions=len(prices.sessions), panel=digest.hex())
            if digest.hex() != import_panel:
                raise PlanningRefused("RC1_IMPORT_MISMATCH", "Check the reviewed origin digest")
        db.execute("""
            INSERT INTO stocker_rebuild.rc1_panel(session, initial, evidence, digest, payload)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(singleton) DO UPDATE SET
            session=excluded.session, initial=excluded.initial, evidence=excluded.evidence,
            digest=excluded.digest, payload=excluded.payload
        """, (day, not previous, key, digest, data))
        return dict(session=str(day), status="collected", symbols=len(panel.series))


def run(dsn: str, root: Path, day: date, path: Path | None):
    try:
        evidence = read_intervals(path)
        now = datetime.now(timezone.utc)
        try:
            return collect(dsn, root, day, now, intervals=evidence)
        except PlanningRefused as error:
            if error.reason != "RC1_COLLECTION_INVENTORY_REQUIRED":
                raise
        rc1_universe.observe(dsn, day)
        return collect(dsn, root, day, now, intervals=evidence)
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except PaperReadBlocked as error:
        return dict(status="blocked", reason=str(error))
    except (ValueError, OSError, psycopg.Error):
        return dict(status="blocked", reason="RC1_COLLECTION_INVALID")
