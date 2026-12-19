"""Check the offline simulator against its own transaction evidence. Never repair it."""

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
import json
from typing import NamedTuple
from uuid import UUID

from . import execution, postgres, rc1_collect, rc1_leaders, v3_batch, v3_cycle, v3_feed, v3_posting
from .planning import Contract, PlanningRefused, Session, closing_calendar, decimal_text
from .v3_actions import CashDeal, Dividend, Split
from .v3_allocation import BILL
from .v3_distributions import Conversion
from .wealth_v3 import Book


def _invalid():
    return PlanningRefused("RC1_RESTART_CONFLICT", "Check the original simulator receipts and balances")


class _Term(Contract):
    action: UUID
    event: Dividend | CashDeal | Conversion | Split
    payable: Session | None
    acquisition: str | None = None

    @property
    def ordinary_dividend(self) -> bool | None:
        """A missing field spans both sides of the claim-flag migration."""
        if not isinstance(self.event, Dividend):
            return False
        if "acquisition" not in self.model_fields_set:
            return None
        return self.acquisition is None


def verify_terms(evidence, observations):
    """Compare the original capture with the ordered journal, including older untyped claims."""
    terms = (_Term.model_validate(raw) for raw in evidence["terms"])
    stored = tuple(v3_feed.Evidence(t.event, t.action, t.payable, t.acquisition) for t in terms)
    if stored != observations:
        raise _invalid()


def roundable_dividend(connection, account, posting):
    """Check a later credit against the registered opening's frozen terms."""
    row = connection.execute("""
        SELECT c.payable, a.evidence->'terms'
        FROM stocker_sim.claims c JOIN stocker_sim.action_ids i USING (action_id)
        JOIN stocker_sim.opening_actions a USING (plan_request_id)
        WHERE c.action_id=%s AND c.amount<>%s AND a.evidence->>'account'=%s
    """, (posting.action_id, posting.amount, account)).fetchone()
    if not row:
        return False
    try:
        terms = [_Term.model_validate(raw) for raw in row[1]]
    except (TypeError, ValueError):
        return False
    matches = [term for term in terms if term.action == posting.action_id]
    if len(matches) != 1:
        return False
    term = matches[0]
    return (term.ordinary_dividend is True and term.event.source == str(posting.action_id)
            and term.event.security_id == posting.security_id and term.payable == row[0])


class _Claim(NamedTuple):
    security: str
    amount: Decimal
    payable: date
    ordinary: bool | None
    activity: str | None = None


def _reviewed_deals(day, evidence, sources, positions):
    deals = {sid: t.event for sid, t in sources.items() if isinstance(t.event, (CashDeal, Conversion))}
    successors = evidence.get("successors", {})
    targets = set()
    for raw in evidence.get("reviews", []):
        review = v3_feed.ReviewedDeal.model_validate(raw)
        event = review.terms
        if (event.security_id == BILL or not review.reference.strip() or review.effective != day
                or deals.pop(event.security_id, None) != event):
            raise _invalid()
        if isinstance(event, Conversion):
            target = review.successor
            sid = event.delivered
            if (not target or target.session != day or target.issuer_id != event.issuer_id
                    or sid == BILL or sid in sources or sid in targets):
                raise _invalid()
            listing = target.model_dump(mode="json")
            if sid in evidence["listings"] and evidence["listings"][sid] != listing:
                raise _invalid()
            # A pending, unheld source can lack a saved successor. A delivery cannot.
            if (positions.get(event.security_id) or sid in successors) and successors.get(sid) != listing:
                raise _invalid()
            targets.add(sid)
        elif review.successor is not None:
            raise _invalid()
    if deals or successors.keys() - targets:
        raise _invalid()


