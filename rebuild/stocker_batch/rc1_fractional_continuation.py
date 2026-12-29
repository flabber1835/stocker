"""Derive unused fractional purchase budgets from verified evidence. No journal or broker access."""

from decimal import Decimal
from fractions import Fraction
from uuid import UUID

from pydantic import TypeAdapter

from .purchase_cost import buy_cost_matches
from .paper_orders import BROKER_EVIDENCE, TERMINAL_WITHOUT_FULL_FILL, UNSENT_REASONS, FillDecimal, valid_paper_symbol
from .planning import Contract, Positive, Session, closing_calendar, session_input
from .ranking import Name
from .rc1_fractional_funding import HEADROOM_CENTS, MINIMUM_CENTS
from .v3_allocation import BILL
from .v3_entries import Holding, Slot
from .wealth_v3 import Book


class _Episode(Contract):
    slot: Slot
    issuer_id: Name
    entry_session: Session


class _Owner(Contract):
    security_id: Name
    asset_id: UUID
    episodes: tuple[_Episode, ...]


_OWNERS = TypeAdapter(dict[Name, _Owner])
_POSITIVE = TypeAdapter(Positive)
_FILL = TypeAdapter(FillDecimal)


def _require(ok):
    if not ok:
        raise ValueError("unproven fractional purchase continuation")


def _owners(value):
    rows = _OWNERS.validate_python(value)
    slots = set()
    _require(BILL in rows and len({r.security_id for r in rows.values()}) == len(rows)
             and len({r.asset_id for r in rows.values()}) == len(rows))
    for name, row in rows.items():
        _require(valid_paper_symbol(name) and row.asset_id.int and (name == BILL) == (row.security_id == BILL)
                 and (name == BILL) == (not row.episodes))
        order = [lot.slot for lot in row.episodes]
        _require(order == sorted(set(order)) and slots.isdisjoint(order))
        slots.update(order)
    return rows


def ownership(plan: dict, assets: dict[str, UUID]) -> dict:
    """Bind retained lots and admissions to their first owned exchange session."""
    book = Book.model_validate(plan["shadow_book"])
    day = session_input(plan["close_session"])
    calendar = closing_calendar(day)
    opening = session_input(plan["target_session"])
    tickers = plan["action_tickers"]
    _require(book.session == day and calendar.next_session(day).date() == opening
             and BILL in assets and BILL not in tickers and BILL not in tickers.values()
             and len(set(tickers.values())) == len(tickers) and set(tickers.values()) <= assets.keys()
             and tickers.keys() == {lot.security_id for lot in (*book.holdings, *book.entries)})
    owners = {BILL: dict(security_id=BILL, asset_id=assets[BILL], episodes=[])}
    for lot in sorted((*book.holdings, *book.entries), key=lambda row: row.slot):
        entered = opening
        if isinstance(lot, Holding):
            if lot.exit_reason:
                continue
            # The close on which the shadow first bought the lot has age zero.
            entered = calendar.sessions_window(day, -(lot.age + 1))[0].date()
        name = tickers[lot.security_id]
        row = owners.setdefault(name, dict(security_id=lot.security_id, asset_id=assets[name], episodes=[]))
        row["episodes"].append(dict(slot=lot.slot, issuer_id=lot.issuer_id, entry_session=str(entered)))
    return {name: row.model_dump(mode="json") for name, row in _owners(owners).items()}


def _budget(amount):
    _require(isinstance(amount, Decimal) and amount.is_finite() and amount >= 0)
    cents = Fraction(amount) * 100
    _require(cents.denominator == 1)
    return int(cents)


def _spent(name, budget, receipt, gross):
    """Only independently matched executions supply gross, never an estimated average."""
    status, broker = receipt.get("status"), receipt.get("broker_status")
    principal = _POSITIVE.validate_python(receipt.get("notional"))
    _require(receipt.get("security_id") == name and "shares" not in receipt
             and MINIMUM_CENTS <= _budget(principal) + HEADROOM_CENTS <= budget)
    if "approved_notional" in receipt:
        _require(_budget(_POSITIVE.validate_python(receipt["approved_notional"])) == budget)
    if status == "blocked":
        unsent = receipt.get("reason") in UNSENT_REASONS and not set(BROKER_EVIDENCE).intersection(receipt)
        _require(gross is None and not {"filled_shares", "fill_price", "filled_at"}.intersection(receipt)
                 and (unsent or broker in TERMINAL_WITHOUT_FULL_FILL))
        return 0
    _require(status == "reconciled" and broker == "filled"
             or status == "partial" and broker in {"canceled", "expired"})
    _require(isinstance(gross, Fraction) and gross > 0)
    units = _FILL.validate_python(receipt.get("filled_shares"))
    price = _FILL.validate_python(receipt.get("fill_price"))
    debit = round(gross, 2)
    _require(units > 0 and price > 0 and round(Fraction(units) * Fraction(price), 2) == debit
             and buy_cost_matches(principal, debit, broker, funded=True, fractional=True))
    return max(gross, debit) * 100 + HEADROOM_CENTS


def remaining(budgets: dict[str, Decimal], receipts: dict[str, dict], gross: dict[str, Fraction],
              *, skipped: set[str]) -> dict[str, Decimal]:
    """Only a fully filled command releases a subminimum budget."""
    _require(receipts.keys().isdisjoint(skipped) and receipts.keys() | skipped == budgets.keys()
             and gross.keys() <= receipts.keys() and None not in gross.values())
    result = {}
    for name, amount in budgets.items():
        _require(isinstance(name, str) and valid_paper_symbol(name))
        cents = _budget(amount)
        spent = 0 if name in skipped else _spent(name, cents, receipts[name], gross.get(name))
        left = max(0, (cents - spent) // 1)
        if left >= MINIMUM_CENTS or name in skipped or receipts[name]["status"] != "reconciled":
            result[name] = Decimal(f"{left}e-2")
    return result


def continued(balances: dict[str, Decimal], previous: dict, current: dict, *,
              prior_exposure: Decimal, exposure: Decimal) -> dict[str, Decimal]:
    """Carry through one decision. The caller must verify every link across a gap."""
    for value in (prior_exposure, exposure):
        _require(isinstance(value, Decimal) and value in (0, Decimal("0.55"), 1))
    return _continued(balances, previous, current, prior_exposure, exposure)


def _continued(balances, previous, current, prior_exposure, exposure):
    """Shared long-only lot matching after the caller verifies the exposure policy."""
    for value in (prior_exposure, exposure):
        _require(isinstance(value, Decimal) and value.is_finite() and 0 <= value <= 1)
    old, new = _owners(previous), _owners(current)
    _require(balances.keys() <= old.keys())
    by_id = {row.security_id: name for name, row in new.items()}
    result = {}
    for name, amount in balances.items():
        _budget(amount)
        _require(prior_exposure < 1 if name == BILL else prior_exposure > 0)
        owner = old[name]
        ticker = by_id.get(owner.security_id)
        if ticker is None or owner.episodes != new[ticker].episodes:
            continue
        _require(name == ticker and owner.asset_id == new[ticker].asset_id)
        if prior_exposure == exposure:
            result[name] = amount
    return result
