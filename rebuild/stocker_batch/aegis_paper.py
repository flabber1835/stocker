"""Aegis Max formation and explicitly authorized daily PAPER continuations."""

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from time import sleep
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import re
from uuid import UUID

from . import aegis_max, aegis_max_execution, disputes, execution, paper_coordination, rc1_admission, rc1_approval
from . import rc1_auto_open, rc1_budget, rc1_fractional_power, rc1_paper_check, rc1_posted, rc1_preview
from . import rc1_reconcile, rc1_supervised, rc1_targets, testudo, testudo_account, testudo_engine, testudo_execution
from . import aegis_observation, paper_morning, paper_orders, testudo_inventory, testudo_rehearsal, v3_broker
from . import aegis_continuation as continuation, aegis_delivery, testudo_posted
from . import aegis_payments
from .alpaca_paper import PaperReadBlocked
from .planning import closing_calendar, decimal_text
from .postgres import canonical_json
from .testudo_scaling import Mark
from .v3_allocation import BILL
from .wealth_v3 import Market


@dataclass(frozen=True, repr=False)
class Close:
    reading: aegis_max.Reading
    portfolio: testudo.Portfolio
    market: Market
    marks: dict[str, Mark]
    instruments: dict
    nav: Decimal
    lineage: str
    parent: str
    receipt: str
    notices: tuple[aegis_delivery.Notice, ...] = ()
    dividends: tuple[aegis_payments.Dividend, ...] = ()
    supplements: tuple[dict, ...] = ()


@dataclass(frozen=True, repr=False)
class Mandate:
    paper: UUID
    bill: UUID
    first: date
    last: date
    cash: Decimal
    recurring: bool = False


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PAPER_HELD")


def _seal(mandate, close):
    """Bind the source independently of its cached status and the offline rehearsal."""
    r = close.reading
    material = dict(reading=asdict(r) | dict(session=str(r.session), next_open=str(r.next_open)),
                    lineage=close.lineage, parent=close.parent, receipt=close.receipt,
                    portfolio=close.portfolio.model_dump(mode="json"), market=close.market.model_dump(mode="json"),
                    nav=str(close.nav), marks={k: m.model_dump(mode="json") for k, m in close.marks.items()},
                    instruments={k: [a.model_dump(mode="json"), d.model_dump(mode="json"), str(s)]
                                 for k, (a, d, s) in close.instruments.items()},
                    account=str(mandate.paper), bill=str(mandate.bill), cash=decimal_text(mandate.cash))
    if mandate.recurring:
        material.update(aegis_series=continuation.series(mandate),
                        notices=[n.model_dump(mode="json") for n in close.notices])
        if close.dividends:
            material["distributions"] = [d.model_dump(mode="json") for d in close.dividends]
        if close.supplements:
            from . import rc1_actions
            material["supplements"] = sorted(rc1_actions.fingerprint("cash_dividends", r) for r in close.supplements)
    return sha256(b"aegis-max-paper-formation/1\0" + canonical_json(material)).hexdigest()


def _authority(db, client, mandate, authorize, close, collector):
    _require(type(mandate) is Mandate and type(close) is Close and type(collector) is str and collector
             and type(mandate.recurring) is bool and mandate.first <= close.reading.next_open <= mandate.last
             and (mandate.first < mandate.last if mandate.recurring else mandate.first == mandate.last)
             and mandate.paper.int and mandate.bill.int and mandate.paper != mandate.bill
             and isinstance(mandate.cash, Decimal) and mandate.cash.is_finite() and mandate.cash > 0
             and close.marks[BILL].asset_id == mandate.bill and close.reading.voters == aegis_max.SEATS
             and 0 <= close.reading.affected <= close.reading.voters
             and all(re.fullmatch("[0-9a-f]{64}", v) for v in (close.lineage, close.parent, close.receipt))
             and close.lineage != close.parent
             and closing_calendar(mandate.first).is_session(mandate.first)
             and closing_calendar(close.reading.next_open).previous_session(
                 close.reading.next_open).date() == close.reading.session)
    seal = _seal(mandate, close)

    def guard():
        # Only this pre-transport hold releases an unsubmitted claim.
        if client.account_id != mandate.paper or authorize(db) != mandate or _seal(mandate, close) != seal:
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    guard()
    return seal, guard


