"""One reusable spawned collector, with a fresh finite deadline for each call."""
from __future__ import annotations

import json
import multiprocessing
import os
import time
from datetime import datetime, timedelta
from threading import Lock

from sentinel import supervisor_io

MAX_BYTES = 2048
_UNREAPED = []
_UNREAPED_LOCK = Lock()
_STAGES = ('NOT_STARTED', 'COORDINATES', 'WORKER_OBSERVATION', 'CONNECT', 'OWNER',
           'FINAL_CONTEXT', 'LIVENESS', 'HANDOFF', 'INPUT_FENCE', 'REVIEW', 'ENCODE',
           'PUBLISH', 'COMMIT', 'FAILURE_PUBLICATION')
# Set only in the spawned child. A single byte lets the parent sample a blocked
# child without an additional message, lock or deadline on its control pipe.
_stage_slot = None


def mark_stage(name):
    if _stage_slot is not None:
        _stage_slot.value = _STAGES.index(name)


_TIMEOUT_MESSAGES = {
    'READY_WAIT': 'operational worker initialization exceeded its wall-clock budget',
    'READY_RESULT': 'operational worker initialized after deadline',
    'PRIOR_REAP': 'prior operational worker is not reaped',
    'COLLECTION_WAIT': 'operational collection exceeded its wall-clock budget',
    'COLLECTION_RESULT': 'operational collection result arrived after deadline',
    'PUBLICATION_EXPIRY': 'operational publication has no remaining delivery budget',
    'PUBLICATION_CLOCK_INVALID': 'operational publication elapsed clock is invalid',
}


class WorkerDeadline(TimeoutError):
    """The parent's original deadline facts, independent of child output."""

    def __init__(self, stage, *, started, timeout, checked_at=None, elapsed=None):
        super().__init__(_TIMEOUT_MESSAGES[stage])
        self.collection_stage = None
        self.stage = stage
        self.budget_seconds = timeout
        self.deadline_monotonic = (started + timeout if checked_at is None
                                   and stage != 'PRIOR_REAP' else None)
        self.elapsed_seconds = time.monotonic() - started if elapsed is None else elapsed
        self.checked_at = checked_at
        self.reap_outcome = 'UNREAPED' if stage == 'PRIOR_REAP' else 'NO_CHILD'


def _result(value):
    if (not isinstance(value, dict) or value.get('outcome') not in {
            'PUBLISHED', 'UNCHANGED', 'SUPERSEDED', 'FAILED'}
            or set(value) - {'outcome', 'valid_until', 'type', 'scheduled_wait', 'scheduled_cutoff_until',
                             'watch_parked_changes'}
            or any(not isinstance(item, str) or len(item) > 128
                   for key, item in value.items() if key not in {'scheduled_wait', 'watch_parked_changes'})):
        raise ValueError('operational worker protocol refused')
    outcome = value['outcome']
    if ('scheduled_wait' in value and (outcome != 'PUBLISHED'
                                        or type(value['scheduled_wait']) is not bool)):
        raise ValueError('operational worker scheduling hint refused')
    if ('watch_parked_changes' in value and
            (value.get('scheduled_wait') is not True or value['watch_parked_changes'] is not True)):
        raise ValueError('operational worker parked watch refused')
    if outcome == 'UNCHANGED' and set(value) != {'outcome', 'valid_until'}:
        raise ValueError('retained operational composition carried publication fields')
    if outcome in {'PUBLISHED', 'UNCHANGED'}:
        try:
            expiry = datetime.fromisoformat(value['valid_until'])
        except (KeyError, ValueError):
            raise ValueError('operational worker expiry refused') from None
        if expiry.utcoffset() != timedelta(0):
            raise ValueError('operational worker expiry has no UTC scope')
        if 'scheduled_cutoff_until' in value:
            from sentinel.automation.parked_wait import OBSERVATION_SECONDS

            cutoff_until = datetime.fromisoformat(value['scheduled_cutoff_until'])
            if ('scheduled_wait' in value or 'type' in value or cutoff_until.utcoffset() != timedelta(0)
                    or not timedelta(0) < cutoff_until - expiry <= timedelta(seconds=OBSERVATION_SECONDS)):
                raise ValueError('operational worker scheduled cutoff refused')
    elif 'valid_until' in value:
        raise ValueError('unpublished operational worker result has expiry')
    elif 'scheduled_cutoff_until' in value:
        raise ValueError('unpublished operational worker result has a scheduled cutoff')
    raw = json.dumps(value, allow_nan=False, separators=(',', ':')).encode('ascii')
    if len(raw) > MAX_BYTES:
        raise ValueError('operational worker result exceeds bound')
    return raw


