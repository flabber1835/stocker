"""Whole-share fallback uses the same durable basket as dollar purchases.

Real PostgreSQL, executor, native adapter and final broker guard; market time,
strategy inputs and broker responses are private fixtures, not latency promises.
"""
import asyncio
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D, ROUND_DOWN
import json
import multiprocessing
import os
from uuid import UUID

import psycopg
import pytest

from sentinel import binding, schema
from sentinel.execution import fractional_sizing, journal, market_reservation_record, target_reprojection
from sentinel.execution.contract import Side
from sentinel.execution.guarded import OrderEvidenceNotReady
from sentinel.execution.market_buy_policy import MarketBuyPolicy
from sentinel.execution.plan import OpeningIntent
from sentinel.execution.states import CommandState as S
from sentinel.feed import calendar
from sentinel.paper import market_reservations as funding
from stock_strategy_shared.wealth_core.adapter import PendingOrder
from stock_strategy_shared.wealth_core.engine import Operation
from stock_strategy_shared.wealth_core.state import PortfolioState
from tests.sentinel.test_fractional_flow import fractional_environment
from tests.sentinel.test_limit_day_sizing import references
from tests.sentinel.test_market_reservations import (
    ACCOUNT, NOW, book, command, database, enroll, native, pg, result as reconciliation_result, subject, transition)
from tests.sentinel.test_order_terms_schema import _compiled
from tests.sentinel.test_reserved_native_overlap import RestingVenue, dispatch
from tests.support.current_workflow_clock import BusinessClock
from tests.support.current_workflow_transport import Response
from tests.v5.test_opening import base, case


def inputs(bound):
    shadow, original = case(entries=0)
    state = PortfolioState.from_dict(shadow.wealth_core)
    pending, intents = [], []
    for slot in range(20):
        sid, symbol = f'SEC-X{slot:02}', f'X{slot:02}'
        state.reserve_slot(slot, sid, symbol, 'issuer-' + sid)
        pending.append(PendingOrder(Operation.OPEN_SLOT_POSITION, sid, symbol, slot, 0.,
            original.decision_session.isoformat(), 'ENTRY_DURABLE_RANK', intended_dollars=5000.))
        intents.append(OpeningIntent(sid, slot, D(5000)))
        shadow.feed['series'][sid] = dict(security_id=sid, ticker=symbol, issuer_id='issuer-' + sid,
            split_factor=1., sessions=[], session_indices=[], signal_closes=[], raw_closes=[], volumes=[])
    shadow.wealth_core, shadow.pending = state.to_dict(), [p.to_dict() for p in pending]
    plan = replace(original, **bound.identity.to_dict(), account_nav=D(20000), account_cash=D(20000),
        shadow_snapshot_hash=shadow.state_hash, opening_intents=tuple(intents),
        target_basket={i.security_id: D(0) for i in intents})
    plan = replace(plan, plan_id='sentinel-' + plan.fingerprint())
    raw = base(shadow, plan)
    projection = fractional_sizing.resolve(shadow, plan, raw, references(plan, raw), MarketBuyPolicy(True),
        baseline={'through_event_seq': 0, 'commands': [], 'holdings': {}}, retained_targets={})
    assert len(projection.opening_sizing['purchases']) == 20
    return plan, projection