def _issuers(terms, market):
    """Verify current issuer admission against any earlier CIK in the shadow book."""
    from . import aegis_succession

    resolved = rc1_admission.validate(terms)
    purchases = rc1_admission._new(terms["account"], terms["legs"])
    expected = set(purchases) | (rc1_admission._equities(terms["account"]) if purchases else set())
    _require(expected == resolved.keys() and len(set(resolved.values())) == len(resolved))
    previous = {row.ticker: (sid, row.issuer_id) for sid, row in market.securities.items()}
    links = []
    for ticker, current in sorted(resolved.items()):
        sid, historical = previous[ticker]
        if historical.startswith("SEC_CIK:"):
            raw = historical.removeprefix("SEC_CIK:")
            _require(re.fullmatch("[0-9]{1,10}", raw) and int(raw) > 0)
            link = aegis_succession.check(terms, sid, ticker, historical, current)
            if link:
                links.append(link)
    if links:
        terms["issuer_succession"] = links[0] if len(links) == 1 else links


def _rounding(terms, cash, buying_power):
    buys = {leg["symbol"]: Decimal(leg["notional"]) for leg in terms["legs"] if "notional" in leg}
    # The later native read may move within the permitted dollar of cash.
    # Keep already well-buffered historical plans (including formation) identical.
    limit = min(cash - 1, buying_power)
    if (len(buys) > 1 and (len(terms["legs"]) > len(buys)
                          or sum(buys.values()) + rc1_posted.rounding_buffer(buys, limit) > limit)):
        terms["aegis_rounding"] = "gross/1"


def _proposal(mandate, close, verified, seal, parent):
    account = verified.account
    day, prior = close.reading.next_open, verified.prior_exposure
    _require(account.account == mandate.paper and account.assets[BILL] == mandate.bill and account.session == day)
    first = day == mandate.first
    if first:
        _require(parent is None and account.cash == account.prior_equity == mandate.cash
                 and not account.balances and prior is None
                 and account.fractional_history is None and account.cash_review is None and not account.max_rights)
    else:
        _require(mandate.recurring and prior is not None)
        previous = continuation.parent(mandate, close, parent)
        if close.notices:
            aegis_delivery.verify_rights(account, close, parent)
        else:
            aegis_payments.verify_rights(account, close, parent)
    testudo_execution._power(account, verified.multiplier, verified.buying_power)
    portfolio = testudo.Portfolio.model_validate_json(close.portfolio.model_dump_json())
    market = Market.model_validate_json(close.market.model_dump_json())
    marks = {sid: Mark.model_validate(mark) for sid, mark in close.marks.items()}
    target = aegis_max_execution._decision(close.reading, portfolio, prior)
    with localcontext() as ctx:
        ctx.prec = 64
        testudo_execution._validate_book(portfolio, day, market, marks, account, close.nav, max_episodes=True)
        sizing = account
        if close.notices or account.max_delivery:
            _require(not first and mandate.recurring and account.max_delivery is not None
                     and close.notices == (account.max_delivery.notice,) and target == prior
                     and not portfolio.band and not portfolio.book.entries)
            sizing = aegis_delivery.before(account)
        terms = aegis_max_execution._terms(portfolio, sizing, marks, close.nav, prior, target)
        if account.max_delivery:
            _require(not terms["legs"] and not terms.get("fractional_residuals") and "funding" not in terms)
    terms.update(aegis_paper="formation/1" if first else "continuation/1",
                 testudo_origin=seal, request_id=close.lineage,
                 predecessor=close.parent, session=str(day), exposure=decimal_text(target),
                 account=account.model_dump(mode="json"), multiplier=str(verified.multiplier),
                 buying_power=str(verified.buying_power),
                 valuation=dict(source="prior-close-v1", session=str(close.reading.session), capture=close.receipt))
    if mandate.recurring:
        terms.update(aegis_series=continuation.series(mandate))
    if not first:
        terms.update(aegis_parent=previous)
        testudo_posted.attach(terms)
    rc1_admission.admit(terms, close.instruments, {}, set())
    _require(not terms.get("issuer_admission", {}).get("withheld"))
    if mandate.recurring:
        _rounding(terms, account.cash, verified.buying_power)
    _issuers(terms, market)
    selected = rc1_preview._compile(terms, bind_account=False)
    _require("deficits" not in terms and rc1_posted.active(selected) == bool(selected.plan.buys)
             and (not first or not selected.plan.exits and selected.plan.buys))
    return selected.saved


def _formation(mandate, close, verified, seal):
    return _proposal(mandate, close, verified, seal, None)


