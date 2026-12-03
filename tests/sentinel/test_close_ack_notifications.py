"""A real ACK of delivered history cannot withdraw unchanged signed facts."""
from dataclasses import replace
from datetime import datetime, timezone
import inspect

import pytest

from sentinel.panel import operational_snapshot as snapshots, projection_service as producer, review
from tests.sentinel.test_operational_projection_service import operational, conn, pg, publish, state  # noqa: F401


def notification(db, number):
    identity = f'{number:064x}'
    db.execute("INSERT INTO sentinel_alert_outbox(alert_id,idempotency_key,schema_version,"
        "event_type,severity,payload,state,max_attempts) VALUES (%s,%s,1,'TRIAL_NOT_VERIFIED',"
        "'CRITICAL','{}','DELIVERED',3)", (identity,'close-ack-'+identity))
    db.commit()
    return identity


def acknowledge(operational, count=1):
    db,_,_=operational
    alerts=[notification(db,n+1) for n in range(count)]
    publish(operational)
    original=producer.read(db.info.dsn)
    before=db.execute(f"SELECT envelope,signature,valid_until FROM {snapshots.schema.RECEIPTS} "
                      "WHERE scope='DASHBOARD'").fetchone()
    db.rollback()
    accepted=review.Recorder().acknowledge(original,db.info.dsn,original.operator_review.token,
        actor='close qualification',snapshot_guard=lambda c,p:producer.guard_acknowledgement(c,p,db.info.dsn))
    return db,original,accepted,before,alerts


@pytest.mark.parametrize('count',[0,1,3])
def test_delivered_notification_ack_preserves_current_signed_facts(operational,count):
    db,original,accepted,before,alerts=acknowledge(operational,count)
    for display in (False,True):
        current=producer.read(db.info.dsn,display=display)
        assert current.observation_current, 'delivered-history ACK withdrew unchanged facts'
        assert current.operator_review.status=='CLEAN'
        assert current.operator_review.head==accepted.head
        assert current.observation_valid_until==original.observation_valid_until
    after=db.execute(f"SELECT envelope,signature,valid_until FROM {snapshots.schema.RECEIPTS} "
                     "WHERE scope='DASHBOARD'").fetchone()
    assert before==after
    actual=db.execute('SELECT alert_id,ack_state FROM sentinel_alert_outbox ORDER BY alert_id').fetchall()
    db.rollback()
    assert actual==[(identity,'ACKNOWLEDGED') for identity in alerts]
    assert state(db)['head']==accepted.head


def test_unseen_critical_notice_prevents_ack_metadata_reuse(operational):
    db,original,_,_,_=acknowledge(operational)
    notification(db,9)
    now=datetime.now(timezone.utc)
    assert review.acknowledged_view_owned(db,replace(original,now=now),now) is None
    db.rollback()


@pytest.mark.parametrize('damage',['duplicate','unsorted','invalid','not-list','too-many','actor','time','head'])
def test_only_the_exact_bounded_supported_ack_event_can_be_reused(operational,monkeypatch,damage):
    db,original,_,_,alerts=acknowledge(operational,3)
    read=review.store.recent
    def changed(*args,**kwargs):
        events=read(*args,**kwargs)
        if kwargs.get('limit')!=1:return events
        event={**events[0],'details':dict(events[0]['details'])}
        values={'duplicate':alerts+[alerts[-1]],'unsorted':list(reversed(alerts)),
                'invalid':['foreign'],'not-list':'foreign','too-many':[alerts[0]]*1001}
        if damage in values:event['details']['alert_ids']=values[damage]
        elif damage=='actor':event['details']['actor']=''
        elif damage=='time':event['at']='2001-01-01T00:00:00+00:00'
        else:event['details']['reviewed_head']-=1
        return [event]
    monkeypatch.setattr(review.store,'recent',changed)
    now=datetime.now(timezone.utc)
    assert review.acknowledged_view_owned(db,replace(original,now=now),now) is None
    db.rollback()


def test_new_notice_guard_has_an_executed_falsifier(operational,monkeypatch):
    source=inspect.getsource(review.acknowledged_view_owned)
    guard='or _notices(conn)'
    assert source.count(guard)==1
    scope={}
    exec(source.replace(guard,''),vars(review),scope)
    monkeypatch.setattr(review,'acknowledged_view_owned',scope['acknowledged_view_owned'])
    with pytest.raises(AssertionError):
        test_unseen_critical_notice_prevents_ack_metadata_reuse(operational)