class MixedVenue(RestingVenue):
    """Independent native quantities, prices, holds and posted fill cash."""
    denomination = 'mixed'
    price = D(100)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        for asset in self.by_id.values():
            asset['price'] = self.price

    def fractionable(self, asset):
        return self.denomination == 'mixed' and int(asset['symbol'][1:]) % 2 == 0

    def get(self, url, params):
        response = super().get(url, params)
        path = self.path(url)
        if path.startswith('/v2/assets/'):
            asset = self.by_id[path.rsplit('/', 1)[-1]]
            response.payload['fractionable'] = self.fractionable(asset)
        if path == '/v2/account':
            hold = sum((max(D(0), (D(o['notional']) if o.get('notional') else
                D(o['qty']) * self.by_id[o['asset_id']]['price'])
                - D(o['filled_qty']) * D(o['filled_avg_price'] or '0'))
                for o in self.orders.values() if o['status'] in {'new', 'partially_filled'}), D(0))
            response.payload['buying_power'] = str(self.cash - hold)
            if self.fault == 'external_hold' and self.acceptances:
                response.payload['buying_power'] = '0'
        return response

    def post(self, url, body):
        assert self.path(url) == '/v2/orders' and body['side'] == 'buy'
        assert body['type'] == 'market' and body['time_in_force'] == 'day'
        assert ('qty' in body) != ('notional' in body)
        key, asset = body['client_order_id'], self.by_id[body['symbol']]
        assert not any(o['client_order_id'] == key for o in self.orders.values())
        assert ('notional' in body) == self.fractionable(asset)
        price = asset['price']
        quantity = ((D(body['notional']) / price).quantize(D('0.000000001'), rounding=ROUND_DOWN)
                    if 'notional' in body else D(body['qty']))
        assert 'notional' in body or quantity == quantity.to_integral_value()
        prior = [o['client_order_id'] for o in self.orders.values() if o['status'] == 'new']
        held = sum((D(o['notional']) if o.get('notional') else D(o['qty']) * price
                    for o in self.orders.values() if o['status'] == 'new'), D(0))
        assert price * quantity <= self.cash - held
        assert self.clock.now() < self.window()[0] + timedelta(minutes=10)
        self.wire_attempts.append(key)
        self.requests['POST /v2/orders'] += 1
        index, stamp = len(self.orders) + 1, self.clock.now()
        order_id, when = str(UUID(int=index)), stamp.isoformat()
        order = dict(body, id=order_id, asset_id=asset['id'], symbol=asset['symbol'], status='new',
            filled_qty='0', filled_avg_price=None, filled_at=None, submitted_at=when, created_at=when, updated_at=when)
        self.orders[order_id] = order
        due = (stamp + self.delay).isoformat()
        self.due_events[order_id] = dict(account_id=self.account_uuid, event_id=f'01J5R00000000000000000{index:03d}',
            ref_id=str(UUID(int=100+index)), activity_type='TRD', status='executed', at=due, executed_at=due,
            settle_date=stamp.date().isoformat(), qty=str(quantity), price=str(price), currency='USD',
            net_amount=str(-price * quantity), details=dict(execution_type='fill', order_id=order_id,
                client_order_id=key, asset_id=asset['id'], side='buy', symbol=asset['symbol']))
        self.acceptances.append(dict(key=key, at=when, prior=prior, available=str(self.cash-held)))
        self.persist()
        if self.fault == 'worker_loss' and len(self.acceptances) == 2:
            os._exit(72)
        self.clock.instant += timedelta(seconds=1)
        return Response(order)


