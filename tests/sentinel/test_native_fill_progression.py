"""Audit #399 F19 adjacent controls: legitimate partial-fill progression."""
from __future__ import annotations
import asyncio
from decimal import Decimal
import json
import psycopg
import pytest
from tests.support import native_fill_fixture as original
from sentinel.execution import journal, reconcile as R
from sentinel.execution.states import CommandState as S, RuntimeState
from sentinel.automation import outbox
from tests.sentinel.test_rolling_snapshot_publisher import pg, conn


def test_six_then_four_shares_reconcile_and_notify_once_across_connections(conn):
    owner,command,broker,http,events=original.fixture(conn,native_quantities=('6','4'))
    order=http.routes['/v2/orders/order-1']
    order.update(status='partially_filled',filled_qty='6',filled_avg_price='100')
    http.routes['/v2/orders']=lambda p: [order] if p.get('status')=='open' else []
    http.routes['/v2/positions'][0]['qty']='6'
    http.routes['/v2beta1/events/activities']=original.Response(text=original.sse(events[0]))
    conn.execute('UPDATE sentinel_notification_policy SET web_push_activated_at=%s WHERE id=1',(original.START,))
    conn.commit()
    for _ in range(2):
        result=asyncio.run(R.reconcile(broker=broker,conn=conn,binding=None,deployment=owner.identity))
        assert result.clean and result.runtime_state is RuntimeState.RUNNING,result.to_dict()
        assert result.expected==result.observed=={'SEC-AAPL':Decimal(6)}
        assert journal.load_commands(conn,owner.identity)[0].state is S.PARTIALLY_FILLED
        outbox._reconstruct_missing_transition_alerts(conn);conn.commit()
    assert conn.execute('SELECT SUM(quantity),COUNT(*) FROM sentinel_fills').fetchone()==(Decimal(6),1)
    assert conn.execute("SELECT COUNT(*) FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchone()[0]==1
    order.update(status='filled',filled_qty='10')
    http.routes['/v2/orders']=lambda p: [order] if p.get('status')=='closed' else []
    http.routes['/v2/positions'][0]['qty']='10'
    http.routes['/v2beta1/events/activities']=original.Response(text=original.sse(*events))
    for _ in range(2):
        with psycopg.connect(conn.info.dsn) as restarted:
            result=asyncio.run(R.reconcile(broker=broker,conn=restarted,binding=None,deployment=owner.identity))
            assert result.clean and result.runtime_state is RuntimeState.RUNNING,result.to_dict()
            assert result.expected==result.observed=={'SEC-AAPL':Decimal(10)}
            assert journal.load_commands(restarted,owner.identity)[0].state is S.FILLED
            outbox._reconstruct_missing_transition_alerts(restarted)
    assert conn.execute('SELECT SUM(quantity),SUM(quantity*price),COUNT(*) FROM sentinel_fills').fetchone()==(Decimal(10),Decimal(1000),2)
    alerts=conn.execute("SELECT payload FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchall()
    assert sorted(Decimal(p['quantity']) for (p,) in alerts)==[Decimal(4),Decimal(6)]
    assert not [call for call in http.calls if call[0]!='GET']
    print(json.dumps({'progression':[6,10],'native_total':10,'native_notional':1000,'retained_fill_rows':2,'ordinary_fill_alerts':2}))


@pytest.mark.parametrize('created_at', [None, '2025-01-01T00:00:00Z'])
def test_positive_fill_recovery_cannot_claim_complete_cash_history(conn, created_at):
    from sentinel.execution.alpaca import MalformedBrokerPayload

    owner, _, broker, http, _ = original.fixture(conn, native_quantities=('10',))
    account = http.routes['/v2/account']
    if created_at is not None:
        account['created_at'] = created_at
    result = asyncio.run(R.reconcile(broker=broker, conn=conn,
        binding=None, deployment=owner.identity))
    assert result.clean and result.runtime_state is RuntimeState.RUNNING
    assert result.expected == result.observed == {'SEC-AAPL': Decimal(10)}
    assert journal.load_commands(conn, owner.identity)[0].state is S.FILLED
    with pytest.raises(MalformedBrokerPayload, match='creation|predates'):
        asyncio.run(broker.account_cash_activities(after=original.START, through=original.FILL))
    assert not [call for call in http.calls if call[0] != 'GET']


__all__ = ['conn', 'pg']


@pytest.mark.parametrize("reported_average,coherent", [
    pytest.param("47.960539", True, id="coherent-truncation"),
    pytest.param("47.960538", False, id="contradictory-average"),
])
def test_nov30_notional_buy_recovers_seven_native_fills(conn, monkeypatch, reported_average, coherent):
    """Replay the independent order summary and activities through the PAPER gate."""
    from datetime import timedelta
    from dataclasses import replace
    from sentinel.execution import alpaca, target_reprojection
    from sentinel.execution.fill_integrity import exact_fill_economics
    from sentinel.execution.market_buy_policy import FRACTIONAL_MODE
    from sentinel.execution.plan import ExecutionPlan
    from sentinel.paper.reconciliation_evidence import _dual_mutation_observation_or_refuse
    from sentinel.paper.cash import _cash_authority_or_refuse
    from sentinel.paper.model import PaperDataIntegrityRefused, PaperRetryableRefused
    from tests.support.current_workflow_clock import BusinessClock

    clock = BusinessClock(original.FILL + timedelta(minutes=1))
    monkeypatch.setattr(alpaca, "datetime", clock.datetime)

    # Anonymized order. Gross principal and broker-posted cents are distinct.
    tape = [
        ("5", "47.99", "-239.95"), ("4", "47.99", "-191.96"),
        ("8", "47.95", "-383.60"), ("6", "47.95", "-287.70"),
        ("2", "47.93", "-95.86"), ("1", "47.94", "-47.94"),
        ("1.751147267", "47.94", "-83.95"),
    ]
    owner, command, broker, http, events = original.fixture(
        conn, native_quantities=[qty for qty, _, _ in tape], order_notional=Decimal("1330.97"))
    broker.capabilities = replace(broker.capabilities, recent_fill_history=False)
    plan = ExecutionPlan(command.identity.plan_id, (original.SUBMIT-timedelta(days=1)).date(),
        original.SUBMIT.date(), Decimal(1), {command.security_id: Decimal(0)}, **owner.identity.to_dict(),
        account_nav=Decimal("20000"), account_cash=Decimal("20000"))
    journal.save_plan(conn, plan)
    target_reprojection.record_projection(conn, target_reprojection.TargetProjection(
        plan.plan_id, plan.fingerprint(), plan.effective_session, {}, (), {}, plan.target_basket,
        opening_sizing={"mode": FRACTIONAL_MODE}))
    conn.execute("UPDATE sentinel_notification_policy SET web_push_activated_at=%s WHERE id=1", (original.START,))
    conn.commit()
    for index, (event, (_, price, debit)) in enumerate(zip(events, tape, strict=True)):
        stamp = (original.FILL + timedelta(seconds=index)).isoformat()
        event.update(price=price, net_amount=debit, at=stamp, executed_at=stamp)
        event["details"]["execution_type"] = "fill" if index == len(tape) - 1 else "partial_fill"

    order = http.routes["/v2/orders/order-1"]
    position = http.routes["/v2/positions"][0]

    def publish(status, quantity, average, visible_events):
        page = "closed" if status == "filled" else "open"
        http.routes["/v2/orders"] = lambda params: [order] if params.get("status") == page else []
        order.update(status=status, filled_qty=quantity, filled_avg_price=average)
        position["qty"] = quantity
        http.routes["/v2beta1/events/activities"] = original.Response(text=original.sse(*visible_events))

    def recover(connection):
        return asyncio.run(R.reconcile(
            broker=broker, conn=connection, binding=None, deployment=owner.identity, informational_current_book=True))

    publish("partially_filled", "9", "47.99", events[:2])
    _dual_mutation_observation_or_refuse(recover(conn))
    partial, = journal.load_commands(conn, owner.identity)
    assert (partial.state, partial.filled_quantity) == (S.PARTIALLY_FILLED, Decimal(9))

    publish("filled", "27.751147267", reported_average, events)
    http.routes["/v2/orders:by_client_order_id"] = order
    http.routes["/v2/account"].update(cash="18669.04", equity="20000", buying_power="18669.04",
        multiplier="1", status="ACTIVE", currency="USD", trading_blocked=False, account_blocked=False,
        trade_suspended_by_user=False)
    for attempt in range(2 if coherent else 3):
        if attempt == 2:
            clock.instant += timedelta(seconds=1)
        # The in-flight command's terminal order can arrive by exact lookup
        # before the closed-order page catches up after a process restart.
        http.routes["/v2/orders"] = lambda params: (
            [order] if attempt and coherent and params.get("status") == "closed" else [])
        with psycopg.connect(conn.info.dsn) as restarted:
            result = recover(restarted)
            saved, = journal.load_commands(restarted, owner.identity)
            assert saved.client_key == command.client_key and saved.broker_order_id == "order-1"
            count = restarted.execute(
                "SELECT count(*) FROM sentinel_fills WHERE client_key=%s", (saved.client_key,)).fetchone()[0]
            if coherent:
                observation = _dual_mutation_observation_or_refuse(result)
                assert observation.positions[0].quantity == saved.filled_quantity == Decimal("27.751147267")
                assert saved.state is S.FILLED and count == 7
                economics = exact_fill_economics(restarted, saved)
                assert economics.gross == Decimal("1330.95999997998")
                assert economics.cash == Decimal("-1330.96")
                assert _cash_authority_or_refuse(restarted, plan=plan, deployment=owner.identity,
                    account=asyncio.run(broker.account_snapshot()), observation=observation) is False
            else:
                assert not result.clean and "gross notional" in result.detail
                assert saved.state is S.PARTIALLY_FILLED and saved.filled_quantity == 9 and count == 2
                assert result.native_fill_integrity_refused is (attempt == 2)
                with pytest.raises(PaperDataIntegrityRefused if attempt == 2 else PaperRetryableRefused):
                    _dual_mutation_observation_or_refuse(result)
                refusal = restarted.execute(
                    "SELECT state->'observation' FROM sentinel_processed_sessions "
                    "WHERE cursor_name LIKE 'native-fill-refusal:%' LIMIT 1").fetchone()[0]
                exact, = refusal["exact_order_evidence"]
                assert exact["order"]["filled_average_price"] == reported_average
                assert exact["order"]["filled_quantity"] == "27.751147267"
                assert exact["order"]["notional"] == "1330.97" and len(refusal["fills"]) == 7
            outbox._reconstruct_missing_transition_alerts(restarted)
            emitted = restarted.execute(
                "SELECT count(*) FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchone()[0]
            assert emitted == (7 if coherent else 2)
    assert all(method == "GET" for method, *_ in http.calls)


@pytest.mark.parametrize('bad_price', ['200', '300'])
def test_partial_native_union_refuses_impossible_notional_and_recovers_after_restart(conn, monkeypatch, bad_price):
    from dataclasses import replace
    from fractions import Fraction

    owner, _, broker, http, events = original.fixture(conn, native_quantities=('3', '2', '5'))
    for event, price in zip(events, ('200', '100', '40'), strict=True):
        event.update(price=price, net_amount=str(-Decimal(event['qty']) * Decimal(price)))
    observe = broker._observe_snapshot
    complete = False

    async def history(**kwargs):
        return replace(await observe(**kwargs), fill_history_complete=complete)

    monkeypatch.setattr(broker, '_observe_snapshot', history)
    conn.execute('UPDATE sentinel_notification_policy SET web_push_activated_at=%s WHERE id=1', (original.START,))
    conn.commit()
    http.routes['/v2beta1/events/activities'] = original.Response(text=original.sse(events[0]))
    first = asyncio.run(R.reconcile(broker=broker, conn=conn, binding=None, deployment=owner.identity))
    assert first.clean and first.runtime_state is RuntimeState.RUNNING
    outbox._reconstruct_missing_transition_alerts(conn)
    conn.commit()
    retained = conn.execute('SELECT fill_key,quantity,price FROM sentinel_fills').fetchall()
    count = conn.execute('SELECT count(*) FROM sentinel_observations').fetchone()[0]
    # Each response alone leaves positive residual gross. Together the first
    # five shares exhaust/exceed $1,000, leaving no positive price for the rest.
    assert 2 * Fraction(bad_price) < 1000
    assert (1000 - 3 * 200 - 2 * Fraction(bad_price)) / 5 <= 0
    bad = dict(events[1], price=bad_price, net_amount=str(-2 * Decimal(bad_price)))
    http.routes['/v2beta1/events/activities'] = original.Response(text=original.sse(bad))
    for _ in range(2):
        with psycopg.connect(conn.info.dsn) as restarted:
            result = asyncio.run(R.reconcile(broker=broker, conn=restarted, binding=None, deployment=owner.identity))
            assert result.runtime_state is RuntimeState.RECONCILING, result.to_dict()
            assert result.observation.terminal_recovery_through is None
            assert restarted.execute('SELECT fill_key,quantity,price FROM sentinel_fills').fetchall() == retained
            assert restarted.execute('SELECT count(*) FROM sentinel_observations').fetchone()[0] == count
            outbox._reconstruct_missing_transition_alerts(restarted)
    assert conn.execute("SELECT count(*) FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM sentinel_processed_sessions WHERE cursor_name LIKE 'native-fill-refusal:%'").fetchone()[0] >= 1
    conn.commit()
    complete = True
    http.routes['/v2beta1/events/activities'] = original.Response(text=original.sse(*events))
    for _ in range(2):
        with psycopg.connect(conn.info.dsn) as restarted:
            result = asyncio.run(R.reconcile(broker=broker, conn=restarted, binding=None, deployment=owner.identity))
            assert result.clean and result.runtime_state is RuntimeState.RUNNING, result.to_dict()
            outbox._reconstruct_missing_transition_alerts(restarted)
    assert conn.execute('SELECT SUM(quantity),SUM(quantity*price),COUNT(*) FROM sentinel_fills').fetchone() == (Decimal(10), Decimal(1000), 3)
    assert conn.execute("SELECT count(*) FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchone()[0] == 3
    assert all(method == 'GET' for method, *_ in http.calls)


@pytest.mark.parametrize('price,coherent', [
    ('499.9999999999999999999999999999', True),
    ('500', False),
    ('500.0000000000000000000000000001', False),
])
def test_partial_native_notional_comparison_is_exact_under_low_decimal_precision(price, coherent):
    from datetime import timedelta
    from decimal import localcontext
    from fractions import Fraction
    from sentinel.execution import fill_integrity
    from sentinel.execution.contract import BrokerFill, BrokerObservation, BrokerOrder, Side
    from sentinel.execution.identity import CommandIdentity, DeploymentIdentity

    instrument = original.INSTRUMENT
    key = CommandIdentity(DeploymentIdentity('partial', 'sim', 'account', 1), 'plan', instrument.security_id).client_key
    order = BrokerOrder('order', key, instrument, Side.BUY, S.FILLED,
                        Decimal(10), Decimal(10), Decimal(100), original.SUBMIT)
    fill = BrokerFill(key, 'order', Decimal(2), Decimal(price), original.FILL)
    observation = BrokerObservation(original.FILL + timedelta(seconds=1), orders=(order,), fills=(fill,))
    assert ((Fraction(1000) - 2 * Fraction(price)) / 8 > 0) is coherent
    with localcontext() as context:
        context.prec = 6
        if coherent:
            fill_integrity.validate(observation, {'order': order})
        else:
            with pytest.raises(ValueError, match='positive notional'):
                fill_integrity.validate(observation, {'order': order})
