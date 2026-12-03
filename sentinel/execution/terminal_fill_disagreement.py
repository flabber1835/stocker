"""Distinguish a repeated terminal price contradiction from a moving broker read."""
from dataclasses import asdict, fields
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import hashlib
import json

from sentinel.execution.identity import ALPACA_PAPER_BROKER
from sentinel.execution.journal import JournalUnitOfWork
from sentinel.execution.contract import BrokerFill, BrokerInstrument, BrokerOrder, OrderTerms, Side
from sentinel.execution.states import CommandState


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _read(conn, key):
    row = conn.execute('SELECT state FROM sentinel_processed_sessions WHERE cursor_name=%s', (key,)).fetchone()
    if row is None or key != 'native-fill-refusal:' + _digest(row[0]):
        raise ValueError('retained native fill refusal digest mismatch')
    return row[0]


def _decimal(value):
    if not isinstance(value, str):
        raise ValueError('retained numeric fact must be a decimal string')
    number = Decimal(value)
    if not number.is_finite():
        raise ValueError('retained numeric fact must be finite')
    return number


def _instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError('retained evidence time must be aware')
    return parsed.astimezone(timezone.utc)


def _shape(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ValueError('retained typed evidence shape changed')
    return dict(value)


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('retained native identity is absent')
    return value


def _account(value):
    item = _shape(value, ('broker', 'account_id', 'raw'))
    if not isinstance(item['raw'], dict):
        raise ValueError('retained account raw evidence changed')
    return [_text(item['broker']), _text(item['account_id'])]


def _facts(value):
    """Canonicalize typed values only; the refusal retains the original bytes."""
    if isinstance(value, Decimal):
        return str(Fraction(value))
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {key: _facts(item) for key, item in value.items() if key != 'raw'}
    return value


def _order(value):
    item = _shape(value, (field.name for field in fields(BrokerOrder)))
    instrument = _shape(item['instrument'], (field.name for field in fields(BrokerInstrument)))
    for name in ('security_id', 'symbol', 'broker_id'):
        _text(instrument[name])
    item['instrument'] = BrokerInstrument(**instrument)
    for name in ('quantity', 'notional', 'filled_quantity', 'filled_average_price'):
        if item[name] is not None:
            item[name] = _decimal(item[name])
    item['submitted_at'] = _instant(item['submitted_at'])
    item['side'], item['state'] = Side(item['side']), CommandState(item['state'])
    _text(item['broker_order_id']); _text(item['client_key'])
    if not isinstance(item['raw'], dict):
        raise ValueError('retained order raw evidence changed')
    if item['order_terms'] is None:
        raise ValueError('retained order terms are absent')
    terms = _shape(item['order_terms'], (field.name for field in fields(OrderTerms)))
    if terms['limit_price'] is not None:
        terms['limit_price'] = _decimal(terms['limit_price'])
    item['order_terms'] = OrderTerms(**terms)
    typed = BrokerOrder(**item)
    result = _facts(asdict(typed))
    average = typed.filled_average_price
    if average is None:
        raise ValueError('terminal order average is absent')
    result['filled_average_price'] = [str(Fraction(average)), average.as_tuple().exponent]
    return typed, result


def _fill(value):
    base = {field.name for field in fields(BrokerFill)}
    item = _shape(value, base | {'activity_id', 'asset_id', 'side', 'raw', 'cash_amount'})
    for name in ('broker_order_id', 'activity_id', 'asset_id'):
        _text(item[name])
    if item['client_key'] is not None:
        _text(item['client_key'])
    if not isinstance(item['raw'], dict):
        raise ValueError('retained fill raw evidence changed')
    for name in ('quantity', 'price', 'cash_amount'):
        if item[name] is not None:
            item[name] = _decimal(item[name])
    item['filled_at'] = _instant(item['filled_at'])
    item['side'] = Side(item['side'])
    BrokerFill(**{key: item[key] for key in base})
    return item, _facts(item)


def _typed_evidence(refusal, order_id):
    if (refusal['schema'] != 'sentinel.native-fill-refusal/1'
            or refusal['reason'] != 'native fill gross notional contradicts cumulative order'):
        return None
    observation = refusal['observation']
    account = _account(observation['account_identity'])
    if account[0] != ALPACA_PAPER_BROKER or observation['completeness'] != 'COMPLETE':
        return None
    exacts = [e for e in observation['exact_order_evidence']
              if e['order'] and e['order']['broker_order_id'] == order_id]
    if len(exacts) != 1:
        return None
    exact = exacts[0]
    order, order_facts = _order(exact['order'])
    if (order.state is not CommandState.FILLED or order.filled_quantity <= 0
            or order.external_replacement or order.replaces or order.replaced_by
            or exact['client_key'] != order.client_key
            or exact['initial_order_id'] not in (None, order_id)
            or _account(exact['identity_before']) != account
            or _account(exact['identity_after']) != account):
        return None
    if any(o['broker_order_id'] == order_id and _order(o)[1] != order_facts
           for o in observation['orders']):
        return None
    fills = [_fill(f) for f in observation['fills'] if f['broker_order_id'] == order_id]
    if (not fills or len({f['activity_id'] for f, _ in fills}) != len(fills)
            or any(f['asset_id'] != order.instrument.broker_id or f['side'] is not order.side
                   or f['client_key'] not in (None, order.client_key) for f, _ in fills)
            or sum(Fraction(f['quantity']) for f, _ in fills) != Fraction(order.filled_quantity)):
        return None
    from sentinel.execution.fill_integrity import gross_matches_serialized_average, validate_posted_cash
    for fill, _ in fills:
        if fill['cash_amount'] is not None:
            validate_posted_cash(order.side, fill['quantity'], fill['price'], fill['cash_amount'])
    gross = sum(Fraction(f['quantity']) * Fraction(f['price']) for f, _ in fills)
    if gross_matches_serialized_average(order.filled_quantity, gross, order.filled_average_price, account[0]):
        return None
    # Version the comparison, not the immutable original native refusal record.
    proof = [account, order_facts, sorted((facts for _, facts in fills), key=lambda f: f['activity_id'])]
    started_at = observation.get('started_at') or observation['observed_at']
    observed_start, observed_end = _instant(started_at), _instant(observation['observed_at'])
    exact_start, exact_end = _instant(exact['request_started_at']), _instant(exact['request_completed_at'])
    if (observed_start > observed_end or exact_start > exact_end
            or any(not order.submitted_at <= f['filled_at'] <= max(observed_end, exact_end) for f, _ in fills)):
        return None
    start, end = min(observed_start, exact_start), max(observed_end, exact_end)
    return _digest(proof), start, end


def _evidence(refusal, order_id):
    try:
        return _typed_evidence(refusal, order_id)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None


def confirmed(conn, refusal_key, order_id):
    """Require independently timed and identical exact order and native evidence."""
    with JournalUnitOfWork(conn):
        refusal = _read(conn, refusal_key)
        current = _evidence(refusal, order_id)
        if current is None:
            return False
        digest, start, _ = current
        key = 'terminal-fill-comparison:v2:' + digest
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
