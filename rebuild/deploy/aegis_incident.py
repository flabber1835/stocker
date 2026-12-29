"""A private, create-only stop shared by the installed Max workers."""

from datetime import datetime, timezone
import json
import os
import re
import stat


NAME = "max-incident.json"


def present(path):
    """Only proven absence permits dispatch. Never follow or parse a stop."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def held(base):
    return present(base / NAME) or present(base / "paper-state/HOLD")


def record(base, worker, revision, report):
    """Persist only fields from the worker's public report. First writer wins."""
    evidence = {key: report[key] for key in (
        "status", "stage", "opening", "reason", "filled", "purchases", "sales", "unknown_orders"
    ) if key in report}
    event = dict(schema="aegis-incident/1", observed=datetime.now(timezone.utc).isoformat(),
                 worker=worker, revision=revision if re.fullmatch("[0-9a-f]{40}", revision) else None,
                 report=evidence)
    folder = os.open(base, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise PermissionError("Expected private incident directory")
        try:
            fd = os.open(NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        except FileExistsError:
            return
        # Even a crash during serialization leaves a blocking directory entry.
        with os.fdopen(fd, "wb") as stream:
            os.fsync(folder)
            stream.write((json.dumps(event, sort_keys=True) + "\n").encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(folder)
