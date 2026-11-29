from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from sentinel.automation.model import AutomationConfig
from sentinel.automation.schedule import (
    for_clock,
    for_decision_session,
    next_wake,
)


UTC = timezone.utc


def config(**changes) -> AutomationConfig:
    return AutomationConfig(
        publication_delay_seconds=changes.pop("publication_delay_seconds", 0),
        execution_delay_seconds=changes.pop("execution_delay_seconds", 0),
        **changes,
    )


def test_dst_is_derived_from_each_actual_session() -> None:
    schedule = for_decision_session("2026-03-06", config())

    assert schedule.decision_close_at == datetime(
        2026, 3, 6, 21, 0, tzinfo=UTC)
    assert schedule.effective_session == date(2026, 3, 9)
    # The weekend crosses into US daylight time. A fixed -05 offset fails here.
    assert schedule.execution_open_at == datetime(
        2026, 3, 9, 13, 30, tzinfo=UTC)
    assert schedule.execution_close_at == datetime(
        2026, 3, 9, 20, 0, tzinfo=UTC)


def test_holiday_is_not_weekday_arithmetic() -> None:
    schedule = for_decision_session("2026-09-04", config())

    assert schedule.effective_session == date(2026, 9, 8)
    assert schedule.execution_open_at == datetime(
        2026, 9, 8, 13, 30, tzinfo=UTC)


@pytest.mark.parametrize("instant,decision,effective", [
    ("2026-12-06T21:00:00-05:00", date(2026, 12, 4), date(2026, 12, 7)),
    ("2026-12-06T23:59:59-05:00", date(2026, 12, 4), date(2026, 12, 7)),
    ("2026-12-07T00:00:00-05:00", date(2026, 12, 4), date(2026, 12, 7)),
    ("2026-12-07T04:00:00-05:00", date(2026, 12, 4), date(2026, 12, 7)),
    ("2026-12-07T09:29:59-05:00", date(2026, 12, 4), date(2026, 12, 7)),
    ("2026-12-07T16:00:00-05:00", date(2026, 12, 7), date(2026, 12, 8)),
])
def test_night_exchange_activity_does_not_create_a_second_daily_decision(
        instant, decision, effective) -> None:
    from sentinel.feed.operational_snapshot import source_final_session

    now = datetime.fromisoformat(instant)
    schedule = for_clock(now, config())
    assert source_final_session(now) == decision.isoformat()
    assert schedule.decision_session == decision
    assert schedule.effective_session == effective
    assert schedule.execution_open_at == datetime.combine(
        effective, datetime.min.time(), tzinfo=UTC).replace(
            hour=14, minute=30)


def test_early_close_is_the_final_execution_boundary() -> None:
    # Thanksgiving Thursday is skipped and the next session is the 13:00 ET
    # Friday half-day.
    schedule = for_decision_session("2026-11-25", config())

    assert schedule.effective_session == date(2026, 11, 27)
    assert schedule.execution_close_at == datetime(
        2026, 11, 27, 18, 0, tzinfo=UTC)


def test_clock_resolution_and_wake_are_restart_deterministic() -> None:
    cfg = config(publication_delay_seconds=600, execution_delay_seconds=90)
    now = datetime(2026, 8, 13, 20, 5, tzinfo=UTC)

    first = for_clock(now, cfg)
    restarted = for_clock(now, cfg)
    assert first == restarted
    assert first.decision_session == date(2026, 8, 13)
    assert next_wake(now=now, schedule=first) == now

    after_due = first.prepare_at.replace(microsecond=0)
    assert next_wake(now=after_due, schedule=first) == after_due


def test_schedule_rejects_an_execution_delay_past_the_close() -> None:
    cfg = config(execution_delay_seconds=7 * 60 * 60)

    try:
        for_decision_session("2026-11-25", cfg)
    except ValueError as exc:
        assert "inside the execution session" in str(exc)
    else:                                                        # pragma: no cover
        raise AssertionError("an after-close execution wake was accepted")


def debug_window():
    from sentinel.automation.model import PaperDebugWindow
    return PaperDebugWindow.model_validate(dict(schema="PAPER_DEBUG_WINDOW_V1",
        effective_session="2026-10-21", not_before="2026-10-21T16:00:00Z",
        not_after="2026-10-21T16:30:00Z"))


def test_debug_window_default_fingerprint_and_full_config_roundtrip():
    import hashlib, json
    from sentinel.automation_runtime import config_from_env
    normal = AutomationConfig()
    previous = normal.model_dump(
        mode="json", exclude={"paper_debug_window", "market_buy_policy_sha256"})
    assert normal.fingerprint == hashlib.sha256(json.dumps(previous,
        sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()
    assert AutomationConfig.model_validate(previous).fingerprint == normal.fingerprint
    selected = AutomationConfig(paper_debug_window=debug_window())
    assert selected.fingerprint != normal.fingerprint
    assert AutomationConfig.model_validate(selected.model_dump(mode="json")) == selected
    assert AutomationConfig.model_validate_json(selected.model_dump_json()).fingerprint == selected.fingerprint
    env = dict(SENTINEL_PAPER_BUY_POLICY="PROTECTED_LIMIT_DAY_V1",
        SENTINEL_PAPER_BUY_CAP_BPS="100",
        SENTINEL_PAPER_DEBUG_WINDOW=json.dumps(debug_window().model_dump(mode="json", by_alias=True)))
    assert config_from_env(env).fingerprint == selected.fingerprint


def test_debug_window_changes_execute_at_and_keeps_actual_exchange_open():
    selected = AutomationConfig(paper_debug_window=debug_window())
    slot = for_decision_session("2026-10-20", selected)
    assert slot.execution_open_at == datetime(2026, 10, 21, 13, 30, tzinfo=UTC)
    assert slot.execute_at == debug_window().not_before
    assert slot.execution_close_at == datetime(2026, 10, 21, 20, 0, tzinfo=UTC)
    assert for_decision_session("2026-10-19", selected).execute_at.hour == 13
    from types import SimpleNamespace
    cycle = SimpleNamespace(**slot.model_dump(), config_sha256=selected.fingerprint)
    assert selected.debug_window_for(cycle) == debug_window()
    cycle.config_sha256 = "f"*64
    assert selected.debug_window_for(cycle) is None


def test_debug_window_rejects_closed_halfday_and_overlong_policy():
    import pytest
    from sentinel.automation.model import PaperDebugWindow
    for changes in (dict(not_after="2026-10-21T16:30:01Z"),
            dict(not_after="2026-10-21T16:00:00Z"),
            dict(not_before="2026-10-21T13:00:00Z", not_after="2026-10-21T13:30:00Z"),
            dict(effective_session="2026-11-27", not_before="2026-11-27T17:45:00Z", not_after="2026-11-27T18:15:00Z"),
            dict(not_before="2026-10-21T16:00:00.001Z")):
        value = debug_window().model_dump(mode="json", by_alias=True)
        value.update(changes)
        with pytest.raises(ValueError):
            PaperDebugWindow.model_validate(value)
