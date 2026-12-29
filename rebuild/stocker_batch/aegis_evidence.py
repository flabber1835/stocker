"""Evidence rules specific to the one-session Max PAPER formation."""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

from . import execution, paper_morning, postgres
from .planning import closing_calendar

_SKEW = timedelta(seconds=2)
_PERMIT = "329b8e10dc555ed1739d57745f3e64e34405359f6c26f94339a053c81bf5d0a6"
_FIELDS = ("target_session", "plan_request_id", "plan_approval_id", "client_order_id",
           "security_id", "asset_id", "starting_shares", "approved_notional", "notional")
_LIMITS = dict(version="aegis-completion/1", session="2026-12-29",
               earliest="2026-12-29T15:15:00+00:00", latest="2026-12-29T20:30:00+00:00")
_PERMIT2 = "bcb69c8e45bf358b0e5ad53b27ebfdd1565e4bddfe68acd3a8b1ffc0aac8389d"
_LIMITS2 = dict(version="aegis-completion/2", session="2026-12-29",
                earliest="2026-12-29T16:06:00+00:00", latest="2026-12-29T20:30:00+00:00",
                prior_start="2026-12-29T15:50:30.865429+00:00", prior_permit=_PERMIT)
# Zero-based positions in the original sorted fingerprint list, checked
# against the second digest even when replaying a single earlier receipt.
_SUFFIX = (0, 3, 4, 6, 12, 13, 14, 16)


def _digest(value):
    return sha256(postgres.canonical_json(value)).hexdigest()


def fingerprint(record):
    """An approved buy identity, independent of fill or lookup results."""
    return _digest({k: record[k] for k in _FIELDS})


def permit(records):
    """The first reviewed manifest remains intact on the existing receipts."""
    return dict(_LIMITS, intents=sorted(fingerprint(r) for r in records))


def permit2(records):
    """Separate proof for only the eight previously unsubmitted purchases."""
    intents = sorted(fingerprint(r) for r in records)
    if len(intents) != 8 or len(set(intents)) != 8:
        raise ValueError("Expected eight distinct purchase identities")
    return dict(_LIMITS2, intents=intents)


def valid_intent(record):
    """Validate a marked receipt. This function cannot extend the ordinary opener."""
    try:
        marker = record["max_completion"]
        if type(marker) is not dict or "shares" in record or record["target_session"] != _LIMITS["session"]:
            return False
        facts = marker.copy()
        raw = facts.pop("start")
        identity = fingerprint(record)
        if _LIMITS2["prior_permit"] != _PERMIT or identity not in facts["intents"]:
            return False
        if facts["version"] == _LIMITS["version"]:
            limits = _LIMITS
            if _digest(facts) != _PERMIT or raw != _LIMITS2["prior_start"]:
                return False
            remaining = [facts["intents"][i] for i in _SUFFIX]
            if _digest(dict(_LIMITS2, intents=remaining)) != _PERMIT2 or identity in remaining:
                return False
        elif facts["version"] == _LIMITS2["version"] and _digest(facts) == _PERMIT2:
            limits = _LIMITS2
        else:
            return False
        start = datetime.fromisoformat(raw)
        claim = datetime.fromisoformat(record["intent_at"])
        end = start + timedelta(minutes=15)
        return (start.tzinfo == timezone.utc and raw == start.isoformat()
                and datetime.fromisoformat(limits["earliest"]) <= start
                and end <= datetime.fromisoformat(limits["latest"])
                and start + timedelta(minutes=2) <= claim < end
                and claim <= paper_morning.utcnow() + _SKEW)
    except (KeyError, TypeError, ValueError, OverflowError, IndexError):
        return False


def valid_sequence(proposal, sequence, receipts):
    """Two ordinary receipts, ten first-window buys and eight second-window buys."""
    marked = {name for name, row in receipts.items() if "max_completion" in row}
    if not marked:
        return True
    if (proposal.get("aegis_paper") != "formation/1" or not proposal.get("aegis_series")
            or len(sequence) != 20 or set(sequence[:len(receipts)]) != receipts.keys()
            or marked != set(sequence[2:len(receipts)])):
        return False
    prefix = sequence[:len(receipts)]
    for names, limits in ((prefix[2:12], _LIMITS), (prefix[12:], _LIMITS2)):
        if not names:
            continue
        first = receipts[names[0]]["max_completion"]
        for name in names:
            row = receipts[name]
            if (not valid_intent(row) or row["max_completion"] != first
                    or row["max_completion"]["version"] != limits["version"]):
                return False
    return True


def unique_ack(db, pending, broker_id):
    """The PAPER account lock spans this read, reconciliation and the next claim."""
    rows = db.execute(f"""
        SELECT result->>'broker_order_id' FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND client_order_id<>%s AND result ? 'broker_order_id'
    """, (pending["plan_request_id"], pending["client_order_id"])).fetchall()
    return all(UUID(value) != broker_id for value, in rows)


def intent_time():
    return paper_morning.utcnow().isoformat()


def times(session, completed, trades=None, *, intent, wire=None, record=None):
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
        if record is not None and "max_completion" in record:
            if record.get("intent_at") != intent or record.get("target_session") != session or not valid_intent(record):
                return False
        elif not opening + timedelta(minutes=2) <= claim < opening + timedelta(minutes=15) or claim > latest:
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
