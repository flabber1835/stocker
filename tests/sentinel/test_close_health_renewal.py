"""A signed producer handoff covers only its exact committed inventory and owner."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import json
import time

import pytest

from sentinel import shadow_health_renewal as renewal, shadow_health_projection as projection
from sentinel import shadow_supervisor as supervisor, shadow_worker_liveness as live
from sentinel import shadow_service_status as status
from sentinel.execution import journal
from tests.sentinel.test_close_shadow_health import handoff, pg  # noqa: F401


def commit_candidate(handoff):
    config, conn, target = handoff
    with journal.writer_lock(conn, recovery_only=True):
        conn.execute('UPDATE sentinel_processed_sessions SET state=state')
        conn.commit()
        owner = supervisor._close_worker(config)
        assert owner is not None
        assert renewal.publish(config, conn, session=projection._signed_projection(config, target).waiting_session,
                               owner=owner, target=target)
    return owner


def test_only_operational_health_accepts_canonical_committed_renewal(handoff, monkeypatch):
    config, conn, target = handoff
    before = target.read_bytes()
    owner = commit_candidate(handoff)
    assert renewal.pending(config, owner=owner, target=target)
    with monkeypatch.context() as original_behavior:
        original_behavior.setattr(renewal, 'pending', lambda *_a, **_kw:False)
        assert supervisor._health(30, config=config) == 1
    assert supervisor._health(30, config=config) == 0
    assert target.read_bytes() == before
    with pytest.raises(projection.ProjectionRenewalRequired):
        projection.health(config, target=target, fallback=pytest.fail)
    conn.execute('UPDATE sentinel_processed_sessions SET state=state')
    assert not renewal.pending(config, owner=owner, target=target)
    assert supervisor._health(30, config=config) == 1


def test_repeated_candidate_and_authority_commits_do_not_renew_deadline(handoff):
    config, conn, target = handoff
    owner = commit_candidate(handoff)
    first = renewal._read(target)
    instant = projection._utc(first['created_at']) + timedelta(seconds=1)
    with journal.writer_lock(conn, recovery_only=True):
        conn.execute('UPDATE sentinel_processed_sessions SET state=state')
        conn.commit()
        assert renewal.publish(config, conn, session=first['target_session'], owner=owner,
                               target=target, now=instant)
    second = renewal._read(target)
    assert second['inventory_sha256'] != first['inventory_sha256']
    assert second['created_at'] == first['created_at']
    assert second['valid_until'] == first['valid_until']
    assert renewal.pending(config, owner=owner, target=target, now=instant)
    assert not renewal.pending(config, owner=owner, target=target,
                               now=projection._utc(first['valid_until']))


@pytest.mark.parametrize('damage', ['hint', 'signature', 'foreign_config', 'foreign_inventory', 'expired',
    'future', 'long', 'owner', 'worker', 'missing', 'latch', 'pending', 'dead_worker', 'corrupt_hint',
    'oversize', 'malformed'])
def test_unowned_or_changed_pending_state_stays_unhealthy(handoff, damage):
    config, conn, target = handoff
    owner = commit_candidate(handoff)
    descriptor = renewal._path(target)
    envelope = json.loads(descriptor.read_bytes())
    value = envelope['renewal']
    if damage == 'signature':
        envelope['hmac_sha256'] = '0'*64
    elif damage == 'foreign_config':
        value['config_sha256'] = '0'*64
    elif damage == 'foreign_inventory':
        value['inventory_sha256'] = '0'*64
    elif damage == 'hint':
        value['hint_sha256'] = '0'*64
    elif damage == 'expired':
        value['valid_until'] = datetime.now(timezone.utc).isoformat()
    elif damage == 'future':
        value['created_at'] = (datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat()
    elif damage == 'long':
        value['valid_until'] = (projection._utc(value['created_at'])+timedelta(seconds=121)).isoformat()
    elif damage == 'owner':
        value['owner']['attempt_id'] = '0'*32
    elif damage == 'worker':
        value['owner']['live_worker']['worker']['start_ticks'] += 1
    elif damage == 'latch':
        supervisor.LATCH_FILE.write_text('latched')
    elif damage == 'pending':
        supervisor._pending_file().unlink()
    elif damage == 'dead_worker':
        live.clear()
    elif damage == 'corrupt_hint':
        target.write_text('{}')
    elif damage == 'missing':
        descriptor.unlink()
    elif damage == 'oversize':
        descriptor.write_bytes(b'x'*(projection.MAX_BYTES+1))
    elif damage == 'malformed':
        descriptor.write_text('{')
    if damage not in {'missing','oversize','malformed'}:
        if damage != 'signature':
            envelope['hmac_sha256'] = renewal._signature(value)
        descriptor.write_text(json.dumps(envelope))
    assert supervisor._health(30, config=config) == 1


def test_publication_requires_completed_commit_and_writer_ownership(handoff):
    config, conn, target = handoff
    owner = supervisor._close_worker(config)
    conn.autocommit = False
    conn.execute('UPDATE sentinel_processed_sessions SET state=state')
    with pytest.raises(ValueError, match='completed commit'):
        renewal.publish(config, conn, session=str(datetime.now(timezone.utc).date()), owner=owner, target=target)
    conn.commit()
    conn.autocommit = True
    with pytest.raises(ValueError, match='canonical writer'):
        renewal.publish(config, conn, session=str(datetime.now(timezone.utc).date()), owner=owner, target=target)
    assert not renewal._path(target).exists()


def test_owner_change_during_pending_read_refuses(handoff, monkeypatch):
    config, conn, target = handoff
    commit_candidate(handoff)
    original = renewal.pending
    def replaced(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result
        live.clear()
        return result
    monkeypatch.setattr(renewal, 'pending', replaced)
    assert supervisor._health(30, config=config) == 1


def test_inventory_guard_has_an_executed_falsifier(handoff, monkeypatch):
    config, conn, target = handoff
    owner = commit_candidate(handoff)
    conn.execute('UPDATE sentinel_processed_sessions SET state=state')
    def refuses():
        assert not renewal.pending(config, owner=owner, target=target)
    refuses()
    source = inspect.getsource(renewal.pending)
    guard = "inventory == value['inventory_sha256']"
    assert source.count(guard) == 1
    scope = {}
    exec(compile(source.replace(guard, 'True'), '<removed inventory guard>', 'exec'), vars(renewal), scope)
    monkeypatch.setattr(renewal, 'pending', scope['pending'])
    with pytest.raises(AssertionError):
        refuses()


def test_fixed_handoff_cap_has_an_executed_falsifier(handoff, monkeypatch):
    import os
    config, conn, target = handoff
    active = json.loads(live.ACTIVE_FILE.read_bytes())
    live.record(active['attempt_id'], os.getpid(), active['worker']['pid'], time.monotonic()+300)
    status.publish(supervisor.LATCH_FILE, 'e'*32)
    owner = commit_candidate(handoff)
    descriptor = renewal._path(target)
    envelope = json.loads(descriptor.read_bytes())
    value = envelope['renewal']
    begin = projection._utc(value['created_at'])
    assert projection._utc(value['valid_until']) == begin+timedelta(seconds=renewal.MAX_SECONDS)
    assert owner['worker_deadline'] > begin+timedelta(seconds=121)
    value['valid_until'] = (begin+timedelta(seconds=121)).isoformat()
    envelope['hmac_sha256'] = renewal._signature(value)
    descriptor.write_text(json.dumps(envelope))
    def refuses():
        assert not renewal.pending(config, owner=owner, target=target,
                                   now=begin+timedelta(seconds=120.5))
    refuses()
    source = inspect.getsource(renewal.pending)
    guard = 'or not end <= begin + timedelta(seconds=MAX_SECONDS)'
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard,''),'<removed handoff cap>','exec'),vars(renewal),namespace)
    monkeypatch.setattr(renewal,'pending',namespace['pending'])
    with pytest.raises(AssertionError):
        refuses()


@pytest.mark.parametrize('microseconds,expected', [(-1,0),(1,1)])
def test_signed_heartbeat_can_tighten_but_never_extend_observed_deadline(handoff, monkeypatch, microseconds, expected):
    config, conn, target = handoff
    commit_candidate(handoff)
    original = renewal.pending
    def heartbeat(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result
        current = status._load(supervisor.LATCH_FILE.with_name(status.NAME))
        status._write(supervisor.LATCH_FILE.with_name(status.NAME),current.model_copy(update={
            'worker_deadline':current.worker_deadline+timedelta(microseconds=microseconds),
            'observed_at':datetime.now(timezone.utc)}))
        return result
    monkeypatch.setattr(renewal,'pending',heartbeat)
    assert supervisor._health(30,config=config) == expected
    owner = supervisor._close_worker(config)
    if microseconds < 0:
        assert original(config,owner=owner,target=target)
        assert not original(config,owner=owner,target=target,now=owner['worker_deadline'])


@pytest.mark.parametrize('transition,expected',[('renewed',0),('latch',1),('unacknowledged',1),('unstable',1)])
def test_actual_hint_publication_reobserves_completed_handoff(handoff,monkeypatch,transition,expected):
    config,conn,target=handoff
    commit_candidate(handoff)
    old=projection._signed_projection(config,target)
    inventory,present=projection._inventory(conn)
    assert present
    begin=projection._utc(old.current_until)
    following=begin+timedelta(days=1)
    renewed=projection.Projection(schema_id=projection.SCHEMA,config_sha256=old.config_sha256,
        inventory_sha256=inventory,session=old.waiting_session,record_sha256='c'*64,
        runtime_authority_sha256='d'*64,waiting_session=following.date().isoformat(),
        calendar_identity=old.calendar_identity,valid_from=begin.isoformat(),
        current_until=following.isoformat(),
        valid_until=(projection._utc(old.valid_until)+timedelta(days=1)).isoformat()).model_dump()
    original_pending=renewal.pending
    original_health=projection.health
    reads=[]
    def health(*args,**kwargs):
        reads.append(True)
        if len(reads)>2:
            raise ValueError('hint observation retry exceeded')
        return original_health(*args,**kwargs)
    def publication(*args,**kwargs):
        # Stand-in for the fully verified publisher's atomic hint replacement.
        # Financial publication itself is qualified separately with the real book.
        value=dict(renewed)
        if transition=='unstable':
            value['inventory_sha256']=('0' if len(reads)==1 else '1')*64
        projection._write({'projection':value,'hmac_sha256':projection._signature(value)},target)
        renewal.retire(target)
        if transition=='latch':
            supervisor.LATCH_FILE.write_text('critical')
        elif transition=='unacknowledged':
            live.clear()
        return original_pending(*args,**kwargs)
    monkeypatch.setattr(projection,'health',health)
    monkeypatch.setattr(renewal,'pending',publication)
    def acceptance():
        reads.clear()
        assert supervisor._health_snapshot(30,config) == expected
        if transition in {'renewed','unstable'}:
            assert len(reads) == 2  # One bounded observation after actual hint replacement.
    acceptance()
    if transition=='unstable':
        source=inspect.getsource(supervisor._health_snapshot)
        guard='if renewal_retry and exc.projection_inventory is not None:'
        assert source.count(guard) == 1
        namespace={}
        exec(compile(source.replace(guard,'if exc.projection_inventory is not None:'),
            '<removed hint retry bound>','exec'),vars(supervisor),namespace)
        monkeypatch.setattr(supervisor,'_health_snapshot',namespace['_health_snapshot'])
        with pytest.raises(AssertionError):
            acceptance()
