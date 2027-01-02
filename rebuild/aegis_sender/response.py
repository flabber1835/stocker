"""Validate one retail order observation without granting execution or settlement authority."""
from datetime import datetime, timedelta
from decimal import localcontext
import json
import re

from aegis_ira import broker, guard, guard_journal
from stocker_batch.planning import closing_calendar


# The order codec verifies identity, decimal amounts, lifecycle and duplicate keys.
# Admit only the ordinary retail equity fields, including nullable legacy fields.
_EMPTY = {"broker_reason", "event_outcome", "group_id", "group_role", "hwm", "ratio_qty", "source", "subtag"}
_FIELDS = _EMPTY | {
    "account_id", "asset_class", "asset_id", "canceled_at", "client_order_id", "created_at", "currency",
    "expired_at", "expires_at", "extended_hours", "failed_at", "filled_at", "filled_avg_price", "filled_qty",
    "id", "legs", "limit_price", "notional", "order_class", "order_id", "order_type", "origin",
    "position_intent", "qty", "replaced_at", "replaced_by", "replaces", "side", "status", "stop_price",
    "submitted_at", "symbol", "time_in_force", "trail_percent", "trail_price", "type", "updated_at",
}
_OPEN = ("accepted", "pending_new", "new", "partially_filled", "pending_cancel")
_SKEW = timedelta(seconds=2)


def _check(ok):
    if not ok:
        raise ValueError


def _continue(command, prior, seen, marked_at, observed_at):
    _check(type(prior) is broker.Observation)
    prior = broker.Observation.model_validate(prior)
    prior.receipt(command)
    _chronology(command, prior, {}, marked_at, observed_at)
    _check(prior.fee is prior.daily is None and not prior.partials and seen.broker == prior.broker)
    if prior.terminal:
        _check(seen.status == prior.status and seen.quantity == prior.quantity)
    elif not seen.terminal:
        _check(_OPEN.index(prior.status) <= _OPEN.index(seen.status))

    updates = {}
    for name in ("created_at", "submitted_at"):
        old, new = getattr(prior, name), getattr(seen, name)
        _check(old is None or new is None or new == old)
        updates[name] = old or new
    _check(seen.quantity >= prior.quantity)
    if seen.quantity == prior.quantity:
        _check(seen.price == prior.price and (prior.instant is None or seen.instant == prior.instant))
    elif prior.quantity:
        _check(seen.quantity * seen.price > prior.quantity * prior.price)
    if prior.lower_bound is not None:
        if seen.instant is None:
            updates["last_known"] = prior.lower_bound
        else:
            _check(seen.instant >= prior.lower_bound)
    if prior.first_fill_by or prior.quantity and seen.quantity > prior.quantity:
        updates["first_fill_by"] = prior.first_fill_by or prior.lower_bound
    return broker.Observation.model_validate(seen.model_copy(update=updates))


def _observed(seen, prior, observed_at):
    # Store local receipt times unchanged. Apply broker clock tolerance only once.
    acknowledged = prior.acknowledged_by if prior else None
    updates = {"acknowledged_by": acknowledged or observed_at}
    if seen.quantity:
        same = prior and seen.quantity == prior.quantity
        by = (prior.quantity_by if same else None) or observed_at
        updates["quantity_by"] = by
        # An observation bounds a missing fill time without inventing its execution instant.
        bounds = (seen.first_fill_by, seen.lower_bound, (by + _SKEW, 0))
        updates["first_fill_by"] = min(t for t in bounds if t is not None)
    return broker.Observation.model_validate(seen.model_copy(update=updates))


def _chronology(command, seen, row, marked_at, observed_at):
    _check(seen.status != "filled" or seen.instant is not None)
    calendar = closing_calendar(command.opening)
    start = (calendar.session_open(command.opening).to_pydatetime(), 0)
    close = (calendar.session_close(command.opening).to_pydatetime(), 0)
    # Submission may precede creation. Both must precede any known execution.
    times = seen.order_times()
    first = seen.first_fill_by or seen.lower_bound
    if first is not None:
        _check(start <= first and (seen.lower_bound is not None or seen.quantity_by is not None))
    if seen.lower_bound is not None:
        _check(first <= seen.lower_bound <= close)
    _check(all(start <= t <= close and (first is None or t <= first) for t in times))
    if seen.acknowledged_by is not None:
        _check(marked_at <= seen.acknowledged_by <= observed_at
               and all(t <= (seen.acknowledged_by + _SKEW, 0) for t in times))
        _check(bool(seen.quantity) == (seen.quantity_by is not None))
    if seen.quantity_by is not None:
        _check(seen.acknowledged_by <= seen.quantity_by <= observed_at
               and first <= (seen.quantity_by + _SKEW, 0)
               and (seen.lower_bound is None or seen.lower_bound <= (seen.quantity_by + _SKEW, 0)))
    actual = [*times, seen.lower_bound, first]
    latest = max(start, seen.lower_bound or start, *times)
    if "expires_at" in row:
        _check(guard.fill_time(row["expires_at"]) >= latest)
    for field in ("canceled_at", "expired_at", "failed_at", "updated_at"):
        if row.get(field) is not None:
            stamp = guard.fill_time(row[field])
            _check(stamp >= latest)
            actual.append(stamp)
            latest = stamp
    if marked_at is not None:
        _check(all((marked_at - _SKEW, 0) <= t <= (observed_at + _SKEW, 0)
                   for t in actual if t is not None))


