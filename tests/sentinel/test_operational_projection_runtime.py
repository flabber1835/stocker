"""Finite background collection and independent role liveness, without HTTP."""
from datetime import datetime, timedelta, timezone
import inspect
from types import SimpleNamespace
from pathlib import Path

import pytest

from sentinel.panel import projection_service as producer, verification_service as verifier
from sentinel.panel.operational_snapshot import SnapshotUnavailable


def test_shared_projection_roles_have_matching_public_context_without_broker_or_push_secrets():
    import yaml
    root = Path(__file__).resolve().parents[2]
    base = yaml.safe_load((root/'docker-compose.sentinel.yml').read_text())
    overlay = yaml.safe_load((root/'docker-compose.sentinel-automation.yml').read_text())
    panel = {**base['services']['sentinel-panel']['environment'],
             **overlay['services'].get('sentinel-panel', {}).get('environment', {})}
    verifier = overlay['services']['sentinel-verifier']['environment']
    for name in ('SENTINEL_SHADOW_STARTING_CASH', 'SENTINEL_PUBLIC_ORIGIN',
                 'SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY'):
        assert panel[name] == verifier[name]
    assert panel['SENTINEL_SHADOW_STARTING_CASH'] == '${SENTINEL_SHADOW_STARTING_CASH:-50000}'
    assert not {'ALPACA_API_KEY', 'ALPACA_SECRET_KEY', 'SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY'} & verifier.keys()


class Stop:
    def __init__(self):
        self.stopped = False
        self.waits = []

    def is_set(self): return self.stopped
    def set(self): self.stopped = True
    def wait(self, seconds):
        self.waits.append(seconds)
        return self.stopped


