"""Build a new, non-dispatchable RC1 preview from read-only PAPER evidence."""

from datetime import date, datetime, timedelta
from uuid import UUID

import psycopg

from . import alpaca_data, paper_morning, paper_orders, rc1_fees, rc1_opening_cash
from . import rc1_paper_check as check, rc1_supervised, rc1_targets, v3_broker, v3_cycle
from .alpaca_paper import PaperClient, PaperReadBlocked
from .planning import PlanningRefused, adjacent_sessions, closing_calendar
from .v3_allocation import BILL


def _check_clock(client, opening, opened, *, resize, handover_read=False, late_start=None):
    requested = paper_orders.monotonic()
    clock = paper_orders.MarketClock.model_validate(client.request("/v2/clock"))
    now = paper_morning.utcnow()
    if isinstance(client, paper_orders.GuardedClient):
        handover_read = False
        late_start = client.start if isinstance(client, paper_orders.LateHandoverClient) else None
    start, end = paper_orders.session_window(opening, late_start=late_start, handover_read=handover_read)
    if resize:
        start = max(start, opened + timedelta(minutes=1))
    if (not clock.is_open or not start <= min(now, clock.timestamp)
            or max(now, clock.timestamp) >= end
            or abs(now - clock.timestamp) > timedelta(minutes=2)
            or clock.next_close != closing_calendar(opening).session_close(opening).to_pydatetime()):
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
    return requested + (end - max(now, clock.timestamp)).total_seconds()


def _observe(client, opening, opened, resize, *, handover_read=False, cash_review=None):
    equity = v3_broker.opening_account(client)
    _check_clock(client, opening, opened, resize=resize, handover_read=handover_read)
    actual = v3_broker.observe(client, client.account_id, opening, expected=equity)
    if cash_review is not None:
        rc1_fees.confirm(cash_review.fees, opening, actual.activity)
    if (actual.activity and cash_review is None) or actual.cash != equity.cash:
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    return equity.last_equity, actual.cash, {p.symbol: (p.asset_id, p.shares) for p in actual.positions}


class _Asset(paper_orders.Asset):
    id: UUID


def _assets(client, tickers, *, inherited=()):
    symbols = set(tickers.values()) | {BILL}
    if len(symbols) != len(tickers) + 1 or not all(map(paper_orders.valid_paper_symbol, symbols)):
        raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
    for symbol in inherited:
        if not paper_orders.valid_paper_symbol(symbol):
            raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
        symbols.add(symbol)
    assets = {}
    for symbol in sorted(symbols):
        asset = _Asset.model_validate(client.request(f"/v2/assets/{symbol}"))
        if (asset.symbol != symbol or not asset.tradable or not asset.fractionable
                or not asset.id.int or asset.id in assets.values()):
            raise PaperReadBlocked("RC1_ASSET_DISCREPANCY")
        assets[symbol] = asset.id
    return assets


def _opening_prices(assets, opened):
    payload = alpaca_data.MarketData().get("/v2/stocks/bars", dict(
        symbols=",".join(sorted(assets)), timeframe="1Min", feed="sip", adjustment="raw", asof="-",
        start=opened.isoformat(), end=(opened + timedelta(seconds=59)).isoformat(),
    ))
    bars = payload.get("bars")
    if not isinstance(bars, dict) or bars.keys() != assets.keys():
        raise PaperReadBlocked("RC1_OPENING_PRICES_INCOMPLETE")
    prices = {}
    for symbol, rows in bars.items():
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or datetime.fromisoformat(rows[0]["t"]) != opened):
            raise PaperReadBlocked("RC1_OPENING_PRICES_INCOMPLETE")
        alpaca_data.positive_bar_value(rows[0], "v", "SIP volume", symbol)
        prices[symbol] = str(alpaca_data.positive_bar_value(rows[0], "o", "raw SIP open", symbol))
    return prices


def build(planning_dsn: str, close: date, client: PaperClient, *,
          shadow_account: UUID | None = None,
          fractional_history: dict | None = None,
          cash_review: rc1_opening_cash.Review | None = None,
          migration: rc1_targets.Inventory | None = None) -> tuple[rc1_targets.Account, str]:
    """Caller owns the dedicated PAPER lock and independently checks the BIL pin."""
    if not planning_dsn or not planning_dsn.strip():
        raise PaperReadBlocked("RC1_PLANNING_DSN_REQUIRED")
    if not isinstance(client, PaperClient) or not client.account_id.int:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    calendar = closing_calendar(close)
    previous, opening = adjacent_sessions(calendar, close)
    opened = calendar.session_open(opening).to_pydatetime()
    handover = migration is not None and migration.mode == "handover"
    deadline = rc1_supervised._deadline(opening, handover_read=handover)
    source = planning_dsn, previous, close, opening, client.account_id, shadow_account
    try:
        with check.publication(*source) as (db, original, _):
            key, digest, _, _ = original
            plan = v3_cycle.approved(db, opening, key, digest)
        priced = rc1_targets.needs_prices(plan, fractional_history)
        options = dict(handover_read=handover and priced)
        if cash_review is not None:
            if migration or not cash_review.fees:
                raise PaperReadBlocked("RC1_FEE_UNCONFIRMED")
            options["cash_review"] = cash_review
        prior, cash, positions = _observe(client, opening, opened, priced, **options)
        if migration:
            if migration.close != close or migration.paper != client.account_id or "formation" not in plan:
                raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
            migration.history(client, opening)
        assets = _assets(client, plan["action_tickers"], inherited=migration.positions if migration else ())
        if any(assets.get(s) != asset for s, (asset, _) in positions.items()):
            raise PaperReadBlocked("RC1_POSITION_DISCREPANCY")
        account = rc1_targets.Account(
            account=client.account_id, session=str(opening), prior_equity=str(prior), cash=str(cash),
            assets=assets, balances={s: str(qty) for s, (_, qty) in positions.items()},
            quotes={}, price_session=str(close) if priced else None, fractional_history=fractional_history,
            migration=migration, cash_review=cash_review,
        )
        if _observe(client, opening, opened, priced, **options) != (prior, cash, positions):
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
        with check.publication(*source, account=account) as (_, current, saved):
            if original != current:
                raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
        check.check_sale_funding(client, account, saved)
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        return rc1_targets.Account.model_validate(saved["proposal"]["account"]), saved["request_id"]
    except PlanningRefused:
        raise
    except (psycopg.Error, ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OSError, EOFError):
        raise PaperReadBlocked("RC1_PAPER_INPUTS_INVALID") from None
