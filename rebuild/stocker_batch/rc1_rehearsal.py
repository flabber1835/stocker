"""A completed RC1 session from SIP observations and simulated fills."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum, auto
from functools import cache
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from . import execution, postgres, rc1_actions, rc1_collect, rc1_daily, rc1_prices, rc1_project, rc1_universe
from . import rc1_action_versions
from . import rc1_evidence, rc1_integrity, rc1_leaders, sentinel_checkpoints, v3_cycle, v3_feed, v3_posting
from .alpaca_data import MARKET_ZONE, MarketData, SIP_DELAY
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, PlanningRefused, Positive, closing_calendar
from .v3_allocation import BILL
from .v3_distributions import Conversion


class Settlement(Contract):
    postings: tuple[v3_posting.Posting, ...] = ()
    movements: tuple[v3_posting.Movement, ...] = ()
    split_changes: tuple[v3_feed.SplitChange, ...] = ()
    reviews: tuple[v3_feed.ReviewedDeal, ...] = ()
    renames: tuple[v3_feed.Rename, ...] = ()
    leader_exchanges: tuple[rc1_leaders.Exchange, ...] = ()


def _invalid():
    return PlanningRefused("RC1_REHEARSAL_INVALID", "Check the rehearsal session, review and opening")


_QUOTES = TypeAdapter(dict[str, Positive])


def prepared_inputs(db, root, day, now, digest):
    """An interrupted opening can precede the separate daily receipt."""
    _, eligible = rc1_collect.inventory(db, day)
    symbols = {item.asset.ticker for item in eligible.values()}
    return rc1_collect.recover_inputs(root, day, now, symbols, digest)


def _opening_quotes(symbols, prices):
    expected = {}
    for sid, ticker in (symbols | {BILL: BILL}).items():
        quote = prices.equities[ticker]
        if not quote.raw_open or not quote.bars[-1] or not quote.bars[-1].volume:
            raise _invalid()
        expected[sid] = quote.raw_open
    return expected


def reviewed_actions(actions, day, review, settlement):
    return v3_feed.reviewed(actions, day, review, settlement.reviews,
                            renames=settlement.renames, split_changes=settlement.split_changes)


def verify_prepared(db, day, key, digest, plan, review, settlement, prices, actions, observations, *, root, offline=True):
    """Verify an unpublished opening without relying on its mutable simulator quotes."""
    saved = v3_posting._saved(db, key)
    request = v3_posting._request(plan["action_account"], digest, review.listings, settlement.postings,
                                  movements=settlement.movements, reviews=settlement.reviews,
                                  renames=settlement.renames, split_changes=settlement.split_changes,
                                  distributions=review)
    if (not saved or saved[0] != day or not v3_posting._matches(saved[2], request)
            or saved[2].get("events") != saved[1]):
        raise _invalid()
    # The review pins the deal but its payable date comes from the captured feed.
    rc1_action_versions.verify(db, day, actions)
    rc1_integrity.verify_terms(saved[2], observations)
    versions = rc1_action_versions.payment_versions(actions, observations)
    if any(field in saved[2] and saved[2][field] != versions.get(field) for field in rc1_action_versions.PAYMENTS):
        raise _invalid()
    quotes, pin, inputs, marks, confirmation = db.execute("""
        SELECT quotes, review, input_digest, leader_marks, leader_confirmation FROM stocker_rebuild.rc1_rehearsal
        WHERE session=%s AND request_id=%s AND plan_digest=%s
    """, (day, key, digest)).fetchone()
    if offline and (marks != {} or confirmation is not None or settlement.leader_exchanges):
        raise PlanningRefused("RC1_LEADER_REVIEW_REQUIRED", "Review unpublished terminal marks")
    rc1_leaders.verify_terminal(saved[2], pin, inputs, marks, confirmation)
    exchanges = settlement.leader_exchanges
    if confirmation is not None:
        exchanges = tuple(rc1_leaders.Exchange.model_validate(item) for item in confirmation["exchanges"])
    delivery = confirmation.get("delivery") if confirmation else None
    rc1_leaders.check_exchange_scope(actions.groups, plan["close_session"], day, exchanges, delivery=delivery, root=root)
    symbols = rc1_collect.current_symbols(plan, saved[2])
    for deal in settlement.reviews:
        del symbols[deal.terms.security_id]
    expected = _opening_quotes(symbols, prices)
    actual = dict(db.execute("SELECT security_id, price FROM stocker_sim.quotes"))
    if actual != expected or _QUOTES.validate_python(quotes) != expected:
        raise PlanningRefused("RC1_PREPARED_QUOTE_CHANGED", "Verify original opening prices")


def check_review_identity(db, plan, review, catalog=None):
    """Check new evidence before pinning it. Prepared openings retain their original pins."""
    if "formation" in plan and any(not rc1_evidence.valid_cusip(v.cusip) for v in review.listings.values()):
        raise PlanningRefused("RC1_SEED_REVIEW_REQUIRED", "Verify the first opening CUSIPs")
    bill = review.listings.get(BILL)
    if bill is None:
        return
    if catalog is None:
        catalog, _ = rc1_collect.inventory(db, review.session)
    entry = catalog.entries.get(bill.asset_id)
    if (bill.ticker != BILL or not rc1_evidence.valid_cusip(bill.cusip)
            or not entry or entry.asset.ticker != BILL or entry.asset.asset_id != bill.asset_id
            or not entry.decision or entry.decision.status != "excluded"
            or not entry.decision.composite or not entry.decision.share_class or not entry.decision.broad):
        raise PlanningRefused("RC1_BILL_REVIEW_REQUIRED", "Verify BIL against the dated listing inventory")


def _opening_listings(plan, catalog, review, settlement, prior_state):
    """Check continuing identities and price exceptional cash exits before posting."""
    symbols = {v.asset.ticker for v in catalog.entries.values() if v.decision.status == "eligible"}
    replacements = {c.security_id: c for c in settlement.split_changes}
    entries = {e["security_id"] for e in plan["shadow_book"]["entries"]}
    continuing = plan["action_tickers"].copy()
    cash_marks = {}
    for rename in settlement.renames:
        sid = rename.security_id
        if (sid not in review.listings or continuing.get(sid) != rename.previous
                or any(item.asset.ticker == rename.previous for item in catalog.entries.values())):
            raise _invalid()
        continuing[sid] = review.listings[sid].ticker
    for deal in settlement.reviews:
        event = deal.terms
        if (isinstance(event, Conversion) and event.delivered not in continuing
                or event.security_id not in continuing or event.security_id not in review.listings
                or review.listings[event.security_id].asset_id in catalog.entries
                or continuing[event.security_id] in symbols):
            raise _invalid()
        if event.kind == "cash":
            sid = event.security_id
            if sid in entries:
                if (not rc1_evidence.valid_cusip(review.listings[sid].cusip)
                        or any(lot["security_id"] == sid for lot in plan["shadow_book"]["holdings"])
                        or any(v.asset.ticker == continuing[sid] for v in catalog.entries.values())):
                    raise _invalid()
            elif "action_parent" not in plan:
                raise _invalid()
            asset = review.listings[sid].asset_id
            old = prior_state().series.get(asset)
            if (not old or str(old.permanent_id or asset) != sid or old.asset.ticker != continuing[sid]
                    or not old.bars[-1] or not old.bars[-1].signal_close
                    or str(old.bars[-1].session) != plan["close_session"]):
                raise _invalid()
            bar = old.bars[-1]
            if sid in plan["measurement_state"]["prices"]:
                if plan["measurement_state"]["prices"][sid] != bar.signal_close:
                    raise _invalid()
                cash_marks[sid] = float(event.cash_per_share * Decimal(str(bar.signal_close)) / bar.raw_close)
        del continuing[event.security_id]
    for sid, ticker in continuing.items():
        listing = review.listings.get(sid)
        if not listing or listing.ticker != ticker:
            raise _invalid()
        item = catalog.entries.get(listing.asset_id)
        if not item or item.decision.status != "eligible" or item.asset.ticker != ticker:
            raise _invalid()
        if sid in replacements:
            old = replacements[sid].previous.asset_id
            if old != listing.asset_id and old in catalog.entries:
                raise _invalid()
        elif str(listing.asset_id) != sid:
            if UUID(sid) in catalog.entries or "action_parent" not in plan:
                raise _invalid()
            # prepare checks retained holdings against the parent directory.
            # A re-entry has no holding there, so use the ranked panel.
            if sid in entries:
                old = prior_state().series.get(listing.asset_id)
                if not old or old.asset != item.asset or str(old.permanent_id) != sid:
                    raise _invalid()
    return symbols, continuing, cash_marks


class _Stage(Enum):
    NEEDS_INVENTORY = auto()
    PUBLISHED = auto()


@dataclass(frozen=True)
class _Prepared:
    digest: str
    captured: tuple[rc1_prices.Prices, rc1_actions.Capture]


def _stage(db, day, account, root, review, settlement, pin, now, catalog=None, *,
           offline=False, audit=None) -> _Stage | _Prepared:
    calendar = closing_calendar(day)
    if (not account.int or review.session != day or review.unresolved or not calendar.is_session(day)
            or now < calendar.session_close(day).to_pydatetime() + SIP_DELAY):
        raise _invalid()
    with postgres.read_committed_transaction(db):
        sentinel_checkpoints.lock_offline(db)
        prior = db.execute("""
            SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication WHERE session=%s AND account=%s
        """, (calendar.previous_session(day).date(), account)).fetchone()
        if not prior:
            raise _invalid()
        rc1_integrity.verify_current(db, account)
        plan = v3_cycle.approved(db, day, *prior)
        previous = db.execute("""
            SELECT account, review, request_id, plan_digest, input_digest
            FROM stocker_rebuild.rc1_rehearsal WHERE session=%s
        """, (day,)).fetchone()
        if previous and previous[:4] != (account, pin, *prior):
            raise _invalid()
        frozen = verified = None
        sealed = (offline or rc1_daily.automatic_digest(review.reference) is not None
                  or os.path.lexists(rc1_daily.receipt_path(root, day)))
        if sealed:
            if review.pending or review.releases:
                verified = v3_posting.VerifiedReview(db, root, day, review)
                if pin != verified.pin:
                    raise _invalid()
                frozen = verified.frozen
            else:
                frozen = rc1_daily.reviewed_day(db, root, day, review)
            if previous and previous[4] != rc1_collect.input_digest(*frozen):
                raise PlanningRefused("RC1_CAPTURE_CHANGED", "Check the original prepared observations")
            catalog, _ = rc1_collect.inventory(db, day)
            if audit:
                audit.stamp("inventory")
        latest = db.execute("SELECT session FROM stocker_rebuild.rc1_panel").fetchone()
        if not latest or latest[0] not in (day, calendar.previous_session(day).date()):
            raise _invalid()
        if latest[0] == day:
            if not previous:
                raise _invalid()
            if not db.execute("SELECT 1 FROM stocker_rebuild.rc1_publication WHERE session=%s", (day,)).fetchone():
                raise PlanningRefused("RC1_RESTART_PANEL_PENDING", "Review the unfinished shadow publication")
            return _Stage.PUBLISHED
        if previous:
            if frozen is None:
                frozen = prepared_inputs(db, root, day, now, previous[4])
            observations = reviewed_actions(frozen[1], day, review, settlement)
            verify_prepared(db, day, *prior, plan, review, settlement, *frozen, observations, root=root, offline=offline)
            return _Prepared(prior[1], frozen)
        if catalog is None:
            return _Stage.NEEDS_INVENTORY
        if catalog.session != day or catalog.missing:
            raise _invalid()

        @cache
        def prior_state():
            # Cash deals, re-entries and leader checks share this transaction's prior panel.
            return rc1_collect.restore(db, rc1_collect.latest(db))[1]

        check_review_identity(db, plan, review, catalog)
        symbols, continuing, cash_marks = _opening_listings(plan, catalog, review, settlement, prior_state)
        source = None if sealed else MarketData()
        actions = frozen[1] if sealed else rc1_actions.capture(root, source, day, day)
        prior_day = calendar.previous_session(day).date()
        for kind in ("cash_dividends", "forward_splits", "reverse_splits"):
            for row in actions.groups.get(kind, ()):
                if (row["symbol"] in continuing.values()
                        and str(prior_day) < row["ex_date"] < str(day)):
                    raise PlanningRefused("RC1_ACTION_DATE_INVALID", "Require a trading session for each ex-date")
        if audit:
            audit.stamp("actions")
        prices = frozen[0] if sealed else rc1_prices.capture(root, source, day, symbols, now, initial=False)
        if audit:
            audit.stamp("sip")
        marks, confirmation = {}, None
        inputs = rc1_collect.input_digest(prices, actions)
        unheld = plan["measurement_state"]["prices"].keys() - plan["action_tickers"].keys()
        if settlement.leader_exchanges or any(UUID(k) not in catalog.entries for k in unheld):
            previous_series = prior_state().series
            if offline or now.astimezone(MARKET_ZONE).date() != day:
                source = None
            elif sealed and not settlement.leader_exchanges:
                source = MarketData()  # Only same-day leader confirmation, never historical recovery.
            marks, confirmation = rc1_leaders.terminal_marks(
                plan, previous_series, catalog, prices, actions.groups, settlement.leader_exchanges, source,
                sealed=(db, root, review, inputs) if sealed else None)
        marks.update(cash_marks)
        v3_posting.prepare(db, actions, day, *prior, review.listings, settlement.postings,
                           movements=settlement.movements, split_changes=settlement.split_changes,
                           reviews=settlement.reviews, renames=settlement.renames,
                           distributions=review, expected_account=account, verified=verified,
                           terminal_pin=rc1_leaders.terminal_pin(pin, inputs, marks, confirmation))
        opens = {sid: str(value) for sid, value in _opening_quotes(continuing, prices).items()}
        db.execute("DELETE FROM stocker_sim.quotes")
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,%s)", list(opens.items()))
        db.execute("""
            INSERT INTO stocker_rebuild.rc1_rehearsal
                (session, account, review, request_id, plan_digest, quotes, leader_marks, leader_confirmation, input_digest)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (day, account, pin, *prior, Jsonb(opens), Jsonb(marks),
              Jsonb(confirmation) if confirmation else None, inputs))
        if confirmation is not None:
            rc1_leaders.confirmation_time(day)
        return _Prepared(prior[1], (prices, actions))


