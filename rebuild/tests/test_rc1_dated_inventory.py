"""Listing availability must survive expiry of the review window."""

from datetime import timedelta
from unittest.mock import Mock

import pytest

from stocker_batch import figi, figi_cache, rc1_schedule as job, rc1_universe
from test_figi import asset
from test_figi_cache import journal, YES
from test_rc1_schedule import START, ENV, DONE, blocked


def test_missing_review_does_not_lose_observation(journal, monkeypatch, capsys):
    day = START.date()
    clock = START + timedelta(minutes=42)
    assets = Mock(return_value=[asset("A")])
    mapper = Mock(batch_size=1)
    mapper.lookup.return_value = [YES]

    def observe(dsn, session):
        assert dsn == ENV["STOCKER_PLANNING_DSN"] and day == session
        return figi_cache.refresh(journal, day, assets, mapper, today=lambda: clock.date())

    monkeypatch.setattr(rc1_universe, "observe", observe)
    review = Mock(return_value=blocked("RC1_DISTRIBUTION_REVIEW_REQUIRED"))
    monkeypatch.setattr(job.rc1_rehearsal, "evening", review)
    assert job.supervise(ENV, clock=lambda: clock, wait=Mock(side_effect=AssertionError)) == 1
    assert "RC1_DISTRIBUTION_REVIEW_REQUIRED" in capsys.readouterr().err
    review.assert_called_once()
    clock += timedelta(days=1)
    assets.side_effect = mapper.lookup.side_effect = AssertionError
    catalog = observe(ENV["STOCKER_PLANNING_DSN"], day)
    assert catalog.session == day and not catalog.missing and catalog.entries
    assets.assert_called_once()
    mapper.lookup.assert_called_once()


@pytest.mark.parametrize("fault", ["transient", "late", "permanent"])
def test_inventory_failure_cannot_advance_without_success(monkeypatch, capsys, fault):
    now = START
    mapper = Mock()

    def advance(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    def observe(dsn, session):
        mapper()
        if fault == "permanent":
            raise ValueError("never log")
        if fault == "late":
            advance(2700)
        if fault == "transient" and mapper.call_count == 1:
            raise figi.unavailable()
        return Mock(entries={1: Mock(decision=YES, observed=session)})

    monkeypatch.setattr(rc1_universe, "observe", observe)
    review = Mock(return_value=DONE)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", review)
    code = job.supervise(ENV, clock=lambda: now, wait=advance)
    err = capsys.readouterr().err
    if fault == "transient":
        assert code == 0 and mapper.call_count == 2 and now == START + timedelta(minutes=5)
        review.assert_called_once()
    else:
        assert code == 1 and "alert" in err and "never log" not in err
        review.assert_not_called()
