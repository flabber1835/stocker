"""Account-bound native fill receipts for URL-selected notifications only.

No financial ledger writes, completeness claims, or broker mutations live here.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

from sentinel.automation import outbox
from sentinel.execution import fill_integrity, journal, native_activity
from sentinel.execution.identity import ALPACA_PAPER_BROKER


SINCE_ENV = "SENTINEL_FILL_NOTIFICATIONS_SINCE"
DEADLINE_SECONDS = 18
POLL_SECONDS = 30
_BATCH_SIZE = 3
_NATIVE_POLL_STATES = ("ACKNOWLEDGED", "PARTIALLY_FILLED", "CANCEL_PENDING")


class FillNotificationRefused(ValueError):
    pass


def _binding(conn, *, config=None):
    if config is not None:
        from sentinel.trading_environment import TradingEnvironment
        if config.environment is TradingEnvironment.LIVE:
            from sentinel.execution.trading_readonly import live_binding
            return live_binding(conn, config=config)
    from sentinel import local_paper
    value = local_paper.bound_account(conn)
    if value is None:
        raise FillNotificationRefused("LOCAL_PAPER_REQUIRED")
    return (value.deployment_id, value.broker, value.broker_account_id,
            value.takeover_epoch)


def _existing(conn, *, client_keys=None, fill_keys=None):
    predicates, params = [], []
    for field, keys in (('client_key', client_keys), ('fill_key', fill_keys)):
        if keys is not None:
            predicates.append(f"payload->>'{field}'=ANY(%s)")
            params.append(sorted(keys))
    rows = conn.execute(
        "SELECT payload FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'"
        + (" AND " + " AND ".join(predicates) if predicates else ""), tuple(params)).fetchall()
    return [row[0] for row in rows]


def _coverage(payloads):
    covered = {}
    for payload in payloads:
        key = payload.get('client_key')
        covered[key] = covered.get(key, Fraction(0)) + Fraction(Decimal(payload['quantity']))
    return covered


def _receipts_by_fill(payloads):
    result = {}
    for payload in payloads:
        result.setdefault(payload.get('fill_key'), []).append(payload)
    return result


def _command(row, covered):
    command = dict(zip(("client_key", "broker_order_id", "broker_id", "symbol",
        "security_id", "side", "quantity", "filled_quantity", "order_terms",
        "notional", "state"), row, strict=True))
    command["covered"] = Fraction(covered)
    return command


def _legacy_candidates(conn, bound, since, *, rotation):
    rows = conn.execute(
        "SELECT client_key,broker_order_id,broker_instrument_id,symbol,security_id,side,"
        " quantity,filled_quantity,order_terms,notional,state FROM sentinel_commands"
        " WHERE broker=%s AND broker_account_id=%s AND deployment_id=%s"
        " AND takeover_epoch=%s AND created_at>=%s"
        " AND (filled_quantity>0 OR state=ANY(%s))"
        " AND broker_order_id IS NOT NULL ORDER BY updated_at DESC,client_key",
        (bound[1], bound[2], bound[0], bound[3], since,
         list(_NATIVE_POLL_STATES))).fetchall()
    if not rows:
        return []
    covered = _coverage(_existing(conn, client_keys={row[0] for row in rows}))
    eligible = []
    for row in rows:
        command = _command(row, covered.get(row[0], Fraction(0)))
        if (command["covered"] < Fraction(command["filled_quantity"])
                or command["state"] in _NATIVE_POLL_STATES):
            eligible.append(command)
    if len(eligible) > _BATCH_SIZE:
        offset = (rotation * _BATCH_SIZE) % len(eligible)
        eligible = eligible[offset:] + eligible[:offset]
    return eligible[:_BATCH_SIZE]


def _candidates(conn, bound, since, *, rotation):
    """Select a rotating batch in one snapshot before retrieving order fields."""
    rows = conn.execute("""
        WITH scoped AS MATERIALIZED (
            SELECT client_key, filled_quantity, state, updated_at
            FROM sentinel_commands
            WHERE broker=%s AND broker_account_id=%s AND deployment_id=%s
              AND takeover_epoch=%s AND created_at>=%s
              AND (filled_quantity>0 OR state=ANY(%s))
              AND broker_order_id IS NOT NULL
        ), quantities AS (
            SELECT c.client_key,
                   CASE WHEN a.payload->>'quantity' ~ %s
                        THEN (a.payload->>'quantity')::numeric END AS quantity
            FROM sentinel_alert_outbox a
            JOIN scoped c ON c.client_key=a.payload->>'client_key'
            WHERE a.event_type='BROKER_FILL'
        ), coverage AS MATERIALIZED (
            SELECT client_key, sum(quantity) AS covered,
                   bool_or(quantity IS NULL) AS legacy
            FROM quantities GROUP BY client_key
        ), eligible AS (
            SELECT s.client_key, coalesce(c.covered,0) AS covered,
                   row_number() OVER (ORDER BY s.updated_at DESC,s.client_key)-1 AS slot,
                   count(*) OVER () AS total
            FROM scoped s LEFT JOIN coverage c USING (client_key)
            WHERE s.filled_quantity>coalesce(c.covered,0) OR s.state=ANY(%s)
        ), batch AS (
            SELECT client_key,covered, CASE WHEN total<=%s THEN slot
                ELSE mod(slot+total-mod(%s,total),total) END AS ordinal
            FROM eligible ORDER BY ordinal LIMIT %s
        )
        SELECT EXISTS (SELECT FROM coverage WHERE legacy),
               c.client_key,c.broker_order_id,c.broker_instrument_id,c.symbol,
               c.security_id,c.side,c.quantity,c.filled_quantity,c.order_terms,
               c.notional,c.state,b.covered
        FROM (SELECT 1) seed LEFT JOIN batch b ON true
        LEFT JOIN sentinel_commands c USING (client_key)
        ORDER BY b.ordinal
        """, (bound[1], bound[2], bound[0], bound[3], since, list(_NATIVE_POLL_STATES),
              r'^[+-]?[0-9]{1,80}(\.[0-9]{1,80})?$', list(_NATIVE_POLL_STATES),
              _BATCH_SIZE, rotation * _BATCH_SIZE, _BATCH_SIZE)).fetchall()
    if rows[0][0]:
        return _legacy_candidates(conn, bound, since, rotation=rotation)
    return [_command(row[1:-1], row[-1]) for row in rows if row[1] is not None]


def _enrollment(conn, now):
    since = native_activity.aware_time(os.environ[SINCE_ENV])
    activated = conn.execute(
        "SELECT web_push_activated_at FROM sentinel_notification_policy WHERE id=1").fetchone()
    if activated is None:
        raise FillNotificationRefused("NOTIFICATION_POLICY_MISSING")
    since = max(since, activated[0])
    if since > now:
        raise FillNotificationRefused("FUTURE_NOTIFICATION_BOUNDARY")
    return since


def paper_work_pending(conn, *, now):
    """Read-only admission. The child independently repeats the selected read."""
    since = _enrollment(conn, now)
    return bool(_candidates(conn, _binding(conn), since, rotation=0))


def _check_order(command, order):
    from sentinel.execution.contract import OrderTerms
    if not isinstance(order, dict):
        raise FillNotificationRefused("EXACT_ORDER_REQUIRED")
    expected = {"id": command["broker_order_id"],
                "client_order_id": command["client_key"],
                "asset_id": command["broker_id"],
                "side": command["side"].lower()}
    if any(order.get(k) != v for k, v in expected.items()):
        raise FillNotificationRefused("COMMAND_ORDER_IDENTITY_CHANGED")
    native_qty = None if order.get("qty") is None else native_activity._decimal(order["qty"], positive=True)
    native_notional = None if order.get("notional") is None else native_activity._decimal(order["notional"], positive=True)
    native_filled = native_activity._decimal(order.get("filled_qty"))
    if (native_qty != command["quantity"] or native_notional != command.get("notional")
            or native_filled < command["filled_quantity"]
            or order.get("replaces") or order.get("replaced_by")):
        raise FillNotificationRefused("COMMAND_ORDER_ECONOMICS_CHANGED")
    terms = OrderTerms(order["type"], order["time_in_force"],
                       None if order.get("limit_price") is None else Decimal(order["limit_price"]),
                       order_class=order.get("order_class") or "simple",
                       extended_hours=order.get("extended_hours", False))
    if terms.to_dict() != command["order_terms"]:
        raise FillNotificationRefused("COMMAND_ORDER_TERMS_CHANGED")
    return native_filled


def _notification_order(order):
    """Bound nanosecond order time at the activity wire's microsecond precision."""
    raw = order.get("filled_at")
    return dict(order, filled_at=native_activity.activity_clock_ceiling(raw).isoformat()) if raw else order


