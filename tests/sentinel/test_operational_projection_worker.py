"""Reusable collection retains only process-local projections, with finite IPC."""
from datetime import datetime, timedelta, timezone
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace
import time

import pytest

from sentinel import supervisor_io
from sentinel.panel import projection_service as producer
from sentinel.panel import projection_worker as worker

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='deployed collector uses Linux parent-death supervision')
PRIVATE = 'postgresql://fixture:private-password@private-host/private-account'
_LOADS = 0
_PUBLICATION_CALLS = 0


def published(value):
    return dict(outcome='PUBLISHED', valid_until=(
        datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat(), type=value)


def memo_probe(filename, prior_failed):
    """Only canonical authority loading is a named isolated fixture here."""
    from sentinel import dual_plan_authority
    from sentinel.panel import intent_memo
    global _LOADS
    current = json.loads(Path(filename).read_text())
    original_version, original_load = intent_memo.row_version, dual_plan_authority.load_authority
    def load(*args, **kwargs):
        global _LOADS
        _LOADS += 1
        return dict(plan_id='fixture-plan', authority_sha256='a'*64,
            plan_fingerprint='b'*64, decision_session='2031-01-01', tickers={},
            broker_observation=dict(completeness='COMPLETE', account_identity=['fixture'],
                observed_at='2031-01-01T00:00:00+00:00', positions=[]))
    try:
        intent_memo.row_version = lambda *args: ('2031-01-01', 100,
            str(current['version']), '(0,1)', 101, 102, 'fixture-system',
            '2031-01-01T00:00:00+00:00', '0', True)
        dual_plan_authority.load_authority = load
        projection = intent_memo.memo.read(SimpleNamespace(info=SimpleNamespace(dsn='credential-free-fixture')),
                                           plan_id='fixture-plan')
        assert 'authority_sha256' not in projection
    finally:
        intent_memo.row_version, dual_plan_authority.load_authority = original_version, original_load
    # Mutable evidence is independently observed for every collection. It is
    # never borrowed from the dated-intent memo or a previous whole result.
    return published(f'{os.getpid()}:{_LOADS}:{id(intent_memo.memo)}:'
                     +current['mutable']+':'+str(prior_failed))


def timeout_probe(prior_failed):
    if prior_failed:
        time.sleep(60)
    return published(str(os.getpid()))


def private_exception(prior_failed):
    if prior_failed:
        raise ValueError(PRIVATE)
    return published(str(os.getpid()))


def scheduled_composition_probe(prior_failed):
    from unittest.mock import patch

    from sentinel.panel import composition, segment_disclosure, sources
    from tests.sentinel.test_panel_historical_mirror_schedule import healthy_history_panel

    now = datetime.now(timezone.utc)
    page = healthy_history_panel(now=now, execute_at=now+timedelta(hours=3))
    # Drive the actual composition builder's result shape through the real
    # process protocol with synthetic inputs. No signing files or DB needed.
    coordinates = ('a'*64, {'SHADOW':'b'*64, 'PAPER':'c'*64})
    with (patch.object(producer, '_display_coordinates', return_value=(*coordinates, {})),
          patch.object(producer, '_coordinates', return_value=coordinates),
          patch.object(sources, 'build_panel', return_value=page),
          patch.object(segment_disclosure, 'disclose', return_value=page),
          patch('sentinel.panel.readiness_handoff.compose_candidate', return_value=None),
          patch('sentinel.panel.composition.scheduled_wait', return_value=not prior_failed),
          patch('sentinel.panel.composition._write', return_value=(now+timedelta(seconds=30), 'sig'))):
        return composition.collect('private', 'owner', '/private', 'fixture', coherent_display=True)


class ParkedCompositionProbe:
    def __init__(self):
        self.collector = producer.CompositionCollector()
        self.now = datetime.now(timezone.utc)
        self.expires = self.now + timedelta(seconds=50)

    def __call__(self, prior_failed):
        from unittest.mock import patch
        from sentinel.panel import composition

        sample = composition.WakeSample(self.now, ('source',), ('generation',), self.expires)
        first = {'outcome': 'PUBLISHED', 'valid_until': self.expires.isoformat(),
                 'scheduled_wait': True, 'parked_signature': 'generation'}
        with (patch.object(composition, 'wake_sample', return_value=sample),
              patch.object(composition, 'collect', return_value=first),
              patch.object(self.collector, 'observer_for', return_value=None)):
            return self.collector('private', 'owner', '/private', 'fixture', prior_failed)


def test_parked_composition_results_cross_the_actual_worker_connection():
    probe = ParkedCompositionProbe()
    collector = worker.Worker(probe)
    try:
        first = collector.call(False, timeout=10)
        assert first == {'outcome': 'PUBLISHED', 'valid_until': probe.expires.isoformat(),
                         'scheduled_wait': True, 'watch_parked_changes': True}
        assert collector.call(False, timeout=10) == {
            'outcome': 'UNCHANGED', 'valid_until': first['valid_until']}
    finally:
        collector.close()


def protocol_probe(filename, prior_failed):
    mode = Path(filename).read_text()
    Path(filename+'.pid').write_text(str(os.getpid()))
    if mode == 'oversized':
        return {'outcome': 'PUBLISHED', 'type': 'x'*(worker.MAX_BYTES+1)}
    if mode == 'unknown':
        return {'outcome': 'PUBLISHED', 'unexpected': 'field'}
    if mode == 'nonstring':
        return {'outcome': 'FAILED', 'type': 1}
    if mode == 'outcome':
        return {'outcome': 'invented'}
    if mode == 'missing_expiry':
        return {'outcome': 'PUBLISHED', 'type': 'fixture'}
    if mode == 'naive_expiry':
        return {'outcome': 'PUBLISHED', 'valid_until': '2031-01-01T00:00:00'}
    if mode == 'failed_expiry':
        return {**published('ValueError'), 'outcome': 'FAILED'}
    if mode == 'nonboolean_schedule':
        return {**published('fixture'), 'scheduled_wait': 'true'}
    if mode == 'unpublished_schedule':
        return {'outcome': 'SUPERSEDED', 'scheduled_wait': True}
    return published(str(os.getpid()))


def oversized_wire(channel, function, args, parent_pid, stage_slot):
    supervisor_io._parent_death(parent_pid)
    try:
        channel.send_bytes(b'R')
        channel.recv_bytes(maxlength=1)
        channel.send_bytes(b'x'*(worker.MAX_BYTES+1))
    finally:
        channel.close()


def malformed_wire(channel, function, args, parent_pid, stage_slot):
    supervisor_io._parent_death(parent_pid)
    try:
        channel.send_bytes(b'R')
        channel.recv_bytes(maxlength=1)
        channel.send_bytes(b'not-json')
    finally:
        channel.close()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path('/proc')/str(pid)/'stat'
    if status.exists():
        # A dead parent's child may wait for container PID1 to reap its zombie.
        return status.read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    return True


def test_two_calls_keep_same_pid_and_intent_memo_but_reobserve_mutable_facts(tmp_path):
    filename = tmp_path/'mutable.json'
    filename.write_text(json.dumps({'version': 1, 'mutable': 'first'}))
    collection = worker.Worker(memo_probe, str(filename))
    try:
        first = collection.call(False, timeout=20)
        filename.write_text(json.dumps({'version': 1, 'mutable': 'second'}))
        second = collection.call(True, timeout=20)
        first_pid, first_loads, memo_id, first_mutable, first_flag = first['type'].split(':')
        second_pid, second_loads, second_memo, second_mutable, second_flag = second['type'].split(':')
        assert first_pid == second_pid and memo_id == second_memo
        assert first_loads == second_loads == '1'
        assert (first_mutable, first_flag) == ('first', 'False')
        assert (second_mutable, second_flag) == ('second', 'True')
        filename.write_text(json.dumps({'version': 2, 'mutable': 'third'}))
        third = collection.call(False, timeout=20)
        assert third['type'].split(':') == [first_pid, '2', memo_id, 'third', 'False']
        pid = int(first_pid)
    finally:
        collection.close()
    assert not alive(pid) and collection.process is None


def test_hung_call_is_killed_and_reaped_then_next_call_gets_a_fresh_pid():
    collection = worker.Worker(timeout_probe)
    try:
        first_pid = int(collection.call(False, timeout=20)['type'])
        started = time.monotonic()
        with pytest.raises(worker.WorkerDeadline, match='wall-clock') as error:
            collection.call(True, timeout=.15)
        assert error.value.stage == 'COLLECTION_WAIT'
        assert error.value.budget_seconds == .15
        assert error.value.deadline_monotonic >= started + .15
        assert .14 <= error.value.elapsed_seconds < 2
        assert error.value.reap_outcome == 'KILLED'
        assert time.monotonic()-started < 3
        assert collection.process is None and not alive(first_pid)
        next_pid = int(collection.call(False, timeout=20)['type'])
        assert next_pid != first_pid
    finally:
        collection.close()
    assert not alive(next_pid)


def test_actual_composition_scheduling_hint_crosses_spawned_worker_protocol():
    collection = worker.Worker(scheduled_composition_probe)
    try:
        for expected in (True, False):
            value = collection.call(not expected, timeout=20)
            assert value['outcome'] == 'PUBLISHED'
            assert value['scheduled_wait'] is expected
    finally:
        collection.close()


def publish_once_then_hang(expiry, private_argument, _prior_failed):
    assert private_argument == PRIVATE
    global _PUBLICATION_CALLS
    _PUBLICATION_CALLS += 1
    if _PUBLICATION_CALLS > 1:
        producer._stage('HANDOFF')
        time.sleep(60)
    return dict(outcome='PUBLISHED', valid_until=expiry)


class FinitePublisherLoop:
    def __init__(self, turns):
        self.turns = turns
        self.delays = []

    def is_set(self):
        return self.turns == 0

    def wait(self, delay):
        self.delays.append(delay)
        self.turns -= 1


@pytest.mark.parametrize('proof', ['current', 'expired', 'absent'])
@pytest.mark.parametrize('prior_failure', [False, True])
def test_parent_retries_an_exact_scheduled_cutoff_without_recording_a_new_failure(
        monkeypatch, tmp_path, proof, prior_failure):
    due = datetime(2031, 1, 1, tzinfo=timezone.utc)
    checked_at = due + timedelta(milliseconds=1)
    reports = []

    class PositionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return checked_at.astimezone(tz) if tz is not None else checked_at

    monkeypatch.setattr(producer, 'datetime', PositionClock)
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'heartbeat')
    monkeypatch.setattr(producer, '_report_parent_deadline',
        lambda _, error, expiry: reports.append((error.stage, expiry)) or True)

    def run(_collect, _url, _owner, _state, _instance, failed, **_options):
        calls.append(failed)
        if prior_failure and len(calls) == 1:
            return {'outcome': 'FAILED', 'type': 'CommitUnknown'}
        if len(calls) == (2 if prior_failure else 1):
            expired = {'outcome': 'PUBLISHED', 'valid_until': due.isoformat()}
            if proof != 'absent':
                bound = checked_at if proof == 'expired' else due + timedelta(seconds=6)
                expired['scheduled_cutoff_until'] = bound.isoformat()
            return json.loads(worker._result(expired))
        assert not producer.HEARTBEAT.exists()
        return {'outcome': 'PUBLISHED', 'valid_until': (due + timedelta(seconds=30)).isoformat()}

    calls = []
    stopped = FinitePublisherLoop(3 if prior_failure else 2)
    publisher = producer.Publisher(PRIVATE, 'fixture-owner', stopped=stopped, runner=run)
    publisher.run()
    benign = proof == 'current'
    assert calls == ([False, True] if prior_failure else [False]) + [not benign]
    assert reports == ([] if benign else [('PUBLICATION_EXPIRY', due)])
    assert stopped.delays[-2] == (producer.MIN_REFRESH_SECONDS if benign else producer.POLL_SECONDS)
    assert producer.HEARTBEAT.exists()
    assert not publisher.composition_wake.is_set()


