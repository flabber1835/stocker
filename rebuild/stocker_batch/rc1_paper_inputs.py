"""Build a new, non-dispatchable RC1 preview from read-only PAPER evidence."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from uuid import UUID

import psycopg

from . import alpaca_data, disputes, execution, paper_morning, paper_orders, postgres, rc1_integrity
from . import rc1_paper_check as check, rc1_preview, rc1_report, rc1_supervised, rc1_targets, v3_broker, v3_cycle
from .alpaca_paper import PaperClient, PaperReadBlocked
from .planning import PlanningRefused, adjacent_sessions, closing_calendar
from .v3_allocation import BILL


@contextmanager
def _publication(dsn, previous, close, opening, paper, shadow, *, account=None):
    with check._planning_connection(dsn) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if db.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS "
                      f"(SELECT FROM {execution.PAPER_ACCOUNT})").fetchone()[0]:
            raise PaperReadBlocked("SENTINEL_OFFLINE_REQUIRED")
        if disputes.held(db, opening):
            raise PaperReadBlocked("PLAN_DISPUTED")
        if account is None:
            saved = None
            snapshot = rc1_report._snapshot(db, close)
        else:
            saved, capture = rc1_preview._current(db, close, account)
            snapshot = rc1_report._decision(db, close, capture)
        row = db.execute(f"""
            SELECT p.request_id, p.account FROM stocker_rebuild.rc1_publication p
            JOIN {postgres.TABLE} c ON c.request_id = p.request_id
            JOIN LATERAL json_to_record((c.frozen_input->>'snapshot')::json)
                AS frozen(prior_request_id text, prior_digest text) ON true
            LEFT JOIN stocker_rebuild.rc1_rehearsal r ON r.session = p.session
            LEFT JOIN stocker_rebuild.rc1_publication prev ON prev.session = %s
            WHERE p.session = %s AND (
                (p.seed IS NOT NULL AND r.session IS NULL AND c.result->'plan'->>'action_parent' IS NULL
                    AND frozen.prior_request_id IS NULL AND frozen.prior_digest IS NULL
                    AND NOT EXISTS (SELECT FROM stocker_rebuild.rc1_publication WHERE session < p.session))
                OR (p.seed IS NULL AND prev.account = p.account AND r.account = p.account
                    AND c.result->'plan'->>'action_parent' = prev.request_id
                    AND (frozen.prior_request_id, frozen.prior_digest) = (prev.request_id, prev.plan_digest)
                    AND (r.request_id, r.plan_digest) = (prev.request_id, prev.plan_digest)))
        """, (previous, close)).fetchone()
        if not row:
            raise PaperReadBlocked("RC1_PREDECESSOR_MISMATCH")
        key, owner = row
        if not owner.int or owner == paper or (shadow is not None and owner != shadow):
            raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
        yield db, (key, snapshot["plan_digest"], owner, snapshot["capture"]), saved


def _check_clock(client, opening, opened, *, resize):
    clock = paper_orders.MarketClock.model_validate(client.request("/v2/clock"))
    now = paper_morning.utcnow()
    start = opened + timedelta(minutes=1) if resize else opened
    if (not clock.is_open or not start <= min(now, clock.timestamp)
            or max(now, clock.timestamp) >= opened + paper_orders.OPENING_WINDOW
            or abs(now - clock.timestamp) > timedelta(minutes=2)
            or clock.next_close != closing_calendar(opening).session_close(opening).to_pydatetime()):
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")


def _observe(client, opening, opened, resize):
    equity = v3_broker.opening_account(client)
    _check_clock(client, opening, opened, resize=resize)
    actual = v3_broker.observe(client, client.account_id, opening, expected=equity)
    if actual.activity or actual.cash != equity.cash:
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    return equity.last_equity, actual.cash, {p.symbol: (p.asset_id, p.shares) for p in actual.positions}


class _Asset(paper_orders.Asset):
    id: UUID


def _assets(client, tickers):
    symbols = set(tickers.values()) | {BILL}
    if len(symbols) != len(tickers) + 1 or not all(map(paper_orders.valid_paper_symbol, symbols)):
        raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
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
          shadow_account: UUID | None = None) -> tuple[rc1_targets.Account, str]:
    """Caller owns the dedicated PAPER lock and independently checks the BIL pin."""
    if not planning_dsn or not planning_dsn.strip():
        raise PaperReadBlocked("RC1_PLANNING_DSN_REQUIRED")
    if not isinstance(client, PaperClient) or not client.account_id.int:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    calendar = closing_calendar(close)
    previous, opening = adjacent_sessions(calendar, close)
    opened = calendar.session_open(opening).to_pydatetime()
    deadline = rc1_supervised._deadline(opening)
    source = planning_dsn, previous, close, opening, client.account_id, shadow_account
    try:
        with _publication(*source) as (db, original, _):
            key, digest, owner, _ = original
            rc1_integrity.verify_current(db, owner, publication=(key, close))
            plan = v3_cycle.approved(db, opening, key, digest)
        resize = plan["resize_snapshot"] is not None
        prior, cash, positions = _observe(client, opening, opened, resize)
        assets = _assets(client, plan["action_tickers"])
        if any(assets.get(s) != asset for s, (asset, _) in positions.items()):
            raise PaperReadBlocked("RC1_POSITION_DISCREPANCY")
        account = rc1_targets.Account(
            account=client.account_id, session=str(opening), prior_equity=str(prior), cash=str(cash),
            assets=assets, balances={s: str(qty) for s, (_, qty) in positions.items()},
            quotes=_opening_prices(assets, opened) if resize else {},
        )
        if _observe(client, opening, opened, resize) != (prior, cash, positions):
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
        with _publication(*source, account=account) as (_, current, saved):
            if original != current:
                raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        return account, saved["request_id"]
    except PlanningRefused:
        raise
    except (psycopg.Error, ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OSError, EOFError):
        raise PaperReadBlocked("RC1_PAPER_INPUTS_INVALID") from None
