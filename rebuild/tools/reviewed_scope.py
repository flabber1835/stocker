"""Check that reviewed retrospective roles preserve the original action capture."""

from dataclasses import dataclass, field, replace
from typing import Literal
from urllib.parse import urlsplit

from stocker_batch import rc1_action_index as actions
from stocker_batch.planning import PlanningRefused


@dataclass(frozen=True, slots=True, kw_only=True)
class PartyReview(actions.Participant):
    """An externally reviewed disposition with no listed security to link."""
    role: str = field(default="resolution", init=False)
    symbol: None = field(default=None, init=False)
    cusip: None = field(default=None, init=False)
    isin: None = field(default=None, init=False)
    name: str
    source: str
    disposition: Literal["redemption", "liquidation", "private-acquirer"]


def _completed(old, event):
    if (old.kind != "cash_mergers" or not old.incomplete or event.participants[:-1] != old.participants
            or replace(old, incomplete=False, participants=event.participants) != event):
        return False
    party = event.participants[-1]
    if (type(party) is not PartyReview or party.role != "resolution"
            or party.disposition not in ("redemption", "liquidation", "private-acquirer")
            or any(v is not None for v in (party.symbol, party.cusip, party.isin))
            or not isinstance(party.name, str) or not party.name.strip() or not isinstance(party.source, str)):
        return False
    url = urlsplit(party.source)
    return url.scheme == "https" and bool(url.hostname) and url.username is None


def reviewed_index(capture, index):
    """Caller verifies the reviewed sources. Rebuild all search links from the checked records."""
    try:
        original = actions.build(capture.groups)
        events = tuple(index.events)
        if all(old == event or _completed(old, event)
               for old, event in zip(original.events, events, strict=True)):
            return actions.Index(events)
    except (AttributeError, IndexError, TypeError, ValueError):
        pass
    raise PlanningRefused("RC1_REVIEWED_SCOPE_INVALID", "Verify the original actions and reviewed buyers")
