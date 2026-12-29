"""Prove an invested Max opening using the isolated PAPER journal and broker observations."""

from decimal import Decimal
from hashlib import sha256
import re

from . import disputes, paper_coordination, paper_morning, paper_orders, rc1_account_basis, rc1_approval
from . import aegis_payments
from . import rc1_opening_cash, rc1_paper_check, rc1_paper_inputs
from . import rc1_targets, testudo_account, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import closing_calendar, decimal_text
from .postgres import canonical_json
from .v3_allocation import BILL


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PREDECESSOR_UNPROVEN")


def series(mandate):
    """Distinguish the recurring authority from any earlier, single-session grant."""
    _require(mandate.recurring is True)
    record = ["max-recurring/1", str(mandate.paper), str(mandate.bill),
              str(mandate.first), str(mandate.last), decimal_text(mandate.cash)]
    return sha256(canonical_json(record)).hexdigest()


def parent(mandate, close, selected):
    day, prior = close.reading.next_open, close.reading.session
    _require(mandate.first <= prior < day <= mandate.last and selected is not None)
    terms = selected.saved["proposal"]
    reviewed = str(closing_calendar(prior).previous_session(prior).date())
    _require(selected.saved["status"] == "rc1_supervised" and selected.plan.target_session == prior
             and selected.saved["reviewed_close"] == reviewed and terms.get("session") == str(prior)
             and terms.get("aegis_paper") == ("formation/1" if prior == mandate.first else "continuation/1")
             and terms.get("aegis_series") == series(mandate)
             and terms.get("request_id") == close.parent
             and re.fullmatch("[0-9a-f]{64}", terms.get("testudo_origin", ""))
             and terms.get("exposure") == decimal_text(Decimal(str(close.reading.exposure)))
             and terms["account"]["assets"][BILL] == str(mandate.bill)
             and terms["account"]["account"] == str(mandate.paper)
             and terms["valuation"]["source"] == "prior-close-v1" and terms["valuation"]["session"] == reviewed)
    return selected.saved["request_id"]


def _latest(db, mandate, close):
    prior = close.reading.session
    _require(rc1_approval._journal(db, mandate.paper) and not disputes.paper_held(db, db, prior))
    rows = db.execute(f"""
        SELECT target_session, approval_id, isfinite(rc1_verified_at),
               rc1_review IS NULL AND rc1_cash_digest IS NULL
        FROM {paper_coordination.APPROVALS} WHERE account_id=%s ORDER BY target_session
    """, (mandate.paper,)).fetchall()
    expected = closing_calendar(prior).sessions_in_range(mandate.first, prior)
    _require(rows and [row[0] for row in rows] == [day.date() for day in expected]
             and all(valid and clean for _, _, valid, clean in rows))
    key = rows[-1][1]
    selected = rc1_approval.load(db, mandate.paper, prior, key)
    parent(mandate, close, selected)
    return selected, key


def observe(db, client, mandate, close, *, preflight=False, _review_follows=False):
    """Evening checks use today's positions only. Reprove the next morning's entire basis."""
    day, prior = close.reading.next_open, close.reading.session
    selected, key = _latest(db, mandate, close)
    now = paper_morning.utcnow().astimezone(paper_orders.MARKET_ZONE).date()
    _require(now == day or preflight and prior <= now < day
             and closing_calendar(day).previous_session(day).date() == prior)
    if not preflight:
        opened = closing_calendar(day).session_open(day).to_pydatetime()
        rc1_paper_inputs._check_clock(client, day, opened, resize=True)
    actual = v3_broker.opening_account(client)
    current = v3_broker.observe(client, mandate.paper, now, expected=actual)
    assets = {m.symbol: m.asset_id for m in close.marks.values()}
    v3_broker.require_long_positions(current.positions)
    _require(current.session == now and current.account == mandate.paper and current.cash == actual.cash
             and all(assets.get(p.symbol) == p.asset_id for p in current.positions))
    carry = {}
    if now < day:
        aegis_payments.ahead(db, client, current, close, selected, key, carry)
    elif close.notices:
        from . import aegis_delivery
        carry["max_delivery"] = aegis_delivery.prove(db, client, current, close, selected, key, carry=carry)
        carry["max_rights"] = aegis_delivery.pending(
            carry["max_delivery"], close, selected, {p.symbol: p.shares for p in current.positions}, carry.get("cash_review"))
    else:
        aegis_payments.collect(db, client, current, close, selected, key, carry)
    account = rc1_targets.Account(
        account=mandate.paper, session=str(day), price_session=str(prior), assets=assets,
        balances={p.symbol: str(p.shares) for p in current.positions},
        quotes={m.symbol: str(m.raw_close) for m in close.marks.values()},
        cash=str(actual.cash), prior_equity=str(actual.last_equity), **carry)
    account = testudo_account._inventory(client, account, mandate.paper, mandate.bill,
                                        **({"max_payments": True} if account.cash_review else {}))
    if account.max_delivery:
        aegis_delivery.confirm(account, current.activity)
    if account.cash_review:
        rc1_opening_cash.basis(db, account)
    # collect() has reconciled every date and prior fee page. Only adjusted
    # accounts require a different replay here. Preflight still brackets the
    # asset sweep, and approval and dispatch each re-read the full interval.
    checked = (preflight or _review_follows) and not account.cash_review and not account.max_delivery
    history = client if now == day and not checked else None
    rc1_account_basis.continuation(db, account, prior, selected, key, None, history)
    if now == day:
        if preflight or not _review_follows:
            rc1_paper_check._observe(account, client)
    else:
        rc1_paper_check.verify_assets(client, account)
        _require(current == v3_broker.observe(client, mandate.paper, now, expected=actual))
    verified = testudo_account._power(client, account, Decimal(selected.saved["proposal"]["exposure"]))
    return verified, selected
