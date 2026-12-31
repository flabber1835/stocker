"""Appended only to the held guest. No code here can publish or acknowledge a day."""

import io
import os
import sys
from datetime import date
from functools import partial

_DUE = date(2026, 12, 31)
_PRIOR = date(2026, 12, 30)


def _expect(value):
    if not value:
        raise ValueError("Evidence unavailable")


def _conflict_input(error):
    """Only the reviewed path. Never serialize a frame, its arguments or an exception."""
    from aegis_roth import collect as native
    from stocker_batch import aegis_amendments, aegis_panel, testudo_collection
    from stocker_batch.planning import PlanningRefused

    _expect(isinstance(error, PlanningRefused) and error.reason == "TESTUDO_PRIOR_ACTION_CONFLICT")
    trace, path = error.__traceback__, []
    while trace is not None:
        path.append(trace.tb_frame)
        trace = trace.tb_next
    _expect([frame.f_code for frame in path[-5:]] == [
        f.__code__ for f in (native.collect, aegis_amendments.screen, aegis_panel.roll,
                            aegis_panel._actions, testudo_collection.check_earlier)])
    _expect(path[-1].f_locals["session"] == _PRIOR)
    return path[-5]


def _retain_conflict(error, frame, folder, detail):
    from aegis_roth import collect as native

    record = frame.f_locals["record"]
    previous = frame.f_locals["previous"]
    _expect(record.receipt.session == _DUE and previous.receipt.session == _PRIOR
            and frame.f_locals["state"] is not None and not any(folder.iterdir()))
    try:
        suffix = detail(error)
    except Exception:
        suffix = "|UNKNOWN"
    paired = "OK"
    try:
        native._check_pairs(previous, record, frame.f_locals["pairs"], frame.f_locals["tracked"],
                            frame.f_locals["terms"], frame.f_locals["provider"])
    except Exception:
        # A second independent fault never turns into a successful price comparison.
        paired = "FAILED"
    native.rc1_daily._ready(_DUE, native.context._clock())
    row = dict(session=str(_DUE), receipt_sha256=record.receipt_sha256, digest=record.digest)
    native.log.write(folder / "observation.gz", frame.f_locals["packed"])
    native.log.write(folder / "context.json", frame.f_locals["payload"])
    native.log.write(folder / "day.json", native.canonical_json(row))
    return "Q533.CONFLICT." + paired + suffix


def _observe(delegate, detail, send_day, retained, root, action, pipe, output):
    """Use the original guest once. Isolate its ordinary result and all optional display labels."""
    _expect(action == "collect" and not retained.tell())
    folder = root / "day"
    with io.BytesIO() as discarded:
        try:
            delegate(root, action, pipe, discarded)
        except Exception as error:
            try:
                frame = _conflict_input(error)
            except Exception:
                frame = None
            if frame is None:
                # Preserve unrelated transport causes and failure categories.
                raise
            report = _retain_conflict(error, frame, folder, detail)
        else:
            _expect(discarded.tell() > 0)
            report = "Q533.CLEAR.OK"
    from aegis_roth import collect as native

    native.rc1_daily._ready(_DUE, native.context._clock())
    native.archive_days._read(folder, _DUE)
    digest = native.envelope.frame_digest(folder)
    result = dict(digest=digest, captured=str(_DUE), report=report)
    send_day(retained, result, folder, {"day.json", "context.json", "observation.gz"})


def _emit(main_entry, retained, failure):
    # No guest log or original pipe response can reach the host. Flush only
    # after the guest has exited its scratch context successfully.
    with os.fdopen(os.dup(1), "wb") as channel:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        try:
            _expect(sys.argv == ["-c", "collect"])
            main_entry()
            _expect(39 < retained.tell() <= 384 << 20)
        except BaseException as error:
            channel.write(failure(error).replace("C532.", "C533.", 1).encode("ascii"))
        else:
            channel.write(retained.getbuffer())


if __name__ == "aegis_quarantine":
    with io.BytesIO() as _retained:
        run = partial(_observe, run, action_detail, send, _retained)
        _emit(main, _retained, _failure_code)