@dataclass(frozen=True, repr=False)
class Projection:
    collector: str
    mandate: Mandate
    close: Close
    verified: testudo_account.Verified
    seal: str
    initial: bytes | None = None

    def _check(self, day, account):
        _require(self is testudo_engine._active.get() and account == self.verified.account
                 and day == self.close.reading.session and self.seal == _seal(self.mandate, self.close))

    def before_observation(self, day, account, parent):
        """Use the just-built preview only before the independent broker sweep."""
        self._check(day, account)
        saved = json.loads(self.initial)
        terms = saved["proposal"]
        prior = continuation.parent(self.mandate, self.close, parent) if parent is not None else None
        _require(terms["account"] == account.model_dump(mode="json")
                 and terms.get("aegis_parent") == prior)
        return saved

    def read(self, day, account, parent):
        self._check(day, account)
        return _proposal(self.mandate, self.close, self.verified, self.seal, parent)


def preflight(db, client, mandate, authorize, close, collector):
    """Read-only inspection between the close and open. Never activate a projection."""
    seal, guard = _authority(db, client, mandate, authorize, close, collector)
    day, prior = close.reading.next_open, close.reading.session
    _require(not disputes.paper_held(db, db, day))
    with rc1_budget.limited(client), rc1_paper_check.planning_guard(collector, day):
        testudo_rehearsal._clock(client, prior, day)
        if day != mandate.first:
            verified, parent = continuation.observe(db, client, mandate, close, preflight=True)
            saved = _proposal(mandate, close, verified, seal, parent)
            testudo_rehearsal._clock(client, prior, day)
            guard()
            plan = saved["plan"]
            return dict(status="ready", opening=str(day), exposure=saved["proposal"]["exposure"],
                        sales=len(plan["exits"]), proposed=len(plan["buys"]))
        _require(not rc1_approval._journal(db, mandate.paper))
        actual = testudo_rehearsal._account(client, mandate.paper)
        rc1_fractional_power._check_power(actual)
        account = rc1_targets.Account(
            account=mandate.paper, session=str(day), price_session=str(prior), balances={},
            cash=str(actual.cash), prior_equity=str(actual.last_equity),
            assets={m.symbol: m.asset_id for m in close.marks.values()},
            quotes={m.symbol: str(m.raw_close) for m in close.marks.values()})
        account = testudo_account._inventory(client, account, mandate.paper, mandate.bill)
        rc1_paper_check.verify_assets(client, account)
        verified = testudo_account.Verified(account, actual.multiplier, actual.buying_power, None)
        saved = _formation(mandate, close, verified, seal)
        if paper_morning.utcnow().astimezone(paper_orders.MARKET_ZONE).date() == day:
            observed = v3_broker.observe(client, mandate.paper, day)
            _require(not observed.activity and not observed.positions and observed.cash == actual.cash)
        _require(actual == testudo_rehearsal._account(client, mandate.paper))
        testudo_rehearsal._clock(client, prior, day)
        guard()
    proposal = saved["proposal"]
    buys = {leg["symbol"]: Decimal(leg["notional"]) for leg in proposal["legs"]}
    decisions = rc1_posted._decisions(proposal, buys, actual.cash, actual.buying_power)
    purchases = sum(row["notional"] != "0" for row in decisions)
    return dict(status="ready", opening=str(day), exposure=saved["proposal"]["exposure"],
                purchases=purchases, **({"proposed": len(buys)} if purchases != len(buys) else {}))


def _payments(result, account):
    """A verified opening can still have explicitly outstanding payments."""
    if account.max_rights:
        result["pending_payments"] = len(account.max_rights)
        result["earliest_payment"] = str(min(right.payable for right in account.max_rights))
    return result


def _existing(db, client, mandate, close, seal, approval, *, lookup=False, held=False):
    day, key = close.reading.next_open, approval.approval_id
    selected = rc1_approval.load(db, mandate.paper, day, key)
    terms = selected.saved["proposal"]
    _require(terms.get("aegis_paper") == ("formation/1" if day == mandate.first else "continuation/1")
             and terms.get("aegis_series") == (continuation.series(mandate) if mandate.recurring else None)
             and terms.get("testudo_origin") == seal
             and terms.get("request_id") == close.lineage and terms.get("predecessor") == close.parent
             and selected.saved["reviewed_close"] == str(close.reading.session)
             and terms["account"]["assets"][BILL] == str(mandate.bill)
             and terms["valuation"]["capture"] == close.receipt)
    row = db.execute(f"""
        SELECT isfinite(rc1_verified_at) FROM {paper_coordination.APPROVALS}
        WHERE approval_id=%s AND rc1_review IS NULL AND rc1_cash_digest IS NULL
    """, (key,)).fetchone()
    account = rc1_targets.Account.model_validate(terms["account"])
    if held:
        _require(lookup and row == (None,))
        return aegis_observation.inspect_claim(db, client, selected, key)
    if row == (True,):
        _require(rc1_approval._journal(db, mandate.paper) and not disputes.paper_held(db, db, day))
        # Re-entry is verification only. Preserve the attestation even on a fresh discrepancy.
        count, _ = rc1_supervised._progress(db, client, account, selected, key, final=True)
        result = dict(status="verified", opening=str(day), **({"filled": count} if lookup else {}))
        return _payments(result, account)
    _require(lookup and row == (None,))
    digest = selected.saved["preview_digest"]
    found = None
    oid = execution.outstanding_order_id(db, "")
    if oid is not None:
        _require(paper_coordination.has_claims(db, (oid,), key))
        found = rc1_supervised.run(db, client, "recover", day, digest)
        if found["status"] != "reconciled":
            return found
    # A process can stop between the final receipt and its account-level attestation.
    bound, pending = rc1_approval.journal_state(db, mandate.paper)
    _require(bound and pending == [day] and not disputes.paper_held(db, db, day))
    legs, receipts = rc1_reconcile._receipts(db, db, selected, key, account, progress=True)
    if len(receipts) != len(rc1_posted.sequence(selected, legs)):
        if found is None:
            raise PaperReadBlocked("AEGIS_OPENING_INCOMPLETE")
        return found
    return _payments(rc1_supervised.run(db, client, "verify", day, digest), account)


