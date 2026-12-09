"""Real-ledger fee inference, replay, restore and bounded-policy falsifiers."""
import asyncio
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from fractions import Fraction

import pytest

from sentinel import binding
from sentinel.execution import broker_cash as cash, journal, omitted_fee_reconciliation as fees
from sentinel.execution.contract import BrokerAccountIdentity, BrokerObservation, MalformedBrokerEvidence
from sentinel.execution.evidence import BrokerEvidencePending, OmittedFeeAmountPending
from sentinel.execution.plan import ExecutionPlan
from tests.sentinel.test_paper_current_cash_acceptance import conn, pg, selected, NOW, ACCOUNT_NUMBER, ACCOUNT_UUID
from tests.sentinel.test_alpaca_boundary_overlay import activity_event, sse

SCOPE = dict(broker="alpaca", account_id=ACCOUNT_NUMBER)
LATER = NOW + timedelta(minutes=1)


def run(coro):
    return asyncio.run(coro)


def omitted(n=2, **changes):
    event = activity_event(activity_type="FEE", activity_subtype="CAT", qty="0", price="0",
        ref_id=f"33333333-3333-3333-3333-{n:012d}", event_id=f"01J5R{n:021d}",
        details={"system_date": "2026-08-19"}, **changes)
    event.pop("net_amount")
    return event


@pytest.fixture
def case(conn):
    known = activity_event()
    broker, _ = selected(events=sse(known))
    prior = run(cash.ingest_account_cash(conn, broker_adapter=broker, through=NOW, **SCOPE))
    bound = binding.load(conn)
    plan = ExecutionPlan("fee-plan", NOW.date(), (NOW + timedelta(days=1)).date(), D(1),
        data_version=1, deployment_id=bound.deployment_id, broker=bound.broker,
        broker_account_id=bound.broker_account_id, takeover_epoch=bound.takeover_epoch,
        account_nav=D(100), account_cash=D(100))
    journal.save_plan(conn, plan)
    baseline = cash.record_plan_baseline(conn, plan_id=plan.plan_id,
        decision_session=plan.decision_session, activity_state=prior)
    observation = BrokerObservation(observed_at=LATER, started_at=LATER,
        account_identity=BrokerAccountIdentity("alpaca", ACCOUNT_NUMBER, {"id": ACCOUNT_UUID}))
    seq = journal.record_observation(conn, observation, "RUNNING")
    conn.commit()

    async def confirm():
        return LATER + timedelta(seconds=1)

    basis = fees.FeeBasis(account_id=ACCOUNT_NUMBER, native_uuid=ACCOUNT_UUID, plan_id=plan.plan_id,
        plan_sha256=cash._digest(journal._plan_economics(plan)),
        baseline_sha256=fees.baseline_hash(cash._plan_baseline_row(conn, plan.plan_id)),
        baseline_total=baseline.balance_total, fill_cash=Fraction(100), prior_membership=prior.membership_root,
        prior_event_id=prior.last_event_id, observation_id=seq,
        observation_sha256=cash._digest(journal.load_observation_payload(conn, seq)),
        book_sha256="a" * 64, account_sha256="b" * 64, observed_cash=D("99.99"),
        started_at=LATER, observed_at=LATER, confirm=confirm)
    return known, prior, plan, basis


def ingest(conn, events, basis=None, *, through=LATER):
    broker, _ = selected(events=sse(*events))
    return run(cash.ingest_account_cash(conn, broker_adapter=broker, through=through, fee_basis=basis, **SCOPE))


@pytest.mark.parametrize("amount", ["0.01", "0.02"])
def test_inference_is_exact_internal_once_and_original_event_is_untouched(conn, case, amount):
    known, prior, _, basis = case
    event = omitted()
    basis = replace(basis, observed_cash=D(100) - D(amount))
    state = ingest(conn, [known, event], basis)
    conn.commit()
    assert state.balance_total == prior.balance_total - D(amount)
    proof = fees.retained(conn, **SCOPE)[event["ref_id"]]
    assert proof.amount == -D(amount) and proof.native_event == event and "net_amount" not in event
    row = conn.execute("SELECT amount,detail FROM sentinel_cash_flows WHERE flow_id=%s",
                       (cash.broker_flow_id(activity_id=event["ref_id"], **SCOPE),)).fetchone()
    assert row[0] == -D(amount) and ";inferred=" in row[1]
    assert not cash.broker_flow_is_external(cash.broker_flow_id(activity_id=event["ref_id"], **SCOPE), row[1])
    cash._native_cash_ledger(conn, **SCOPE)
    # Restart/replay uses the original inference, even with no current basis.
    assert ingest(conn, [known, event], through=LATER + timedelta(seconds=2)).balance_total == state.balance_total
    assert len(fees.retained(conn, **SCOPE)) == 1


