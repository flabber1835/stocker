"""Freeze a dated action observation and reconcile simulated broker postings."""

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import Field

from . import postgres, rc1_action_versions, sentinel_checkpoints, v3_cycle, v3_feed, v3_history
from .rc1_actions import Capture
from .planning import Contract, PlanningRefused, Session, decimal_text
from .ranking import Name
from .v3_actions import CashDeal, Dividend, Split
from .v3_allocation import BILL
from .v3_distributions import Conversion
from .v3_entries import Amount
from .v3_pending import Notice, Release
from .wealth_v3 import Book


class Delivery(Contract):
    security_id: Name
    shares: Amount
    before: Amount | None = None
    after: Amount | None = None


class Movement(Contract):
    status: Literal["confirmed"]
    action_id: UUID
    account: UUID
    security_id: Name
    session: Session
    before: Amount
    delivery: Delivery | None = None
    after: Annotated[Decimal, Field(ge=0, allow_inf_nan=False, decimal_places=9)]


class Posting(Contract):
    status: Literal["posted"]
    activity_id: Name
    action_id: UUID
    account: UUID
    security_id: Name
    session: Session
    amount: Amount
    balance: Amount


def _invalid():
    return PlanningRefused("RC1_ACTION_MISMATCH", "Confirm the prepared actions and posted cash")


def directory_digest(root):
    return sha256(str(root.resolve()).encode()).hexdigest()


def pending_pin(directory, review):
    evidence = dict(directory_digest=directory, review=review.model_dump(mode="json"))
    return b"pending-v1:" + sha256(postgres.canonical_json(evidence)).digest()


class VerifiedReview:
    """Use the exact sealed capture checked by the scheduled rehearsal."""

    def __init__(self, db, root, session, review):
        from . import rc1_daily

        review.require_automatic()
        self.frozen = rc1_daily.reviewed_day(db, root, session, review)
        self.directory = directory_digest(root)
        self.root = root
        self.pin = pending_pin(self.directory, review)


def check_releases(review, book):
    from . import rc1_dividend_resolution

    review.require_automatic()
    if review.releases:
        seconds = int(review.reference.split(":")[1])
        expected, used = rc1_dividend_resolution.confirmed(book.pending, review.witnesses, review.session, seconds)
        if expected != review.releases or used != review.witnesses:
            raise _invalid()
    rights = {r.notice.digest(): r.notice for r in book.pending}
    for event in review.releases:
        notice = rights.pop(event.origin, None)
        if (not notice or not notice.confirmed_price or event.security_id != notice.security_id
                or event.ex != notice.ex or event.known >= review.session or event.per_share != notice.total()):
            raise _invalid()


def _credit(connection, account, session, posting, items=()):
    from . import rc1_integrity

    if (posting.session != session or str(posting.account) != account or not posting.activity_id.strip()
            or posting.activity_id != posting.activity_id.strip()
            or connection.execute("SELECT 1 FROM stocker_sim.claims WHERE activity_id=%s",
                                  (posting.activity_id,)).fetchone()):
        raise _invalid()
    # A damaged mutable claim cannot undo a previously recorded payment.
    # The offline lock serializes writers. Identical prepared retries have
    # already returned their original evidence before reaching this point.
    if connection.execute("""
        SELECT 1 FROM stocker_sim.opening_actions a
        CROSS JOIN LATERAL jsonb_array_elements(a.evidence->'postings') AS p(item)
        WHERE (p.item->>'action_id')::uuid=%s::uuid OR p.item->>'activity_id'=%s LIMIT 1
    """, (posting.action_id, posting.activity_id)).fetchone():
        raise _invalid()
    # Same-day dividends can pay before this opening's evidence is inserted.
    fresh = any(item.provider_id == posting.action_id and isinstance(item.event, Dividend)
                and item.event.security_id == posting.security_id for item in items)
    can_round = fresh or rc1_integrity.roundable_dividend(connection, account, posting)
    updated = connection.execute("""
        UPDATE stocker_sim.claims SET activity_id=%s
        FROM (VALUES (%s::numeric)) AS credit(paid)
        WHERE action_id=%s AND security_id=%s AND payable<=%s AND activity_id IS NULL
        AND (amount=paid OR (ordinary_dividend AND %s AND paid=round(amount, 2) AND abs(amount-paid)<0.005))
    """, (posting.activity_id, posting.amount, posting.action_id, posting.security_id, session, can_round))
    if updated.rowcount != 1 or connection.execute("""
        UPDATE stocker_sim.cash SET balance=%s WHERE account AND balance + %s = %s
    """, (posting.balance, posting.amount, posting.balance)).rowcount != 1:
        raise _invalid()