@pytest.mark.parametrize('denomination', ['mixed', 'whole'])
def test_twenty_native_purchases_accepted_before_any_fill_and_recover_without_replay(
        database, monkeypatch, fractional_environment, tmp_path, denomination):
    schema.ensure_schema(database)
    bound = binding.bind(database, deployment_id='mixed-native', broker='alpaca', broker_account_id='PA-private')
    database.execute("UPDATE sentinel_account_binding SET established_at='2026-02-12T00:00:00Z'")
    plan, projection = inputs(bound)
    journal.save_plan(database, plan)
    target_reprojection.record_projection(database, projection)
    database.commit()
    opened, _ = calendar.session_window(plan.effective_session)
    clock = BusinessClock(opened + timedelta(seconds=61))
    clock.install(monkeypatch)
    monkeypatch.setattr(MixedVenue, 'denomination', denomination)
    evidence = tmp_path / 'native.json'
    result, venue = asyncio.run(dispatch(database, evidence, None, clock, monkeypatch,
        inputs=inputs, venue_type=MixedVenue))
    assert len(venue.acceptances) == 20, result.to_dict()
    assert venue.acceptances[-1]['prior'] == [r['key'] for r in venue.acceptances[:-1]]
    assert len(result.submitted) == 20 and not result.deferral_reasons, result.to_dict()
    commands = journal.load_commands(database, bound.identity)
    assert all(c.state is S.ACKNOWLEDGED for c in commands)
    assert sum(c.notional is None for c in commands) == (20 if denomination == 'whole' else 10)
    assert len(funding.load(database, plan)['members']) == 20
    assert venue.cash == 20000 and not venue.positions
    keys = [r['key'] for r in venue.acceptances]
    # A fresh adapter/callback resumes from durable records, with native fills posted.
    clock.instant += MixedVenue.delay + timedelta(seconds=1)
    result, recovered = asyncio.run(dispatch(database, evidence, None, clock, monkeypatch, recover=True,
        inputs=inputs, venue_type=MixedVenue))
    assert not result.submitted and result.reconciliation.clean, result.to_dict()
    assert recovered.wire_attempts == keys and recovered.requests['POST /v2/orders'] == 20
    assert all(c.state is S.FILLED for c in journal.load_commands(database, bound.identity))
    assert len(recovered.positions) == 20 and recovered.cash >= 0


@pytest.mark.parametrize('denomination', ['mixed', 'whole'])
def test_unsubmitted_reserved_shares_keep_their_quantity_through_restart_and_quote_change(
        database, monkeypatch, fractional_environment, tmp_path, denomination):
    schema.ensure_schema(database)
    bound = binding.bind(database, deployment_id='restart-mixed', broker='alpaca', broker_account_id='PA-private')
    database.execute("UPDATE sentinel_account_binding SET established_at='2026-02-12T00:00:00Z'")
    plan, projection = inputs(bound)
    journal.save_plan(database, plan)
    target_reprojection.record_projection(database, projection)
    database.commit()
    opened, _ = calendar.session_window(plan.effective_session)
    clock = BusinessClock(opened + timedelta(seconds=61))
    clock.install(monkeypatch)
    monkeypatch.setattr(MixedVenue, 'denomination', denomination)
    evidence = tmp_path / 'restart.json'
    result, initial = asyncio.run(dispatch(database, evidence, 'external_hold', clock, monkeypatch,
        inputs=inputs, venue_type=MixedVenue))
    assert len(initial.acceptances) == 1, result.to_dict()
    original = {c.client_key: (c.quantity, c.notional) for c in journal.load_commands(database, bound.identity)}
    assert len(original) == 20
    # Quotes have doubled. A reserved nine-share command must be deferred,
    # not rewritten as four shares under its existing client key.
    monkeypatch.setattr(MixedVenue, 'price', D(200))
    result, expensive = asyncio.run(dispatch(database, evidence, None, clock, monkeypatch, recover=True,
        inputs=inputs, venue_type=MixedVenue))
    current = journal.load_commands(database, bound.identity)
    assert {c.client_key: (c.quantity, c.notional) for c in current} == original
    assert all(c.notional is not None or c.state is S.PLANNED for c in current if c.client_key != initial.acceptances[0]['key'])
    assert len(expensive.acceptances) == (10 if denomination == 'mixed' else 1), result.to_dict()
    monkeypatch.setattr(MixedVenue, 'price', D(100))
    result, admitted = asyncio.run(dispatch(database, evidence, None, clock, monkeypatch, recover=True,
        inputs=inputs, venue_type=MixedVenue))
    assert len(admitted.acceptances) == 20 and len(set(admitted.wire_attempts)) == 20, result.to_dict()
    assert {c.client_key: (c.quantity, c.notional) for c in journal.load_commands(database, bound.identity)} == original


