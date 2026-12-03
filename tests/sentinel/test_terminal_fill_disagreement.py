"""A persisted contradiction requires two independent, matching terminal reads."""
import copy
import json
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
    refusal = evidence(when)
    observation = refusal['observation']
    observation['account_identity']['broker'] = broker
    for field in ('identity_before', 'identity_after'):
        observation['exact_order_evidence'][0][field]['broker'] = broker
    observation['exact_order_evidence'][0]['order']['state'] = state
    observation['fills'][0].update(activity_id='id' if identified else None,
                                   quantity=observed_qty, price=price)
    if not exact:
        observation['exact_order_evidence'] = []
    if not complete:
        observation['completeness'] = 'INCONSISTENT'
    return fill_integrity._retain(conn, refusal, when.date())


FIRST = datetime(2026, 11, 30, 14, 39, tzinfo=timezone.utc)


def evidence(when):
    account = dict(broker='alpaca', account_id='paper', raw={})
    order = dict(broker_order_id='order', client_key='key', state='FILLED', quantity='2',
                 filled_quantity='2', filled_average_price='20', external_replacement=False,
                 replaces=None, replaced_by=None, instrument=dict(security_id='security', symbol='AAA',
                 broker_id='asset'), side='BUY', submitted_at=FIRST-timedelta(seconds=10), raw={},
                 notional=None, order_terms=dict(order_type='market', time_in_force='day',
                 limit_price=None, order_class='simple', extended_hours=False))
    exact = [dict(order=order, client_key='key', identity_before=copy.deepcopy(account),
                  identity_after=copy.deepcopy(account), initial_order_id='order',
                  request_started_at=when, request_completed_at=when + timedelta(seconds=1))]
    observation = dict(account_identity=account, completeness='COMPLETE', orders=[],
                       exact_order_evidence=exact, observed_at=when,
                       fills=[dict(broker_order_id='order', activity_id='id', client_key='key',
                                   quantity='2', price='19.5', asset_id='asset', side='BUY', raw={},
                                   filled_at=FIRST-timedelta(seconds=5), cash_amount='-39.00')])
    return dict(schema='sentinel.native-fill-refusal/1',
                   reason='native fill gross notional contradicts cumulative order', observation=observation)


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


def recorded(conn, item):
    key = fill_integrity._retain(conn, item, FIRST.date())
    return key, terminal_fill_disagreement.confirmed(conn, key, 'order')


def equivalent(item):
    observation = item['observation']
    order = observation['exact_order_evidence'][0]['order']
    order.update(quantity='2.000', filled_quantity='2.00', raw={'updated_at': 'cosmetic successor'})
    order['submitted_at'] = (FIRST-timedelta(seconds=10)).astimezone(timezone(timedelta(hours=-5)))
    fill = observation['fills'][0]
    fill.update(quantity='2.0000', price='19.5000', cash_amount='-39.000', raw={'wire': 'changed'})
    fill['filled_at'] = (FIRST-timedelta(seconds=5)).astimezone(timezone(timedelta(hours=-5)))
    # Ordinary and exact order observations may disagree only in wire spelling.
    observation['orders'] = [copy.deepcopy(order)]
    observation['orders'][0]['quantity'] = '2'
    observation['orders'][0]['raw'] = {'different': 'incidental payload'}
    return item


def assert_equivalent_confirms(conn):
    first = evidence(FIRST)
    key, answer = recorded(conn, first)
    assert not answer
    retained = terminal_fill_disagreement._read(conn, key)
    later = equivalent(evidence(FIRST+timedelta(seconds=2)))
    second, answer = recorded(conn, later)
    assert answer, 'equivalent financial facts restarted contradiction tracking'
    assert terminal_fill_disagreement._read(conn, key) == retained
    assert terminal_fill_disagreement._read(conn, second)['observation']['fills'][0]['price'] == '19.5000'
    assert conn.execute("SELECT count(*) FROM sentinel_processed_sessions WHERE cursor_name LIKE "
                        "'terminal-fill-comparison:v2:%'").fetchone()[0] == 1


def test_equivalent_financial_facts_confirm_without_rewriting_evidence(conn):
    assert_equivalent_confirms(conn)


def test_comparison_survives_new_connection_and_does_not_use_legacy_rows(conn):
    import psycopg
    key, answer = recorded(conn, evidence(FIRST))
    assert not answer
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
                 "VALUES ('terminal-fill-comparison:legacy',%s,%s::jsonb)",
                 (FIRST.date(), json.dumps({'first_refusal': key})))
    conn.commit()
    with psycopg.connect(conn.info.dsn) as restarted:
        later = equivalent(evidence(FIRST+timedelta(seconds=2)))
        assert recorded(restarted, later)[1]
        assert recorded(restarted, later)[1]
        assert restarted.execute("SELECT state FROM sentinel_processed_sessions WHERE cursor_name="
                                 "'terminal-fill-comparison:legacy'").fetchone()[0] == {'first_refusal': key}


