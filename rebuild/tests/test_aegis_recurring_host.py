"""Recurring sessions, revocation, skipped holidays and the immutable one-shot mandate."""

from dataclasses import replace
from datetime import date, datetime, timezone
from hashlib import sha256
import json

import pytest

from deploy import aegis_paper_timer as timer, aegis_paper_host as host
from test_aegis_paper_host import MANDATE, REV, install, write


def policy(fixture, **changes):
    daily = dict(fixture.data, mode=host.RECURRING, last=None)
    write(fixture.policy, json.dumps(daily | changes))
    return sha256(fixture.policy.read_bytes()).hexdigest()


def test_recurring_authority_requires_new_pin_and_exact_new_scope(install):
    pin = policy(install)
    with pytest.raises(ValueError):
        host._mandate(REV, install.pin)
    mandate, _ = host._mandate(REV, pin)
    assert mandate.recurring and mandate.first == MANDATE.first and mandate.last > MANDATE.last
    assert mandate.paper == MANDATE.paper and mandate.cash == MANDATE.cash
    for change in [dict(last="2026-12-29"), dict(mode="LIVE"), dict(first="2026-12-30"), dict(cash="125000.00")]:
        with pytest.raises(ValueError):
            host._mandate(REV, policy(install, **change))
    pin = policy(install)
    (timer.WORK / "HOLD").touch()
    with pytest.raises(ValueError):
        host._mandate(REV, pin)


def test_no_weekend_replay_or_late_catchup(install, monkeypatch):
    pin = policy(install)
    monkeypatch.setattr(host.paper_morning, "utcnow", lambda: datetime(2027, 1, 1, 14, 32, tzinfo=timezone.utc))
    assert host.run("open", REV, pin) == {"status": "holiday"}
    assert not install.observed
    weekly = timer.units(REV, pin, recurring=True)
    unit = weekly["aegis-max-paper-open.timer"].decode()
    assert "Persistent=false" in unit and unit.count("OnCalendar") == 1
    assert "Mon..Fri *-*-* 09:32:00 America/New_York" in unit
    assert "Restart=no" in weekly["aegis-max-paper-open.service"].decode()
    with pytest.raises(ValueError):
        timer.units(REV, pin, recurring=1)


@pytest.mark.parametrize("when,action,expected", [
    ("2026-12-28T22:45", "preflight", "2026-12-29"),
    ("2026-12-29T14:32", "open", "2026-12-29"),
    ("2026-12-31T23:45", "preflight", "2027-01-04"),
    ("2027-01-01T14:32", "open", None),
    ("2027-01-02T14:32", "open", None),
    ("2027-03-15T13:32", "open", "2027-03-15"),
    ("2027-03-15T14:32", "open", "closed"),
    ("2027-03-15T13:31", "open", "closed"),
    ("2027-03-15T13:32", "recover", "closed"),
    ("2027-03-15T13:47", "recover", "2027-03-15"),
    ("2027-11-26T18:01", "recover", "closed"),
    ("2027-11-26T18:01", "preflight", "2027-11-29"),
])
def test_session_calendar(when, action, expected, monkeypatch):
    mandate = replace(MANDATE, last=date(2028, 1, 3), recurring=True)
    monkeypatch.setattr(host.paper_morning, "utcnow", lambda: datetime.fromisoformat(when).replace(tzinfo=timezone.utc))
    day = host._opening(action, mandate)
    if expected == "closed":
        with pytest.raises(host.PaperReadBlocked):
            host._window(action, day)
    elif expected:
        assert str(day) == expected and host._window(action, day) is None
        assert host._report(action, dict(status=host.SUCCESS[action]), day)["opening"] == expected
    else:
        assert day is None
    assert host._opening(action, MANDATE) == MANDATE.first
