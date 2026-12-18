"""Stage transitions with the real simulator journal and synthetic observations."""

from unittest.mock import Mock

import pytest

from stocker_batch import rc1_rehearsal as daily
from test_rc1_rehearsal_actions import rehearsal


def test_retry_uses_committed_preparation_then_skips_completed_opening(rehearsal, monkeypatch):
    r = rehearsal
    r.next()
    r.observe.reset_mock()
    simulate = daily.execution.run_simulated_open
    collect = Mock(wraps=daily.rc1_collect.collect)
    monkeypatch.setattr(daily.rc1_collect, "collect", collect)
    digests = []

    def opening(dsn, day, *, v3_digest):
        # The fixture connection can see this only after preparation commits.
        row = r.db.execute("SELECT plan_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                           (day,)).fetchone()
        assert row == (v3_digest,)
        digests.append(v3_digest)
        if len(digests) == 1:
            return dict(status="unknown")
        return simulate(dsn, day, v3_digest=v3_digest)

    monkeypatch.setattr(daily.execution, "run_simulated_open", opening)
    assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
    assert r.db.execute("SELECT evidence ? 'terminal_pin' FROM stocker_sim.opening_actions WHERE session=%s",
                        (r.day,)).fetchone() == (False,)
    r.observe.assert_called_once_with(r.dsn, r.day)
    collect.assert_not_called()
    r.observe.side_effect = AssertionError("must reuse the prepared inventory")
    assert r.run(reference="changed")["reason"] == "RC1_REHEARSAL_INVALID"
    assert len(digests) == 1
    result = r.run()
    assert result["status"] == "projected"
    assert r.run() == result
    assert len(digests) == 2 and digests[0] == digests[1]
    collect.assert_called_once()
    assert collect.call_args.kwargs["captured"][0] is r.prices


@pytest.mark.parametrize("fault", ["inventory", "ticker"])
def test_invalid_listing_stops_before_posting_or_simulation(rehearsal, monkeypatch, fault):
    r = rehearsal
    r.next()
    if fault == "inventory":
        r.observe.side_effect = lambda *args: None
    else:
        next(iter(r.directory.values()))["ticker"] = "SWAPPED"
    blocked = Mock(side_effect=AssertionError("invalid inventory cannot prepare or execute an opening"))
    monkeypatch.setattr(daily.v3_posting, "prepare", blocked)
    monkeypatch.setattr(daily.execution, "run_simulated_open", blocked)
    monkeypatch.setattr(daily.rc1_project, "project", blocked)
    assert r.run() == dict(status="blocked", reason="RC1_REHEARSAL_INVALID")
    blocked.assert_not_called()