def _serve(channel, function, args, parent_pid, stage_slot):
    global _stage_slot
    _stage_slot = stage_slot
    supervisor_io._parent_death(parent_pid)
    try:
        try:
            prepare = getattr(function, 'prepare', None)
            if prepare is not None:
                prepare()
        except Exception as exc:
            channel.send_bytes(b'F'+type(exc).__name__.encode('ascii')[:128])
            return
        channel.send_bytes(b'R')
        while True:
            command = channel.recv_bytes(maxlength=1)
            if command == b'S':
                return
            if command not in {b'0', b'1'}:
                raise ValueError('operational worker command refused')
            try:
                value = function(*args, command == b'1')
            except Exception as exc:
                value = {'outcome':'FAILED', 'type':type(exc).__name__}
            # A malformed protocol result ends this child. It cannot be treated
            # as an ordinary source failure and reused for another collection.
            result = _result(value)
            channel.send_bytes(result)
    finally:
        try:
            # Stateful collector callables explicitly own their dependency
            # observers. A forced outer exit is covered by parent-death guards.
            close = getattr(function, 'close', None)
            if close is not None:
                close()
        finally:
            channel.close()


def _require_reaped(*, started, timeout):
    with _UNREAPED_LOCK:
        for previous in tuple(_UNREAPED):
            if previous.is_alive():
                raise WorkerDeadline('PRIOR_REAP', started=started, timeout=timeout)
            previous.join(timeout=0)
            previous.close()
            _UNREAPED.remove(previous)


def _retain_unreaped(process):
    with _UNREAPED_LOCK:
        _UNREAPED.append(process)


class Worker:
    def __init__(self, function, *args):
        self.function = function
        self.args = args
        self.process = None
        self.channel = None
        self.stage_slot = None

    def start(self, *, timeout):
        """Bound cold initialization separately when explicitly requested.

        READY attests only dependency initialization, never source/financial
        currentness. A direct call still charges implicit startup to its budget.
        """
        if self.process is not None:
            return
        started = time.monotonic()
        try:
            self._start(started=started, timeout=timeout)
            remaining = timeout-(time.monotonic()-started)
            if remaining <= 0 or not self.channel.poll(remaining):
                raise WorkerDeadline('READY_WAIT', started=started, timeout=timeout)
            if self.channel.recv_bytes(maxlength=129) != b'R':
                raise ValueError('operational worker initialization refused')
            if time.monotonic()-started >= timeout:
                raise WorkerDeadline('READY_RESULT', started=started, timeout=timeout)
        except BaseException as error:
            self._close_on_error(error)
            raise

    def _start(self, *, started, timeout):
        _require_reaped(started=started, timeout=timeout)
        context = multiprocessing.get_context('spawn')
        parent, child = context.Pipe(duplex=True)
        self.stage_slot = context.RawValue('B', 0)
        process = context.Process(target=_serve,
            args=(child, self.function, self.args, os.getpid(), self.stage_slot))
        try:
            process.start()
        except BaseException:
            parent.close()
            child.close()
            raise
        child.close()
        self.process, self.channel = process, parent

    def call(self, prior_failed, *, timeout):
        started = time.monotonic()
        if self.process is None:
            self.start(timeout=timeout)
        try:
            if self.stage_slot is not None:
                self.stage_slot.value = 0
            self.channel.send_bytes(b'1' if prior_failed else b'0')
            remaining = timeout-(time.monotonic()-started)
            if remaining <= 0 or not self.channel.poll(remaining):
                raise WorkerDeadline('COLLECTION_WAIT', started=started, timeout=timeout)
            raw = self.channel.recv_bytes(maxlength=MAX_BYTES)
            value = json.loads(raw)
            _result(value)
            if time.monotonic()-started >= timeout:
                raise WorkerDeadline('COLLECTION_RESULT', started=started, timeout=timeout)
            return value
        except BaseException as error:
            self._close_on_error(error)
            raise

    def _close_on_error(self, error):
        if not isinstance(error, WorkerDeadline):
            self.close()
            return
        if error.stage in {'COLLECTION_WAIT', 'COLLECTION_RESULT'} and self.stage_slot is not None:
            index = self.stage_slot.value
            if index < len(_STAGES):
                error.collection_stage = _STAGES[index]
        try:
            outcome = self.close()
        except Exception:
            outcome = 'CLEANUP_FAILED'
        if error.stage != 'PRIOR_REAP':
            error.reap_outcome = outcome

    def close(self):
        process, channel = self.process, self.channel
        self.process, self.channel = None, None
        if process is None:
            return 'NO_CHILD'
        try:
            outcome = 'ALREADY_EXITED'
            if process.is_alive():
                try:
                    channel.send_bytes(b'S')
                except (OSError, EOFError):
                    pass
                process.join(timeout=.25)
                outcome = 'GRACEFUL'
            if process.is_alive():
                process.kill()
                process.join(timeout=1)
                outcome = 'KILLED'
            if process.is_alive():
                _retain_unreaped(process)
                return 'UNREAPED'
            process.join(timeout=0)
            process.close()
            return outcome
        except BaseException:
            _retain_unreaped(process)
            raise
        finally:
            channel.close()