def opening_worker(dsn, evidence, denomination, at):
    clock = BusinessClock(at)
    MixedVenue.denomination = denomination
    with pytest.MonkeyPatch.context() as patch, psycopg.connect(dsn) as conn:
        clock.install(patch)
        result, _ = asyncio.run(dispatch(conn, evidence, 'worker_loss', clock, patch,
            inputs=inputs, venue_type=MixedVenue))
        raise AssertionError(f'second broker acceptance not reached: {result.to_dict()}')


@pytest.mark.parametrize('denomination', ['mixed', 'whole'])
def test_worker_loss_after_acceptance_recovers_remaining_eighteen_without_duplicates(
        pg, database, monkeypatch, fractional_environment, tmp_path, denomination):
    schema.ensure_schema(database)
    bound = binding.bind(database, deployment_id='crash-mixed', broker='alpaca', broker_account_id='PA-private')
    database.execute("UPDATE sentinel_account_binding SET established_at='2026-02-12T00:00:00Z'")
    plan, projection = inputs(bound)
    journal.save_plan(database, plan)
    target_reprojection.record_projection(database, projection)
    database.commit()
    opened, _ = calendar.session_window(plan.effective_session)
    evidence = tmp_path / 'crash.json'
    worker = multiprocessing.get_context('spawn').Process(target=opening_worker,
        args=(pg.sync_dsn, evidence, denomination, opened + timedelta(seconds=61)))
    worker.start()
    try:
        worker.join(120)
        assert worker.exitcode == 72
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
    saved = json.loads(evidence.read_text())
    assert len(saved['acceptances']) == 2
    assert sorted(c.state.value for c in journal.load_commands(database, bound.identity)).count('SEND_PENDING') == 1
    from datetime import datetime
    clock = BusinessClock(datetime.fromisoformat(saved['acceptances'][-1]['at']) + timedelta(seconds=1))
    clock.install(monkeypatch)
    monkeypatch.setattr(MixedVenue, 'denomination', denomination)
    result, venue = asyncio.run(dispatch(database, evidence, None, clock, monkeypatch, recover=True,
        inputs=inputs, venue_type=MixedVenue))
    assert len(venue.acceptances) == 20 and len(set(venue.wire_attempts)) == 20, result.to_dict()
    assert [r['key'] for r in venue.acceptances[:2]] == [r['key'] for r in saved['acceptances']]
    assert venue.cash == 20000 and not venue.positions
    assert all(c.state is S.ACKNOWLEDGED for c in journal.load_commands(database, bound.identity))


@pytest.mark.parametrize('whole', [True, False])
@pytest.mark.parametrize('fault', ['', 'excess-hold', 'unknown', 'changed-quantity', 'foreign'])
def test_mixed_reservation_identity_cash_and_restart(database, subject, whole, fault):
    subject['projection'].opening_sizing['purchases'] = {sid: {'budget': '46'} for sid in ('AAA', 'BBB')}
    subject['projection'].target_basket = dict.fromkeys(('AAA', 'BBB'), D(0))
    first, second = (command(subject['plan'], sid) for sid in ('AAA', 'BBB'))
    first = replace(first, notional=None, quantity=D(4))
    if whole:
        second = replace(second, notional=None, quantity=D(4))
    with journal.writer_lock(database, recovery_only=True):
        basis = enroll(database, (first, second), subject, book())
        assert market_reservation_record.principal(basis['members'][first.client_key]) == 45
        first = transition(database, first, S.SEND_PENDING)
        first = transition(database, first, S.UNKNOWN if fault == 'unknown' else S.ACKNOWLEDGED,
                           broker_order_id='first')
        observed = book(native(first))
        if fault == 'changed-quantity':
            observed = book(replace(native(first), quantity=D(5)))
        if fault == 'foreign':
            observed = book(native(first), replace(native(first), client_key='foreign', broker_order_id='foreign'))
        if fault == 'unknown':
            with pytest.raises(OrderEvidenceNotReady):
                funding.remaining_keys(database, basis=basis, **subject,
                    reconciliation=reconciliation_result(observed))
            return
        second = transition(database, second, S.SEND_PENDING)
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from sentinel.execution.contract import BrokerAccountSnapshot
        broker = SimpleNamespace(observe=AsyncMock(return_value=observed))
        account = BrokerAccountSnapshot(ACCOUNT, D(100), D(100), D(53 if fault == 'excess-hold' else 60), D(1), 'ACTIVE')
        proof = funding.prove(database, basis=basis, **subject, broker=broker, account=account,
                             activity=None, candidate_key=second.client_key)
        if fault:
            from sentinel.paper.model import PaperActivationRefused
            with pytest.raises((OrderEvidenceNotReady, PaperActivationRefused)):
                asyncio.run(proof)
        else:
            assert asyncio.run(proof) is observed


