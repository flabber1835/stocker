"""Bounded operational handoff after a canonical commit, never financial GO."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json

from sentinel import shadow_health_projection as projection
from sentinel.feed import publication, store

SCHEMA = 'sentinel.shadow-health-renewal/1'
MAX_SECONDS = 120


def _path(target):
    return target.with_name('shadow-health-renewal.json')


def retire(target):
    """Only the fully verified projection publisher calls this after its write."""
    _path(target).unlink(missing_ok=True)


def _signature(value):
    return publication._receipt_hmac({'purpose': SCHEMA, 'pending_renewal': value})


def _owner(value):
    return {key: value[key] for key in ('incarnation', 'attempt_id', 'live_worker')}


def _raw(target):
    with target.open('rb') as stream:
        value = stream.read(projection.MAX_BYTES+1)
    if len(value) > projection.MAX_BYTES:
        raise ValueError('health renewal exceeds bound')
    return value


def _hint(config, target, now):
    signed = projection._signed_projection(config, target)
    projection._temporal_health(signed, now)
    return signed, hashlib.sha256(_raw(target)).hexdigest()


def _read(target):
    raw = _raw(_path(target))
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or set(envelope) != {'renewal', 'hmac_sha256'}:
        raise ValueError('health renewal envelope changed')
    value = envelope['renewal']
    if (not isinstance(value, dict) or set(value) != {'schema', 'config_sha256', 'hint_sha256',
            'inventory_sha256', 'target_session', 'owner', 'created_at', 'valid_until'}
            or value['schema'] != SCHEMA
            or not hmac.compare_digest(str(envelope['hmac_sha256']), _signature(value))):
        raise ValueError('health renewal authentication changed')
    return value


def publish(config, conn, *, session, owner, target=None, now=None):
    """Canonical producer only, strictly after a durable candidate/authority commit.

    The caller retains the canonical session writer lock. Repeated publication
    for this attempt and original hint preserves the first deadline, including
    across the second (authority) commit.
    """
    if not config.operational_source_only or owner is None:
        return False
    from psycopg.pq import TransactionStatus
    from sentinel.execution.journal import WRITER_LOCK_KEY
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('health renewal requires a completed commit')
    held = conn.execute("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
        "AND pid=pg_backend_pid() AND classid=%s AND objid=%s AND objsubid=1 "
        "AND mode='ExclusiveLock' AND granted)",
        (WRITER_LOCK_KEY >> 32, WRITER_LOCK_KEY & 0xffffffff)).fetchone()[0]
    if not held:
        raise ValueError('health renewal requires canonical writer ownership')
    instant = now or datetime.now(timezone.utc)
    target = target or projection.path()
    old, hint = _hint(config, target, instant)
    if old.waiting_session != session:
        return False
    inventory, present = projection._inventory(conn)
    if not present or inventory == old.inventory_sha256:
        return False
    if not owner['armed_at'] <= instant < owner['worker_deadline']:
        return False
    created = instant
    end = min(instant + timedelta(seconds=MAX_SECONDS), owner['worker_deadline'])
    try:
        prior = _read(target)
    except FileNotFoundError:
        prior = None
    # An unreadable signed handoff is not an opportunity to restart its clock.
    if prior and prior['hint_sha256'] == hint and prior['owner'] == _owner(owner):
        created = projection._utc(prior['created_at'])
        end = min(end, projection._utc(prior['valid_until']))
    value = dict(schema=SCHEMA, config_sha256=projection._config(config), hint_sha256=hint,
        inventory_sha256=inventory, target_session=session, owner=_owner(owner),
        created_at=created.isoformat(), valid_until=end.isoformat())
    projection._write({'renewal': value, 'hmac_sha256': _signature(value)}, _path(target))
    return True


def pending(config, *, owner, target, now=None):
    """Read current metadata and exact owner; never return a financial verdict."""
    if owner is None or not config.operational_source_only:
        return False
    instant = now or datetime.now(timezone.utc)
    try:
        old, hint = _hint(config, target, instant)
        value = _read(target)
        begin, end = map(projection._utc, (value['created_at'], value['valid_until']))
        if (value['config_sha256'] != projection._config(config) or value['hint_sha256'] != hint
                or value['owner'] != _owner(owner) or value['target_session'] != old.waiting_session
                or not owner['armed_at'] <= begin <= instant < min(end, owner['worker_deadline'])
                or not end <= begin + timedelta(seconds=MAX_SECONDS)):
            return False
        conn = store.connect(config.database_url, connect_timeout=1, statement_timeout_ms=750)
        try:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            inventory, present = projection._inventory(conn)
            return present and inventory == value['inventory_sha256'] and inventory != old.inventory_sha256
        finally:
            conn.rollback()
            conn.close()
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return False