def _saved(connection, key):
    return connection.execute("""
        SELECT session, events, evidence FROM stocker_sim.opening_actions WHERE plan_request_id=%s
    """, (key,)).fetchone()


def _tagged_review(connection, session, key):
    scheduled, published = connection.execute("""
        SELECT to_regclass('stocker_rebuild.rc1_rehearsal') IS NOT NULL,
               to_regclass('stocker_rebuild.rc1_publication') IS NOT NULL
    """).fetchone()
    if scheduled != published:
        raise _invalid()
    if not scheduled:
        return False
    return connection.execute("""
        SELECT 1 FROM stocker_rebuild.rc1_rehearsal
        WHERE session=%s AND request_id=%s AND (octet_length(review)<>32
            OR leader_marks IS DISTINCT FROM '{}'::jsonb OR leader_confirmation IS NOT NULL)
    """, (session, key)).fetchone() is not None


def require_prepared(connection, key, plan, securities=None):
    saved = _saved(connection, key)
    if not saved or not saved[2] or saved[0].isoformat() != plan["target_session"]:
        raise _invalid()
    if saved[2].get("account") != plan["action_account"] or saved[2].get("events") != saved[1]:
        raise _invalid()
    if securities is not None:
        targets = {r["security_id"]: saved[2]["listings"][r["security_id"]]
                   for k in ("renames", "split_changes") for r in saved[2].get(k, [])}
        for sid, target in (targets | saved[2].get("successors", {})).items():
            mark = securities.get(sid)
            if not mark or mark.ticker != target["ticker"] or mark.issuer_id != target["issuer_id"]:
                raise _invalid()
    events = v3_history._ACTIONS.validate_python(saved[1])
    if ("pending_review" in saved[2] or "terminal_pin" in saved[2]
            or any(isinstance(event, (Notice, Release)) for event in events)
            or "measurement_state" in plan and _tagged_review(connection, saved[0], key)):
        from . import rc1_integrity

        rc1_integrity.verify_current(connection, UUID(plan["action_account"]))
    return events


def _move(connection, item, balance, receipt, account, session):
    sid = item.event.security_id
    expected = Fraction(balance) * Fraction(item.event.ratio) if isinstance(item.event, Split) else 0
    if (not receipt or receipt.session != session or str(receipt.account) != account
            or receipt.security_id != sid or receipt.before != balance
            or bool(receipt.delivery) != isinstance(item.event, Conversion)
            or Fraction(receipt.after) != expected):
        raise _invalid()
    if connection.execute("""
        UPDATE stocker_sim.positions SET shares=%s WHERE security_id=%s AND shares=%s
    """, (receipt.after, sid, balance)).rowcount != 1:
        raise _invalid()


def _consideration(event, shares):
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            units, residual = event.delivery(shares)
    except ValueError:
        raise _invalid() from None
    if not units:
        raise _invalid()
    return units, residual


def _deliver(connection, event, balance, receipt, previous):
    units, residual = _consideration(event, Fraction(balance))
    delivery = receipt.delivery
    if delivery.security_id != event.delivered or delivery.shares != units or delivery.before != previous:
        raise _invalid()
    if previous is not None:
        updated = connection.execute("""
            UPDATE stocker_sim.positions SET shares=shares+%s
            WHERE security_id=%s AND shares=%s AND shares+%s=%s
        """, (units, event.delivered, previous, units, delivery.after))
        if updated.rowcount != 1:
            raise _invalid()
        return residual
    if delivery.after is not None:
        raise _invalid()
    if connection.execute("""
        INSERT INTO stocker_sim.positions VALUES (%s,%s)
        ON CONFLICT (security_id) DO UPDATE SET shares=excluded.shares
        WHERE stocker_sim.positions.shares=0
    """, (event.delivered, units)).rowcount != 1:
        raise _invalid()
    return residual


def _claim(connection, item, balance, residual):
    if balance:
        with localcontext() as ctx:
            ctx.prec = 64
            rate = item.event.per_share if isinstance(item.event, Dividend) else item.event.cash_per_share
            amount = (rate or Decimal(0)) * balance + residual
        if not amount:
            return
        connection.execute("""
            INSERT INTO stocker_sim.claims (action_id, security_id, amount, payable, ordinary_dividend)
            VALUES (%s,%s,%s,%s,%s)
        """, (item.provider_id, item.event.security_id, amount, item.payable, isinstance(item.event, Dividend)))


