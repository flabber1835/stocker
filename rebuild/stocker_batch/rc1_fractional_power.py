"""Recheck posted cash and unlevered buying power on the bound PAPER account."""

from decimal import Decimal
from fractions import Fraction

from .alpaca_paper import PaperClient, PaperReadBlocked
from .paper_orders import OpeningAccount, order_account
from .planning import Positive, ShadowCash
from .rc1_fractional_funding import HEADROOM_CENTS, MINIMUM_CENTS


class _Account(OpeningAccount):
    cash: ShadowCash
    buying_power: ShadowCash
    multiplier: Positive


def _check_power(account):
    if (not isinstance(account, _Account) or account.multiplier != 1
            or abs(Fraction(account.cash) - Fraction(account.buying_power)) > 1):
        raise PaperReadBlocked("RC1_BUYING_POWER_INVALID")


def recheck_sale(client: PaperClient, prior_equity: Decimal) -> None:
    """Check continued eligibility while proceeds from the last sale may still be posting."""
    _check_power(order_account(client, prior_equity, model=_Account))


def _observe(client, prior_equity, expected_cash):
    account = order_account(client, prior_equity, model=_Account)
    if account.cash != expected_cash:
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    _check_power(account)
    return account


def read(client: PaperClient, prior_equity: Decimal, expected_cash: Decimal) -> Decimal:
    """Return the native balance. The group allocator also caps spending at posted cash."""
    return _observe(client, prior_equity, expected_cash).buying_power


def for_buy(client, prior_equity, expected_cash, notional, cash_limit) -> OpeningAccount:
    """Recheck a single order without repricing the approved group."""
    account = _observe(client, prior_equity, expected_cash)
    limit = min(account.cash, account.buying_power)
    if cash_limit is not None:
        limit = min(limit, cash_limit)
    gross = Fraction(notional) * 100 + HEADROOM_CENTS
    if gross.denominator != 1 or not MINIMUM_CENTS <= gross <= Fraction(limit) * 100:
        raise PaperReadBlocked("INSUFFICIENT_CASH")
    return account
