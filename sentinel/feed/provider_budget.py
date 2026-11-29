"""Monotonic acquisition units and isolated, restart-safe provider cooldowns."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import time


_deadline = ContextVar("source_acquisition_deadline", default=None)
_COOLDOWNS = "provider-rate-limits.sqlite"
MAX_PROVIDER_COOLDOWN_SECONDS = 3600
_INVALID_HINT_COOLDOWN_SECONDS = 60


def remaining():
    end = _deadline.get()
    return None if end is None else max(0.0, end - time.monotonic())


@contextmanager
def budget(seconds):
    end = time.monotonic() + seconds
    outer = _deadline.get()
    token = _deadline.set(end if outer is None else min(end, outer))
    try:
        yield
    finally:
        _deadline.reset(token)


def cache_root():
    root = Path(os.environ.get("SENTINEL_STATE_DIR", tempfile.gettempdir())) / "source-cache-v1"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def _connection():
    left = remaining()
    conn = sqlite3.connect(cache_root() / _COOLDOWNS, timeout=5 if left is None else min(left, 5))
    conn.execute("CREATE TABLE IF NOT EXISTS cooldown (provider TEXT PRIMARY KEY, until REAL)")
    return conn


def defer_for(seconds, *, provider):
    """Persist only a finite provider wait; return the effective delay."""
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or isinstance(seconds, float) and not math.isfinite(seconds)):
        seconds = _INVALID_HINT_COOLDOWN_SECONDS
    delay = min(MAX_PROVIDER_COOLDOWN_SECONDS, max(1, seconds))
    key = hashlib.sha256(provider.encode()).hexdigest()
    conn = _connection()
    try:
        with conn:
            conn.execute("INSERT INTO cooldown VALUES (?,?) ON CONFLICT(provider) "
                         "DO UPDATE SET until=MAX(until,excluded.until)",
                         (key, time.time() + delay))
    finally:
        conn.close()
    return delay


def cooldown_remaining(provider):
    if not (cache_root() / _COOLDOWNS).exists():
        return 0
    key = hashlib.sha256(provider.encode()).hexdigest()
    conn = _connection()
    try:
        row = conn.execute("SELECT until FROM cooldown WHERE provider=?", (key,)).fetchone()
        if row is None:
            return 0
        now = time.time()
        until = row[0]
        if (not isinstance(until, (int, float))
                or isinstance(until, float) and not math.isfinite(until)
                or until - now > MAX_PROVIDER_COOLDOWN_SECONDS):
            # A pre-upgrade hint or malformed cache value cannot strand every
            # later acquisition. Narrow the expiry once, preserving provider
            # isolation and any concurrently replaced row.
            bounded_until = now + MAX_PROVIDER_COOLDOWN_SECONDS
            with conn:
                conn.execute("UPDATE cooldown SET until=? WHERE provider=? AND until IS ?",
                             (bounded_until, key, until))
                refreshed = conn.execute(
                    "SELECT until FROM cooldown WHERE provider=?", (key,)).fetchone()
            until = refreshed[0] if refreshed is not None else bounded_until
            if (not isinstance(until, (int, float))
                    or isinstance(until, float) and not math.isfinite(until)):
                return MAX_PROVIDER_COOLDOWN_SECONDS
        return min(MAX_PROVIDER_COOLDOWN_SECONDS, max(0, until - now))
    finally:
        conn.close()