def _reserve(connection, identifier, key):
    if connection.execute("""
        INSERT INTO stocker_sim.action_ids VALUES (%s,%s) ON CONFLICT DO NOTHING
    """, (identifier, key)).rowcount != 1:
        raise _invalid()


def _request(account, digest, listings, postings, *, movements, reviews, renames, split_changes, distributions):
    # Keep the original request shape for journals without stock deliveries.
    request = dict(account=account, digest=digest,
                   reviews=[r.model_dump(mode="json", exclude_none=True) for r in reviews],
                   movements=[m.model_dump(mode="json", exclude_none=True) for m in movements],
                   listings={sid: r.model_dump(mode="json") for sid, r in listings.items()},
                   postings=[p.model_dump(mode="json") for p in postings])
    if renames:
        request["renames"] = [r.model_dump(mode="json") for r in renames]
    if split_changes:
        request["split_changes"] = [r.model_dump(mode="json") for r in split_changes]
    if distributions is not None:
        if distributions.listings != listings:
            raise PlanningRefused("RC1_DISTRIBUTION_DISCREPANCY", "Review the distribution scope")
        if (distributions.pending or distributions.releases) and (
                postings or movements or reviews or renames or split_changes):
            raise _invalid()
        request["distributions"] = distributions.model_dump(mode="json", exclude={"listings"})
    return request


def _matches(evidence, request):
    return (bool(evidence) and all((k in evidence) == (k in request)
                                   for k in ("renames", "split_changes", "distributions"))
            and all(evidence.get(k) == v for k, v in request.items()))


