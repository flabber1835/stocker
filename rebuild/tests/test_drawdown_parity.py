"""Synthetic price and study inputs compared with frozen reference 769230484."""

from datetime import date
from decimal import Decimal
from math import inf, nextafter
from types import SimpleNamespace

import pytest

from sentinel_cases import reading
from stocker_batch import rc1_breadth as breadth, rc1_handover, sentinel_checkpoints as journal
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.sentinel_planning import DatedSignals
from stocker_batch.sentinel_replay import Observation, advance

DAY, NEXT = date(2008, 1, 2), date(2008, 1, 3)


def supplied(drawdown):
    return reading(DAY, shadow_nav=90., shadow_drawdown=drawdown, recent_r20=-.085, spy_r20=0.)


def test_restart_refuses_a_different_decision_within_the_old_tolerance():
    saved = SimpleNamespace(observation=supplied(-.10), decision=SimpleNamespace(next_open=NEXT))
    context = journal.ShadowContext(DAY, NEXT, 100.)
    with pytest.raises(PlanningRefused) as exc:
        journal._check_prior(saved, context, NEXT)
    assert exc.value.reason == "SENTINEL_PEAK_MISMATCH"
    saved.observation = supplied(90. / 100. - 1.)
    journal._check_prior(saved, context, NEXT)


@pytest.mark.parametrize("nav,limit", [(84.5, -.155), (94., -.06)])
def test_restart_checks_other_thresholds(nav, limit):
    observation = supplied(nextafter(limit, inf)).model_copy(update={"shadow_nav": nav})
    saved = SimpleNamespace(observation=observation, decision=SimpleNamespace(next_open=NEXT))
    with pytest.raises(PlanningRefused) as exc:
        journal._check_prior(saved, journal.ShadowContext(DAY, NEXT, 100.), NEXT)
    assert exc.value.reason == "SENTINEL_PEAK_MISMATCH"


@pytest.mark.parametrize("nav,peak,dd", [
    ("90", "100", -.10), ("91", "100", 90. / 100. - 1.), ("90", "101", 90. / 101. - 1.),
])
def test_handover_rejects_inconsistent_marks_before_recording(monkeypatch, nav, peak, dd):
    def unexpected(*args, **kwargs):
        pytest.fail("Recorded an inconsistent drawdown")

    monkeypatch.setattr(journal, "replay_locked", unexpected)
    item = dict(nav=nav, peak=peak, observation=supplied(dd).model_dump(mode="json"))
    with pytest.raises(PlanningRefused) as exc:
        rc1_handover._replay(None, dict(capital="100", trail=[item]))
    assert exc.value.reason == "RC1_HANDOVER_CONFLICT"


@pytest.mark.parametrize("mark,target,damaged,green", [
    (nextafter(90., -inf), "0.55", 1, 0), (90., "1", 0, 0), (nextafter(90., inf), "1", 0, 0),
    (nextafter(92.5, -inf), "1", 0, 0), (92.5, "1", 0, 1), (nextafter(92.5, inf), "1", 0, 1),
])
def test_reference_price_boundaries(mark, target, damaged, green):
    signals = DatedSignals(**supplied(-.10).model_dump(mode="json", exclude={"shadow_nav", "shadow_drawdown"}))
    observation = Observation.from_marks(signals, mark, 100.)
    assert observation.shadow_drawdown == mark / 100. - 1.
    calendar = closing_calendar(DAY)
    assert advance(calendar, None, observation).target == Decimal(target)
    assert advance(calendar, None, supplied(-.10)).target == Decimal("0.55")
    holding = breadth.Member(0, ("A", "", "A"), 100., 12, (89.,) * 253 + (mark,))
    assert breadth.measure((holding,), (0.,) * 252) == breadth.Breadth(damaged, green)
