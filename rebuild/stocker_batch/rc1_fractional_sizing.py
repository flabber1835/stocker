"""Offline fractional PAPER targets at one verified decision close."""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from .planning import V5_SLOTS
from .simulator import SHARE_DECIMAL_PLACES
from .v3_allocation import BILL
from .wealth_v3 import Book


@dataclass(frozen=True)
class Allocation:
    retain: dict[str, Decimal]
    budgets: dict[str, Decimal]
    entry_slots: dict[str, int]


def _floor(value: Fraction, places: int) -> Decimal:
    return Decimal(f"{value * 10**places // 1}e-{places}")


def _amount(value: Decimal, *, zero=False) -> Fraction:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or not zero and not value:
        raise ValueError("expected a finite long-only amount")
    return Fraction(value)


def _key(sid):
    return "SENTINEL:BIL" if sid == BILL else sid


def allocate(book: Book, shadow_nav: Decimal, exposure: Decimal, *,
             cash: Decimal, balances: dict[str, Decimal], quotes: dict[str, Decimal],
             resize: bool, carry: dict[str, Decimal], omitted: frozenset[str] = frozenset(),
             reviewed_outside: frozenset[str] = frozenset()) -> Allocation:
    """Use permanent IDs and prior verified obligations. Separate sale targets from gross buy budgets."""
    if _amount(exposure, zero=True) not in (0, Fraction(55, 100), 1):
        raise ValueError("invalid allocation")
    return _allocate(book, shadow_nav, exposure, cash=cash, balances=balances, quotes=quotes,
                     resize=resize, carry=carry, omitted=omitted, reviewed_outside=reviewed_outside)


def _allocate(book: Book, shadow_nav: Decimal, exposure: Decimal, *,
              cash: Decimal, balances: dict[str, Decimal], quotes: dict[str, Decimal],
              resize: bool, carry: dict[str, Decimal], omitted: frozenset[str] = frozenset(),
              reviewed_outside: frozenset[str] = frozenset(), max_episodes: bool = False) -> Allocation:
    """Long-only arithmetic after the caller verifies its policy-specific exposure."""
    nav = _amount(shadow_nav)
    fraction = _amount(exposure, zero=True)
    if fraction > 1 or type(resize) is not bool:
        raise ValueError("invalid allocation")
    prices = {sid: _amount(price) for sid, price in quotes.items()}
    held = {sid: _amount(qty) for sid, qty in balances.items()}
    pending = {sid: _amount(value, zero=True) for sid, value in carry.items()}
    if (any((qty * 10**SHARE_DECIMAL_PLACES).denominator != 1 for qty in held.values())
            or any((value * 100).denominator != 1 for value in pending.values())):
        raise ValueError("invalid share increment or gross budget")

    exiting, continuing = {}, {}
    for lot in book.holdings:
        sid = lot.security_id
        group = exiting if lot.exit_reason else continuing
        group[sid] = group.get(sid, 0) + _amount(lot.shares)
    owned = exiting.keys() | continuing.keys()
    partial = exiting.keys() & continuing.keys()
    entrants = {item.security_id for item in book.entries}
    outside = held.keys() - owned - {BILL}
    if (BILL in owned | entrants or "SENTINEL:BIL" in prices
            or prices.keys() != owned | entrants | outside | {BILL}
            or outside != reviewed_outside):
        raise ValueError("unconfirmed account or closing price scope")
    if resize:
        if carry or omitted:
            raise ValueError("a new allocation requires fresh admission")
    else:
        sleeve = {BILL} if fraction < 1 else set()
        required = (owned if fraction else set()) | sleeve
        if (outside or partial and max_episodes is not True or held.keys() - required
                or omitted - owned or omitted & (held.keys() | pending.keys())
                or pending.keys() - ((continuing.keys() if fraction else set()) | sleeve)
                or required - held.keys() - omitted - pending.keys()):
            raise ValueError("unconfirmed continuing positions or obligations")

    equity = _amount(cash, zero=True) + sum(q * prices[sid] for sid, q in held.items())
    if not equity or sum(q * prices[sid] for sid, q in continuing.items()) > nav:
        raise ValueError("invalid account value or leveraged shadow target")
    core = fraction * equity
    scale = core / nav
    if resize:
        targets = {sid: _floor(q * scale, SHARE_DECIMAL_PLACES) for sid, q in continuing.items()}
        targets[BILL] = _floor((equity - core) / prices[BILL], SHARE_DECIMAL_PLACES)
    else:
        targets = {sid: qty for sid, qty in balances.items() if sid not in exiting}
        for sid in partial & held.keys():
            # The account has one position even when a merger delivered another shadow lot.
            proportion = exiting[sid] / (exiting[sid] + continuing[sid])
            sold = _floor(held[sid] * proportion, SHARE_DECIMAL_PLACES)
            targets[sid] = _floor(held[sid] - Fraction(sold), SHARE_DECIMAL_PLACES)

    retain, budgets = {}, dict(carry)
    # The Max stock cap already excludes the defensive sleeve. Both still compete
    # for actual posted dollars when the purchase group is funded.
    available = core - sum(value for sid, value in pending.items() if not max_episodes or sid != BILL)
    for sid in (held.keys() | targets.keys()) - entrants:
        target = targets.get(sid, Decimal(0))
        delta = Fraction(target) - held.get(sid, 0)
        if delta < 0:
            retain[sid] = target
        elif delta > 0:
            budgets[sid] = _floor(delta * prices[sid], 2)
        if sid != BILL:
            available -= Fraction(target) * prices[sid]

    slots = {}
    for entry in sorted(book.entries, key=lambda e: e.slot):
        sid = entry.security_id
        raw = min(scale * _amount(entry.intended), max(available, 0))
        available -= raw
        # Only a reviewed migration can already own a pending entrant.
        difference = raw - held.get(sid, 0) * prices[sid]
        if difference < 0:
            retain[sid] = _floor(raw / prices[sid], SHARE_DECIMAL_PLACES)
        elif difference >= Fraction(1, 100):
            slots[sid] = entry.slot
            budgets[sid] = _floor(difference, 2)

    priority = sorted(budgets, key=lambda sid: (slots.get(sid, V5_SLOTS), _key(sid)))
    return Allocation({sid: retain[sid] for sid in sorted(retain, key=_key)},
                      {sid: budgets[sid] for sid in priority}, slots)
