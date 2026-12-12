"""Synthetic controller observations, with milestones checked against formed study #441."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from pydantic import TypeAdapter, ValidationError
import pytest

from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.sentinel_replay import Checkpoint, Observation, advance


@pytest.fixture(scope="module")
def calendar():
    return closing_calendar(date(2008, 1, 15))


def reading(day, **changes):
    values = dict(shadow_nav=100, shadow_drawdown=0, shadow_r5=0, shadow_r10=0, shadow_r20=0,
                  shadow_r40=0, damaged_breadth=10 / 13, green_breadth=1 / 13, stops20=0,
                  spy_r20=-.02, spy_vol_ratio=.05, recent_r20=-.01, recent_r40=0)
    return Observation(session=day, **(values | changes))


def january_case(day):
    # Only the observation inputs vary. The controller owns the timing of each change.
    if day <= date(2008, 1, 15):
        return reading(day)
    if day <= date(2008, 1, 31):
        return reading(day, damaged_breadth=12 / 13 if day.day < 22 else 1, green_breadth=0,
                       shadow_nav=88, shadow_drawdown=-.12, shadow_r5=-.06)
    if day < date(2008, 2, 13):
        return reading(day, shadow_nav=91, shadow_drawdown=-.09)
    return reading(day, shadow_r20=.02, damaged_breadth=.5, green_breadth=.3,
                   recent_r20=.01 if day >= date(2008, 5, 5) else -.01)


def replay(calendar, observations, prior=None):
    result = {}
    for observation in observations:
        decision = advance(calendar, prior, observation)
        result[observation.session.isoformat()] = decision
        prior = decision.checkpoint
    return result


def restart(state):
    codec = TypeAdapter(Checkpoint)
    return codec.validate_json(codec.dump_json(state))


def test_one_bad_close_survives_restart_and_changes_78_next_open_targets(calendar):
    days = calendar.sessions_in_range("2008-01-08", "2008-05-16").date
    clean = [january_case(day) for day in days]
    expected = replay(calendar, clean)
    original = expected["2008-01-14"].checkpoint
    # The only change is one damaged holding reclassified as neutral.
    faulty = [clean[5].model_copy(update={"damaged_breadth": 9 / 13}), *clean[6:]]
    before = replay(calendar, faulty[:5], original)
    assert list(before)[-1] == "2008-01-22"
    assert all(d.target == expected[k].target == 1 for k, d in before.items())
    saved = restart(before["2008-01-22"].checkpoint)
    assert saved.damage_history[0] == 9 / 13 and saved.owned_streak == 4
    with pytest.raises(ValueError, match="Incomplete damage history"):
        replace(saved, damage_history=saved.damage_history[1:])
    changed = replay(calendar, faulty[5:], saved)
    assert changed["2008-01-23"].next_open == date(2008, 1, 24)
    assert changed["2008-01-23"].checkpoint.stress.fast is not None
    assert changed["2008-01-23"].checkpoint.owned_cap
    assert expected["2008-01-23"].checkpoint.stress.fast is None
    assert changed["2008-02-15"].checkpoint.stress.fast is None
    assert changed["2008-02-15"].checkpoint.recovering

    gap = calendar.sessions_in_range("2008-01-23", "2008-05-13").strftime("%Y-%m-%d").tolist()
    assert len(gap) == 78
    assert [k for k, d in changed.items() if d.target != expected[k].target] == gap
    for k in gap:
        assert changed[k].target == 0
        assert expected[k].target == (Decimal("0.55") if k < "2008-02-25" else 1)
    assert changed["2008-05-14"].target == 1
    assert changed["2008-05-14"].next_open == date(2008, 5, 15)
    assert all(d == expected[k] for k, d in changed.items() if k >= "2008-05-14")

    # Rebuild from before the error, including the five closes preceding its effect.
    corrected = replay(calendar, clean[5:], restart(original))
    assert corrected == {k: d for k, d in expected.items() if k >= "2008-01-15"}
    assert changed["2008-01-23"].target == 0


def test_consecutive_exchange_sessions_and_complete_observations_are_required(calendar):
    prior = advance(calendar, None, reading(date(2008, 1, 18))).checkpoint
    for day in (18, 21, 23):  # duplicate, market holiday, skipped trading day
        with pytest.raises(PlanningRefused):
            advance(calendar, prior, reading(date(2008, 1, day)))
    for extra in (dict(target=1), dict(damaged_breadth_delta5=.5), dict(green_breadth=.9),
                  dict(shadow_r10=float("nan"))):
        with pytest.raises(ValidationError):
            reading(date(2008, 1, 22), **extra)


def test_leadership_warmup_never_counts_as_recovery(calendar):
    days = calendar.sessions_in_range("2008-01-02", "2008-03-03").date
    state = None
    for i, day in enumerate(days[:40], 1):
        inputs = dict(recent_r20=None if i < 20 else .01, recent_r40=None if i < 40 else 0)
        if i in (20, 40):
            missing = inputs | {f"recent_r{i}": None}
            with pytest.raises(ValueError, match="after warmup"):
                advance(calendar, state, reading(day, **missing))
        state = advance(calendar, state, reading(day, **inputs)).checkpoint
        assert state.healthy_leadership == (1 if i == 40 else 0)


def test_slow_stress_then_alternate_recovery(calendar):
    days = calendar.sessions_in_range("2008-01-02", "2008-04-30").date
    losses = [reading(day, shadow_nav=80 if i == 0 else 77, shadow_drawdown=-.2,
                      shadow_r40=-.04) for i, day in enumerate(days[:30])]
    # Forty-session leadership remains weak. Eight positive observations can
    # release only after native risk clears and both comparisons agree.
    rebound = [reading(day, shadow_r20=.01, green_breadth=.3, damaged_breadth=.5,
                       recent_r20=.02, recent_r40=-.05, spy_r20=.01) for day in days[30:56]]
    decisions = list(replay(calendar, losses + rebound).values())
    assert [d.target for d in decisions] == [1] * 29 + [0] * 26 + [1]
    assert decisions[29].checkpoint.stress.slow is not None
    assert decisions[48].checkpoint.stress.slow is None
    assert decisions[-2].checkpoint.positive_leadership == 7
    assert decisions[-1].checkpoint.healthy_leadership == 0
    assert not decisions[-1].checkpoint.recovering


def test_divergence_cap_survives_restart_until_eight_healthy_leaders(calendar):
    days = calendar.sessions_in_range("2008-01-02", "2008-01-31").date
    trigger = reading(days[0], shadow_drawdown=-.10, recent_r20=-.085, spy_r20=0)
    entry = advance(calendar, None, trigger)
    assert entry.checkpoint.divergence and not entry.checkpoint.owned_cap
    recovery = [reading(day, recent_r20=.02) for day in days[1:9]]
    path = replay(calendar, recovery, restart(entry.checkpoint))
    assert [entry.target, *(d.target for d in path.values())] == [Decimal("0.55")] * 8 + [1]


@pytest.mark.parametrize(("before", "expected"), [(12, 0), (13, 1), (14, 1)])
def test_historical_float_boundary_is_reproduced_without_retuning(calendar, before, expected):
    days = calendar.sessions_in_range("2008-01-15", "2008-01-23").date
    history = [reading(day, damaged_breadth=before / 20) for day in days[:5]]
    signal = reading(days[5], damaged_breadth=19 / 20, green_breadth=0, shadow_drawdown=-.10, shadow_r5=-.05)
    # In the historical profile, 19/20 - 13/20 falls just below 0.30.
    assert replay(calendar, [*history, signal])["2008-01-23"].target == expected
