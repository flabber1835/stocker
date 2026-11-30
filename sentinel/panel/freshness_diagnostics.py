"""Bounded diagnostics for a withdrawn view; never changes its verdict."""
import json
import logging
from threading import Lock
import time

_lock = Lock()
_previous = None
_reported_at = 0.0


def report(panel, *, generated_at, valid_until, head_changed):
    global _previous, _reported_at
    if panel.observation_current:
        with _lock:
            _previous = None
        return
    expired = panel.now >= valid_until
    key = (tuple(panel.observation_changed_scopes), expired, head_changed)
    now = time.monotonic()
    with _lock:
        if key == _previous and 0 <= now - _reported_at < 30:
            return
        _previous, _reported_at = key, now
    logging.getLogger(__name__).warning('SENTINEL_PANEL_FRESHNESS=%s', json.dumps({
        'schema': 'sentinel.panel-freshness/1',
        'checked_at': panel.now.isoformat(), 'generated_at': generated_at.isoformat(),
        'original_valid_until': valid_until.isoformat(), 'expired': expired,
        'changed_scopes': list(panel.observation_changed_scopes),
        'review_changed': head_changed,
        'display_current': panel.observation_display_current,
        'retained': panel.observation_retained,
    }, sort_keys=True, separators=(',', ':')))