def test_hold_ceiling_falsifier(database, subject):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(funding, 'prove', _compiled(funding.prove,
            'if abs(gap) > 1 and not holds - 1 <= gap <= holds + share_holds + 1:', 'if False:'))
        with pytest.raises(pytest.fail.Exception):
            test_mixed_reservation_identity_cash_and_restart(database, subject, True, 'excess-hold')


@pytest.mark.parametrize('state', [S.PARTIALLY_FILLED, S.CANCELLED, S.REJECTED])
def test_partial_whole_share_cash_does_not_block_its_funded_sibling(database, subject, state):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sentinel.execution.alpaca import NativeBrokerFill
    from sentinel.execution.contract import BrokerAccountSnapshot, BrokerPosition
    subject['projection'].opening_sizing['purchases'] = {sid: {'budget': '46'} for sid in ('AAA', 'BBB')}
    subject['projection'].target_basket = dict.fromkeys(('AAA', 'BBB'), D(0))
    first, second = (replace(command(subject['plan'], sid), notional=None, quantity=D(4)) for sid in ('AAA', 'BBB'))
    with journal.writer_lock(database, recovery_only=True):
        basis = enroll(database, (first, second), subject, book())
        first = transition(database, first, S.SEND_PENDING)
        first = transition(database, first, S.ACKNOWLEDGED, broker_order_id='first')
        first = transition(database, first, S.PARTIALLY_FILLED, filled_quantity=D(2), filled_average_price=D(10))
        if state is not S.PARTIALLY_FILLED:
            first = transition(database, first, state)
        transition(database, second, S.SEND_PENDING)
        order = native(first, state=state, filled_quantity=D(2), filled_average_price=D(10),
                       submitted_at=NOW - timedelta(seconds=5))
        observed = replace(book(order), positions=(BrokerPosition(first.instrument, D(2)),))
        fill = NativeBrokerFill(first.client_key, 'first', D(2), D(10), NOW,
            activity_id='fill', asset_id=first.instrument.broker_id, side=Side.BUY, cash_amount=D(-20))
        broker = SimpleNamespace(observe=AsyncMock(return_value=observed), supports_owned_order_fills=True,
                                 owned_order_fills=AsyncMock(return_value=(fill,)))
        account = BrokerAccountSnapshot(ACCOUNT, D(100), D(80), D(60 if state is S.PARTIALLY_FILLED else 80), D(1), 'ACTIVE')
        kwargs = dict(basis=basis, **subject, broker=broker, account=account, activity=None, candidate_key=second.client_key)
        assert asyncio.run(funding.prove(database, **kwargs)) is observed
        with pytest.raises(OrderEvidenceNotReady, match='posted purchases'):
            asyncio.run(funding.prove(database, **{**kwargs, 'account': replace(account, cash=D(81))}))


@pytest.mark.parametrize('changes', [dict(quantity='1.5'), dict(quantity=None), dict(cash_principal=None),
    dict(notional='10'), dict(cash_principal='10.001'), dict(cash_principal='NaN'), dict(extra='10')])
def test_reservation_amount_rejects_ambiguous_or_unfunded_native_values(changes):
    from pydantic import ValidationError
    value = dict(security_id='AAA', broker_id='asset', symbol='AAA', quantity='1', cash_principal='10')
    with pytest.raises(ValidationError):
        market_reservation_record.ReservedPurchase.model_validate({**value, **changes})


