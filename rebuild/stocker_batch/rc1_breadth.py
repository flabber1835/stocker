"""Sentinel breadth from the current RC1 shadow holdings and lagged market returns."""

from dataclasses import dataclass
from itertools import combinations
from math import isfinite

import numpy as np

from .sentinel_replay import research_drawdown

PEER_DAYS = 252
MIN_PAIRS = 120
PeerKey = tuple[str, str, str]


@dataclass(frozen=True)
class Member:
    slot: int
    key: PeerKey
    peak: float
    age: int
    closes: tuple[float | None, ...]  # 253 prior marks followed by today's mark


@dataclass(frozen=True)
class Breadth:
    damaged: float
    green: float


def _residuals(prices, benchmark):
    with np.errstate(invalid="ignore"):
        changes = prices[1:] / prices[:-1] - 1
    available = np.isfinite(changes)
    if available.sum() < MIN_PAIRS:
        return None
    x = benchmark[available]
    y = changes[available]
    centered = x - x.mean()
    variance = centered @ centered
    if variance <= 0:
        return None
    beta = (centered @ (y - y.mean())) / variance
    changes[available] = y - beta * x
    return changes


def _correlation(a, b):
    common = np.isfinite(a) & np.isfinite(b)
    if common.sum() < MIN_PAIRS:
        return None
    x, y = a[common], b[common]
    x -= x.mean()
    y -= y.mean()
    scale = np.sqrt((x @ x) * (y @ y))
    return float((x @ y) / scale) if scale > 0 else None


def measure(held: tuple[Member, ...], lagged_spy_returns: tuple[float, ...]) -> Breadth:
    if not held:
        return Breadth(0., 0.)
    held = tuple(sorted(held, key=lambda m: m.slot))
    benchmark = np.asarray(lagged_spy_returns, dtype=float)
    if (benchmark.shape != (PEER_DAYS,) or not np.isfinite(benchmark).all()
            or len({m.slot for m in held}) != len(held)):
        raise ValueError("require distinct slots and aligned prior SPY returns")

    green, red, impaired, residuals = [], [], [], []
    shared = {}
    for member in held:
        if len(member.closes) != PEER_DAYS + 2 or member.age < 0:
            raise ValueError("invalid holding window")
        mark = member.closes[-1]
        if not mark or not isfinite(mark) or not 0 < mark <= member.peak or not isfinite(member.peak):
            raise ValueError("require the current mark and updated peak")
        sid = member.key[2]
        if sid in shared:
            original, prior, returns = shared[sid]
            if original.key != member.key or not np.array_equal(
                    np.asarray(original.closes, float), np.asarray(member.closes, float), equal_nan=True):
                raise ValueError("conflicting price histories for one security")
        else:
            prior = np.asarray(member.closes[:-1], dtype=np.float32).astype(float)
            if np.isinf(prior).any() or (prior <= 0).any():
                raise ValueError("invalid split-adjusted history")
            returns = _residuals(prior, benchmark)
            shared[sid] = member, prior, returns
        drawdown = research_drawdown(float(mark), float(member.peak))
        r21 = mark / prior[-21] - 1
        green.append(bool(drawdown > -.075 and r21 > 0 and (member.age < 63 or mark > prior[-63])))
        red.append(bool(drawdown <= -.10 and r21 < 0))
        impaired.append(bool(drawdown <= -.10 or r21 <= -.03))
        residuals.append(returns)

    peers = [[] for _ in held]
    for i, j in combinations((k for k, values in enumerate(residuals) if values is not None), 2):
        score = _correlation(residuals[i], residuals[j])
        if score is not None and score >= .145:
            peers[i].append((-score, held[j].key, j))
            peers[j].append((-score, held[i].key, i))

    damaged = 0
    for i, candidates in enumerate(peers):
        nearest = sorted(candidates)[:3]
        stressed = int(red[i]) + sum(red[j] for _, _, j in nearest)
        if impaired[i] or (not green[i] and 2 * stressed >= 1 + len(nearest)):
            damaged += 1
    return Breadth(damaged / len(held), sum(green) / len(held))
