"""Recheck posted cash and unlevered buying power on the bound PAPER account."""

from decimal import Decimal
from fractions import Fraction

from . import paper_orders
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


def wait_for_posting(client, prior_equity, before, after, deadline):
    """Observe a single Max fill. No estimate from this wait authorizes another order."""
    if not paper_orders.max_opening(client) or deadline is None:
        return
    cash_posted = power_posted = False
    for delay in (0, 1, 2, 4):
        if paper_orders.monotonic() + delay >= deadline:
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        client.opening_budget.require_available()
        if delay:
            paper_orders.sleep(delay)
        client.guard()
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        account = order_account(client, prior_equity, model=_Account)
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        if account.cash != after and (cash_posted or account.cash != before):
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
        cash_posted = account.cash == after
        stale = before != after and account.buying_power == before
        if (account.multiplier != 1 or stale and power_posted
                or not stale and abs(Fraction(account.buying_power) - Fraction(after)) > 1):
            raise PaperReadBlocked("RC1_BUYING_POWER_INVALID")
        power_posted = not stale
        if cash_posted and power_posted:
            _check_power(account)
            return
    raise PaperReadBlocked("RC1_BUYING_POWER_INVALID" if cash_posted else "RC1_ACCOUNT_DISCREPANCY")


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