def test_legacy_dollar_record_is_preserved_exactly():
    old = dict(security_id='AAA', broker_id='asset', symbol='AAA', notional='10')
    parsed = market_reservation_record.ReservedPurchase.model_validate(old)
    assert parsed.to_dict() == old and parsed.principal == 10


def test_original_singleton_branch_is_detected(database, monkeypatch, fractional_environment, tmp_path):
    from sentinel.execution import executor
    legacy = '''if funded_group and delta.notional is None:
                if prepared:
                    deferred.extend(item.security_id for item in authorized_candidates[index:])
                    break
                funded_group = False
            elif deployment.broker == ALPACA_LIVE_BROKER and delta.side is Side.SELL:'''
    monkeypatch.setattr(executor, '_execute_session_locked', _compiled(executor._execute_session_locked,
        'if deployment.broker == ALPACA_LIVE_BROKER and delta.side is Side.SELL:', legacy))
    with pytest.raises(AssertionError, match='assert 1 == 20'):
        test_twenty_native_purchases_accepted_before_any_fill_and_recover_without_replay(
            database, monkeypatch, fractional_environment, tmp_path, 'whole')


def test_terminal_market_overrun_cannot_release_another_members_allocation(database, subject):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sentinel.execution.alpaca import NativeBrokerFill
    from sentinel.execution.contract import BrokerAccountSnapshot, BrokerPosition
    from sentinel.execution.fractional_progress import PostingFunds
    symbols = ('AAA', 'BBB', 'CCC', 'DDD')
    subject['projection'].opening_sizing['purchases'] = {sid: {'budget': '46'} for sid in symbols}
    subject['projection'].target_basket = dict.fromkeys(symbols, D(0))
    commands = [replace(command(subject['plan'], sid), notional=None, quantity=D(4)) for sid in symbols]
    first, second = commands[:2]
    with journal.writer_lock(database, recovery_only=True):
        basis = enroll(database, commands, subject, book(), funds=PostingFunds(D(200), D(200), D(0), D(0)))
        first = transition(database, first, S.SEND_PENDING)
        transition(database, second, S.SEND_PENDING)
        order = native(first, state=S.FILLED, filled_quantity=D(4), filled_average_price=D('18.75'),
                       submitted_at=NOW - timedelta(seconds=5))
        observed = replace(book(order), positions=(BrokerPosition(first.instrument, D(4)),))
        fill = NativeBrokerFill(first.client_key, order.broker_order_id, D(4), D('18.75'), NOW,
            activity_id='overrun', asset_id=first.instrument.broker_id, side=Side.BUY, cash_amount=D(-75))
        broker = SimpleNamespace(observe=AsyncMock(return_value=observed), supports_owned_order_fills=True,
                                 owned_order_fills=AsyncMock(return_value=(fill,)))
        # $125 covers this next $46 member, but not the three remaining $46
        # obligations. The first member's overrun is never negative reserved cash.
        account = BrokerAccountSnapshot(ACCOUNT, D(200), D(125), D(125), D(1), 'ACTIVE')
        with pytest.raises(OrderEvidenceNotReady, match='current spendable cash'):
            asyncio.run(funding.prove(database, basis=basis, **subject, broker=broker, account=account,
                                     activity=None, candidate_key=second.client_key))


def test_terminal_overrun_guard_falsifier(database, subject, monkeypatch):
    monkeypatch.setattr(funding, 'prove', _compiled(funding.prove,
        "outstanding = sum((max(Fraction(0), Fraction(principal(basis['members'][k])) + Fraction(MARKET_BUY_HEADROOM) + debits.get(k, 0))",
        "outstanding = sum((Fraction(principal(basis['members'][k])) + Fraction(MARKET_BUY_HEADROOM) + debits.get(k, 0)"))
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_terminal_market_overrun_cannot_release_another_members_allocation(database, subject)