def test_absent_key_is_typed_but_null_blank_zero_and_explicit_values_are_not_inferred(conn, case):
    known, _, _, _ = case
    event = omitted()
    with pytest.raises(OmittedFeeAmountPending) as pending:
        ingest(conn, [known, event])
    assert pending.value.batch.activities[0].net_amount == D(25)
    for value in (None, "", "0", "-0.01", "0.01"):
        native = dict(event, net_amount=value)
        try:
            state = ingest(conn, [known, native])
        except OmittedFeeAmountPending:
            pytest.fail("explicit field entered omitted-only fallback")
        except (BrokerEvidencePending, MalformedBrokerEvidence, cash.BrokerCashAuthorityRefused):
            pass  # Existing explicit-field refusal remains authoritative.
        else:
            assert not fees.retained(conn, **SCOPE)
        conn.rollback()


@pytest.mark.parametrize("balance", ["100", "100.01", "99.999", "99.97", "99", "0"])
def test_nonqualifying_cash_never_creates_proof_or_advances_cursor(conn, case, balance):
    known, prior, _, basis = case
    with pytest.raises(cash.BrokerCashAuthorityRefused):
        ingest(conn, [known, omitted()], replace(basis, observed_cash=D(balance)))
    assert cash.load_activity_state(conn, **SCOPE) == prior
    assert not fees.retained(conn, **SCOPE)
    assert conn.execute("SELECT count(*) FROM sentinel_cash_flows").fetchone()[0] == 1


@pytest.mark.parametrize("damage", ["two-fees", "foreign", "live", "stale", "cursor", "event", "credit", "nonfee"])
def test_ambiguous_or_changed_evidence_refuses_atomically(conn, case, damage):
    known, prior, _, basis = case
    events = [known, omitted()]
    if damage == "two-fees": events.append(omitted(3))
    if damage == "foreign": basis = replace(basis, account_id="foreign")
    if damage == "live": basis = replace(basis, native_uuid="foreign")
    if damage == "stale": basis = replace(basis, started_at=LATER - timedelta(seconds=31))
    if damage == "cursor": basis = replace(basis, prior_event_id="wrong")
    if damage == "event": events[-1]["details"]["system_date"] = "not-a-date"
    if damage == "credit": events.append(activity_event(ref_id="44444444-4444-4444-4444-444444444444",
        event_id="01J5R000000000000000000003", net_amount="0.01"))
    if damage == "nonfee": events[-1]["activity_type"] = "INT"
    with pytest.raises((cash.BrokerCashAuthorityRefused, BrokerEvidencePending, ValueError)):
        ingest(conn, events, basis)
    assert not fees.retained(conn, **SCOPE)
    assert cash.load_activity_state(conn, **SCOPE) == prior


def test_confirmation_is_not_a_second_fee_and_conflict_requires_recovery(conn, case):
    known, _, _, basis = case
    event = omitted()
    state = ingest(conn, [known, event], basis)
    conn.commit()
    native = dict(event, net_amount="-0.01")
    confirmed = ingest(conn, [known, native], through=LATER + timedelta(seconds=2))
    assert confirmed.balance_total == state.balance_total
    assert conn.execute("SELECT count(*) FROM sentinel_processed_sessions WHERE cursor_name LIKE %s",
                        (fees.CONFIRM_PREFIX + "%",)).fetchone()[0] == 1
    conn.commit()
    for changed in (dict(event, net_amount="-0.02"), dict(native, activity_subtype="OTHER"),
                    dict(native, settle_date="2026-08-21")):
        with pytest.raises(cash.BrokerCashAuthorityRefused, match="conflict|changed"):
            ingest(conn, [known, changed], through=LATER + timedelta(seconds=3))
        assert cash.load_activity_state(conn, **SCOPE).balance_total == state.balance_total


