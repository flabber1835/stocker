"""Multi-price quantity orders retain exact economics across partial recovery."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
from fractions import Fraction
import asyncio

import psycopg
import pytest

from sentinel.automation import outbox
from sentinel.execution import alpaca, journal, reconcile
from sentinel.execution.commands import Command
from sentinel.execution.contract import Side
from sentinel.execution.fill_integrity import exact_fill_economics, require_durable_coverage
from sentinel.execution.identity import CommandIdentity
from sentinel.execution.states import CommandState as S, RuntimeState
from tests.sentinel.test_rolling_snapshot_publisher import pg, conn
from tests.support import native_fill_fixture as native
from tests.support.current_workflow_clock import BusinessClock


@pytest.mark.parametrize('side,unit', [
    pytest.param(Side.BUY, D('1'), id='whole-buy'),
    pytest.param(Side.SELL, D('1'), id='whole-sell'),
    pytest.param(Side.SELL, D('1.2'), id='fractional-sell'),
])
@pytest.mark.parametrize('terminal', ['filled', 'canceled'])
@pytest.mark.parametrize('average,coherent', [
    pytest.param('10.016666', True, id='truncated'),
    pytest.param('10.016665', False, id='contradictory'),
])
def test_market_quantity_order_rounding_survives_restart(
        conn, monkeypatch, side, unit, terminal, average, coherent):
    # 1 @ 10.01 + 2 @ 10.02 has mean 10.016666..., independent of unit.
    # The six-place truncated average differs from nearest rounding.
    filled = 3 * unit
    requested = filled if terminal == 'filled' else 2 * filled
    clock = BusinessClock(native.FILL + timedelta(minutes=1))
    monkeypatch.setattr(alpaca, 'datetime', clock.datetime)
    owner, command, broker, http, events = native.fixture(
        conn, native_quantities=(requested,), order_quantity=requested)
    prior_orders, prior_events = [], []

    def recover(connection):
        clock.instant += timedelta(seconds=1)
        return asyncio.run(reconcile.reconcile(broker=broker, conn=connection,
            binding=None, deployment=owner.identity))

    if side is Side.SELL:
        # Acquire the opening inventory through the real parser and journal.
        initial = recover(conn)
        assert initial.clean and initial.expected == initial.observed == {'SEC-AAPL': requested}
        prior_orders = [deepcopy(http.routes['/v2/orders/order-1'])]
        prior_events = deepcopy(events)
        command = Command(CommandIdentity(owner.identity, 'rounding-sale', native.INSTRUMENT.security_id),
                          native.INSTRUMENT, side, requested)
        journal.save_command(conn, command)
        pending = command.transition(S.SEND_PENDING)
        journal.save_command(conn, pending, previous=S.PLANNED)
        acknowledged = pending.transition(S.ACKNOWLEDGED, broker_order_id='order-2')
        journal.save_command(conn, acknowledged, previous=S.SEND_PENDING)
        conn.execute('UPDATE sentinel_commands SET created_at=%s WHERE client_key=%s',
                     (native.SUBMIT, command.client_key))
        conn.commit()

    order_id = 'order-2' if side is Side.SELL else 'order-1'
    order = native.full_order(id=order_id, client_order_id=command.client_key,
        side=side.value.lower(), qty=str(requested), submitted_at=native.SUBMIT.isoformat())
    http.routes[f'/v2/orders/{order_id}'] = order
    http.routes['/v2/orders:by_client_order_id'] = lambda p: next(
        item for item in [order, *prior_orders] if item['client_order_id'] == p['client_order_id'])
    sign = -1 if side is Side.BUY else 1
    events = []
    posted = []
    for index, (qty, price) in enumerate(((unit, D('10.01')), (2 * unit, D('10.02'))), 10):
        cash = (sign * qty * price).quantize(D('.01'))
        posted.append(cash)
        stamp = (native.FILL + timedelta(seconds=index)).isoformat()
        events.append(native.activity_event(
            event_id=f'01J5R0000000000000000{index:06d}',
            ref_id=f'22222222-2222-2222-2222-{index:012d}',
            at=stamp, executed_at=stamp, activity_type='TRD', qty=str(qty),
            price=str(price), net_amount=str(cash), details={
                'execution_type': 'partial_fill' if index == 10 or terminal == 'canceled' else 'fill',
                'order_id': order_id, 'client_order_id': command.client_key,
                'asset_id': 'asset-aapl', 'side': side.value.lower()}))

    conn.execute('UPDATE sentinel_notification_policy SET web_push_activated_at=%s WHERE id=1', (native.START,))
    conn.commit()

    def publish(status, quantity, reported, visible):
        order.update(status=status, filled_qty=str(quantity), filled_avg_price=reported)
        http.routes['/v2/orders'] = lambda p: (
            ([order] if status == 'partially_filled' else []) if p.get('status') == 'open'
            else [*prior_orders, *([order] if status != 'partially_filled' else [])])
        held = quantity if side is Side.BUY else requested - quantity
        http.routes['/v2/positions'] = ([{'symbol': 'AAPL', 'asset_id': 'asset-aapl', 'qty': str(held)}]
                                      if held else [])
        http.routes['/v2beta1/events/activities'] = native.Response(text=native.sse(*prior_events, *visible))

    publish('partially_filled', unit, '10.01', events[:1])
    partial = recover(conn)
    assert partial.clean and partial.runtime_state is RuntimeState.RUNNING, partial.to_dict()
    outbox._reconstruct_missing_transition_alerts(conn)
    conn.commit()
    saved = next(c for c in journal.load_commands(conn, owner.identity) if c.client_key == command.client_key)
    assert (saved.state, saved.filled_quantity) == (S.PARTIALLY_FILLED, unit)
    retained = conn.execute('SELECT fill_key,quantity,price FROM sentinel_fills WHERE client_key=%s',
                            (command.client_key,)).fetchall()

    publish(terminal, filled, average, events)
    gross = Fraction(unit) * Fraction('10.01') + 2 * Fraction(unit) * Fraction('10.02')
    assert Fraction(5, 10_000_000) < gross / Fraction(filled) - Fraction('10.016666') < Fraction(1, 1_000_000)
    for _ in range(2):
        # New DB connections replay the same native IDs without submitting orders.
        with psycopg.connect(conn.info.dsn) as restarted:
            result = recover(restarted)
            saved = next(c for c in journal.load_commands(restarted, owner.identity) if c.client_key == command.client_key)
            rows = restarted.execute('SELECT fill_key,quantity,price FROM sentinel_fills WHERE client_key=%s',
                                     (command.client_key,)).fetchall()
            if coherent:
                assert result.clean and result.runtime_state is RuntimeState.RUNNING, result.to_dict()
                expected = filled if side is Side.BUY else requested - filled
                assert result.expected == result.observed == ({'SEC-AAPL': expected} if expected else {})
                assert saved.state is (S.FILLED if terminal == 'filled' else S.CANCELLED)
                assert saved.filled_quantity == filled and saved.quantity == requested and saved.notional is None
                assert saved.filled_average_price == D(average)
                assert len(rows) == 2 and len({row[0] for row in rows}) == 2
                economics = exact_fill_economics(restarted, saved)
                assert economics.gross == gross and economics.cash == sum(map(Fraction, posted))
                assert require_durable_coverage(restarted, owner.identity.to_dict())
            else:
                assert not result.clean and 'gross notional' in result.detail
                assert saved.state is S.PARTIALLY_FILLED and saved.filled_quantity == unit
                assert rows == retained
            outbox._reconstruct_missing_transition_alerts(restarted)
            alerts = restarted.execute(
                "SELECT payload FROM sentinel_alert_outbox WHERE event_type='BROKER_FILL'").fetchall()
            own_alerts = [p for (p,) in alerts if p['client_key'] == command.client_key]
            assert len(own_alerts) == (2 if coherent else 1)
    assert all(method == 'GET' for method, *_ in http.calls)


__all__ = ['pg', 'conn']
