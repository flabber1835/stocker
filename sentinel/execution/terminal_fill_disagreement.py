"""Distinguish a repeated terminal price contradiction from a moving broker read."""
from datetime import datetime
from fractions import Fraction
import hashlib
import json

from sentinel.execution.identity import ALPACA_PAPER_BROKER
from sentinel.execution.journal import JournalUnitOfWork


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _read(conn, key):
    row = conn.execute('SELECT state FROM sentinel_processed_sessions WHERE cursor_name=%s', (key,)).fetchone()
    if row is None or key != 'native-fill-refusal:' + _digest(row[0]):
        raise ValueError('retained native fill refusal digest mismatch')
    return row[0]


def _evidence(refusal, order_id):
    if (refusal['schema'] != 'sentinel.native-fill-refusal/1'
            or refusal['reason'] != 'native fill gross notional contradicts cumulative order'):
        return None
    observation = refusal['observation']
    account = observation['account_identity']
    if not account or account['broker'] != ALPACA_PAPER_BROKER or observation['completeness'] != 'COMPLETE':
        return None
    exact = next((e for e in observation['exact_order_evidence']
                  if e['order'] and e['order']['broker_order_id'] == order_id), None)
    if not exact or exact['order']['state'] != 'FILLED':
        return None
    order = exact['order']
    if order['external_replacement'] or order['replaces'] or order['replaced_by']:
        return None
    if any(o['broker_order_id'] == order_id and o != order for o in observation['orders']):
        return None
    fills = [f for f in observation['fills'] if f['broker_order_id'] == order_id]
    if (not fills or any(not f.get('activity_id') for f in fills)
            or sum(Fraction(f['quantity']) for f in fills) != Fraction(order['filled_quantity'])):
        return None
    # Exclude request times and incidental account balances from the identity.
    # Include all original native fill and order fields, including cash postings.
    proof = [account['broker'], account['account_id'], order, sorted(fills, key=lambda f: f['activity_id'])]
    started_at = observation.get('started_at') or observation['observed_at']
    start = min(datetime.fromisoformat(started_at), datetime.fromisoformat(exact['request_started_at']))
    end = max(datetime.fromisoformat(observation['observed_at']), datetime.fromisoformat(exact['request_completed_at']))
    return _digest(proof), start, end


def confirmed(conn, refusal_key, order_id):
    """Require independently timed and identical exact order and native evidence."""
    with JournalUnitOfWork(conn):
        refusal = _read(conn, refusal_key)
        current = _evidence(refusal, order_id)
        if current is None:
            return False
        digest, start, _ = current
        key = 'terminal-fill-comparison:' + digest
        inserted = conn.execute(
            'INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES (%s,%s,%s::jsonb)'
            ' ON CONFLICT (cursor_name) DO NOTHING RETURNING cursor_name',
            (key, start.date(), json.dumps({'first_refusal': refusal_key}))).fetchone()
        if inserted:
            return False
        first_key = conn.execute("SELECT state->>'first_refusal' FROM sentinel_processed_sessions "
                                 "WHERE cursor_name=%s", (key,)).fetchone()[0]
        previous = _evidence(_read(conn, first_key), order_id)
        if previous is None or digest != previous[0]:
            raise ValueError('retained terminal fill comparison changed')
        return start > previous[2]