@pytest.mark.parametrize("damage", ["proof", "expense", "baseline", "plan", "observation"])
def test_selective_restore_cannot_detach_inference_from_its_evidence(conn, case, damage):
    known, _, plan, basis = case
    event = omitted()
    ingest(conn, [known, event], basis)
    conn.commit()
    if damage == "proof":
        conn.execute("DELETE FROM sentinel_processed_sessions WHERE cursor_name LIKE %s", (fees.PREFIX + "%",))
    if damage == "expense":
        conn.execute("DELETE FROM sentinel_cash_flows WHERE flow_id=%s",
                     (cash.broker_flow_id(activity_id=event["ref_id"], **SCOPE),))
    if damage == "baseline":
        conn.execute("DELETE FROM sentinel_processed_sessions WHERE cursor_name=%s", (cash.PLAN_BASELINE_PREFIX + plan.plan_id,))
    if damage == "plan": conn.execute("DELETE FROM sentinel_execution_plans WHERE plan_id=%s", (plan.plan_id,))
    if damage == "observation": conn.execute("DELETE FROM sentinel_observation_provenance WHERE observation_seq=%s", (basis.observation_id,))
    with pytest.raises(cash.BrokerCashAuthorityRefused):
        cash._native_cash_ledger(conn, **SCOPE)
    conn.rollback()
    cash._native_cash_ledger(conn, **SCOPE)


def test_daily_cap_and_replay_never_create_repeated_allowances(conn, case):
    known, _, _, basis = case
    first, second, third = omitted(), omitted(3), omitted(4)
    state = ingest(conn, [known, first], basis)
    conn.commit()
    second_basis = replace(basis, prior_membership=state.membership_root,
                           prior_event_id=state.last_event_id, observed_cash=D('99.98'))
    state = ingest(conn, [known, first, second], second_basis, through=LATER + timedelta(seconds=2))
    conn.commit()
    assert len(fees.retained(conn, **SCOPE)) == 2
    third_basis = replace(basis, prior_membership=state.membership_root,
                          prior_event_id=state.last_event_id, observed_cash=D('99.97'))
    with pytest.raises(cash.BrokerCashAuthorityRefused, match='daily'):
        ingest(conn, [known, first, second, third], third_basis, through=LATER + timedelta(seconds=3))
    assert len(fees.retained(conn, **SCOPE)) == 2
    assert cash.load_activity_state(conn, **SCOPE) == state


def test_missing_inferred_native_reference_refuses_complete_replay(conn, case):
    known, _, _, basis = case
    ingest(conn, [known, omitted()], basis)
    conn.commit()
    with pytest.raises(cash.BrokerCashAuthorityRefused, match='omitted a retained inferred fee'):
        ingest(conn, [known], through=LATER + timedelta(seconds=2))


def test_exact_amount_guard_falsifier(conn, case, monkeypatch):
    monkeypatch.setattr(fees, 'ALLOWED', fees.ALLOWED | {D('-0.001')})
    with pytest.raises(pytest.fail.Exception):
        test_nonqualifying_cash_never_creates_proof_or_advances_cursor(conn, case, '99.999')
    conn.rollback()


def test_absent_key_guard_falsifier(conn, case, monkeypatch):
    import inspect
    import textwrap
    from sentinel.execution import alpaca
    method = alpaca.FinancialGradeAlpacaExecutionBroker.account_cash_activities
    source = textwrap.dedent(inspect.getsource(method))
    assert source.count('and "net_amount" not in event') == 1
    namespace = {}
    exec(compile(source.replace('and "net_amount" not in event', 'and True'),
                 '<removed-absent-key-guard>', 'exec'), vars(alpaca), namespace)
    monkeypatch.setattr(alpaca.FinancialGradeAlpacaExecutionBroker, 'account_cash_activities',
                        namespace['account_cash_activities'])
    with pytest.raises(pytest.fail.Exception):
        test_absent_key_is_typed_but_null_blank_zero_and_explicit_values_are_not_inferred(conn, case)


def test_inferred_fee_is_visible_as_an_account_fact(conn, case, monkeypatch):
    from sentinel.panel.sources import _inferred_fee_overview
    known, _, _, basis = case
    ingest(conn, [known, omitted()], basis)
    conn.commit()
    original = fees.retained
    reads = []

    def read_fees(c, **scope):
        reads.append(scope)
        return original(c, **scope)

    monkeypatch.setattr(fees, 'retained', read_fees)
    view = _inferred_fee_overview(conn, account_id=ACCOUNT_NUMBER)
    assert view.debit == D('0.01') and not view.confirmed
    assert reads == [SCOPE]
    ingest(conn, [known, dict(omitted(), net_amount='-0.01')], through=LATER + timedelta(seconds=2))
    assert _inferred_fee_overview(conn, account_id=ACCOUNT_NUMBER).confirmed
    conn.execute('UPDATE sentinel_cash_flows SET amount=-0.02 WHERE flow_id=%s',
                 (cash.broker_flow_id(activity_id=omitted()['ref_id'], **SCOPE),))
    with pytest.raises(cash.BrokerCashAuthorityRefused, match='ledger economics changed'):
        _inferred_fee_overview(conn, account_id=ACCOUNT_NUMBER)