def _reviewed_splits(day, evidence, sources, previous):
    splits = {sid: t for sid, t in sources.items() if isinstance(t.event, Split)}
    for raw in evidence.get("split_changes", []):
        change = v3_feed.SplitChange.model_validate(raw)
        sid = change.security_id
        term = splits.pop(sid, None)
        if (sid == BILL or not term or not change.reference.strip()
                or term.action != change.provider_id or term.event.ratio != change.ratio
                or change.current.session != day or change.previous.session >= day
                or change.current.model_dump(mode="json") != evidence["listings"].get(sid)
                or change.previous.model_dump(mode="json") != previous.get(sid)):
            raise _invalid()
    for sid in splits.keys() & previous.keys():
        if any(previous[sid][field] != evidence["listings"][sid][field] for field in ("asset_id", "cusip")):
            raise _invalid()


class _Claims:
    """Rebuild entitlements independently of the mutable simulator claim rows."""

    def __init__(self, db):
        self.db = db
        self.registered = dict(db.execute("SELECT action_id, plan_request_id FROM stocker_sim.action_ids"))
        self.expected: dict[UUID, _Claim] = {}
        self.paid: set[str] = set()
        self.listings = {}

    def _pending(self, review, key, evidence, positions, pin):
        """Check the original review against independent pre-opening fills and approved rights."""
        record = evidence.get("pending_review")
        if (not isinstance(record, dict) or record.keys() != {"directory", "positions"}
                or pin != v3_posting.pending_pin(record["directory"], review)
                or any(evidence.get(k) for k in ("postings", "movements", "reviews", "renames", "split_changes"))):
            raise _invalid()
        expected = {}
        for notice in review.pending:
            sid = notice.security_id
            expected[sid] = decimal_text(positions.get(sid, Decimal(0)))
            for source in notice.sources:
                if self.registered.pop(source.provider_id, None) != key:
                    raise _invalid()
        if record["positions"] != expected:
            raise _invalid()
        if review.releases:
            plan = v3_cycle.approved(self.db, review.session, key, evidence["digest"])
            if plan["action_account"] != evidence["account"]:
                raise _invalid()
            v3_posting.check_releases(review, Book.model_validate(plan["shadow_book"]))

    def opening(self, day, key, evidence, events, positions, *, scheduled, pin=None):
        for rename in evidence.get("renames", []):
            if self.registered.pop(UUID(rename["provider_id"]), None) != key:
                raise _invalid()
        terms = [_Term.model_validate(t) for t in evidence["terms"]]
        # Stock events omit BIL and carry no payable date. Recheck the
        # independent review even if a claim agrees with a damaged term.
        grouped = set()
        extra = ()
        if scheduled or "distributions" in evidence:
            try:
                review = v3_feed.DistributionReview.model_validate(
                    {**evidence["distributions"], "listings": evidence["listings"]})
                review.compare(day, terms)
                grouped = {sid for sid, value in review.ordinary.items() if isinstance(value, tuple)}
                extra = review.pending + review.releases
                if extra:
                    if not scheduled:
                        raise _invalid()
                    self._pending(review, key, evidence, positions, pin)
            except (KeyError, TypeError, ValueError):
                raise _invalid() from None
        # A tagged pin on the separate rehearsal survives erasure of the entire release row.
        if not extra and ("pending_review" in evidence or pin is not None and len(pin) != 32):
            raise _invalid()
        # Deal and split validation only need a representative per source.
        # Keep every reviewed dividend for the individual entitlements below.
        sources = {}
        if any(rename["security_id"] in grouped for rename in evidence.get("renames", [])):
            raise _invalid()
        for term in terms:
            sid = term.event.security_id
            if sid in grouped:
                if term.ordinary_dividend is not True:
                    raise _invalid()
            elif sid in sources:
                raise _invalid()
            sources.setdefault(sid, term)
        expected = [t.event for t in terms if t.event.security_id != BILL]
        if events != evidence["events"] or events != [e.model_dump(mode="json") for e in (*expected, *extra)]:
            raise _invalid()
        _reviewed_deals(day, evidence, sources, positions)
        _reviewed_splits(day, evidence, sources, self.listings)
        self.listings = evidence["listings"] | evidence.get("successors", {})
        required = {}
        for term in terms:
            event = term.event
            if not term.action.int or self.registered.pop(term.action, None) != key:
                raise _invalid()
            shares = positions.get(event.security_id)
            if isinstance(event, Split):
                if term.payable is not None or event.ratio == 1:
                    raise _invalid()
                if shares:
                    required[term.action] = event, None
                continue
            ordinary = isinstance(event, Dividend)
            if (not term.payable or term.payable < day or ordinary and event.source != str(term.action)):
                raise _invalid()
            if not shares:
                continue
            rate = event.per_share if ordinary else event.cash_per_share
            amount = shares * (rate or Decimal(0))
            units = None
            if isinstance(event, Conversion):
                units, residual = v3_posting._consideration(event, Fraction(shares))
                amount += residual
            if not ordinary:
                required[term.action] = event, units
            if amount:
                self.expected[term.action] = _Claim(event.security_id, amount, term.payable, term.ordinary_dividend)
        return required

    def settle(self, posting):
        claim = self.expected.get(posting.action_id)
        activity = posting.activity_id
        if (not claim or claim.activity is not None or posting.security_id != claim.security
                or posting.session < claim.payable or not activity.strip()
                or activity.strip() != activity or activity in self.paid):
            raise _invalid()
        # As in _credit, permit a unique nearest cent only on an ordinary dividend.
        if posting.amount != claim.amount and not (
            claim.ordinary is True and posting.amount == round(claim.amount, 2)
            and abs(posting.amount - claim.amount) < Decimal("0.005")
        ):
            raise _invalid()
        self.expected[posting.action_id] = claim._replace(activity=activity)
        self.paid.add(activity)

    def check(self, db):
        rows = db.execute("""
            SELECT action_id, security_id, amount, payable, ordinary_dividend, activity_id FROM stocker_sim.claims
        """)
        saved = {key: _Claim(*values) for key, *values in rows}
        for key, claim in self.expected.items():
            # Either flag was possible before #812. Neither authorizes rounding.
            if claim.ordinary is None and key in saved:
                saved[key] = saved[key]._replace(ordinary=None)
        if self.registered or self.expected != saved:
            raise _invalid()


