"""Single-session Aegis Max formation under the isolated supervised PAPER lock."""

from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import re
from uuid import UUID

from . import aegis_max, aegis_max_execution, disputes, execution, paper_coordination, rc1_admission, rc1_approval
from . import rc1_auto_open, rc1_budget, rc1_fractional_power, rc1_paper_check, rc1_posted, rc1_preview
from . import rc1_reconcile, rc1_supervised, rc1_targets, testudo, testudo_account, testudo_engine, testudo_execution
from . import aegis_observation, paper_morning, paper_orders, testudo_inventory, testudo_rehearsal, v3_broker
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


@dataclass(frozen=True, repr=False)
class Mandate:
    paper: UUID
    bill: UUID
    first: date
    last: date
    cash: Decimal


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
    return sha256(b"aegis-max-paper-formation/1\0" + canonical_json(material)).hexdigest()


def _authority(db, client, mandate, authorize, close, collector):
    _require(type(mandate) is Mandate and type(close) is Close and type(collector) is str and collector
             and mandate.first == mandate.last == close.reading.next_open
             and mandate.paper.int and mandate.bill.int and mandate.paper != mandate.bill
             and isinstance(mandate.cash, Decimal) and mandate.cash.is_finite() and mandate.cash > 0
             and close.marks[BILL].asset_id == mandate.bill and close.reading.voters == aegis_max.SEATS
             and 0 <= close.reading.affected <= close.reading.voters
             and all(re.fullmatch("[0-9a-f]{64}", v) for v in (close.lineage, close.parent, close.receipt))
             and close.lineage != close.parent
             and closing_calendar(mandate.first).previous_session(mandate.first).date() == close.reading.session)
    seal = _seal(mandate, close)

    def guard():
        # Only this pre-transport hold releases an unsubmitted claim.
        if client.account_id != mandate.paper or authorize(db) != mandate or _seal(mandate, close) != seal:
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    guard()
    return seal, guard


def _issuers(terms, market):
    """Verify current issuer admission against any earlier CIK in the shadow book."""
    resolved = rc1_admission.validate(terms)
    purchases = rc1_admission._new(terms["account"], terms["legs"])
    _require(set(purchases) == resolved.keys())
    previous = {row.ticker: (sid, row.issuer_id) for sid, row in market.securities.items()}
    for ticker, current in resolved.items():
        sid, historical = previous[ticker]
        if historical.startswith("SEC_CIK:"):
            raw = historical.removeprefix("SEC_CIK:")
            _require(re.fullmatch("[0-9]{1,10}", raw) and int(raw) > 0)
            if historical == "SEC_CIK:1135152":
                # Documented 2017 succession. Reject a stale predecessor even if the ticker matches.
                _require(sid == "13303" and ticker == "FTI" and terms["session"] == "2026-12-29"
                         and current == "SEC_CIK:0001681459")
                record = terms["issuer_admission"]["bindings"][ticker]
                listing, decision = record["asset"], record["decision"]
                _require(listing["exchange"] == "NYSE" and listing["ticker"] == ticker
                         and listing["asset_id"] == "3da39dd1-747d-4b23-99ab-e59c22a69ab7"
                         and decision["composite"] == "BBG00DL8NMV2" and decision["share_class"] == "BBG00DL8NMT5")
                terms["issuer_succession"] = dict(ticker=ticker, historical=historical, current=current,
                                                  effective="2017-01-16", filing="0001681459-26-000053")
            else:
                _require(current == "SEC_CIK:" + raw.zfill(10))


def _formation(mandate, close, verified, seal):
    account = verified.account
    _require(account.account == mandate.paper and account.cash == account.prior_equity == mandate.cash
             and account.assets[BILL] == mandate.bill and account.session == mandate.first
             and not account.balances and verified.prior_exposure is None
             and account.fractional_history is None and account.cash_review is None)
    testudo_execution._power(account, verified.multiplier, verified.buying_power)
    portfolio = testudo.Portfolio.model_validate_json(close.portfolio.model_dump_json())
    market = Market.model_validate_json(close.market.model_dump_json())
    marks = {sid: Mark.model_validate(mark) for sid, mark in close.marks.items()}
    target = aegis_max_execution._decision(close.reading, portfolio, None)
    with localcontext() as ctx:
        ctx.prec = 64
        testudo_execution._validate_book(portfolio, mandate.first, market, marks, account, close.nav)
        terms = aegis_max_execution._terms(portfolio, account, marks, close.nav, None, target)
    _require(terms.get("funding") == rc1_posted.POLICY and "deficits" not in terms)
    terms.update(aegis_paper="formation/1", testudo_origin=seal, request_id=close.lineage,
                 predecessor=close.parent, session=str(mandate.first), exposure=decimal_text(target),
                 account=account.model_dump(mode="json"), multiplier=str(verified.multiplier),
                 buying_power=str(verified.buying_power),
                 valuation=dict(source="prior-close-v1", session=str(close.reading.session), capture=close.receipt))
    rc1_admission.admit(terms, close.instruments, {}, set())
    _require(not terms.get("issuer_admission", {}).get("withheld"))
    _issuers(terms, market)
    selected = rc1_preview._compile(terms, bind_account=False)
    _require(not selected.plan.exits and selected.plan.buys)
    return selected.saved


