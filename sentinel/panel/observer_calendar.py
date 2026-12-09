"""Exchange-day material for the bounded dashboard financial readers."""
from contextvars import ContextVar
from datetime import date
import hmac
import struct

from sentinel.feed import calendar


observer_day = ContextVar('financial_observer_exchange_day', default=None)


class ObserverDay:
    """One authenticated close boundary per verifier owner, independent of its ledger."""
    def __init__(self):
        from multiprocessing import get_context
        from secrets import token_bytes
        self.key = token_bytes(32)
        self.slot = get_context('spawn').RawArray('B', 48)

    def read(self, day):
        raw = bytes(self.slot)
        payload, signature = raw[:16], raw[16:]
        if not hmac.compare_digest(hmac.digest(self.key, payload, 'sha256'), signature):
            return None
        ordinal, previous, close = struct.unpack('!IIq', payload)
        if ordinal == day.toordinal():
            return date.fromordinal(previous).isoformat(), close
        return None

    def store(self, day, previous, close):
        payload = struct.pack('!IIq', day.toordinal(), date.fromisoformat(previous).toordinal(), close)
        self.slot[:] = payload + hmac.digest(self.key, payload, 'sha256')


def latest_closed_session(instant):
    memo = observer_day.get()
    if memo is None:
        return calendar.latest_closed_session(instant)
    now = calendar._now_et(instant)
    day = now.date()
    saved = memo.read(day)
    if saved is not None:
        previous, close = saved
        return day.isoformat() if close and now.timestamp() >= close else previous
    result = calendar.latest_closed_session(now)
    try:
        opened, closed = calendar.session_window(day)
    except calendar.NonSessionDate:
        memo.store(day, result, 0)
    else:
        if not closed.microsecond:
            try:
                previous = result if now < closed else calendar.latest_closed_session(opened)
            except calendar.CalendarUnavailable:
                return result
            memo.store(day, previous, int(closed.timestamp()))
    return result