def _settled(evidence, day, account, positions, cash, claims, required):
    # Use the posted amount, which can differ from the gross dividend claim.
    for record in evidence["postings"]:
        posting = v3_posting.Posting.model_validate(record)
        claims.settle(posting)
        cash += posting.amount
        if (posting.account, posting.session, posting.balance) != (account, day, cash):
            raise _invalid()
    # Use pre-opening balances for every source and successor, independent of receipt order.
    changes = {}
    for record in evidence["movements"]:
        move = v3_posting.Movement.model_validate(record)
        event, units = required.pop(move.action_id, (None, None))
        if (not event or move.security_id != event.security_id or move.account != account
                or move.session != day or move.before != positions.get(move.security_id)):
            raise _invalid()
        after = Fraction(move.before) * Fraction(event.ratio) if isinstance(event, Split) else 0
        if Fraction(move.after) != after or bool(move.delivery) != isinstance(event, Conversion):
            raise _invalid()
        changes[move.security_id] = move.after
        delivery = move.delivery
        if delivery:
            previous = positions.get(event.delivered) or None
            if (delivery.security_id != event.delivered or delivery.shares != units
                    or delivery.before != previous or delivery.after != (previous + units if previous else None)):
                raise _invalid()
            changes[event.delivered] = delivery.after if previous else delivery.shares
    if required:
        raise _invalid()
    positions.update(changes)
    return cash


def _orders(db, day, key, digest, frozen, pending):
    if frozen is None and pending:
        return []
    if frozen == dict(status="no_trade", plan_request_id=key, target_session=str(day)):
        return []
    expected, receipts = v3_batch._read(db, day, key, digest, frozen)
    if not pending and len(receipts) != len(expected):
        raise _invalid()
    return list(zip(expected[:len(receipts)], receipts, strict=True))


