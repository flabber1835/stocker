"""Appended to the verified guest script. No provider-controlled output."""

import os
import sys
from http.client import HTTPException
from json import JSONDecodeError


# These numbers, not filenames or function names, cross the boundary.
_MODULES = {
    "aegis_diagnostic": 1, "aegis_roth.collect": 2, "aegis_roth.provider": 3,
    "deploy.aegis_context": 4, "deploy.aegis_supplement": 5,
    "deploy.testudo_host": 6, "deploy.aegis_ownership": 7,
    "stocker_batch.alpaca_data": 10, "stocker_batch.figi": 11, "stocker_batch.figi_cache": 12,
    "stocker_batch.rc1_prices": 13, "stocker_batch.rc1_actions": 14,
    "stocker_batch.rc1_daily": 15, "stocker_batch.rc1_collect": 16,
    "stocker_batch.rc1_history": 17, "stocker_batch.rc1_issuer_cache": 18,
    "stocker_batch.rc1_issuer_reference": 19, "stocker_batch.testudo_evidence": 20,
    "stocker_batch.aegis_journal": 21, "stocker_batch.aegis_amendments": 22,
    "stocker_batch.aegis_market": 23, "stocker_batch.aegis_books": 24,
    "stocker_batch.aegis_panel": 25, "stocker_batch.aegis_issuer": 26,
    "stocker_batch.aegis_notices": 27, "stocker_batch.aegis_exchange": 28,
    "stocker_batch.planning": 29,
    "aegis_backup.archive": 30, "aegis_backup.archive_days": 31,
    "aegis_backup.archive_store": 32, "aegis_backup.archive_commit": 33,
    "aegis_backup.archive_replay": 34, "aegis_backup.database": 35,
    "aegis_backup.envelope": 36, "aegis_backup.recovery": 37,
}


def _locations(error):
    trace = error.__traceback__
    while trace is not None:
        frame = trace.tb_frame
        module = _MODULES.get(frame.f_globals.get("__name__"))
        # The host prepends exactly one line to guest.py. Omit this wrapper.
        if module and frame.f_code is not _diagnostic_code.__code__:
            line = trace.tb_lineno - (module == 1)
            if 1 <= line <= 9999:
                yield f".{module:02d}-{line}"
        trace = trace.tb_next


def _failure_code(error):
    locations = list(_locations(error))
    kind = type(error)
    if (kind.__module__, kind.__name__) == ("deploy.aegis_context", "SourceUnavailable"):
        # The provider replaces errors with a fixed refusal. Recover the failing
        # validation line or transport category, never the exception's contents.
        cause = error.__context__
        if cause is not None:
            locations.extend(_locations(cause))
        category = (21 if isinstance(cause, TimeoutError) else 22 if isinstance(cause, OSError)
                    else 23 if isinstance(cause, HTTPException) else 24 if isinstance(cause, ValueError)
                    else 20)
    elif (kind.__module__, kind.__name__) == ("stocker_batch.planning", "PlanningRefused"):
        category = 30
    else:
        categories = (PermissionError, FileNotFoundError, TimeoutError, OSError, ImportError,
                      KeyError, TypeError, JSONDecodeError, ValueError, ArithmeticError, AttributeError,
                      RuntimeError, AssertionError, IndexError, EOFError, MemoryError, KeyboardInterrupt,
                      SystemExit)
        category = next((i for i, cls in enumerate(categories, 2) if isinstance(error, cls)), 89)
    return f"C532.{category:02d}" + "".join(locations[-4:])


def _diagnostic_code():
    if sys.argv != ["-c", "collect"]:
        return "C532.01"
    try:
        main()  # Defined by the installed guest. Owns the disposable scratch context.
    except BaseException as error:
        return _failure_code(error)
    return "C532.00"


def _diagnose():
    # Move both streams to the sink for the rest of this short-lived process,
    # including buffered data flushed at interpreter shutdown and child output.
    result = os.dup(1)
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        code = _diagnostic_code().encode("ascii")
        if os.write(result, code) != len(code):
            raise SystemExit(1)
    finally:
        os.close(result)


if __name__ == "aegis_diagnostic":
    _diagnose()