def recover(db, client, mandate, authorize, close, collector, *, held=False, complete=None):
    """An unresolved intent may be looked up only by its original broker order identity."""
    seal, check = _authority(db, client, mandate, authorize, close, collector)
    day = close.reading.next_open
    approval = paper_coordination.find_session_approval(db, mandate.paper, day)
    if not approval and not held and complete is not None and mandate.recurring and day > mandate.first:
        from . import aegis_quiet
        return aegis_quiet.record(db, client, mandate, check, close, collector, seal, complete)
    _require(approval)
    with rc1_budget.limited(client):
        if held:
            with db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                result = _existing(db, client, mandate, close, seal, approval, lookup=True, held=True)
        else:
            result = _existing(db, client, mandate, close, seal, approval, lookup=True)
    if result["status"] != "verified":
        result.update(aegis_observation.counts(db, mandate, day))
    return result


def opening(db, client, mandate, authorize, close, collector):
    """The caller holds the PAPER account lock and the independently verified daily source."""
    seal, check = _authority(db, client, mandate, authorize, close, collector)
    day, prior = close.reading.next_open, close.reading.session

    def guard():
        check()
        _require(rc1_auto_open.window(mandate) == (day, prior))

    def attempt():
        guard()
        _require(not disputes.paper_held(db, db, day))
        bound = rc1_approval._journal(db, mandate.paper)
        approval = paper_coordination.find_session_approval(db, mandate.paper, day)
        if approval:
            return _existing(db, client, mandate, close, seal, approval)
        if day == mandate.first:
            _require(not bound)
            verified = testudo_inventory.observe(
                db, client, day, close.marks, expected_account=mandate.paper, expected_bill=mandate.bill,
                origin=seal, candidate=close.lineage, parent=close.parent, _max_review_follows=True)
            parent = None
        else:
            _require(mandate.recurring and bound)
            verified, parent = continuation.observe(db, client, mandate, close, _review_follows=True)
        _require(_seal(mandate, close) == seal)
        preview = _proposal(mandate, close, verified, seal, parent)
        route = Projection(collector, mandate, close, verified, seal, canonical_json(preview))
        token = testudo_engine._active.set(route)
        try:
            digest = preview["request_id"]
            result = rc1_auto_open.execute(db, client, route, prior, verified.account, digest, guard)
            if result["status"] != "verified":
                result.update(aegis_observation.counts(db, mandate, day))
            return _payments(result, verified.account)
        finally:
            testudo_engine._active.reset(token)

    with rc1_budget.limited(client):
        try:
            return attempt()
        except PaperReadBlocked as exc:
            if not mandate.recurring or str(exc) != "PAPER_BROKER_UNAVAILABLE":
                raise
            start = closing_calendar(day).session_open(day).to_pydatetime()
            if paper_morning.utcnow() >= start + paper_orders.OPENING_WINDOW - timedelta(minutes=5):
                raise
            # On fresh observation failures only. The dedicated lock is still held.
            # Claims have an approval FK and the journal excludes unresolved intents.
            if paper_coordination.find_session_approval(db, mandate.paper, day):
                raise
            rc1_approval._journal(db, mandate.paper)
            if db.execute(f"""
                SELECT 1 FROM {execution.INTENTS} WHERE result->>'target_session'=%s
                UNION ALL SELECT 1 FROM {execution.PREFLIGHT} WHERE target_session=%s LIMIT 1
            """, (str(day), day)).fetchone():
                raise
        sleep(3)
        return attempt()