@pytest.mark.parametrize('offset', [timedelta(0), timedelta(seconds=6, microseconds=1)])
def test_worker_protocol_refuses_unbounded_scheduled_proof(offset):
    due = datetime(2031, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match='scheduled cutoff refused'):
        worker._result({'outcome': 'PUBLISHED', 'valid_until': due.isoformat(),
                        'scheduled_cutoff_until': (due + offset).isoformat()})


def assert_parent_deadline_record(monkeypatch, tmp_path, *, preserve=True, expired=False):
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=-30 if expired else 60)
    expiry = expires_at.isoformat()
    monkeypatch.setattr(producer, 'FAST_DEADLINE_SECONDS', .15)
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'heartbeat')
    if not preserve:
        report = producer._report_parent_deadline
        monkeypatch.setattr(producer, '_report_parent_deadline',
                            lambda publisher, error, _expiry: report(publisher, error, None))
    publisher = producer.Publisher(PRIVATE, 'fixture-owner',
                                   stopped=FinitePublisherLoop(1 if expired else 2))
    publisher.worker = worker.Worker(publish_once_then_hang, expiry, PRIVATE)
    publisher.component_attempted.set()
    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(read_fd, False)
        with os.fdopen(write_fd, 'w', encoding='ascii') as sink, monkeypatch.context() as streams:
            streams.setattr(sys, 'stderr', sink)
            publisher.run()
        raw = os.read(read_fd, 4096).decode()
        assert PRIVATE not in raw
        prefix = 'SENTINEL_PROJECTION_DEADLINE='
        records = [json.loads(line[len(prefix):]) for line in raw.splitlines()
                   if line.startswith(prefix)]
        assert len(records) == 1
        record = records[0]
        assert record['schema'] == 'sentinel.projection-deadline/1'
        assert record['publisher'] == 'FAST'
        assert record['original_valid_until'] == expiry, 'lost original publication expiry'
        assert record['collection_stage'] == (None if expired else 'HANDOFF')
        assert record['budget_seconds'] == .15
        assert record['stage'] == ('PUBLICATION_EXPIRY' if expired else 'COLLECTION_WAIT')
        assert record['reap_outcome'] == ('WORKER_RETAINED' if expired else 'KILLED')
        if expired:
            assert record['deadline_monotonic'] is None
            assert datetime.fromisoformat(record['checked_at']) >= expires_at
        else:
            assert record['deadline_monotonic'] > 0
            assert record['checked_at'] is None
        assert (publisher.worker.process is not None) is expired
        assert producer.HEARTBEAT.exists() is not expired
    finally:
        os.close(read_fd)
        publisher.worker.close()