@dataclass(frozen=True, repr=False)
class Projection:
    collector: str
    mandate: Mandate
    close: Close
    verified: testudo_account.Verified
    seal: str

    def read(self, day, account, parent):
        _require(self is testudo_engine._active.get() and parent is None and account == self.verified.account
                 and day == self.close.reading.session and self.seal == _seal(self.mandate, self.close))
        return _formation(self.mandate, self.close, self.verified, self.seal)


def preflight(db, client, mandate, authorize, close, collector):
    """Check the unbound account between the close and open. Never activate a projection."""
    seal, guard = _authority(db, client, mandate, authorize, close, collector)
    day, prior = mandate.first, close.reading.session
    _require(not rc1_approval._journal(db, mandate.paper) and not disputes.paper_held(db, db, day))
    with rc1_budget.limited(client), rc1_paper_check.planning_guard(collector, day):
        testudo_rehearsal._clock(client, prior, day)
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


def _existing(db, client, mandate, close, seal, approval, *, lookup=False, held=False):
    day, key = mandate.first, approval.approval_id
    selected = rc1_approval.load(db, mandate.paper, day, key)
    terms = selected.saved["proposal"]
    _require(terms.get("aegis_paper") == "formation/1" and terms.get("testudo_origin") == seal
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
        if lookup:
            # Verify against fresh activity without erasing the prior attestation.
            count, _ = rc1_supervised._progress(db, client, account, selected, key, final=True)
            return dict(status="verified", opening=str(day), filled=count)
        legs, receipts = rc1_reconcile._receipts(db, db, selected, key, account)
        with localcontext() as ctx:
            ctx.prec = 64
            holdings = account.balances.copy()
            for name in rc1_posted.sequence(selected, legs):
                rc1_reconcile.apply_receipt(legs[name], receipts[name], holdings)
        return dict(status="verified", opening=str(day))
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
    return rc1_supervised.run(db, client, "verify", day, digest)


def recover(db, client, mandate, authorize, close, collector, *, held=False):
    """An unresolved intent may be looked up only by its original broker order identity."""
    seal, _ = _authority(db, client, mandate, authorize, close, collector)
    approval = paper_coordination.find_session_approval(db, mandate.paper, mandate.first)
    _require(approval)
    with rc1_budget.limited(client):
        if held:
            with db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                result = _existing(db, client, mandate, close, seal, approval, lookup=True, held=True)
        else:
            result = _existing(db, client, mandate, close, seal, approval, lookup=True)
    if result["status"] != "verified":
        result.update(aegis_observation.counts(db, mandate))
    return result


def opening(db, client, mandate, authorize, close, collector):
    """The caller holds the PAPER account lock and the independently verified daily source."""
    seal, check = _authority(db, client, mandate, authorize, close, collector)
    day, prior = mandate.first, close.reading.session

    def guard():
        check()
        _require(rc1_auto_open.window(mandate) == (day, prior))

    guard()
    with rc1_budget.limited(client):
        _require(not disputes.paper_held(db, db, day))
        bound = rc1_approval._journal(db, mandate.paper)
        approval = paper_coordination.find_session_approval(db, mandate.paper, day)
        if approval:
            return _existing(db, client, mandate, close, seal, approval)
        _require(not bound)
        verified = testudo_inventory.observe(
            db, client, day, close.marks, expected_account=mandate.paper, expected_bill=mandate.bill,
            origin=seal, candidate=close.lineage, parent=close.parent)
        route = Projection(collector, mandate, close, verified, seal)
        token = testudo_engine._active.set(route)
        try:
            digest = route.read(prior, verified.account, None)["request_id"]
            result = rc1_auto_open.execute(db, client, route, prior, verified.account, digest, guard)
            if result["status"] != "verified":
                result.update(aegis_observation.counts(db, mandate))
            return result
        finally:
            testudo_engine._active.reset(token)
