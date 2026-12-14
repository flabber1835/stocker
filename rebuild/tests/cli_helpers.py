"""Start isolated command processes for the rebuild integration tests."""

from datetime import date
import os
from pathlib import Path
import subprocess
import sys

REBUILD = Path(__file__).resolve().parents[1]


def run(
    dsn: str, *args: str, exit_code: int | None = 0,
    entrypoint: tuple[str, ...] = ("-m", "stocker_batch"),
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [sys.executable, "-B", *entrypoint, *args],
        cwd=REBUILD,
        env={**os.environ, "STOCKER_PLANNING_DSN": dsn},
        capture_output=True,
        text=True,
        timeout=45,
    )
    if exit_code is not None:
        assert result.returncode == exit_code, (result.stdout, result.stderr)
    return result


def crash_morning(dsn: str, session: date, submission: str, *, commit_outcome: bool = True,
                  v3_digest: str | None = None) -> None:
    crash = """
import os
import sys

from stocker_batch import execution
from stocker_batch.__main__ import main

commit_outcome = sys.argv.pop(1) == 'True'
submission = sys.argv.pop(1)
digest = sys.argv.pop(1)
submit = getattr(execution, submission)

def crash_during_submission(*args):
    if commit_outcome:
        submit(*args)
    os._exit(97)

setattr(execution, submission, crash_during_submission)
if digest:
    from datetime import date
    execution.run_simulated_open(os.environ["STOCKER_PLANNING_DSN"], date.fromisoformat(sys.argv[-1]), v3_digest=digest)
else:
    main()
"""
    run(dsn, str(commit_outcome), submission, v3_digest or "", "simulate-open", session.isoformat(),
        exit_code=97, entrypoint=("-c", crash))