@pytest.mark.parametrize('damage', [None, 'cash-race', 'book-race', 'missing-receipt', 'pending-baseline',
                                  'unknown', 'partial', 'restriction'])
def test_paper_wrapper_earns_real_reconciliation_outside_ingestion_savepoint(conn, case, monkeypatch, damage):
    from sentinel.paper import cash as paper_cash
    from sentinel.paper.omitted_fee_reconciliation import FeeContext
    from sentinel.paper.model import PaperActivationRefused, PaperRetryableRefused
    from sentinel.execution import reconcile
    from sentinel.execution.contract import BrokerPosition, BrokerInstrument
    from tests.sentinel.test_alpaca_boundary_overlay import account_payload

    known, prior, plan, _ = case
    account = dict(account_payload(), created_at='2026-02-12T00:00:00Z', cash='99.99', equity='100',
        buying_power='99.99', multiplier='1', status='ACTIVE', trading_blocked=False,
        account_blocked=False, trade_suspended_by_user=False)
    broker, _ = selected(events=sse(known, omitted()), routes={'/v2/account': account})
    bound = binding.require(conn)
    initial = run(reconcile.reconcile(broker=broker, conn=conn, binding=None,
        deployment=bound.identity, actions={}, informational_current_book=True))
    assert initial.clean
    clock = lambda: LATER
    context = FeeContext(initial, {}, True, clock)
    if damage == 'unknown':
        from sentinel.execution.commands import Command
        from sentinel.execution.identity import CommandIdentity
        from sentinel.execution.states import CommandState
        from sentinel.execution.contract import Side
        journal.save_command(conn, Command(identity=CommandIdentity(deployment=bound.identity,
            plan_id=plan.plan_id, security_id='unknown-security', revision=0),
            instrument=BrokerInstrument('unknown-security', 'UNK', 'unknown-asset'),
            side=Side.BUY, quantity=D(1), state=CommandState.UNKNOWN))
    if damage == 'restriction':
        initial.restricted_securities = {'restricted-security': 'unresolved corporate action'}
    original_snapshot = broker.account_snapshot
    calls = 0
    async def snapshot():
        nonlocal calls
        calls += 1
        result = await original_snapshot()
        return replace(result, cash=D('99.98')) if damage == 'cash-race' and calls >= 3 else result
    monkeypatch.setattr(broker, 'account_snapshot', snapshot)
    original_observe = broker.observe
    async def observe():
        result = await original_observe()
        if damage == 'book-race' and calls >= 3:
            result = replace(result, positions=(BrokerPosition(
                BrokerInstrument('foreign', 'F', 'f'), D(1)),))
        if damage == 'partial' and calls >= 3:
            from sentinel.execution.contract import Completeness
            result = replace(result, completeness=Completeness.PARTIAL)
        return result
    monkeypatch.setattr(broker, 'observe', observe)
    if damage == 'missing-receipt':
        from sentinel.paper import omitted_fee_reconciliation as paper_fees
        original_bracket = paper_fees._settled_account_evidence_bracket
        async def bracket(**kwargs):
            values = await original_bracket(**kwargs)
            values[0].observation_id = None
            return values
        monkeypatch.setattr(paper_fees, '_settled_account_evidence_bracket', bracket)
    if damage == 'pending-baseline':
        original_baseline = cash.load_plan_baseline
        monkeypatch.setattr(cash, 'load_plan_baseline', lambda *a, **k: replace(
            original_baseline(*a, **k), pending_postings=('unconfirmed-credit',)))
    async def attempt():
        return await paper_cash._broker_cash_state_or_refuse(conn, broker=broker, binding=bound,
            through=LATER, fee_context=context)
    if damage:
        with pytest.raises((PaperActivationRefused, PaperRetryableRefused)):
            run(attempt())
        assert not fees.retained(conn, **SCOPE)
        assert cash.load_activity_state(conn, **SCOPE) == prior
    else:
        state = run(attempt())
        assert state.balance_total == prior.balance_total - D('0.01')
        conn.commit()
        assert len(fees.retained(conn, **SCOPE)) == 1


