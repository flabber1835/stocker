"""Flag possible leftover backup work without entering or retiring any entry."""

import os
import re
import time


STAGING = re.compile(r"\.pending-[a-z0-9_]{8}|\.retired-\d{4}-\d\d-\d\d-[a-f0-9]{64}")
DRILL = re.compile(r"\.rc1-[a-z0-9_]{8}")
GRACE = 90 * 60


def _count(folder, pattern, cutoff, *, optional=False):
    try:
        descriptor = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if optional:
            return 0  # The first backup may still be due.
        raise
    try:
        with os.scandir(descriptor) as entries:
            return sum(entry.stat(follow_symlinks=False).st_mtime <= cutoff
                       for entry in entries if pattern.fullmatch(entry.name))
    finally:
        os.close(descriptor)


def warning(state):
    """Empty means no warning. A match is evidence for inspection, never authority to delete."""
    cutoff = time.time() - GRACE
    try:
        count = _count(state.parent, DRILL, cutoff)
        count += _count(state / "backups", STAGING, cutoff, optional=True)
    except OSError:
        return {"scratch_unavailable": True}
    return {"old_scratch_entries": count} if count else {}
