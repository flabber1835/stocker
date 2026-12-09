"""An already-waiting PAPER plan retains its original dollars across readers."""
from datetime import timedelta
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb
import pytest

from sentinel import dual_plan_authority, paper_plan_preview
from sentinel.panel import display_read_frame, intent_memo, operational_schema, saved_plan
from tests.sentinel.test_fractional_plan_preview import inputs
from tests.sentinel.test_paper_plan_notifications import conn, pg, saved_plan as create_plan


@pytest.fixture
def waiting(conn, monkeypatch):
    monkeypatch.setenv('SENTINEL_PUBLICATION_RECEIPT_KEY', 'private-plan-read-model-' + 'x' * 32)
    now, execute = create_plan(conn)
    conn.execute("""INSERT INTO sentinel_account_binding(deployment_id,broker,broker_account_id,ownership_state)
                    VALUES ('fixture','alpaca','PAPER','SENTINEL_OWNED')""")
    plan, sizing = inputs()
    raw = dict(plan_id='saved-plan', plan_fingerprint='b'*64, shadow_record_sha256='c'*64,
               shadow_runtime_authority_sha256='d'*64, publication={}, account_snapshot={})
    for field in ('tickers', 'marks', 'shadow_state', 'held_share_targets',
                  'market_buy_policy_sha256', 'broker_observation'):
        raw[field] = sizing[field]
    raw.update(schema=dual_plan_authority.MARKET_SCHEMA, decision_session=now.date().isoformat())
    raw['broker_observation']['observed_at'] = (now - timedelta(minutes=1)).isoformat()
    raw['broker_observation']['account_identity']['account_id'] = 'PAPER'
    raw['authority_sha256'] = dual_plan_authority._sha256(raw)
    conn.execute("UPDATE sentinel_automation_cycles SET state='WAITING_OPEN',plan_fingerprint=%s",
                 (raw['plan_fingerprint'],))
    conn.execute('UPDATE sentinel_execution_plans SET account_nav=%s,target_basket=%s',
                 (plan['account_nav'], Jsonb(plan['target_basket'])))
    opening = dict(kind='plan-opening-intents/v1', plan_id='saved-plan',
                   plan_fingerprint=raw['plan_fingerprint'], intents=plan['opening_intents'])
    conn.execute('INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES (%s,%s,%s)',
                 ('plan-opening-intents:v1:saved-plan', execute.date(), Jsonb(opening)))
    conn.execute('INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES (%s,%s,%s)',
                 (dual_plan_authority._cursor('saved-plan'), now.date(), Jsonb(raw)))
    conn.commit()
    return conn


def observe(conn, *, loader=None):
    # Fresh connection, transaction and memo model a verifier process restart.
    with saved_plan.collecting() as changes, display_read_frame.own(
            psycopg.connect(conn.info.dsn), timeout_ms=3000, error_text=str) as frame:
        result = saved_plan.read(frame.connection, authority_loader=loader or intent_memo.IntentMemo().read,
                                 expected_broker='alpaca')
    return result, changes


def persist(conn):
    preview, changes = observe(conn)
    assert preview is not None and len(changes) == 1
    with conn.transaction():
        saved_plan.publish(conn, changes)
    return preview


def no_rebuild(*args, **kwargs):
    pytest.fail('unchanged saved plan rebuilt')


def published(conn):
    with display_read_frame.own(psycopg.connect(conn.info.dsn), timeout_ms=3000, error_text=str) as frame:
        return saved_plan.read_published(frame.connection)


def test_existing_waiting_plan_persists_original_dollars_and_skips_all_rebuilds(waiting, monkeypatch):
    conn = waiting
    monkeypatch.setattr(paper_plan_preview, '_latest_plan_positions', no_rebuild)
    assert published(conn) is None
    original = persist(conn)
    legs = {leg.ticker: leg for leg in original.legs}
    assert (legs['MTD'].purchase_notional, legs['CRL'].purchase_notional,
            legs['EXIT'].change_quantity) == (Decimal('1340.19'), Decimal('1337.67'), Decimal('-3.654321987'))
    # The newest account view can change independently of the dated intent.
    conn.execute('UPDATE sentinel_observations SET positions=%s', (Jsonb({'sell':'0'}),))
    conn.commit()
    monkeypatch.setattr(paper_plan_preview, 'project_original_intent', no_rebuild)
    assert published(conn) == original
    for _ in range(2):
        assert observe(conn, loader=no_rebuild) == (original, [])
    assert conn.execute('SELECT count(*) FROM sentinel_commands').fetchone() == (0,)


