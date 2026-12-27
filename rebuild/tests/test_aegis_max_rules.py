"""Decision boundaries for Aegis Max and the one-extra-close recovery rule."""

from math import nextafter

import pytest

from stocker_batch import aegis_max as am


@pytest.mark.parametrize("affected, voters, expected", [
    (0, 0, False), (4, 4, False), (3, 5, False), (4, 5, True),
    (4, 6, True), (39, 59, False), (40, 59, True), (39, 60, False), (40, 60, True),
])
def test_quorum(affected, voters, expected):
    assert am.quorum(affected, voters) is expected


# Exactly representable gross factors. Sample variance is 20 / (19 * 32**2).
SWINGS = (0.96875, 1.03125) * 10


@pytest.mark.parametrize("gross", [(), SWINGS[:19], (1.0,) * 20])
def test_no_risk_estimate_follows_aurora_even_during_warning(gross):
    assert am.risk_target(1.0, 0.55, True, 0.30, gross) == 1.0


@pytest.mark.parametrize("warned, drawdown, expected", [
    (True, nextafter(0.15, 0.0), 0.55),
    (True, 0.15, 0.3441932172462656),
    (False, nextafter(0.20, 0.0), 1.0),
    (False, 0.20, 0.55),
    (True, 0.20, 0.18285264666207857),
    (False, nextafter(0.25, 0.0), 0.55),
    (False, 0.25, 0.11702569386373028),
    (True, 0.40, 0.11702569386373028),
])
def test_drawdown_thresholds_and_risk_floors(warned, drawdown, expected):
    assert am.risk_target(1.0, 1.0, warned, drawdown, SWINGS) == pytest.approx(expected, abs=1e-14)


def test_unwarned_limit_can_exceed_partial_exposure():
    quieter = (0.9921875, 1.0078125) * 10
    assert am.risk_target(1.0, 1.0, False, 0.20, quieter) == pytest.approx(0.7314105866483143)
    assert am.risk_target(0.55, 1.0, False, 0.20, quieter) == 0.55


def test_small_changes_keep_previous_target_but_respect_aurora():
    assert am.risk_target(1.0, 0.58, True, 0.10, SWINGS) == 0.58
    assert am.risk_target(0.55, 0.58, False, 0.10, SWINGS) == 0.55
    assert am.risk_target(1.0, nextafter(0.95, 1.0), False, 0.10, SWINGS) == nextafter(0.95, 1.0)
    assert am.risk_target(1.0, 0.95, False, 0.10, SWINGS) == 1.0
    assert am.risk_target(0.0, 0.03, True, 0.30, SWINGS) == 0.0


def close(state, *, target=0.0, fast=False, slow=False, core=0.02,
          damage=0.63, green=0.20, spy=0.02, leaders=0.02):
    return state.step(target, fast, slow, core, damage, green, spy, leaders)


@pytest.mark.parametrize("invalid", [{"target": 0.6}, {"target": 0.55, "fast": True}, {"target": 1.0, "slow": True}])
def test_recovery_rejects_inconsistent_sentinel_decisions(invalid):
    with pytest.raises(ValueError):
        close(am.Recovery(), **invalid)


def test_recovery_needs_eight_consecutive_positive_leader_closes_then_one_more_close():
    state = am.Recovery()
    assert [close(state) for _ in range(7)] == [0.0] * 7
    assert close(state, leaders=0.0) == 0.0
    assert [close(state) for _ in range(8)] == [0.0] * 8
    assert close(state, core=-0.01) == 0.55
    assert close(state, green=0.0) == 0.55
    assert close(state, target=1.0) == 1.0


@pytest.mark.parametrize("unhealthy", [
    {"core": None}, {"core": 0.0}, {"damage": nextafter(0.63, 1.0)}, {"green": nextafter(0.20, 0.0)},
])
def test_recovery_needs_three_consecutive_healthy_closes(unhealthy):
    state = am.Recovery()
    for _ in range(7):
        close(state)
    assert close(state, **unhealthy) == 0.0
    assert [close(state) for _ in range(4)] == [0.0, 0.0, 0.0, 0.55]


@pytest.mark.parametrize("bound", [{"spy": 0.019}, {"leaders": 0.019}])
def test_positive_core_return_must_fit_both_bounds_on_signal_close(bound):
    state = am.Recovery()
    assert [close(state, **bound) for _ in range(9)] == [0.0] * 9
    assert close(state) == 0.0
    assert close(state) == 0.55


def test_aged_slow_stress_permits_recovery_while_fast_stress_blocks_it():
    state = am.Recovery()
    assert [close(state, slow=True) for _ in range(20)] == [0.0] * 20
    assert close(state, slow=True) == 0.55
    state = am.Recovery()
    assert [close(state, fast=True, slow=True) for _ in range(22)] == [0.0] * 22
    assert close(state, slow=True) == 0.0
    assert close(state, slow=True) == 0.55


@pytest.mark.parametrize("restart", [{"fast": True}, {"slow": True}])
@pytest.mark.parametrize("active", [False, True])
def test_new_stress_cancels_pending_or_active_exception_until_incumbent_recovers(restart, active):
    state = am.Recovery()
    for _ in range(8):
        close(state)
    if active:
        assert close(state) == 0.55
    assert close(state, **restart) == 0.0
    assert [close(state) for _ in range(10)] == [0.0] * 10
    assert close(state, target=0.55) == 0.55
    assert [close(state) for _ in range(9)] == [0.0] * 8 + [0.55]
