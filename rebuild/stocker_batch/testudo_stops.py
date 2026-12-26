"""Shared trailing stops on Testudo shadow holdings, evaluated once per close."""

from itertools import combinations
from math import isfinite, sqrt
from typing import Annotated

import numpy as np
from pydantic import Field, model_validator

from .planning import Contract, V5_SLOTS
from .ranking import Finite, Name
from .wealth_v3 import Day, Market

Positive = Annotated[Finite, Field(gt=0)]
Members = tuple[Name, ...]


class Group(Contract):
    """The floor as a fraction of last close's value, in permanent ID order."""

    members: Annotated[Members, Field(min_length=2, max_length=V5_SLOTS)]
    floor: Annotated[Positive, Field(lt=1)]
    values: tuple[Positive, ...]
    prices: tuple[Positive, ...]

    @model_validator(mode="after")
    def check_legs(self):
        if (tuple(sorted(set(self.members))) != self.members
                or len(self.members) != len(self.values) or len(self.members) != len(self.prices)):
            raise ValueError("require distinct ordered group members and matching values and prices")
        return self


def _prior_floors(previous, prices):
    """Test the old baskets before excluding queued exits or regrouping."""
    seen, hits, retained = set(), set(), {}
    for group in previous:
        if seen.intersection(group.members):
            raise ValueError("a security cannot have two group stops")
        seen.update(group.members)
        live = [(sid, value, price) for sid, value, price in zip(
            group.members, group.values, group.prices, strict=True) if sid in prices]
        if len(live) < 2:
            continue
        old = sum(value for _, value, _ in live)
        current = sum(value * prices[sid] / price for sid, value, price in live)
        ratio = group.floor * old / current
        if ratio >= 1 - 1e-13:
            hits.update(sid for sid, _, _ in live)
        elif len(live) == len(group.members):
            retained[group.members] = ratio
    return retained, frozenset(hits)


def _returns(history, price):
    if not history:
        return None
    if len(history) > 64 or history[-1] != price:
        raise ValueError("require a signal history ending at the current close")
    if any(p is not None and (not isfinite(p) or p <= 0) for p in history):
        raise ValueError("invalid signal history")
    if len(history) < 64 or None in history:
        return None
    closes = np.asarray(history, dtype=float)
    changes = closes[1:] / closes[:-1] - 1.
    return changes - changes.mean()


def _clusters(returns):
    """Complete linkage. Both merge ties and final ordering follow security IDs."""
    groups = [(sid,) for sid in sorted(returns)]
    unit = {}
    for sid, row in returns.items():
        if row is not None and (norm := np.linalg.norm(row)) >= 1e-12:
            unit[sid] = row / norm
    scores = {(i, j): float(unit[i] @ unit[j]) for i in unit for j in unit if i != j}
    while len(groups) > 1:
        candidates = ((-min(scores.get((i, j), -1.) for i in a for j in b), a, b)
                      for a, b in combinations(groups, 2))
        negative, left, right = min(candidates)
        if negative > -.50:
            break
        groups.remove(left)
        groups.remove(right)
        groups.append(tuple(sorted(left + right)))
        groups.sort()
    return groups


def _risk(members, returns, values, nav):
    raw = np.asarray([values[s] for s in members])
    total = raw.sum()
    if returns[members[0]] is None:  # An incomplete history is always a singleton.
        return total / nav, 0., False
    rows = np.asarray([returns[s] for s in members])
    cov = rows @ rows.T / 62
    u = raw / total
    sigma = sqrt(u @ cov @ u)
    w = raw / nav
    diagonal = (w * w) @ np.diag(cov)
    armed = w @ cov @ w > 2 * diagonal * (1 + 1e-12)
    return total / nav, sigma, armed


def _widths(weights, sigma):
    """Redistribute the squared risk budget. Singletons consume budget too."""
    base = .30 * np.minimum(1., np.sqrt(.05 / weights))
    if (not np.all(np.isfinite(sigma) & (sigma > 1e-12))
            or np.ptp(sigma) == 0 or weights.max() <= .05):
        return base
    remaining = np.sum((weights * base) ** 2)
    scale = sigma * np.sqrt(.05 / weights)
    widths = np.full_like(base, .30)
    free = np.ones(len(weights), dtype=bool)
    while free.any():
        factor = sqrt(remaining / np.sum((weights[free] * scale[free]) ** 2))
        capped = free & (factor * scale >= .30)
        if not capped.any():
            widths[free] = factor * scale[free]
            break
        remaining -= np.sum((weights[capped] * .30) ** 2)
        free[capped] = False
    return widths


def update(previous: tuple[Group, ...], day: Day, market: Market,
           histories: dict[str, tuple[float | None, ...]], *,
           changed: tuple[Group, ...] = ()) -> tuple[tuple[Group, ...], frozenset[str]]:
    """Return the next stop state and IDs to flag for ordinary next-opening exits."""
    nav = float(day.nav)
    if day.book.session != market.session or not isfinite(nav) or nav <= 0:
        raise ValueError("require matching Testudo close and positive NAV")
    values, prices, queued = {}, {}, set()
    for lot in day.book.holdings:
        sid = lot.security_id
        row, signal = market.securities.get(sid), market.signals.get(sid)
        if (not row or row.issuer_id != lot.issuer_id or not row.raw_close
                or not signal or not isfinite(float(signal))):
            raise ValueError("require current raw and signal prices for every held security")
        values[sid] = values.get(sid, 0.) + float(lot.shares * row.raw_close)
        prices[sid] = float(signal)
        if lot.exit_reason:
            queued.add(sid)

    if any(v <= 0 or not isfinite(v) for v in values.values()) or sum(values.values()) / nav > 1 + 1e-12:
        raise ValueError("invalid held values for Testudo NAV")
    retained, hits = _prior_floors(previous, prices)
    # Two distinct prior groups may both deliver the same security. Test
    # their floors independently, without granting either a new identity.
    for basket in changed:
        _, converted_hits = _prior_floors((basket,), prices)
        hits |= converted_hits
    eligible = sorted(prices.keys() - queued - hits)
    if len(eligible) < 2:
        return (), hits
    returns = {sid: _returns(histories.get(sid), prices[sid]) for sid in eligible}
    groups = _clusters(returns)
    risks = [_risk(group, returns, values, nav) for group in groups]
    weights, sigma, armed = zip(*risks, strict=True)
    widths = _widths(np.asarray(weights), np.asarray(sigma))
    result = []
    for members, width, arm in zip(groups, widths, armed, strict=True):
        floor = max(retained.get(members, 0.), 1. - width if arm else 0.)
        if floor > 0:
            result.append(Group(members=members, floor=floor, values=tuple(values[s] for s in members),
                                prices=tuple(prices[s] for s in members)))
    return tuple(result), hits