@pytest.mark.parametrize('expired', [False, True])
def test_parent_deadline_record_preserves_original_publication(monkeypatch, tmp_path, expired):
    assert_parent_deadline_record(monkeypatch, tmp_path, expired=expired)


def test_omitted_parent_expiry_fails_real_deadline_record_oracle(monkeypatch, tmp_path):
    with pytest.raises(AssertionError, match='lost original publication expiry'):
        assert_parent_deadline_record(monkeypatch, tmp_path, preserve=False)


def test_failed_reap_keeps_parent_timeout_and_existing_restart_guard(monkeypatch):
    monkeypatch.setattr(worker, '_UNREAPED', [])
    joins = []

    def kill():
        raise OSError(PRIVATE)

    child = SimpleNamespace(is_alive=lambda: True, join=lambda timeout: joins.append(timeout),
                            kill=kill)
    collection = worker.Worker(timeout_probe)
    collection.process = child
    collection.channel = SimpleNamespace(send_bytes=lambda _value: None,
                                         poll=lambda _timeout: False, close=lambda: None)
    with pytest.raises(worker.WorkerDeadline) as error:
        collection.call(False, timeout=.15)
    assert error.value.stage == 'COLLECTION_WAIT'
    assert error.value.reap_outcome == 'CLEANUP_FAILED'
    assert joins == [.25]
    assert worker._UNREAPED == [child]
    with pytest.raises(worker.WorkerDeadline) as blocked:
        collection.start(timeout=20)
    assert blocked.value.stage == 'PRIOR_REAP'
    assert blocked.value.reap_outcome == 'UNREAPED'


