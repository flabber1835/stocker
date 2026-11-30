"""A persisted contradiction requires two independent, matching terminal reads."""
from datetime import datetime, timedelta, timezone

import pytest

from sentinel import schema
from sentinel.execution import fill_integrity, terminal_fill_disagreement
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg


@pytest.fixture(autouse=True)
def execution_schema(conn):
    schema.ensure_schema(conn)


def retain(conn, when, *, identified=True, state='FILLED', observed_qty='2', price='19.5',
           exact=True, complete=True, broker='alpaca'):
    order = dict(broker_order_id='order', client_key='key', state=state, filled_quantity='2',
                 filled_average_price='20', external_replacement=False, replaces=None, replaced_by=None)
    evidence = [dict(order=order, request_started_at=when, request_completed_at=when + timedelta(seconds=1))]
    observation = dict(account_identity=dict(broker=broker, account_id='paper'),
                       completeness='COMPLETE' if complete else 'INCONSISTENT', orders=[],
                       exact_order_evidence=evidence if exact else [], observed_at=when,
                       fills=[dict(broker_order_id='order', activity_id='id' if identified else None,
                                   quantity=observed_qty, price=price)])
    refusal = dict(schema='sentinel.native-fill-refusal/1',
                   reason='native fill gross notional contradicts cumulative order', observation=observation)
    return fill_integrity._retain(conn, refusal, when.date())


def test_only_matching_later_complete_terminal_reads_stop(conn):
    first_at = datetime(2026, 11, 30, 14, 39, tzinfo=timezone.utc)
    second_at = first_at + timedelta(seconds=2)

    def confirmed(when, **changes):
        return terminal_fill_disagreement.confirmed(conn, retain(conn, when, **changes), 'order')

    assert not confirmed(first_at)
    assert not confirmed(first_at)
    assert not confirmed(first_at + timedelta(milliseconds=500))
    for changes in [dict(exact=False), dict(complete=False), dict(broker='alpaca-live'),
                    dict(state='PARTIALLY_FILLED'), dict(identified=False), dict(observed_qty='1')]:
        assert not confirmed(second_at, **changes)
        assert not confirmed(second_at + timedelta(seconds=2), **changes)
    assert not confirmed(second_at, price='19')
    assert confirmed(second_at)


def test_edited_first_refusal_cannot_confirm_a_terminal_contradiction(conn):
    first = datetime(2026, 11, 30, 14, 39, tzinfo=timezone.utc)
    key = retain(conn, first)
    assert not terminal_fill_disagreement.confirmed(conn, key, 'order')
    conn.execute("UPDATE sentinel_processed_sessions SET state=state - 'reason' WHERE cursor_name=%s", (key,))
    conn.commit()
    newer = retain(conn, first + timedelta(seconds=2))
    with pytest.raises(ValueError, match='digest mismatch'):
        terminal_fill_disagreement.confirmed(conn, newer, 'order')
