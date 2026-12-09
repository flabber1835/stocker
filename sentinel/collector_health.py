"""Disposable stdlib-only collector heartbeat check; no financial imports."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

HEARTBEAT = Path('/tmp/sentinel-execution-collector-heartbeat')


def health(*, target=HEARTBEAT):
    try:
        stamp = datetime.fromisoformat(target.read_text(encoding='ascii'))
        return 0 if timedelta(0) <= datetime.now(timezone.utc)-stamp <= timedelta(seconds=75) else 1
    except (OSError, ValueError):
        return 1