async def _activities(reader, order_id, *, completed_at):
    items, seen, token = [], set(), None
    for _ in range(10):
        params = {"order_id": order_id, "direction": "asc", "page_size": 100}
        if token:
            params["page_token"] = token
        page = await reader._get("/v2/account/activities/FILL", params)
        observed_at = completed_at()
        if not isinstance(page, list) or len(page) > 100:
            raise FillNotificationRefused("MALFORMED_FILL_PAGE")
        for item in page:
            native_id = item.get("id") if isinstance(item, dict) else None
            if not native_id or native_id in seen:
                raise FillNotificationRefused("REPEATED_OR_MISSING_FILL_ID")
            seen.add(native_id)
            items.append((item, observed_at))
        if len(page) < 100:
            return items
        token = page[-1]["id"]
    raise FillNotificationRefused("FILL_PAGE_LIMIT")


async def _collect(conn, *, reader, since, now, config=None, rotation=0, response_clock=None):
    bound = _binding(conn) if config is None else _binding(conn, config=config)
    candidates = _candidates(conn, bound, since, rotation=rotation)
    conn.commit()  # No transaction or execution-writer lock spans network I/O.
    if not candidates:
        return 0
    first = await reader.identify_account()
    native = native_activity._uuid(first.raw.get("id"), "NATIVE_ACCOUNT_ID_REQUIRED")
    if first.account_id != bound[2] or first.broker != bound[1] or not native:
        raise FillNotificationRefused("BROKER_ACCOUNT_CHANGED")
    subject = hashlib.sha256(outbox._json({"binding": bound, "native": native}).encode()).hexdigest()
    alerts = []
    observed_at = now
    def completed_at():
        nonlocal observed_at
        if response_clock is not None:
            completed = response_clock()
            if not observed_at <= completed <= now + timedelta(seconds=DEADLINE_SECONDS):
                raise FillNotificationRefused("ACTIVITY_OBSERVATION_CLOCK_INVALID")
            observed_at = completed
        return observed_at

    for command in candidates:
        order = await reader._get("/v2/orders/" + command["broker_order_id"])
        native_filled = _check_order(command, order)
        if Fraction(native_filled) <= command["covered"]:
            continue
        activities = await _activities(reader, command["broker_order_id"], completed_at=completed_at)
        fills = []
        for raw, page_at in activities:
            result = native_activity.normalize_activity(
                raw, subject_sha256=subject, account_id=native, broker=bound[1],
                order=order if bound[1] == ALPACA_PAPER_BROKER else _notification_order(order))
            if result.disposition == "QUARANTINED" or result.fill is None:
                raise FillNotificationRefused(result.reason_code or "NATIVE_FILL_REQUIRED")
            fill = result.fill
            if fill.executed_at > page_at:
                raise FillNotificationRefused("FUTURE_FILL")
            if (command["side"] == "BUY" and order.get("limit_price") is not None
                    and fill.price > Decimal(order["limit_price"])):
                raise FillNotificationRefused("FILL_EXCEEDS_LIMIT")
            fills.append(fill.as_broker_fill())
            if fill.executed_at < since:
                continue
            key = journal.fill_fingerprint(fills[-1])
            alert = outbox._fill_alert((fill.broker_order_id, key, fill.client_key,
                command["client_key"], fill.quantity, fill.price, fill.executed_at,
                command["side"], command["security_id"], command["symbol"], 1))
            if alert["event_type"] != "BROKER_FILL":
                raise FillNotificationRefused("NATIVE_COMMAND_IDENTITY_INVALID")
            alert["payload"].pop("reconstructed_from_durable_fill", None)
            alert["payload"].update(notification_only=True,
                source="ALPACA_ORDER_ACTIVITIES_V1", native_activity=raw,
                native_account_id=native, binding=list(bound),
                native_order_filled_at=order.get("filled_at"))
            if config is not None:
                alert["payload"].update(environment=config.environment.value,
                    base_url=config.trading_endpoint.base_url, broker=bound[1])
            alerts.append(alert)
        # Reuse actual adapter normalization and the existing exact arithmetic
        # checks, without claiming that account-wide history is complete.
        broker_order = reader._to_order(order)
        from sentinel.execution.contract import BrokerObservation
        fill_integrity.validate(BrokerObservation(observed_at, account_identity=first, orders=(broker_order,),
            fills=tuple(fills)), {broker_order.broker_order_id: broker_order})
    last = await reader.identify_account()
    if (last.account_id, last.broker, last.raw.get("id")) != (first.account_id, first.broker, native):
        raise FillNotificationRefused("BROKER_ACCOUNT_CHANGED")
    current = _binding(conn) if config is None else _binding(conn, config=config)
    if current != bound:
        raise FillNotificationRefused("DURABLE_BINDING_CHANGED")
    existing = _receipts_by_fill(_existing(conn, fill_keys={alert['payload']['fill_key'] for alert in alerts}))
    for alert in alerts:
        payload = alert["payload"]
        prior_receipts = existing.get(payload['fill_key'], ())
        for prior in prior_receipts:
            if not outbox._same_fill_receipt(prior, payload):
                raise FillNotificationRefused("NATIVE_FILL_ID_REUSED")
            if prior.get("native_activity", payload["native_activity"]) != payload["native_activity"]:
                raise FillNotificationRefused("NATIVE_FILL_CHANGED")
        if not prior_receipts:
            # The ledger can win the insert after the preceding read. Compare
            # the exact immutable fill on conflict, including both provenances.
            try:
                with conn.cursor() as cur:
                    outbox._insert_fill_receipt(cur, alert)
            except outbox.ImmutableAlertChanged as exc:
                raise FillNotificationRefused("NATIVE_FILL_ID_REUSED") from exc
            existing[payload['fill_key']] = [payload]
    conn.commit()
    return len(alerts)


async def collect(conn, *, config, reader=None, now=None, rotation=0):
    """Collect positive native facts; never infer a fill from an order average."""
    if not os.environ.get(SINCE_ENV):
        return 0
    response_clock = (lambda: datetime.now(timezone.utc)) if now is None else None
    now = response_clock() if response_clock is not None else now
    since = _enrollment(conn, now)
    from sentinel.trading_environment import TradingEnvironment
    live = config.environment is TradingEnvironment.LIVE
    if live:
        from sentinel.execution.trading_readonly import live_monitoring_reader
        reader = live_monitoring_reader(config, reader)
    else:
        config.assert_paper()
    if reader is None:
        from sentinel.execution.alpaca import AlpacaExecutionBroker
        reader = AlpacaExecutionBroker(api_key=config.alpaca_key,
            secret_key=config.alpaca_secret, base_url=config.base_url)
    async def observe():
        scope = getattr(reader, '_observation_scope', None) if not live else None
        async with scope(timeout=DEADLINE_SECONDS) if callable(scope) else nullcontext():
            return await _collect(conn, reader=reader, since=since, now=now,
                config=config if live else None, rotation=rotation, response_clock=response_clock)
    return await asyncio.wait_for(observe(), DEADLINE_SECONDS)