def review_pin(root, review, settlement):
    rc1_daily.check_automatic(review, settlement)
    if review.pending or review.releases:
        review.require_automatic()
        return v3_posting.pending_pin(v3_posting.directory_digest(root), review)
    evidence = dict(directory=str(root.resolve()), review=review.model_dump(mode="json"))
    supplied = settlement.model_dump(mode="json", exclude_defaults=True)
    if supplied:
        evidence["settlement"] = supplied
    return sha256(postgres.canonical_json(evidence)).digest()


def lock_rehearsal(db):
    """Serialize the simulated evening and local restart until their connection closes."""
    if not db.execute("SELECT pg_try_advisory_lock(721503, 1)").fetchone()[0]:
        raise PlanningRefused("RC1_SHADOW_BUSY", "Another rehearsal or recovery owns the journal")


def rehearse(dsn, day, account, root, review, now, *, settlement=Settlement(), audit=None):
    with psycopg.connect(dsn, autocommit=True) as db:
        lock_rehearsal(db)
        return rehearse_locked(db, dsn, day, account, root, review, now, settlement, audit=audit)


def rehearse_locked(db, dsn, day, account, root, review, now, settlement, *, offline=False, audit=None, proof=None):
    if proof is not None and not offline:
        raise _invalid()
    pin = review_pin(root, review, settlement)
    stage = _stage(db, day, account, root, review, settlement, pin, now, offline=offline, audit=audit)
    if stage is _Stage.NEEDS_INVENTORY:
        if offline:
            raise _invalid()
        catalog = rc1_universe.observe(dsn, day)
        if audit:
            audit.stamp("inventory")
        stage = _stage(db, day, account, root, review, settlement, pin, now, catalog, audit=audit)
    if isinstance(stage, _Prepared):
        receipt = execution.run_simulated_open(dsn, day, v3_digest=stage.digest)
        if receipt.get("status") not in ("reconciled", "no_trade"):
            raise PlanningRefused("RC1_OPENING_UNRESOLVED", "Confirm every simulated fill")
        if audit:
            audit.stamp("simulation")
    elif stage is not _Stage.PUBLISHED:
        raise _invalid()

    def publish():
        if audit:
            audit.stamp("panel")
            return audit.project(db, day, account)
        return rc1_project.project(db, day, account)

    if isinstance(stage, _Prepared):
        options = {} if proof is None else {"proof": proof}
        result = rc1_collect.collect(dsn, root, day, now, captured=stage.captured, connection=db,
                                     publish=publish, **options)
        if result["status"] != "projected":
            raise _invalid()
        return result
    with postgres.read_committed_transaction(db):
        return publish()


