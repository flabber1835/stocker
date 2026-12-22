"""Dated formation marks kept separate from the ranking population."""

from . import rc1_history
from .figi import Decision, Identity
from .planning import Contract, PlanningRefused
from .ranking_window import Observation
from .rc1_universe import Series
from .v3_allocation import BILL


class ExitMark(Contract):
    asset: Identity
    decision: Decision
    bar: Observation


def screened(asset, decision, days, bars, boundaries):
    """Use the last adjacent pair to check the closing price basis, never to establish history."""
    if asset.ticker == BILL or decision.status != "eligible" or not bars[-1]:
        return None
    pair = Series(asset, days[-2], days[-1], bars[-2:])
    try:
        last = rc1_history.screen(pair, boundaries, days[-1]).bars[-1]
    except PlanningRefused as error:
        # An unprovable exit must not change the independent formation.
        if error.reason != "RC1_HISTORY_UNRESOLVED":
            raise
        return None
    if last and last.session == days[-1] and last.volume:
        return ExitMark(asset=asset, decision=decision, bar=last)
    return None


def validate(marks, series, day):
    keys = {row.permanent_id or key for key, row in series.items()} | series.keys()
    names = {row.asset.ticker for row in series.values()} | {BILL}
    for key, mark in marks.items():
        if (not key.int or mark.asset.asset_id != key or key in keys or mark.asset.ticker in names
                or mark.decision.status != "eligible" or mark.bar.session != day
                or not mark.bar.volume or not mark.bar.signal_close):
            raise ValueError("invalid formation exit mark")
        names.add(mark.asset.ticker)
