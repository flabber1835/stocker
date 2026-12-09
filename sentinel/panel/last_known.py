"""Dated history for an explicitly non-current browser navigation."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import os
import pickle
from dataclasses import dataclass, field
from threading import Lock

MAX_BYTES = 2 * 1024 * 1024
_lock = Lock()
_value = None
_cold_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='dashboard-cold-read')
_cold_request = None


@dataclass
class _Entry:
    content: bytes
    rendered: bool = False
    lock: Lock = field(default_factory=Lock)


def remember(configuration, panel):
    global _value
    # Only this process serializes these detached inputs. No wire/cache/database
    # bytes are ever accepted here or deserialized by the fallback.
    body = pickle.dumps(panel, protocol=5)
    with _lock:
        _value = (configuration, _Entry(body)) if len(body) <= MAX_BYTES else None


def read(configuration):
    from sentinel.panel.render import render
    with _lock:
        if _value is None or _value[0] != configuration:
            return None
        entry = _value[1]
    with entry.lock:
        if not entry.rendered:
            html = render(pickle.loads(entry.content), refresh_pending=True).encode('utf-8')
            entry.content = html if len(html) <= MAX_BYTES else b''
            entry.rendered = True
        return entry.content or None


def clear():
    global _value
    with _lock:
        _value = None


def cold_navigation(configuration, *, timeout=.75):
    """Spend at most one extra paint budget, with one optional database read in flight."""
    global _cold_request
    with _lock:
        if _cold_request is None or _cold_request[1].done():
            _cold_request = configuration, _cold_pool.submit(cold_cards, configuration[1])
        elif _cold_request[0] != configuration:
            return []
        future = _cold_request[1]
    try:
        return future.result(timeout=timeout)
    except Exception:
        return []  # A delayed or unavailable history source still has a launch screen.


def cold_cards(database_url):
    """A cold browser may read the installed PAPER history without a health owner."""
    import psycopg
    from sentinel.feed import store
    from sentinel.panel import review_store, saved_plan, sources
    from sentinel.panel.overview import _clock

    if not database_url or os.getenv('SENTINEL_REVIEWED_DEPLOYMENT_MODE') not in {'dual', 'paper'}:
        return []
    if sources._selected_trading_endpoint().broker_namespace != 'alpaca':
        return []
    cards = []
    with closing(store.connect(database_url, connect_timeout=2, statement_timeout_ms=500)) as conn:
        conn.read_only = True
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with conn.transaction(force_rollback=True):
            now = review_store.database_now(conn)
            plan = saved_plan.read_published(conn, expected_broker='alpaca')  # Isolated cache-only lookup.
            if plan is not None and plan.created_at <= now < plan.execute_at and (
                    plan.observation_at is None or plan.observation_at <= now):
                cards.append(['Saved paper plan for '+str(plan.effective_session),
                              'Saved '+_clock(plan.created_at), 'Recorded shares: '+_clock(plan.observation_at),
                              str(len(plan.legs))+' saved targets'])
            try:
                with conn.transaction():
                    account = _recorded_account_card(conn, now)
            except (psycopg.Error, ValueError, ArithmeticError, TypeError, KeyError):
                account = None
            if account:
                cards.append(account)
    return cards


def _recorded_account_card(conn, now):
    from sentinel.panel import model, overview_data, sources
    from sentinel.panel.overview import _clock
    account = sources._latest_account_evidence(conn)
    bound = sources._bound_account_id(conn)
    row = model.alpaca_account_row(available=account is not None, expected_account_id=bound, **(account or {}))
    if row.status == model.OK and row.as_of is not None and row.as_of <= now:
        observed = overview_data.account_overview(account, expected_account_id=bound)
        if observed is not None:
            return ['Recorded paper account', 'Account snapshot: '+_clock(observed.observed_at),
                    f'Account value ${observed.equity:,.2f}', f'Cash ${observed.cash:,.2f}']
    return None
