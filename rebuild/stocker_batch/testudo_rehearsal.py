"""Read-only Testudo first allocation check. No journal or order path."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from pydantic import AwareDatetime

from . import paper_morning, paper_orders, rc1_fractional_power, rc1_paper_inputs, testudo_scaling
from . import testudo_band
from .alpaca_paper import ClosingEquity, PaperClient, PaperReadBlocked
from .planning import closing_calendar
from .rc1_fractional_funding import Purchase, allocate
from .sentinel_replay import Decision
from .testudo import Portfolio
from .v3_allocation import BILL
from .wealth_v3 import Market


@dataclass(frozen=True)
class Report:
    cash: Decimal
    buying_power: Decimal
    multiplier: Decimal
    power_compatible: bool
    scale: testudo_scaling.Scale
    purchases: tuple[Purchase, ...]


class _Account(rc1_fractional_power._Account):
    equity: ClosingEquity


class _Clock(paper_orders.MarketClock):
    next_open: AwareDatetime


def _clock(client, close, opening):
    calendar = closing_calendar(close)
    clock = _Clock.model_validate(client.request("/v2/clock"))
    now = paper_morning.utcnow()
    if (clock.is_open or abs(clock.timestamp - now) > timedelta(minutes=2)
            or clock.next_open != calendar.session_open(opening).to_pydatetime()
            or clock.next_close != calendar.session_close(opening).to_pydatetime()
            or min(now, clock.timestamp) < calendar.session_close(close).to_pydatetime()
            or max(now, clock.timestamp) >= clock.next_open):
        raise PaperReadBlocked("TESTUDO_REHEARSAL_CLOCK_INVALID")


def _account(client, expected):
    account = paper_orders.opening_account(client, model=_Account)
    if account.id != expected:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    if account.cash != account.equity or account.last_equity != account.cash:
        raise PaperReadBlocked("TESTUDO_CASH_DISCREPANCY")
    if account.multiplier == 1:
        rc1_fractional_power._check_power(account)
    elif account.multiplier < 1 or account.buying_power < account.cash:
        raise PaperReadBlocked("RC1_BUYING_POWER_INVALID")
    if client.positions() or client.open_orders():
        raise PaperReadBlocked("TESTUDO_ACCOUNT_NOT_EMPTY")
    return account


def _preview(account, scale, marks):
    # Use the same permanent-ID priority and bill key as RC1 posted funding.
    ids = {mark.symbol: "SENTINEL:BIL" if sid == BILL else sid for sid, mark in marks.items()}
    purchases = allocate(
        {ids[s]: b for s, b in scale.budgets.items()},
        {ids[s]: n for s, n in scale.entry_slots.items()},
        account_cash=account.cash, buying_power=min(account.cash, account.buying_power),
        pending_credit=Decimal(0), reserved_debit=Decimal(0))
    return Report(account.cash, account.buying_power, account.multiplier, account.multiplier == 1,
                  scale, purchases)


def _check_market(book, market, marks):
    if not isinstance(market, Market) or market.session != book.session:
        raise PaperReadBlocked("TESTUDO_MARKET_MISMATCH")
    for lot in (*book.holdings, *book.entries):
        row = market.securities.get(lot.security_id)
        mark = marks.get(lot.security_id)
        if (row is None or mark is None or mark.session != market.session or row.issuer_id != lot.issuer_id
                or row.ticker != mark.symbol or row.raw_close is None or row.raw_close != mark.raw_close):
            raise PaperReadBlocked("TESTUDO_MARKET_MISMATCH")


def rehearse(client: PaperClient, portfolio: Portfolio, decision: Decision, *,
             expected_account: UUID, marks: dict[str, testudo_scaling.Mark],
             close_market: Market, shadow_nav: Decimal) -> Report:
    """Require independently pinned PAPER identity and dated marks. Return only an estimate."""
    if (not isinstance(client, PaperClient) or not isinstance(expected_account, UUID)
            or not expected_account.int or client.account_id != expected_account):
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    try:
        marks = dict(marks)
        _check_market(portfolio.book, close_market, marks)
        before = _account(client, expected_account)
        scale = testudo_scaling.scale(portfolio, decision, cash=before.cash, marks=marks)
        if not isinstance(shadow_nav, Decimal) or not shadow_nav.is_finite() or scale.shadow_nav != shadow_nav:
            raise PaperReadBlocked("TESTUDO_NAV_MISMATCH")
        band = testudo_band.propose(portfolio.book, close_market.securities, shadow_nav, portfolio.elapsed)
        if band != portfolio.band:
            raise PaperReadBlocked("TESTUDO_MARKET_MISMATCH")
        close = portfolio.book.session
        _clock(client, close, decision.next_open)
        tickers = {sid: mark.symbol for sid, mark in marks.items() if sid != BILL}
        pins = {mark.symbol: mark.asset_id for mark in marks.values()}
        for _ in range(2):
            if rc1_paper_inputs._assets(client, tickers) != pins:
                raise PaperReadBlocked("RC1_ASSET_DISCREPANCY")
        if before != _account(client, expected_account):
            raise PaperReadBlocked("TESTUDO_ACCOUNT_CHANGED")
        _clock(client, close, decision.next_open)
        return _preview(before, scale, marks)
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("TESTUDO_REHEARSAL_INPUT_INVALID") from None