@pytest.mark.parametrize('change', ['quantity', 'price', 'cash', 'account', 'order', 'activity',
                                  'average_precision', 'terms', 'execution_time', 'submission_time',
                                  'native_asset', 'permanent_identity', 'symbol', 'notional',
                                  'posted_availability'])
def test_changed_financial_facts_have_distinct_subjects(conn, change):
    assert not recorded(conn, evidence(FIRST))[1]
    later = evidence(FIRST+timedelta(seconds=2))
    observation = later['observation']
    exact = observation['exact_order_evidence'][0]
    order, fill = exact['order'], observation['fills'][0]
    if change == 'quantity':
        order.update(quantity='3', filled_quantity='3'); fill.update(quantity='3', cash_amount='-58.50')
    elif change == 'price':
        fill.update(price='19.4', cash_amount='-38.80')
    elif change == 'cash':
        fill['cash_amount'] = '-39.001'
    elif change == 'account':
        for account in (observation['account_identity'], exact['identity_before'], exact['identity_after']):
            account['account_id'] = 'other-paper'
    elif change == 'order':
        # A changed client key on the same exact broker order is a different case.
        order['client_key'] = exact['client_key'] = fill['client_key'] = 'other-key'
    elif change == 'activity':
        fill['activity_id'] = 'other-execution'
    elif change == 'average_precision':
        order['filled_average_price'] = '20.0'
    elif change == 'terms':
        order['order_terms'].update(order_type='limit', limit_price='21.00')
    elif change == 'execution_time':
        fill['filled_at'] -= timedelta(seconds=1)
    elif change == 'submission_time':
        order['submitted_at'] -= timedelta(seconds=1)
    elif change == 'native_asset':
        order['instrument']['broker_id'] = fill['asset_id'] = 'other-asset'
    elif change == 'permanent_identity':
        order['instrument']['security_id'] = 'other-security'
    elif change == 'symbol':
        order['instrument']['symbol'] = 'BBB'
    elif change == 'notional':
        order.update(quantity=None, notional='40')
    elif change == 'posted_availability':
        fill['cash_amount'] = None
    assert not recorded(conn, later)[1]
    assert recorded(conn, dict(later, observation={**observation,
        'observed_at': FIRST+timedelta(seconds=4),
        'exact_order_evidence': [{**exact, 'request_started_at': FIRST+timedelta(seconds=4),
                                 'request_completed_at': FIRST+timedelta(seconds=5)}]}))[1]


@pytest.mark.parametrize('fault', ['replacement', 'wrong_side', 'wrong_asset', 'wrong_key',
    'duplicate_activity', 'duplicate_exact', 'wrong_account', 'empty_account', 'foreign_broker',
    'wrong_lookup_key', 'wrong_initial_order', 'contradictory_posted_cash',
    'naive_observation', 'backward_observation', 'backward_exact', 'missing_field',
    'invalid_decimal', 'nonfinite', 'unknown_field', 'missing_posted_fact', 'no_mismatch',
    'mismatched_ordinary_order', 'negative_quantity', 'future_fill'])
def test_malformed_or_ineligible_evidence_never_confirms(conn, fault):
    assert not recorded(conn, evidence(FIRST))[1]
    item = evidence(FIRST+timedelta(seconds=2))
    observation = item['observation']; exact = observation['exact_order_evidence'][0]
    order, fill = exact['order'], observation['fills'][0]
    if fault == 'replacement': order['replaced_by'] = 'replacement'
    elif fault == 'wrong_side': fill['side'] = 'SELL'
    elif fault == 'wrong_asset': fill['asset_id'] = 'foreign-asset'
    elif fault == 'wrong_key': fill['client_key'] = 'foreign-key'
    elif fault == 'duplicate_activity':
        fill.update(quantity='1', cash_amount='-19.50')
        observation['fills'].append(copy.deepcopy(fill))
    elif fault == 'duplicate_exact': observation['exact_order_evidence'].append(copy.deepcopy(exact))
    elif fault == 'wrong_account': exact['identity_after']['account_id'] = 'foreign'
    elif fault == 'empty_account': observation['account_identity']['account_id'] = ''
    elif fault == 'foreign_broker': observation['account_identity']['broker'] = 'alpaca-live'
    elif fault == 'wrong_lookup_key': exact['client_key'] = 'foreign-key'
    elif fault == 'wrong_initial_order': exact['initial_order_id'] = 'foreign-order'
    elif fault == 'contradictory_posted_cash': fill['cash_amount'] = '-38'
    elif fault == 'naive_observation': observation['observed_at'] = FIRST.replace(tzinfo=None)
    elif fault == 'backward_observation': observation['started_at'] = FIRST+timedelta(seconds=3)
    elif fault == 'backward_exact': exact['request_completed_at'] = FIRST
    elif fault == 'missing_field': del order['instrument']
    elif fault == 'invalid_decimal': fill['price'] = '1/2'
    elif fault == 'nonfinite': fill['cash_amount'] = 'NaN'
    elif fault == 'unknown_field': fill['new_economics'] = 'unsupported'
    elif fault == 'missing_posted_fact': del fill['cash_amount']
    elif fault == 'no_mismatch': fill.update(price='20', cash_amount='-40')
    elif fault == 'mismatched_ordinary_order':
        observation['orders'] = [copy.deepcopy(order)]; observation['orders'][0]['quantity'] = '3'
    elif fault == 'negative_quantity': fill['quantity'] = '-2'
    elif fault == 'future_fill': fill['filled_at'] = FIRST+timedelta(seconds=10)
    assert not recorded(conn, item)[1]
    encoded = json.loads(json.dumps(item, default=str))
    assert terminal_fill_disagreement._evidence(encoded, 'order') is None