def test_parallel_worker_starts_dispose_one_exited_registry_entry_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    start = Barrier(2)
    disposed = []
    second_join = Event()
    joins = []

    def join(timeout):
        assert timeout == 0
        joins.append(True)
        if len(joins) == 1:
            second_join.wait(.15)
        else:
            second_join.set()

    child = SimpleNamespace(is_alive=lambda: False, join=join,
                            close=lambda: disposed.append(True))
    monkeypatch.setattr(worker, '_UNREAPED', [child])

    def competing_start():
        start.wait(timeout=2)
        worker._require_reaped(started=time.monotonic(), timeout=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(competing_start)
        second = pool.submit(competing_start)
        first.result(timeout=3)
        second.result(timeout=3)
    assert joins == disposed == [True]
    assert worker._UNREAPED == []


@pytest.mark.parametrize('mode', ['oversized', 'unknown', 'nonstring', 'outcome',
                                  'missing_expiry', 'naive_expiry', 'failed_expiry',
                                  'nonboolean_schedule', 'unpublished_schedule'])
def test_invalid_child_metadata_refuses_reaps_and_does_not_poison_successor(tmp_path, mode):
    filename = tmp_path/'mode'
    filename.write_text(mode)
    collection = worker.Worker(protocol_probe, str(filename))
    try:
        with pytest.raises((OSError, EOFError, ValueError)):
            collection.call(False, timeout=20)
        rejected_pid = int(Path(str(filename)+'.pid').read_text())
        assert collection.process is None and not alive(rejected_pid)
        filename.write_text('valid')
        next_pid = int(collection.call(False, timeout=20)['type'])
        assert next_pid != rejected_pid
    finally:
        collection.close()


@pytest.mark.parametrize('server', [oversized_wire, malformed_wire])
def test_parent_enforces_wire_bound_and_json_schema_before_acceptance(monkeypatch, server):
    monkeypatch.setattr(worker, '_serve', server)
    collection = worker.Worker(timeout_probe)
    try:
        with pytest.raises((OSError, EOFError, ValueError)):
            collection.call(False, timeout=20)
        assert collection.process is None
    finally:
        collection.close()


def test_child_exception_preserves_type_and_hides_private_message(capfd):
    collection = worker.Worker(private_exception)
    try:
        first_pid = collection.call(False, timeout=20)['type']
        failed = collection.call(True, timeout=20)
        assert failed == {'outcome': 'FAILED', 'type': 'ValueError'}
        assert PRIVATE not in json.dumps(failed)
        assert collection.call(False, timeout=20)['type'] == first_pid
    finally:
        collection.close()
    captured = capfd.readouterr()
    assert PRIVATE not in captured.out and PRIVATE not in captured.err


def parent_death_probe(filename, prior_failed):
    if prior_failed:
        Path(filename+'.active').write_text(str(os.getpid()))
        time.sleep(60)
    return published(str(os.getpid()))


def serve_without_parent_death(channel, function, args, parent_pid, stage_slot):
    """Executed removed-kernel-guard control, still using the real worker IPC."""
    try:
        channel.send_bytes(b'R')
        while True:
            command = channel.recv_bytes(maxlength=1)
            if command == b'S':
                return
            channel.send_bytes(worker._result(function(*args, command == b'1')))
    finally:
        channel.close()


def parent_with_worker(filename, protected):
    if not protected:
        worker._serve = serve_without_parent_death
    collection = worker.Worker(parent_death_probe, filename)
    result = collection.call(False, timeout=20)
    Path(filename).write_text(result['type'])
    collection.call(True, timeout=60)


def assert_parent_death_kills_blocked_worker(tmp_path, protected=True):
    filename = tmp_path/'worker.pid'
    parent = multiprocessing.get_context('spawn').Process(target=parent_with_worker,
                                                        args=(str(filename), protected))
    parent.start()
    child_pid = None
    try:
        until = time.monotonic()+20
        active = Path(str(filename)+'.active')
        while not active.exists() and time.monotonic() < until:
            assert parent.is_alive(), 'collector parent exited before readiness'
            time.sleep(.02)
        assert filename.exists() and active.exists(), 'collector did not enter its owned blocked call'
        child_pid = int(filename.read_text())
        assert active.read_text() == str(child_pid)
        assert alive(child_pid)
        parent.kill()
        parent.join(3)
        assert not parent.is_alive()
        until = time.monotonic()+3
        while alive(child_pid) and time.monotonic() < until:
            time.sleep(.02)
        assert not alive(child_pid), 'persistent collector survived its owner'
    finally:
        if parent.is_alive():
            parent.kill()
            parent.join(3)
        parent.close()
        if child_pid is not None and alive(child_pid):
            os.kill(child_pid, signal.SIGKILL)


def test_parent_death_kills_persistent_worker_during_a_blocked_call(tmp_path):
    assert_parent_death_kills_blocked_worker(tmp_path)


def test_removed_parent_death_guard_is_detected(tmp_path):
    with pytest.raises(AssertionError, match='survived its owner'):
        assert_parent_death_kills_blocked_worker(tmp_path, protected=False)