def _bill(db, session, capture):
    panel = rc1_collect.latest(db)
    if not panel:
        raise _invalid()
    _, state = rc1_collect.restore(db, panel)
    if panel[0] == session and panel[3] == capture:
        return state.bill
    # Collection replaces the panel before a direct projection can be retried.
    if (panel[0] == closing_calendar(session).next_session(session).date()
            and state.previous_bill and state.previous_bill[0] == capture.hex()):
        return state.previous_bill[1]
    raise _invalid()


def _mark(db, session, key, bill, cash, positions, panel):
    from .rc1_project import closing_equity

    row = db.execute(f"""
        SELECT e.equity, c.frozen_input->>'snapshot', p.capture
        FROM stocker_rebuild.rc1_publication p JOIN {postgres.TABLE} c USING (request_id)
        JOIN stocker_sim.closing_equity e ON (e.plan_request_id, e.session) = (p.request_id, p.session)
        WHERE p.request_id=%s AND p.session=%s
    """, (key, session)).fetchone()
    if not row or v3_cycle._request_id(row[1].encode()) != key:
        raise _invalid()
    equity, snapshot, capture = row
    market = json.loads(snapshot)["market"]["securities"]
    held = {sid: shares for sid, shares in positions.items() if shares}
    if BILL in held and bill is None:
        bill = _bill(db, session, capture) if panel is None else panel.bill(db, session, capture)
    marks = {sid: Decimal(market[sid]["raw_close"]) for sid in held if sid in market}
    if closing_equity(cash, held.items(), marks, bill) != equity:
        raise _invalid()
    return equity


def verify_current(db, account=None, *, publication=None, panel: rc1_collect.CurrentPanel | None = None):
    """Check under the offline lock or a read-only report snapshot, even on a retry."""
    latest = db.execute("""
        SELECT session, request_id, account FROM stocker_rebuild.rc1_publication ORDER BY session DESC LIMIT 1
    """).fetchone()
    if not latest:
        if publication is not None:
            return None  # An independent historical fixture with no RC1 publications.
        if db.execute("""SELECT 1 FROM stocker_sim.claims UNION ALL SELECT 1 FROM stocker_sim.action_ids
                         UNION ALL SELECT 1 FROM stocker_sim.opening_actions LIMIT 1""").fetchone():
            raise _invalid()
        return
    last, head, owner = latest
    if (account is not None and account != owner) or (publication is not None and publication != (head, last)):
        raise _invalid()
    try:
        return _replay(db, owner, last, head, panel=panel)
    except PlanningRefused:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, OSError, EOFError):
        # Damaged stored evidence must block the evening without exposing its contents.
        raise _invalid() from None


def verify(db, account, last, bill):
    """Verify a scheduled rehearsal and its last published mark on restart or backup."""
    head, = db.execute("SELECT request_id FROM stocker_rebuild.rc1_publication WHERE session=%s", (last,)).fetchone()
    _replay(db, account, last, head, bill, scheduled=True)


