"""V3 admissions use one Median-5 ranking and at most one temporary preference."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field

from .planning import V5_SLOTS, Contract
from .ranking import COOLDOWN_SESSIONS, FrozenRanking, Name, RankDay, select_candidates
from .v3_actions import Claim
from .v3_entries import Count, Entry, Seat, Slot, target_dollars


class Cooldown(Contract):
    slot: Slot
    security_id: Name
    age: Annotated[Count, Field(lt=COOLDOWN_SESSIONS)] = 0


class Preference(Contract):
    security_id: Name
    reason: Literal["miss", "deal"]
    wait: Count  # Decision closes to skip before the single recheck.


@dataclass(frozen=True)
class Choice:
    rank: RankDay
    entries: tuple[Entry, ...]
    preference: Preference | None


def choose(frame: FrozenRanking, *, initialized: bool, cash: Decimal, nav: Decimal,
           claims: tuple[Claim, ...] = (),
           occupied: tuple[Seat, ...] = (), cooling: tuple[Cooldown, ...] = (),
           terminal: tuple[str, ...] = (), preference: Preference | None = None) -> Choice:
    if initialized and not frame.formation_started:
        raise ValueError("a previously filled book requires formation history")
    if not initialized and (preference or occupied or cooling or claims or frame.held_issuers or cash != nav):
        raise ValueError("fresh formation requires an unused cash book")
    unavailable = {item.slot for item in (*occupied, *cooling)}
    free = [slot for slot in range(V5_SLOTS) if slot not in unavailable]
    intended = target_dollars(nav, cash) if free else None
    if preference and preference.security_id in terminal:
        preference = None
    waiting = preference is not None and preference.wait > 0
    paused = waiting and preference.reason == "miss"
    credits = []
    if free and intended is None and initialized and preference is None:
        credits = [c for c in claims if c.kind == "deal"]
        if credits:
            with localcontext() as ctx:
                ctx.prec = 64
                if target_dollars(nav, cash + sum(c.amount for c in credits)) is None:
                    credits.clear()

    limit = 0
    if not paused and (intended is not None or credits):
        limit = 1 if initialized else len(free)
    selection = select_candidates(
        frame, limit=limit, cooling_ids={item.security_id for item in cooling},
        priority_id=preference.security_id if preference and not waiting else None,
        blocked_ids=set(terminal).union(item.security_id for item in occupied),
        occupied_issuers={item.issuer_id for item in occupied},
    )
    rank = RankDay(session=frame.session, order=selection.durable_order)
    if selection.selected and credits:
        return Choice(rank, (), Preference(security_id=selection.selected[0], reason="deal",
                                           wait=min(c.remaining for c in credits) - 1))
    if selection.selected:
        entries = tuple(Entry(slot=slot, security_id=sid, issuer_id=frame.securities[sid].issuer_id,
                              intended=intended) for slot, sid in zip(free, selection.selected))
        return Choice(rank, entries, None)
    later = None
    if waiting:
        later = preference.model_copy(update={"wait": preference.wait - 1})
    return Choice(rank, (), later)
