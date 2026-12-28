"""Testudo adapter for a supervised, locked Rebuild PAPER session. No scheduler."""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
import json

from . import disputes, paper_coordination, rc1_admission, rc1_approval, rc1_auto_open, rc1_budget
from . import rc1_preview, testudo_account, testudo_execution, testudo_inventory, testudo_posted, testudo_source
from .alpaca_paper import PaperReadBlocked
from .paper_orders import GuardedClient
from .v3_allocation import BILL

_active = ContextVar("testudo_projection", default=None)


def _require(ok):
    if not ok:
        raise PaperReadBlocked("TESTUDO_EXECUTION_HELD")


@dataclass(frozen=True, repr=False)
class Mandate:
    source: testudo_source.Source
    collector: str
    first: date
    last: date


@dataclass(frozen=True, repr=False)
class Projection:
    """The committed close and starting inventory stay fixed throughout one opening."""
    collector: str
    close: testudo_source.Close
    verified: testudo_account.Verified

    def read(self, day, account, parent):
        _require(self is _active.get())
        close, verified = self.close, self.verified
        source = close.source
        _require(close.state.signals.session == day == account.price_session
                 and account == verified.account and account.account == source.account
                 and account.assets[BILL] == source.bill)
        if parent is None:
            _require(verified.prior_exposure is None and not account.balances)
        else:
            previous = parent.saved["proposal"]
            _require(previous.get("testudo_origin") == source.origin
                     and previous.get("testudo_candidate") == source.candidate
                     and previous.get("request_id") == close.parent
                     and previous.get("exposure") == str(verified.prior_exposure))
        proposal = testudo_execution.prepare(
            close.state, close.market, close.marks, account, expected_account=source.account,
            shadow_nav=close.nav, prior_exposure=verified.prior_exposure,
            multiplier=verified.multiplier, buying_power=verified.buying_power)
        terms = json.loads(proposal.payload)
        testudo_posted.attach(terms)
        terms.update(request_id=source.tip, plan_digest=proposal.digest,
                     testudo_origin=source.origin, testudo_candidate=source.candidate,
                     valuation=dict(source="prior-close-v1", session=str(day), capture=close.receipt))
        rc1_admission.admit(terms, close.instruments, {}, set())
        _require(not terms.get("issuer_admission", {}).get("withheld") and "deficits" not in terms)
        rc1_admission.validate(terms)
        return rc1_preview._compile(terms, bind_account=False).saved


def is_projection(route):
    from . import aegis_paper
    return type(route) is Projection or type(route) is aegis_paper.Projection


def require_guarded(route, client):
    _require(is_projection(route) and _active.get() is route and type(client) is GuardedClient)
    client.guard()


def _existing(db, saved, day, approval):
    source = saved.source
    selected = rc1_approval.load(db, source.account, day, approval.approval_id)
    prior = selected.saved["proposal"]
    close = str(saved.state.signals.session)
    _require(prior.get("testudo_origin") == source.origin and prior.get("testudo_candidate") == source.candidate
             and prior.get("request_id") == source.tip and prior.get("testudo")
             and selected.saved["reviewed_close"] == close
             and prior.get("valuation") == dict(source="prior-close-v1", session=close, capture=saved.receipt)
             and prior["account"]["assets"][BILL] == str(source.bill)
             and db.execute(f"""
                 SELECT FROM {paper_coordination.APPROVALS} WHERE approval_id=%s
                 AND isfinite(rc1_verified_at) AND rc1_review IS NULL AND rc1_cash_digest IS NULL
             """, (approval.approval_id,)).fetchone() is not None)
    return dict(status="existing")


def opening(db, client, mandate: Mandate, authorize):
    """Callback for run_paper_session(supervised=True). No implicit authorization."""
    _require(type(mandate) is Mandate and mandate.collector and mandate.first <= mandate.last)
    day, close = rc1_auto_open.window(mandate)
    source = mandate.source

    def guard():
        if (client.account_id != source.account or not source.account.int or not source.bill.int
                or source.bill == source.account or authorize(db) != mandate
                or rc1_auto_open.window(mandate) != (day, close)):
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    guard()
    with rc1_budget.limited(client), testudo_source.locked(source, day) as saved:
        _require(saved.source == source and saved.state.signals.session == close
                 and not disputes.paper_held(db, db, day))
        bound = rc1_approval._journal(db, source.account)
        existing = paper_coordination.find_session_approval(db, source.account, day)
        if existing:
            return _existing(db, saved, day, existing)
        _require(bound or mandate.first == day)
        verified = testudo_inventory.observe(
            db, client, day, saved.marks, expected_account=source.account, expected_bill=source.bill,
            origin=source.origin, candidate=source.candidate, parent=saved.parent)
        route = Projection(mandate.collector, saved, verified)
        account = verified.account
        parent = rc1_approval.verified_parent(db, account, close)
        token = _active.set(route)
        try:
            digest = route.read(close, account, parent)["request_id"]
            return rc1_auto_open.execute(db, client, route, close, account, digest, guard)
        finally:
            _active.reset(token)