def _replay(db, account, last, head, bill=None, *, scheduled=False, panel=None):
    """Check each fill at its own opening, before later trades or corporate actions."""
    cash, seed_equity, snapshot = db.execute(f"""
        SELECT p.seed, e.equity, c.frozen_input->>'snapshot'
        FROM stocker_rebuild.rc1_publication p JOIN {postgres.TABLE} c USING (request_id)
        JOIN stocker_sim.closing_equity e ON e.plan_request_id=p.request_id
        WHERE p.seed IS NOT NULL
    """).fetchone()
    origin = json.loads(snapshot)
    if cash != seed_equity or cash != Decimal((origin.get("formation") or origin["prior"])["cash"]):
        raise _invalid()
    claims = _Claims(db)
    fills = {oid: values for oid, *values in db.execute("""
        SELECT client_order_id, security_id, shares, price, notional, proceeds FROM stocker_sim.fills
    """)}
    rejected = {oid: values for oid, *values in db.execute("""
        SELECT client_order_id, security_id, shares, notional, reason FROM stocker_sim.rejections
    """)}
    registered = {oid for oid, in db.execute("SELECT client_order_id FROM stocker_sim.order_ids")}
    if registered != fills.keys() | rejected.keys() or fills.keys() & rejected.keys():
        raise _invalid()

    openings = db.execute(f"""
        SELECT a.session, a.plan_request_id, p.plan_digest, a.evidence, f.result, a.events,
               r.plan_digest, p.account, r.review, r.input_digest, r.leader_marks, r.leader_confirmation
        FROM stocker_sim.opening_actions a
        FULL JOIN stocker_rebuild.rc1_rehearsal r ON (a.plan_request_id,a.session)=(r.request_id,r.session)
        LEFT JOIN stocker_rebuild.rc1_publication p ON p.request_id=a.plan_request_id
        LEFT JOIN {execution.PREFLIGHT} f ON (f.plan_request_id,f.target_session)=(a.plan_request_id,a.session)
        ORDER BY a.session
    """)
    positions = {}
    observed = 0
    pending = False
    with localcontext() as ctx:
        ctx.prec = 64
        for day, key, digest, evidence, frozen, events, rehearsed, owner, pin, inputs, marks, confirmation in openings:
            # Direct RC1 projections can use a manually prepared opening. Recovery
            # requires the stronger scheduled rehearsal record for every opening.
            if (owner != account or not evidence or evidence["account"] != str(account)
                    or evidence["digest"] != digest or ((scheduled or rehearsed is not None) and rehearsed != digest)):
                raise _invalid()
            pending = day > last
            # Published legacy observations have no separate terminal proof.
            if "terminal_pin" in evidence or pending and rehearsed is not None:
                rc1_leaders.verify_terminal(evidence, pin, inputs, marks, confirmation)
            if pending:
                if key != head:
                    raise _invalid()
                # A staged successor can have postings and fills after the published mark.
                equity = _mark(db, last, head, bill, cash, positions, panel)
            required = claims.opening(day, key, evidence, events, positions, scheduled=rehearsed is not None, pin=pin)
            cash = _settled(evidence, day, account, positions, cash, claims, required)
            for order, receipt in _orders(db, day, key, digest, frozen, pending):
                observed += 1
                oid, status = order["client_order_id"], receipt["status"]
                fill = fills.pop(oid, None)
                if not fill:
                    refusal = rejected.pop(oid, None)
                    if not pending or status == "reconciled":
                        raise _invalid()
                    expected = [order["security_id"], Decimal(order["shares"]) if "shares" in order else None,
                                Decimal(order["notional"]) if "notional" in order else None]
                    if refusal and refusal[:3] != expected:
                        raise _invalid()
                    if status == "blocked" and (not refusal or refusal[3] != receipt.get("reason")):
                        raise _invalid()
                    continue
                sid, shares, _, notional, proceeds = fill
                cash += proceeds if proceeds else -notional
                positions[sid] = positions.get(sid, 0) + (shares if notional else -shares)
                expected = v3_batch._fill_receipt(order, (*fill, positions[sid]))
                # A crash can leave a durable fill before reconciliation. Never resolve it here.
                if receipt != expected and not (pending and status == "unknown"):
                    raise _invalid()
        if not pending:
            equity = _mark(db, last, head, bill, cash, positions, panel)
    claims.check(db)
    if (fills or rejected or db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() != (observed,)
            or db.execute("SELECT balance FROM stocker_sim.cash").fetchall() != [(cash,)]
            or dict(db.execute("SELECT security_id, shares FROM stocker_sim.positions")) != positions):
        raise _invalid()
    return equity
