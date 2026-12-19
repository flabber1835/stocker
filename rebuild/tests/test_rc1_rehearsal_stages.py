"""Stage transitions with the real simulator journal and synthetic observations."""

from unittest.mock import Mock

import pytest

from stocker_batch import rc1_panel, rc1_rehearsal as daily, v3_warmup
from stocker_batch.planning import PlanningRefused
from test_rc1_rehearsal_actions import rehearsal


def test_one_ranking_per_verified_close_and_none_on_retry(rehearsal, monkeypatch):
    r = rehearsal
    r.next()
    ranking = Mock(wraps=v3_warmup.ranking)
    monkeypatch.setattr(v3_warmup, "ranking", ranking)
    r.close()
    assert ranking.call_count == 1


def test_missing_publication_rolls_back_the_new_panel(rehearsal, monkeypatch):
    r = rehearsal
    before = daily.rc1_collect.latest(r.db)
    r.next()
    result = dict(status="projected", request_id="missing", plan_digest="also missing",
                  plan=dict(target_session=str(r.day), target_core_exposure="1"))
    with monkeypatch.context() as attempt:
        attempt.setattr(daily.rc1_project, "project", Mock(return_value=result))
        assert r.run() == dict(status="blocked", reason="RC1_COLLECTION_CONFLICT")
    assert daily.rc1_collect.latest(r.db) == before
    r.close()


def test_missing_prior_leader_blocks_both_combined_and_standalone_collection(rehearsal, monkeypatch):
    r = rehearsal
    before = daily.rc1_collect.latest(r.db)
    leader = min(r.plan["measurement_state"]["prices"].keys() - r.plan["action_tickers"].keys())
    r.next()
    original = rc1_panel.Panel.closing_inputs

    def incomplete(*args, **kwargs):
        market, signals = original(*args, **kwargs)
        del signals.prices[leader]
        return market, signals

    monkeypatch.setattr(rc1_panel.Panel, "closing_inputs", incomplete)
    assert r.run() == dict(status="blocked", reason="RC1_COLLECTION_CONFLICT")
    with pytest.raises(PlanningRefused) as refused:
        daily.rc1_collect.collect(r.dsn, r.root, r.day, r.now())
    assert refused.value.reason == "RC1_COLLECTION_CONFLICT"
    assert daily.rc1_collect.latest(r.db) == before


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
