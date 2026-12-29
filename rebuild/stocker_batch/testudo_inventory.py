"""Observe Testudo's isolated PAPER account under the existing execution lock."""

from datetime import date
from hashlib import sha256
from uuid import UUID

from . import paper_coordination as coord, postgres, rc1_approval, rc1_auto_open, rc1_paper_inputs
from . import testudo_account, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import closing_calendar
from .rc1_targets import Account
from .testudo_scaling import Mark
from .v3_allocation import BILL


def _require(ok):
    if not ok:
        raise PaperReadBlocked("TESTUDO_OPENING_INVENTORY_UNPROVEN")


def observe(db, client, day: date, marks: dict[str, Mark], *, expected_account: UUID, expected_bill: UUID,
            origin: str, candidate: str, parent: str, _max_review_follows=False) -> testudo_account.Verified:
    """Read a fresh first allocation or a continuation of this exact strategy history."""
    calendar = closing_calendar(day)
    _require(calendar.is_session(day) and client.account_id == expected_account and expected_account.int
             and marks[BILL].asset_id == expected_bill and marks[BILL].symbol == BILL)
    close = calendar.previous_session(day).date()
    assets = {m.symbol: m.asset_id for m in marks.values()}
    _require(len(assets) == len(marks) and all(m.session == close for m in marks.values()))
    bound = rc1_approval._journal(db, expected_account)
    opened = calendar.session_open(day).to_pydatetime()
    rc1_paper_inputs._check_clock(client, day, opened, resize=True)
    equity = v3_broker.opening_account(client)
    current = v3_broker.observe(client, expected_account, day, expected=equity)
    _require(bound or not current.activity)
    _require(current.cash == equity.cash and all(assets.get(p.symbol) == p.asset_id for p in current.positions))
    carry = {}
    pins = dict(expected_account=expected_account, expected_bill=expected_bill)
    if bound:
        prior = coord.find_session_approval(db, expected_account, close)
        _require(prior)
        selected = rc1_approval.load(db, expected_account, close, prior.approval_id)
        plan = selected.saved["proposal"]
        _require(plan.get("testudo_origin") == origin and plan.get("testudo_candidate") == candidate
                 and plan.get("request_id") == parent and plan.get("testudo"))
        rc1_auto_open.reconcile_previous(db, client, current, close, selected, prior.approval_id, carry)
        pins.update(approval_id=prior.approval_id, expected_digest=sha256(postgres.canonical_json(plan)).hexdigest())
    account = Account(account=expected_account, session=str(day), prior_equity=str(equity.last_equity),
                      cash=str(current.cash), balances={p.symbol: str(p.shares) for p in current.positions},
                      assets=assets, quotes={m.symbol: str(m.raw_close) for m in marks.values()},
                      price_session=str(close), **carry)
    if _max_review_follows:
        _require(not bound)
        pins.update(_max_review_follows=True)
    verify = testudo_account.continuation if bound else testudo_account.first
    return verify(db, client, account, **pins)
