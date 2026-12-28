"""Evidence rules specific to the one-session Max PAPER formation."""

from datetime import date, datetime, timedelta
from uuid import UUID

from . import execution, paper_morning
from .planning import closing_calendar

_SKEW = timedelta(seconds=2)


def unique_ack(db, pending, broker_id):
    """The PAPER account lock spans this read, reconciliation and the next claim."""
    rows = db.execute(f"""
        SELECT result->>'broker_order_id' FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND client_order_id<>%s AND result ? 'broker_order_id'
    """, (pending["plan_request_id"], pending["client_order_id"])).fetchall()
    return all(UUID(value) != broker_id for value, in rows)


def intent_time():
    return paper_morning.utcnow().isoformat()


def times(session, completed, trades=None, *, intent, wire=None):
    """Independent of response order. A valid fill may arrive after the submission window."""
    day = date.fromisoformat(session)
    cal = closing_calendar(day)
    opening = cal.session_open(day).to_pydatetime()
    close = cal.session_close(day).to_pydatetime()
    latest = paper_morning.utcnow() + _SKEW

    def parse(value):
        stamp = datetime.fromisoformat(value)
        if not earliest <= stamp <= latest or stamp >= close:
            raise ValueError("Outside formation hours")
        return stamp

    try:
        claim = datetime.fromisoformat(intent)
        if not opening + timedelta(minutes=2) <= claim < opening + timedelta(minutes=15) or claim > latest:
            return False
        earliest = claim - _SKEW
        filled = parse(completed)
        if wire is not None:
            for key in ("created_at", "submitted_at"):
                if wire.get(key) is not None and parse(wire[key]) > filled + _SKEW:
                    return False
        if trades is None:
            return True
        return abs(max(parse(t["transaction_time"]) for t in trades) - filled) <= _SKEW
    except (ValueError, TypeError, OverflowError, KeyError):
        return False