def read_review(review_path):
    try:
        data = review_path.read_bytes()
    except FileNotFoundError:
        raise PlanningRefused("RC1_DISTRIBUTION_REVIEW_REQUIRED", "Supply the dated review") from None
    fields = json.loads(data, object_pairs_hook=postgres.unique_keys, parse_float=Decimal)
    if not isinstance(fields, dict):
        raise _invalid()
    settlement = Settlement.model_validate(fields.pop("settlement", {}))
    review = v3_feed.DistributionReview.model_validate(fields)
    rc1_daily.check_automatic(review, settlement)
    review.require_automatic()
    return review, settlement


def run(dsn, day, account, root, review_path, *, now=None, audit=None):
    try:
        review, settlement = read_review(review_path)
        if audit:
            audit.stamp("review")
        saved = rehearse(dsn, day, UUID(account), root, review, now or datetime.now(timezone.utc),
                         settlement=settlement, audit=audit)
        return dict(status=saved["status"], request_id=saved["request_id"], plan_digest=saved["plan_digest"],
                    opening=saved["plan"]["target_session"], exposure=saved["plan"]["target_core_exposure"])
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except PaperReadBlocked as error:
        return dict(status="blocked", reason=str(error))
    except (KeyError, ValueError, OSError, psycopg.Error):
        return dict(status="blocked", reason="RC1_REHEARSAL_INVALID")


def evening(dsn, env, *, now=None, audit=None):
    """One timer wake-up, in the simulation journal only."""
    now = now or datetime.now(timezone.utc)
    if not now.tzinfo:
        return dict(status="blocked", reason="RC1_CLOCK_INVALID")
    day = now.astimezone(MARKET_ZONE).date()
    try:
        calendar = closing_calendar(day)
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    if not calendar.is_session(day):
        return dict(status="skipped", session=str(day))
    if now < calendar.session_close(day).to_pydatetime() + SIP_DELAY:
        return dict(status="blocked", reason="ALPACA_CLOSE_NOT_READY", session=str(day))
    account = env.get("STOCKER_RC1_SHADOW_ACCOUNT")
    root = Path(env.get("STOCKER_RC1_DIRECTORY", ""))
    if (not account or not root.is_absolute() or env.get("STOCKER_PAPER_DSN")
            or env.get("STOCKER_PAPER_COORDINATOR_DSN")):
        return dict(status="blocked", reason="RC1_SHADOW_CONFIGURATION_INVALID", session=str(day))
    review = root / "reviews" / f"{day}.json"
    return dict(run(dsn, day, account, root, review, now=now, audit=audit), session=str(day))