def test_superseded_work_does_not_create_failure_or_clear_a_real_failure(monkeypatch, tmp_path):
    stop, calls = Stop(), []
    answers = ('SUPERSEDED', 'SUPERSEDED', 'FAILED', 'SUPERSEDED', 'PUBLISHED', 'PUBLISHED')
    heartbeat = tmp_path/'operational-heartbeat'
    monkeypatch.setattr(producer, 'HEARTBEAT', heartbeat)
    def runner(function, *args, **kwargs):
        calls.append((function, args, kwargs))
        if len(calls) <= 4:
            assert not heartbeat.exists()
        if len(calls) == len(answers): stop.set()
        return {'outcome': answers[len(calls)-1],
                'valid_until': (datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()}
    worker = producer.Publisher('private-qualified-db', 'same-owner', stopped=stop, runner=runner)
    worker.run()
    assert [args[-1] for _, args, _ in calls] == [False, False, False, True, True, False]
    assert all(args[1] == 'same-owner' and args[3] == worker.instance for _, args, _ in calls)
    assert all(options == {'timeout': producer.FAST_DEADLINE_SECONDS, 'start_method': 'spawn'}
               for _, _, options in calls)
    assert heartbeat.exists() and all(0 <= delay <= 30 for delay in stop.waits)


def test_transport_or_malformed_child_response_is_latched_until_success(monkeypatch, tmp_path):
    stop, previous = Stop(), []
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'heartbeat')
    monkeypatch.setattr(producer.supervisor_io, 'report', lambda *_: None)
    def runner(_function, *args, **_kwargs):
        previous.append(args[-1])
        if len(previous) == 1: raise TimeoutError('private transport detail')
        if len(previous) == 2: return None
        stop.set()
        return {'outcome': 'PUBLISHED',
                'valid_until': (datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()}
    producer.Publisher('private-db', 'owner', stopped=stop, runner=runner).run()
    assert previous == [False, True, True]


def test_first_deadline_gets_prompt_replacement_and_repeated_failure_remains_bounded(monkeypatch, tmp_path):
    from sentinel.panel.projection_worker import WorkerDeadline

    stop, previous = Stop(), []
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'heartbeat')

    def runner(_function, *args, **options):
        assert options['timeout'] == producer.FAST_DEADLINE_SECONDS
        previous.append(args[-1])
        if len(previous) < 3:
            raise WorkerDeadline('COLLECTION_WAIT', started=producer.time.monotonic(),
                                 timeout=producer.FAST_DEADLINE_SECONDS)
        stop.set()
        return {'outcome': 'PUBLISHED',
                'valid_until': (datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()}

    producer.Publisher('private-db', 'owner', stopped=stop, runner=runner).run()
    assert stop.waits[:2] == [1, 5]
    assert previous == [False, True, True]


def test_commit_wake_during_publication_runs_one_immediate_follow_up(monkeypatch, tmp_path):
    stop, calls = Stop(), []
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'wake-heartbeat')

    class Wake:
        def __init__(self):
            self.pending = False
            self.waits = []

        def set(self):
            self.pending = True

        def clear(self):
            self.pending = False

        def wait(self, seconds):
            self.waits.append((seconds, self.pending))
            assert self.pending or stop.stopped, 'commit wake was lost during publication'
            return self.pending

    def runner(*_args, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            worker.request_refresh()
            worker.request_refresh()  # Several commits coalesce into one follow-up.
        else:
            stop.set()
        return {'outcome': 'PUBLISHED', 'valid_until':
                (datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()}

    worker = producer.Publisher('private-db', 'owner', stopped=stop, runner=runner,
                                wake_on_publication=True)
    wake = Wake()
    worker.publication_wake = wake
    worker.run()
    assert len(calls) == 2 and len(wake.waits) == 2
    assert wake.waits[0][1] is True


def test_removed_commit_wake_is_detected(monkeypatch, tmp_path):
    monkeypatch.setattr(producer.Publisher, 'request_refresh', lambda self: None)
    with pytest.raises(AssertionError, match='commit wake was lost'):
        test_commit_wake_during_publication_runs_one_immediate_follow_up(monkeypatch, tmp_path)


@pytest.mark.parametrize('first_outcome', ['SUPERSEDED', 'PUBLISHED'])
def test_full_composition_wakes_fast_publication_even_before_a_miss(monkeypatch, tmp_path, first_outcome):
    from threading import Event, Thread

    monkeypatch.setattr(producer, 'SUPERSEDED_RETRY_SECONDS', 30)
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'handoff-heartbeat')
    fast_waiting, fast_finished, ordinary_composition, ordinary_published = Event(), Event(), Event(), Event()
    full_calls, fast_calls, wakes = [], [], []

    class FastWake(Event):
        def wait(self, timeout):
            fast_waiting.set()
            return super().wait(timeout)

    def fast(*_args, **_kwargs):
        fast_calls.append(True)
        if len(fast_calls) == 1 and first_outcome == 'SUPERSEDED':
            return {'outcome': 'SUPERSEDED'}
        if len(fast_calls) >= 2:
            fast_finished.set()
        if len(fast_calls) >= 3:
            ordinary_published.set()
        return {'outcome': 'PUBLISHED', 'valid_until':
                (datetime.now(timezone.utc)+timedelta(seconds=45)).isoformat()}

    def full(*_args, **_kwargs):
        full_calls.append(True)
        if len(full_calls) == 2:
            ordinary_composition.set()
        return {'outcome': 'PUBLISHED', 'valid_until':
                (datetime.now(timezone.utc)+timedelta(seconds=45)).isoformat()}

    worker = producer.Publisher('private', 'owner', runner=fast, wake_on_publication=True)
    worker.publication_wake = FastWake()
    worker.composition_worker = SimpleNamespace(start=lambda **_: None, call=full)
    def record_wake():
        wakes.append(True)
        worker.publication_wake.set()
    monkeypatch.setattr(worker, 'request_refresh', record_wake)
    fast_thread, full_thread = Thread(target=worker.run), Thread(target=worker.run_composition)
    fast_thread.start()
    try:
        assert fast_waiting.wait(3)
        assert worker.awaiting_composition.is_set() == (first_outcome == 'SUPERSEDED')
        full_thread.start()
        assert fast_finished.wait(3), 'fresh composition waited for the old 30-second retry'
        worker.composition_wake.set()
        assert ordinary_composition.wait(3)
        assert ordinary_published.wait(3), 'completed replacement was not delivered promptly'
    finally:
        worker.stopped.set()
        worker.publication_wake.set()
        worker.composition_wake.set()
        fast_thread.join(3)
        if full_thread.ident is not None:
            full_thread.join(3)
    assert not fast_thread.is_alive() and not full_thread.is_alive()
    assert len(wakes) == 2 and len(fast_calls) == 3


def test_miss_during_full_collection_requests_another_pass(monkeypatch):
    from threading import Event, Thread
    entered, release, reran = Event(), Event(), Event()
    calls = []
    def full(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            assert release.wait(4)
        else:
            reran.set()
        return {'outcome':'PUBLISHED', 'valid_until':
            (datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()}
    def fast(*args, **kwargs):
        return {'outcome':'SUPERSEDED'}
    publisher = producer.Publisher('private', 'owner', runner=fast)
    publisher.composition_worker = SimpleNamespace(start=lambda **kwargs:None, call=full)
    monkeypatch.setattr(producer, 'SUPERSEDED_RETRY_SECONDS', 30)
    worker = Thread(target=publisher.run_composition)
    reader = Thread(target=publisher.run)
    worker.start()
    try:
        assert entered.wait(3)
        reader.start()
        assert publisher.awaiting_composition.wait(3)
        release.set()
        assert reran.wait(3), 'miss during composition was lost'
        assert len(calls) == 2
    finally:
        publisher.stopped.set()
        publisher.composition_wake.set()
        release.set()
        worker.join(5)
        if reader.ident is not None:
            reader.join(5)


def test_waiting_for_a_prior_miss_loses_the_replacement_wake(monkeypatch, tmp_path):
    import textwrap
    source = textwrap.dedent(inspect.getsource(producer.Publisher.run_composition))
    before = '                self.awaiting_composition.clear()\n                self.request_refresh()'
    after = ('                if self.awaiting_composition.is_set():\n'
             '                    self.awaiting_composition.clear()\n'
             '                    self.request_refresh()')
    assert source.count(before) == 1
    changed = {}
    exec(source.replace(before, after), producer.__dict__, changed)
    monkeypatch.setattr(producer.Publisher, 'run_composition', changed['run_composition'])
    with pytest.raises(AssertionError, match='fresh composition waited'):
        test_full_composition_wakes_fast_publication_even_before_a_miss(monkeypatch, tmp_path, 'PUBLISHED')


@pytest.mark.parametrize('failure_path', ['child', 'parent_recorded', 'parent_recording_failed'])
def test_composition_failure_wakes_fast_and_retries_after_ordinary_delay(monkeypatch, failure_path):
    from sentinel.panel import composition

    publisher = producer.Publisher('private', 'owner', runner=object(), wake_on_publication=True)
    calls, waits, recorded, reports = [], [], [], []

    def call(*_args, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            if failure_path == 'child':
                return {'outcome': 'FAILED', 'type': 'QueryCanceled'}
            raise TimeoutError('private query')
        return {'outcome': 'PUBLISHED', 'valid_until':
                (datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()}

    def record(*_args):
        recorded.append(True)
        if failure_path == 'parent_recording_failed':
            raise OSError('private filename')

    def wait(delay):
        waits.append((delay, publisher.publication_wake.is_set(),
                      publisher.component_attempted.is_set()))
        publisher.publication_wake.clear()
        if len(waits) == 2:
            publisher.stopped.set()

    publisher.composition_worker = SimpleNamespace(start=lambda **_: None, call=call)
    publisher.composition_wake = SimpleNamespace(clear=lambda: None, wait=wait)
    monkeypatch.setattr(composition, 'failure', record)
    monkeypatch.setattr(producer.supervisor_io, 'report', reports.append)
    publisher.run_composition()
    assert len(calls) == 2, 'composition did not retry after failure'
    assert waits[0] == (producer.POLL_SECONDS, True, True)
    assert waits[1][1:] == (True, True)
    assert len(recorded) == int(failure_path != 'child')
    assert reports == (['operational composition failure could not be recorded: OSError']
                       if failure_path == 'parent_recording_failed' else [])


@pytest.mark.parametrize('alive', [False, True])
def test_shutdown_retains_existing_bounded_join(monkeypatch, tmp_path, alive):
    heartbeat = tmp_path/'heartbeat'
    heartbeat.write_text(datetime.now(timezone.utc).isoformat())
    monkeypatch.setattr(producer, 'HEARTBEAT', heartbeat)
    joined = []
    worker = producer.Publisher('private-db', 'owner')
    worker.thread = SimpleNamespace(join=lambda timeout: joined.append(timeout), is_alive=lambda: alive)
    worker.started = True
    if alive:
        with pytest.raises(TimeoutError, match='bounded shutdown'): worker.close()
    else:
        worker.close()
        assert not heartbeat.exists()
    assert worker.stopped.is_set() and joined == [2*producer.DEADLINE_SECONDS+3]


def test_shutdown_before_first_financial_refresh_closes_without_starting_a_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'never-started')
    worker = producer.Publisher('private-db', 'owner')
    worker.close()
    assert not worker.started and worker.stopped.is_set()
    assert worker.worker.process is None


@pytest.mark.parametrize('exception,outcome', [
    (producer.CollectionSuperseded('changed subject'), 'SUPERSEDED'),
    (SnapshotUnavailable('SNAPSHOT_PANEL_INVALID'), 'FAILED'),
    (ValueError('private malformed source'), 'FAILED'),
])
def test_only_typed_collection_supersession_is_expected_work(monkeypatch, tmp_path, exception, outcome):
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'collection-heartbeat')
    def refused(*_, **_options): raise exception
    monkeypatch.setattr(producer, 'publish_once', refused)
    def unavailable_fallback(*_): raise RuntimeError('private unavailable fallback')
    monkeypatch.setattr(producer, 'publish_failure', unavailable_fallback)
    result = producer.collect_result('unused', 'owner', '/private', 'instance')
    assert result['outcome'] == outcome
    assert 'private' not in str(result)


@pytest.mark.parametrize('defect', ['none', 'missing_verifier', 'missing_projector',
    'stale_verifier', 'stale_projector', 'future_verifier', 'future_projector',
    'malformed_verifier', 'malformed_projector', 'naive_verifier', 'naive_projector'])
def test_role_health_requires_fresh_valid_independent_heartbeats(monkeypatch, tmp_path, defect):
    paths = {'verifier': tmp_path/'verifier', 'projector': tmp_path/'projector'}
    monkeypatch.setattr(verifier, 'HEARTBEAT', paths['verifier'])
    monkeypatch.setattr(producer, 'HEARTBEAT', paths['projector'])
    now = datetime.now(timezone.utc)
    for component, path in paths.items():
        if defect == 'missing_'+component: continue
        value = now
        if defect == 'stale_'+component: value -= timedelta(seconds=46)
        if defect == 'future_'+component: value += timedelta(seconds=1)
        if defect == 'naive_'+component: value = value.replace(tzinfo=None)
        path.write_text('malformed' if defect == 'malformed_'+component else value.isoformat())
    assert verifier.health() == (0 if defect == 'none' else 1)


@pytest.mark.parametrize('remaining,cost,expected', [(30, 2, 23), (10, 6, 2),
    (90, 1, 30), (2, 6, .25)])
def test_adaptive_refresh_reserves_original_ceiling_and_measured_cost(remaining, cost, expected):
    now = datetime(2031, 4, 21, 20, tzinfo=timezone.utc)
    expiry = now+timedelta(seconds=remaining)
    assert producer.refresh_delay(expiry, now=now, elapsed=cost) == expected


@pytest.mark.parametrize('remaining,cost', [(0, 1), (-1, 1), (30, -1),
    (30, float('inf')), (30, float('nan'))])
def test_adaptive_refresh_refuses_expiry_or_invalid_measurement(remaining, cost):
    now = datetime(2031, 4, 21, 20, tzinfo=timezone.utc)
    with pytest.raises((ValueError, TimeoutError)):
        producer.refresh_delay(now+timedelta(seconds=remaining), now=now, elapsed=cost)


def test_variable_collection_cost_does_not_add_a_gap_between_short_native_leases(monkeypatch, tmp_path):
    """A quick previous call cannot justify sleeping through the next slow one."""
    anchor = datetime(2031, 4, 21, 20, tzinfo=timezone.utc)
    clock = SimpleNamespace(seconds=0.0)
    costs = [2.0, 4.9, 3.0, 4.9]
    intervals = []
    stop = Stop()
    class Wall(datetime):
        @classmethod
        def now(cls, tz=None):
            return anchor+timedelta(seconds=clock.seconds)
    def wait(seconds):
        stop.waits.append(seconds)
        clock.seconds += seconds
        return stop.stopped
    stop.wait = wait
    monkeypatch.setattr(producer, 'datetime', Wall)
    monkeypatch.setattr(producer, 'time', SimpleNamespace(monotonic=lambda: clock.seconds))
    monkeypatch.setattr(producer, 'HEARTBEAT', tmp_path/'bounded-heartbeat')
    def runner(*args, **kwargs):
        clock.seconds += costs[len(intervals)]
        # The late native read sees a 12s lease renewed on its original 3s cadence.
        heartbeat = 3*(clock.seconds//3)
        expiry = heartbeat+12
        intervals.append((clock.seconds, expiry))
        if len(intervals) == len(costs):
            stop.set()
        return {'outcome':'PUBLISHED', 'valid_until':(anchor+timedelta(seconds=expiry)).isoformat()}
    producer.Publisher('private-db', 'same-owner', stopped=stop, runner=runner).run()
    assert len(intervals) == 4
    assert all(current[0] < prior[1] for prior, current in zip(intervals, intervals[1:]))
    assert all(expiry-finished <= 12 for finished, expiry in intervals)


def test_optimistic_previous_call_delay_is_detected(monkeypatch, tmp_path):
    def old_delay(expiry, *, now, elapsed):
        return max(.25, min(30, (expiry-now).total_seconds()-elapsed-2))
    monkeypatch.setattr(producer, 'refresh_delay', old_delay)
    with pytest.raises(AssertionError):
        test_variable_collection_cost_does_not_add_a_gap_between_short_native_leases(monkeypatch, tmp_path)


def test_superseded_collection_retries_before_original_short_lease_expires(monkeypatch, tmp_path):
    anchor = datetime(2031, 4, 21, 20, tzinfo=timezone.utc)
    clock = SimpleNamespace(seconds=0.0)
    stop, calls, publications = Stop(), [], []
    heartbeat = tmp_path/'supersession-heartbeat'
    class Wall(datetime):
        @classmethod
        def now(cls, tz=None):
            return anchor+timedelta(seconds=clock.seconds)
    def wait(seconds):
        stop.waits.append(seconds)
        if len(calls) == 2:
            assert heartbeat.read_text() == anchor.isoformat(), 'supersession renewed success heartbeat'
        clock.seconds += seconds
        return stop.stopped
    stop.wait = wait
    monkeypatch.setattr(producer, 'datetime', Wall)
    monkeypatch.setattr(producer, 'time', SimpleNamespace(monotonic=lambda: clock.seconds))
    monkeypatch.setattr(producer, 'HEARTBEAT', heartbeat)
    def runner(_function, *args, **options):
        calls.append((args, options))
        assert options == {'timeout': producer.FAST_DEADLINE_SECONDS, 'start_method': 'spawn'}
        if len(calls) == 2:
            # A receipt changes during this fast publication. Its
            # superseded result publishes no replacement for the t12 proof.
            clock.seconds += 3
            return {'outcome': 'SUPERSEDED'}
        if len(calls) == 3:
            clock.seconds += 2
            stop.set()
        native_heartbeat = 3*(clock.seconds//3)
        expiry = native_heartbeat+12
        publications.append((clock.seconds, native_heartbeat, expiry))
        return {'outcome': 'PUBLISHED', 'valid_until':
                (anchor+timedelta(seconds=expiry)).isoformat()}
    producer.Publisher('private-db', 'same-owner', stopped=stop, runner=runner).run()
    assert len(calls) == 3 and [args[-1] for args, _ in calls] == [False, False, False]
    assert publications[0] == (0, 0, 12)
    assert publications[1][0] < publications[0][2], 'superseded collection left an expiry gap'
    assert publications[1][0] == 11
    assert all(expiry-native == 12 for _, native, expiry in publications)
    assert stop.waits[:2] == [5, 1]


def test_five_second_supersession_backoff_falsifier(monkeypatch, tmp_path):
    monkeypatch.setattr(producer, 'SUPERSEDED_RETRY_SECONDS', 5)
    with pytest.raises(AssertionError, match='superseded collection left an expiry gap'):
        test_superseded_collection_retries_before_original_short_lease_expires(monkeypatch, tmp_path)


@pytest.mark.parametrize('prior_failure', [False, True])
def test_repeated_supersessions_yield_keep_failure_and_stop_without_heartbeat(
        monkeypatch, tmp_path, prior_failure):
    stop, calls = Stop(), []
    answers = (['FAILED'] if prior_failure else [])+['SUPERSEDED']*4
    heartbeat = tmp_path/'never-successful'
    monkeypatch.setattr(producer, 'HEARTBEAT', heartbeat)
    def runner(_function, *args, **options):
        calls.append((args, options))
        assert not heartbeat.exists()
        return {'outcome': answers[len(calls)-1]}
    def wait(seconds):
        stop.waits.append(seconds)
        if len(calls) == len(answers):
            stop.set()
        return stop.stopped
    stop.wait = wait
    producer.Publisher('private-db', 'same-owner', stopped=stop, runner=runner).run()
    assert len(calls) == len(answers) and not heartbeat.exists()
    assert [args[-1] for args, _ in calls] == [False]+[prior_failure]*(len(answers)-1)
    superseded_waits = stop.waits[1:] if prior_failure else stop.waits
    assert superseded_waits == [1]*4 and all(value > 0 for value in superseded_waits)
    assert all(options == {'timeout': producer.FAST_DEADLINE_SECONDS, 'start_method': 'spawn'} for _, options in calls)


@pytest.mark.parametrize('refusal', [verifier.QueryCanceled, verifier.LockNotAvailable])
def test_projection_starts_once_after_first_successful_financial_refresh(monkeypatch, tmp_path, refusal):
    import time
    stop, refreshes, starts, rolled_back = Stop(), [], [], []
    connection = SimpleNamespace(closed=False, broken=False, rollback=lambda: rolled_back.append(True))
    monkeypatch.setattr(verifier, 'HEARTBEAT', tmp_path/'financial-heartbeat')
    monkeypatch.setattr(verifier, '_renew_owner', lambda *_: time.monotonic()+100)
    def refresh(*_, **__):
        refreshes.append(True)
        if len(refreshes) == 1: raise refusal('private typed availability')
        if len(refreshes) == 3: stop.set()
    monkeypatch.setattr(verifier, '_refresh_readers', refresh)
    verifier._run_owned_loop(connection, {}, 'private-db', 'owner', {}, stop,
        time.monotonic()+100, on_first_refresh=lambda: starts.append(len(refreshes)))
    assert starts == [2] and rolled_back == [True]
    assert verifier.RETRY_POLL_SECONDS in stop.waits and 15 in stop.waits


def test_removed_first_refresh_once_guard_is_detected(monkeypatch, tmp_path):
    code = inspect.getsource(verifier._run_owned_loop)
    guard = 'if on_first_refresh is not None and not projection_started:'
    assert code.count(guard) == 1
    namespace = {}
    exec(compile(code.replace(guard, 'if on_first_refresh is not None:'),
                 '<removed-first-projection-start-guard>', 'exec'), vars(verifier), namespace)
    monkeypatch.setattr(verifier, '_run_owned_loop', namespace['_run_owned_loop'])
    with pytest.raises(AssertionError):
        test_projection_starts_once_after_first_successful_financial_refresh(
            monkeypatch, tmp_path, verifier.QueryCanceled)
