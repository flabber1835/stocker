"""Retain the first preparation cutoff across activation-owner restart."""
from datetime import datetime, timedelta
import re
from pathlib import Path

from sentinel_phase_records import publish_immutable, read_document

SCHEMA = "sentinel.preparation-wait-deadline/1"


def retain_deadline(request_path, *, installation_sha256, source_commit, decision_session, cutoff):
    """A new observation may shorten this request's first finite wait, never extend it."""
    if (not isinstance(cutoff, datetime) or cutoff.utcoffset() != timedelta(0)
            or not isinstance(installation_sha256, str) or not isinstance(source_commit, str)
            or re.fullmatch(r"[0-9a-f]{64}", installation_sha256) is None
            or re.fullmatch(r"[0-9a-f]{40}", source_commit) is None):
        raise ValueError("preparation deadline identity is malformed")
    subject = dict(schema=SCHEMA, installation_sha256=installation_sha256,
                   source_commit=source_commit, decision_session=decision_session)
    path = Path(request_path).parent / "preparation-wait-deadline.json"
    if not path.exists():
        publish_immutable(path, dict(subject, cutoff=cutoff.isoformat()))
    if path.is_symlink() or path.stat().st_nlink != 1 or path.stat().st_size > 4096:
        raise ValueError("preparation wait record is aliased or exceeds its bound")
    stored = read_document(path)
    if not isinstance(stored, dict) or set(stored) != set(subject) | {"cutoff"} or any(
            stored.get(key) != value for key, value in subject.items()):
        raise ValueError("preparation wait changed its original subject")
    if not isinstance(stored["cutoff"], str):
        raise ValueError("preparation wait cutoff is malformed")
    original = datetime.fromisoformat(stored["cutoff"])
    if original.utcoffset() != timedelta(0) or original.isoformat() != stored["cutoff"]:
        raise ValueError("preparation wait cutoff is malformed")
    return min(cutoff, original)
