from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest
from psycopg.types.json import Jsonb

from sentinel import local_paper
from sentinel.execution import opening_display
from sentinel.panel import app, delivery, display_dependencies, projection_service, review, review_store, sources
from tests.sentinel.test_opening_display_observation import BOUND, CYCLE, PLAN, waiting_cycle
from tests.sentinel.test_operational_projection_service import conn, operational, pg, save_financial
from tests.sentinel.test_panel_historical_mirror_schedule import healthy_history_panel
from tests.support.panel_composition import compose_and_publish


@pytest.mark.parametrize('fault', [None, 'cash', 'positions', 'orders', 'authority',
                                    'marker_scope', 'other_flag', 'financial_receipt'])
def test_signed_preopen_handoff_waits_for_independent_publication(operational, monkeypatch, fault):
    db, owner, _ = operational
    monkeypatch.setenv(local_paper.MODE_ENV, local_paper.MODE)
    monkeypatch.setenv(local_paper.ACCOUNT_ENV, BOUND[2])
    db.execute('UPDATE sentinel_account_binding SET deployment_id=%s,broker_account_id=%s WHERE id=1',
               (BOUND[0], BOUND[2]))
    seq = waiting_cycle(db)
    scope, _ = opening_display._scope(db, BOUND, collecting=True)

    def account(flags, equity, cash):
        db.execute('INSERT INTO sentinel_broker_account_evidence '
            '(broker,broker_account_id,status,flags,equity,cash,buying_power,multiplier,observed_at) '
            "VALUES(%s,%s,'ACTIVE',%s,%s,%s,10000,1,clock_timestamp())",
            (BOUND[1], BOUND[2], Jsonb(flags), equity, cash))
        db.commit()

    def build(**_):
        page = healthy_history_panel(now=datetime.now(timezone.utc), execute_at=scope.execute_at)
        saved = page.row('paper_plan')
        preview = saved.paper_plan.model_copy(update={'cycle_id': CYCLE, 'plan_id': PLAN})
        return display_dependencies.overlay(page, {'paper_plan': replace(saved, paper_plan=preview)})

    def publish():
        compose_and_publish(db.info.dsn, owner, '/private', 'preopen-handoff')

    monkeypatch.setattr(sources, 'build_panel', build)
    monkeypatch.setattr(app, '_read_panel', lambda: projection_service.read(db.info.dsn, display=True))
    account({}, 50000, 10000)
    save_financial(db, 'SHADOW')
    save_financial(db, 'PAPER', [build().row('paper_reconciliation')])
    publish()
    assert app.operational_health().status_code == 200
    signed = projection_service.read(db.info.dsn, display=True)
    review.Recorder().acknowledge(signed, db.info.dsn, signed.operator_review.token,
        actor='offline qualifier', snapshot_guard=lambda c, p: projection_service.guard_acknowledgement(c, p, db.info.dsn))
    publish()
    signed = projection_service.read(db.info.dsn, display=True)
    baseline = json.loads(app.operational_health().body)
    assert baseline['color'] == 'green', (baseline['warning_keys'], baseline['reason_codes'])

    captured = opening_display.Receipt(schema_version=opening_display.SCHEMA,
        scope=scope, observed_at=datetime.now(timezone.utc))
    marker = opening_display.confirm(db, BOUND, captured)
    assert marker is not None
    if fault == 'marker_scope':
        marker['scope']['plan_fingerprint'] = 'd' * 64
    flags = {opening_display.FLAG: marker}
    if fault == 'other_flag':
        flags['unrecognized'] = True
    account(flags, 50001, 9900 if fault == 'cash' else 10000)
    if fault in {'positions', 'orders'}:
        if fault == 'positions':
            db.execute('UPDATE sentinel_observations SET positions=%s WHERE seq=%s', (Jsonb({'new': '1'}), seq))
        else:
            db.execute('UPDATE sentinel_observations SET orders=%s WHERE seq=%s', (Jsonb([{'state':'ACKNOWLEDGED'}]), seq))
        db.commit()
    elif fault == 'authority':
        db.execute("UPDATE sentinel_automation_control SET authority_verdict='FAIL' WHERE id=1")
        db.commit()
    elif fault == 'financial_receipt':
        save_financial(db, 'PAPER', [build().row('paper_reconciliation')])
    page = projection_service.read(db.info.dsn, display=True)
    assert not page.observation_current
    assert delivery.display_current(page) is (fault is None), 'unexpected preopen display verdict'
    response = app.operational_health()
    assert response.status_code == 503
    assert not json.loads(response.body)['current']
    with pytest.raises(review_store.ReviewRefused):
        projection_service.guard_acknowledgement(db, page, db.info.dsn)
    db.rollback()
    if fault is None:
        assert page.row('broker').as_of == signed.row('broker').as_of
        assert page.observation_valid_until <= signed.observation_valid_until
        continuity = json.loads(response.body)['display_trading_continuity']
        assert continuity['color'] == 'green', (continuity['warning_keys'], continuity['reason_codes'])
        save_financial(db, 'PAPER', [build().row('paper_reconciliation')])
        publish()
        response = app.operational_health()
        assert response.status_code == 200 and json.loads(response.body)['current']


@pytest.mark.parametrize('fault', [None, 'marker_scope'])
def test_removing_opening_evidence_is_detected_in_signed_replay(operational, monkeypatch, fault):
    if fault is None:
        monkeypatch.setattr(display_dependencies, 'preopen_observation_deadline', lambda *a, **k: None)
    else:
        monkeypatch.setattr(opening_display, 'confirm',
                            lambda conn, bound, receipt: receipt.model_dump(mode='json'))
    with pytest.raises(AssertionError, match='unexpected preopen display verdict'):
        test_signed_preopen_handoff_waits_for_independent_publication(operational, monkeypatch, fault)