def test_dashboard_runtime_reads_durable_plan_through_normal_frame(waiting, monkeypatch):
    from sentinel.panel import sources

    conn = waiting
    monkeypatch.setenv('SENTINEL_REVIEWED_DEPLOYMENT_MODE', 'dual')
    monkeypatch.setenv('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
    expected = persist(conn)
    monkeypatch.setattr(paper_plan_preview, 'project_original_intent', no_rebuild)
    with saved_plan.collecting() as changes, display_read_frame.own(psycopg.connect(conn.info.dsn),
            timeout_ms=sources.STATEMENT_TIMEOUT_MS, error_text=str) as frame:
        rows, _ = sources._runtime_rows(conn.info.dsn, frame=frame)
        assert next(row.paper_plan for row in rows if row.key=='paper_plan') == expected
        assert changes == []


def test_publication_rollback_and_replacement_are_visible_to_next_reader(waiting):
    conn = waiting
    original, changes = observe(conn)
    with pytest.raises(RuntimeError):
        with conn.transaction():
            saved_plan.publish(conn, changes)
            raise RuntimeError('composition owner failed to publish')
    assert observe(conn) == (original, changes)
    persist(conn)
    conn.execute('UPDATE sentinel_execution_plans SET account_nav=5000,target_exposure=0.55')
    conn.commit()
    replacement = persist(conn)
    assert next(x for x in replacement.legs if x.ticker=='MTD').purchase_notional == Decimal('367.82')
    assert observe(conn, loader=no_rebuild) == (replacement, [])
    assert conn.execute(f'SELECT count(*) FROM {operational_schema.RECEIPTS} WHERE scope=%s',
                        (saved_plan.SCOPE,)).fetchone() == (1,)


def test_signed_receipt_and_original_row_cannot_conceal_corruption(waiting):
    conn = waiting
    original = persist(conn)
    conn.execute(f'UPDATE {operational_schema.RECEIPTS} SET signature=%s WHERE scope=%s',
                 ('0'*64, saved_plan.SCOPE))
    conn.commit()
    assert published(conn) is None
    assert persist(conn) == original
    assert observe(conn, loader=no_rebuild) == (original, [])
    conn.execute("UPDATE sentinel_processed_sessions SET state=state || %s WHERE cursor_name=%s",
                 (Jsonb({'tickers':{'hold':'FORGED'}}), dual_plan_authority._cursor('saved-plan')))
    conn.commit()
    assert published(conn) is None
    with pytest.raises(dual_plan_authority.DualPlanAuthorityRefused, match='digest'):
        observe(conn)


def test_new_generation_replaces_old_plan_without_showing_previous_previews(waiting):
    conn = waiting
    previous = persist(conn)
    conn.execute("UPDATE sentinel_automation_control SET generation=2")
    conn.execute("""INSERT INTO sentinel_execution_plans
        SELECT (jsonb_populate_record(p,to_jsonb(p) || '{"plan_id":"new-plan","account_nav":5000}')).*
        FROM sentinel_execution_plans p WHERE p.plan_id='saved-plan'""")
    conn.execute("""INSERT INTO sentinel_automation_cycles
        SELECT (jsonb_populate_record(c,to_jsonb(c) || jsonb_build_object('cycle_id',repeat('d',64),
            'plan_id','new-plan','control_generation',2))).*
        FROM sentinel_automation_cycles c WHERE c.plan_id='saved-plan'""")
    conn.execute("""INSERT INTO sentinel_processed_sessions(cursor_name,session,state)
        SELECT 'plan-opening-intents:v1:new-plan',session,state || '{"plan_id":"new-plan"}'
          FROM sentinel_processed_sessions WHERE cursor_name='plan-opening-intents:v1:saved-plan'""")
    old = dual_plan_authority.load_authority(conn, plan_id='saved-plan')
    old['plan_id'] = 'new-plan'
    del old['authority_sha256']
    old['authority_sha256'] = dual_plan_authority._sha256(old)
    conn.execute('INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES (%s,%s,%s)',
                 (dual_plan_authority._cursor('new-plan'), old['decision_session'], Jsonb(old)))
    conn.commit()
    assert published(conn) is None
    replacement = persist(conn)
    assert replacement.plan_id != previous.plan_id and replacement.cycle_id != previous.cycle_id
    assert published(conn) == replacement
    assert next(x for x in replacement.legs if x.ticker=='MTD').purchase_notional == Decimal('669.59')


def test_original_ticker_and_opening_intents_are_rechecked(waiting):
    conn = waiting
    persist(conn)
    conn.execute("""INSERT INTO sentinel_bars(security_id,session,ticker,close_unadjusted)
                    SELECT 'sell',decision_session,'CONFLICT',1 FROM sentinel_execution_plans""")
    conn.commit()
    assert published(conn) is None
    with pytest.raises(ValueError, match='ticker is ambiguous'):
        observe(conn)
    conn.execute("DELETE FROM sentinel_bars WHERE security_id='sell'")
    conn.execute("""UPDATE sentinel_processed_sessions
                    SET state=jsonb_set(state,'{intents,0,intended_dollars}','"200.75"')
                    WHERE cursor_name='plan-opening-intents:v1:saved-plan'""")
    conn.commit()
    assert published(conn) is None
    assert next(x for x in persist(conn).legs if x.ticker=='MTD').purchase_notional == Decimal('199.75')


@pytest.mark.parametrize('statement', [
    'UPDATE sentinel_automation_control SET kill_switch_engaged=true',
    'UPDATE sentinel_automation_control SET enabled=false',
    'UPDATE sentinel_automation_control SET generation=generation+1',
    'UPDATE sentinel_automation_control SET takeover_epoch=takeover_epoch+1',
    "UPDATE sentinel_automation_control SET config_sha256=repeat('d',64)",
    "UPDATE sentinel_account_binding SET broker_account_id='other'",
    "UPDATE sentinel_account_binding SET ownership_state='FROZEN'",
    "UPDATE sentinel_execution_plans SET superseded_by='replacement'",
    "UPDATE sentinel_automation_cycles SET state='EXECUTING'",
    "UPDATE sentinel_automation_cycles SET historical_state_only=true",
    """UPDATE sentinel_automation_cycles SET decision_close_at=clock_timestamp()-interval '2 days',
       prepare_at=clock_timestamp()-interval '2 days',execution_open_at=clock_timestamp()-interval '1 day',
       execute_at=clock_timestamp()-interval '1 day'""",
])
def test_persisted_plan_still_requires_current_eligibility(waiting, statement):
    persist(waiting)
    waiting.execute(statement)
    waiting.commit()
    assert observe(waiting, loader=no_rebuild) == (None, [])
    assert published(waiting) is None


def test_duplicate_ready_plan_refuses_even_if_first_plan_already_persisted(waiting):
    persist(waiting)
    waiting.execute("""INSERT INTO sentinel_execution_plans
        SELECT (jsonb_populate_record(p,to_jsonb(p) || jsonb_build_object(
            'plan_id','another-plan','decision_session',p.decision_session+1))).*
        FROM sentinel_execution_plans p WHERE p.plan_id='saved-plan'""")
    waiting.execute("""INSERT INTO sentinel_automation_cycles
        SELECT (jsonb_populate_record(c,to_jsonb(c) || jsonb_build_object('cycle_id',repeat('d',64),
            'plan_id','another-plan','decision_session',c.decision_session+1))).*
        FROM sentinel_automation_cycles c WHERE c.plan_id='saved-plan'""")
    waiting.commit()
    assert published(waiting) is None
    with pytest.raises(ValueError, match='multiple current next-open plans'):
        observe(waiting, loader=no_rebuild)