class History(guard.Record):
    seen: broker.Observation
    received: datetime
    terminal: tuple[datetime, int] | None
    terminal_by: tuple[datetime, int] | None
    first_update: tuple[datetime, int] | None
    updated: tuple[datetime, int] | None


def advance(command, reply, marked, wall, raw, hint) -> bytes:
    """Validate the next observation while the exercise ledger holds its row lock."""
    previous = History.model_validate_json(raw) if raw is not None else None
    prior = previous.seen if previous else None
    _check(hint is None or type(hint) is broker.Observation and hint == prior)
    _check(previous is None or marked <= previous.received <= wall)
    seen, row = _decode(command, *reply, prior=prior, marked_at=marked, observed_at=wall)
    terminal = next((guard.fill_time(row[key]) for key in ("canceled_at", "expired_at", "failed_at")
                     if row.get(key) is not None), None)
    updated = guard.fill_time(row["updated_at"]) if row.get("updated_at") is not None else None
    first_update = (previous.first_update if previous else None) or updated
    _check(first_update is None or all(t <= first_update for t in seen.order_times()))
    terminal_by = previous.terminal_by if previous else None
    if seen.terminal:
        terminal_by = min(t for t in (terminal_by, (wall + _SKEW, 0), updated) if t is not None)
    if previous:
        _check(not previous.terminal or not terminal or terminal == previous.terminal)
        _check(not previous.updated or not updated or updated >= previous.updated)
        terminal = terminal or previous.terminal
        updated = updated or previous.updated
    if terminal_by is not None:
        _check(terminal is None or terminal <= terminal_by)
        latest = terminal or terminal_by
        _check(all(t <= latest for t in (*seen.order_times(), seen.lower_bound) if t is not None))
    history = History(seen=seen, received=wall, terminal=terminal, terminal_by=terminal_by,
                      first_update=first_update, updated=updated)
    return history.model_dump_json().encode("utf-8")


def decode(command, status, content_type, body, *, prior=None, marked_at=None, observed_at=None):
    return _decode(command, status, content_type, body, prior=prior, marked_at=marked_at, observed_at=observed_at)[0]


def _decode(command: guard_journal.Intent, status: int, content_type: str, body: bytes, *,
           prior: broker.Observation | None = None, marked_at: datetime | None = None,
           observed_at: datetime | None = None) -> tuple[broker.Observation, dict]:
    """An inconclusive reply never establishes absence or permits another submission."""
    try:
        _check(type(status) is int and status == 200 and type(content_type) is str and len(content_type) <= 128
               and re.fullmatch(r"application/json(?:;[ \t]*charset=utf-8)?", content_type, re.I | re.ASCII))
        _check(marked_at is observed_at is None or
               guard._utc(marked_at) and guard._utc(observed_at) and marked_at <= observed_at)
        with localcontext() as ctx:
            ctx.prec = 64
            seen = broker.decode(command, body, require_fee=True)
            row = json.loads(body.decode("utf-8"))
            intent = "buy_to_open" if command.side == "buy" else "sell_to_close"
            _check(row.keys() <= _FIELDS and all(row.get(key) is None for key in _EMPTY)
                   and row.get("position_intent", intent) == intent and row.get("origin") in (None, "client")
                   and seen.broker not in (command.account, command.asset))
            if prior is not None:
                seen = _continue(command, prior, seen, marked_at, observed_at)
            if observed_at is not None:
                seen = _observed(seen, prior, observed_at)
            _chronology(command, seen, row, marked_at, observed_at)
            return seen, row
    except Exception:
        pass
    raise ValueError("Unverified order response")