def test_independent_window_uses_both_observation_and_exact_lookup(conn):
    assert not recorded(conn, evidence(FIRST))[1]
    for seconds in (0, .5, 1):
        assert not recorded(conn, equivalent(evidence(FIRST+timedelta(seconds=seconds))))[1]
    item = equivalent(evidence(FIRST+timedelta(seconds=2)))
    item['observation']['started_at'] = FIRST
    assert not recorded(conn, item)[1]
    del item['observation']['started_at']
    assert recorded(conn, item)[1]


def test_reordered_native_executions_keep_one_contradiction_subject(conn):
    first = evidence(FIRST)
    fill = first['observation']['fills'][0]
    fill.update(activity_id='id-a', quantity='1', price='19', cash_amount='-19')
    second_fill = {**fill, 'activity_id': 'id-b', 'price': '20', 'cash_amount': '-20'}
    first['observation']['fills'].append(second_fill)
    assert not recorded(conn, first)[1]
    later = copy.deepcopy(first)
    later['observation']['observed_at'] = FIRST+timedelta(seconds=2)
    later['observation']['exact_order_evidence'][0].update(
        request_started_at=FIRST+timedelta(seconds=2), request_completed_at=FIRST+timedelta(seconds=3))
    later['observation']['fills'].reverse()
    for fill in later['observation']['fills']:
        fill['quantity'] = '1.0000'
        fill['price'] += '.000'
    assert recorded(conn, later)[1]


def test_average_precision_keeps_the_real_rounding_interval(conn):
    # 20.000000 allows PAPER truncation below 20.000001; it is not a contradiction.
    item = evidence(FIRST)
    item['observation']['exact_order_evidence'][0]['order']['filled_average_price'] = '20.000000'
    item['observation']['fills'][0].update(price='20.0000009', cash_amount='-40.0000018')
    assert not recorded(conn, item)[1]
    item['observation']['fills'][0]['price'] = '20.000001'
    assert not recorded(conn, item)[1]
    item['observation']['observed_at'] = FIRST+timedelta(seconds=2)
    item['observation']['exact_order_evidence'][0].update(request_started_at=FIRST+timedelta(seconds=2),
        request_completed_at=FIRST+timedelta(seconds=3))
    assert recorded(conn, item)[1]


def test_representation_guard_removal_is_detected(conn, monkeypatch):
    original = terminal_fill_disagreement._facts
    def broken(value):
        from decimal import Decimal
        return str(value) if isinstance(value, Decimal) else original(value)
    monkeypatch.setattr(terminal_fill_disagreement, '_facts', broken)
    with pytest.raises(AssertionError, match='equivalent financial facts restarted'):
        assert_equivalent_confirms(conn)


@pytest.mark.parametrize('guard', ['account', 'cash', 'average_precision'])
def test_identity_guard_removal_is_detected(conn, monkeypatch, guard):
    if guard == 'account':
        original = terminal_fill_disagreement._account
        monkeypatch.setattr(terminal_fill_disagreement, '_account', lambda value: [original(value)[0], 'paper'])
    elif guard == 'cash':
        original = terminal_fill_disagreement._facts
        def broken(value):
            answer = original(value)
            if isinstance(answer, dict): answer.pop('cash_amount', None)
            return answer
        monkeypatch.setattr(terminal_fill_disagreement, '_facts', broken)
    else:
        original = terminal_fill_disagreement._order
        def broken(value):
            typed, facts = original(value); facts['filled_average_price'] = facts['filled_average_price'][0]
            return typed, facts
        monkeypatch.setattr(terminal_fill_disagreement, '_order', broken)
    with pytest.raises(AssertionError):
        test_changed_financial_facts_have_distinct_subjects(conn, guard)