def test_live_account_cannot_use_paper_fee_inference(conn, case):
    known, prior, _, basis = case
    with pytest.raises(OmittedFeeAmountPending) as pending:
        ingest(conn, [known, omitted()])
    with pytest.raises(cash.BrokerCashAuthorityRefused, match='PAPER'):
        run(fees.resolve(conn, pending=pending.value, prior=prior, broker='alpaca-live',
                         account_id=ACCOUNT_NUMBER, basis=basis, upper=LATER))
    assert not fees.retained(conn, **SCOPE)


@pytest.mark.parametrize('damage', [None, 'unowned', 'changed-cash', 'changed-asset', 'missing-posting'])
def test_new_trade_publications_need_exact_owned_posted_cash(conn, case, damage):
    from sentinel.execution.alpaca import FinancialGradeAlpacaExecutionBroker
    from sentinel.execution.commands import Command
    from sentinel.execution.identity import CommandIdentity
    from sentinel.execution.contract import BrokerInstrument, Side
    from sentinel.execution.states import CommandState
    from tests.sentinel.test_alpaca_activity_sse_accounting import trade_event
    known, prior, plan, basis = case
    bound = binding.require(conn)
    command = Command(identity=CommandIdentity(deployment=bound.identity,
        plan_id=plan.plan_id, security_id='owned', revision=0),
        instrument=BrokerInstrument('owned', 'OWN', 'asset-aapl'), side=Side.BUY,
        quantity=D(1), state=CommandState.FILLED, filled_quantity=D(1), filled_average_price=D(1),
        broker_order_id='order-1')
    trade = dict(trade_event(), ref_id='55555555-5555-5555-5555-555555555555',
                 event_id='01J5R000000000000000000002', qty='1', price='1', net_amount='-1')
    trade['details']['client_order_id'] = command.client_key
    if damage != 'unowned':
        journal.save_command(conn, command)
        journal.record_fills(conn, (FinancialGradeAlpacaExecutionBroker._activity_execution_fill(trade),))
        conn.commit()
    if damage == 'changed-cash': trade['net_amount'] = '-1.01'
    if damage == 'changed-asset': trade['details']['asset_id'] = 'another-asset'
    if damage == 'missing-posting':
        conn.execute('DELETE FROM sentinel_processed_sessions WHERE cursor_name=%s',
                     (journal.FILL_CASH_PREFIX + journal.native_fill_key(trade['ref_id']),))
    basis = replace(basis, fill_cash=Fraction(99), observed_cash=D('98.99'))
    events = [known, trade, omitted(3)]
    if damage:
        with pytest.raises((cash.BrokerCashAuthorityRefused, ValueError)):
            ingest(conn, events, basis)
        assert not fees.retained(conn, **SCOPE)
        assert cash.load_activity_state(conn, **SCOPE) == prior
    else:
        state = ingest(conn, events, basis)
        assert state.balance_total == prior.balance_total - D('0.01')


def test_legacy_cash_replay_verifies_the_original_ledger_before_staging_inference(conn, case):
    known, prior, _, basis = case
    conn.execute("UPDATE sentinel_processed_sessions SET state=state-'stock_merger_proof' WHERE cursor_name=%s",
                 (cash.ACTIVITY_CURSOR_PREFIX + 'alpaca:' + ACCOUNT_NUMBER,))
    conn.commit()
    state = ingest(conn, [known, omitted()], basis)
    conn.commit()
    assert state.balance_total == prior.balance_total - D('0.01')
    cash._native_cash_ledger(conn, **SCOPE)


def test_failure_after_inference_staging_rolls_back_proof_fee_and_cursor(conn, case, monkeypatch):
    known, prior, _, basis = case
    insert = cash._insert_activity
    def fail_late(*args, **kwargs):
        if kwargs['activity'].amount_inference:
            raise cash.BrokerCashAuthorityRefused('injected late ingestion failure')
        return insert(*args, **kwargs)
    monkeypatch.setattr(cash, '_insert_activity', fail_late)
    with pytest.raises(cash.BrokerCashAuthorityRefused, match='late ingestion'):
        ingest(conn, [known, omitted()], basis)
    assert not fees.retained(conn, **SCOPE)
    assert cash.load_activity_state(conn, **SCOPE) == prior
    assert conn.execute('SELECT count(*) FROM sentinel_cash_flows').fetchone()[0] == 1


def test_native_trade_guard_falsifier(conn, case, monkeypatch):
    monkeypatch.setattr(fees, '_trade_commitment', lambda *args: 'f' * 64)
    with pytest.raises(pytest.fail.Exception):
        test_new_trade_publications_need_exact_owned_posted_cash(conn, case, 'unowned')
    conn.rollback()