def prepare(connection, market, session: date, key: str, digest: str,
            listings: dict[str, v3_feed.Listing], postings: tuple[Posting, ...] = (),
            *, movements: tuple[Movement, ...] = (), reviews: tuple[v3_feed.ReviewedDeal, ...] = (),
            renames: tuple[v3_feed.Rename, ...] = (), distributions: v3_feed.DistributionReview | None = None,
            split_changes: tuple[v3_feed.SplitChange, ...] = (),
            expected_account: UUID | None = None, verified: VerifiedReview | None = None,
            terminal_pin: str | None = None):
    """Return the exact stock events to include in the next historical close."""
    with postgres.read_committed_transaction(connection):
        sentinel_checkpoints.lock_offline(connection)
        scales = {r.terms.security_id: r.terms.source_scale for r in reviews if isinstance(r.terms, Conversion)}
        plan = v3_cycle.approved(connection, session, key, digest, source_scales=scales)
        if isinstance(market, Capture):
            rc1_action_versions.verify(connection, session, market)
        account = plan.get("action_account")
        if not account or (expected_account is not None and str(expected_account) != account):
            raise _invalid()
        if "formation" in plan and distributions is None:
            raise _invalid()
        request = _request(account, digest, listings, postings, movements=movements, reviews=reviews,
                           renames=renames, split_changes=split_changes, distributions=distributions)
        if terminal_pin is not None:
            request["terminal_pin"] = terminal_pin
        pending = distributions.pending if distributions else ()
        releases = distributions.releases if distributions else ()
        if pending or releases:
            if (not isinstance(verified, VerifiedReview) or verified.frozen[1] is not market
                    or verified.pin != pending_pin(verified.directory, distributions)):
                raise _invalid()
        saved = _saved(connection, key)
        if saved:
            if not _matches(saved[2], request):
                raise _invalid()
            if saved[0] != session or saved[2].get("events") != saved[1]:
                raise _invalid()
            return require_prepared(connection, key, plan)

        book = Book.model_validate(plan["shadow_book"])
        balances = dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions WHERE shares>0"))
        scope = {v.security_id for v in (*book.holdings, *book.entries)}
        changed = {r.security_id: r.previous for r in renames}
        replaced = {r.security_id: r.previous for r in split_changes}
        previous = {}
        if "action_parent" in plan:
            prior = _saved(connection, plan["action_parent"])
            if not prior or prior[0] != book.session or not prior[2] or prior[2].get("account") != account:
                raise _invalid()
            previous = prior[2]["listings"] | prior[2].get("successors", {})
            for sid in listings.keys() & previous.keys():
                current = request["listings"][sid]
                old = previous[sid]
                if sid in replaced:
                    if (old != replaced[sid].model_dump(mode="json")
                            or any(other != sid and (r["asset_id"] == current["asset_id"]
                                                     or r["cusip"] == current["cusip"])
                                   for other, r in previous.items())):
                        raise _invalid()
                elif (old | {"session": str(session), "ticker": current["ticker"]} != current
                      or old["ticker"] != changed.get(sid, current["ticker"])):
                    raise _invalid()
        transitions = changed.keys() | replaced.keys()
        if not transitions <= (previous.keys() & listings.keys()) or BILL in transitions:
            raise _invalid()
        held = {lot.security_id for lot in book.holdings}
        funded = held - {e["security_id"] for e in plan.get("deferred", [])}
        if "formation" in plan and (balances or postings or movements):
            raise _invalid()
        if "formation" in plan or not plan["prior_exposure"]:
            funded.clear()
        if balances.keys() - {BILL} != funded:
            raise _invalid()
        if BILL in balances:
            scope.add(BILL)
        if (scope != listings.keys() or balances.keys() - scope
                or BILL in listings and listings[BILL].ticker != BILL):
            raise _invalid()
        for lot in (*book.holdings, *book.entries):
            listing = listings[lot.security_id]
            if (listing.issuer_id != lot.issuer_id or changed.get(lot.security_id, listing.ticker)
                    != plan["action_tickers"][lot.security_id]
                    or lot.security_id == BILL):
                raise _invalid()
        if distributions is None:
            items = v3_feed.observe(market, session, listings, reviews, renames=renames, split_changes=split_changes)
        else:
            items = v3_feed.reviewed(market, session, distributions, reviews,
                                     renames=renames, split_changes=split_changes)
        if isinstance(market, Capture) and (versions := rc1_action_versions.dividend_versions(market, items)):
            request["dividend_versions"] = versions
        if pending or releases:
            check_releases(distributions, book)
            if releases:
                from . import rc1_dividend_approvals

                stamp = int(distributions.reference.split(":")[1])
                approved = rc1_dividend_approvals.releases(verified.root, session, book.pending, stamp)
                if approved != (releases, distributions.witnesses):
                    raise _invalid()
            positions = {n.security_id: decimal_text(balances.get(n.security_id, Decimal(0))) for n in pending}
            request["pending_review"] = dict(directory=verified.directory, positions=positions)
            for notice in pending:
                for source in notice.sources:
                    _reserve(connection, source.provider_id, key)
        for rename in renames:
            _reserve(connection, rename.provider_id, key)
        successors = {}
        for review in reviews:
            event = review.terms
            if not isinstance(event, Conversion):
                continue
            lots = [h for h in book.holdings if h.security_id == event.security_id]
            if event.delivered in listings:
                if (event.security_id not in funded or event.delivered not in funded
                        or any(h.exit_reason for h in book.holdings if h.security_id == event.delivered)):
                    raise _invalid()
            if (event.delivered == BILL or event.security_id == BILL or plan["resize_snapshot"] is not None
                    or any(h.exit_reason for h in lots)
                    or any(r["security_id"] == event.security_id for r in plan.get("deferred", []))):
                raise _invalid()
            if lots:
                _consideration(event, sum(Fraction(h.shares) for h in lots))
                successors[event.delivered] = review.successor.model_dump(mode="json")
        request["successors"] = successors
        remaining = {move.action_id: move for move in movements}
        if len(remaining) != len(movements):
            raise _invalid()
        for item in items:
            _reserve(connection, item.provider_id, key)
            balance = balances.get(item.event.security_id)
            if isinstance(item.event, CashDeal) and item.event.security_id == BILL:
                raise _invalid()
            residual = Decimal(0)
            if balance and not isinstance(item.event, Dividend):
                receipt = remaining.pop(item.provider_id, None)
                _move(connection, item, balance, receipt, account, session)
                if isinstance(item.event, Conversion):
                    residual = _deliver(connection, item.event, balance, receipt, balances.get(item.event.delivered))
            if not isinstance(item.event, Split):
                _claim(connection, item, balance, residual)
        if remaining:
            raise _invalid()
        for posting in postings:
            _credit(connection, account, session, posting, items)
        events = tuple(i.event for i in items if i.event.security_id != BILL) + pending + releases
        records = [e.model_dump(mode="json") for e in events]
        request["events"] = records
        request["terms"] = [dict(action=str(i.provider_id), payable=str(i.payable) if i.payable else None,
                                 event=i.event.model_dump(mode="json"), acquisition=i.acquisition) for i in items]
        connection.execute("""
            INSERT INTO stocker_sim.opening_actions (plan_request_id, session, events, evidence)
            VALUES (%s,%s,%s,%s)
        """, (key, session, Jsonb(records), Jsonb(request)))
        return events
