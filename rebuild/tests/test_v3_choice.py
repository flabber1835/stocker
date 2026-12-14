from decimal import Decimal as D

import pytest

from stocker_batch.ranking import FrozenRanking, RankedSecurity
from stocker_batch.v3_actions import Claim
from stocker_batch.v3_choice import Cooldown, Preference, choose
from stocker_batch.v3_entries import Entry


def frame(formed=True, count=3):
    return FrozenRanking(schema="stocker.v5-ranking/1", session="2026-11-27",
                         formation_started=formed, previous=(), held_issuers={},
                         securities={f"S{i}": RankedSecurity(ticker=f"T{i}", issuer_id=f"I{i}",
                                     raw_close=2000, signals=dict(momentum=1, recent=0,
                                     volatility=1, score=100-i)) for i in range(count)})


def decide(*, cash=20, nav=10000, ranking=None, **options):
    ranking = ranking or frame()
    return choose(ranking, initialized=ranking.formation_started, cash=D(cash), nav=D(nav), **options)


def missed(wait=0):
    return Preference(security_id="S1", reason="miss", wait=wait)


def test_retain_one_identity_after_modelled_miss_at_new_budget():
    paused = decide(preference=missed(1))
    assert paused.preference == missed() and not paused.entries
    resumed = decide(preference=paused.preference, nav=12000)
    assert resumed.entries == (Entry(slot=0, security_id="S1", issuer_id="I1", intended=600),)
    assert resumed.preference is None and resumed.rank.order == ("S0", "S1", "S2")


def test_claim_requires_funding_shortfall_and_uses_first_credit_once():
    claim = Claim(security_id="M", kind="deal", amount=15, remaining=2)
    short = decide(cash=0, claims=(claim,))
    assert short.preference == Preference(security_id="S0", reason="deal", wait=1)
    assert not short.entries
    new = frame()
    new.securities["S0"] = new.securities["S0"].model_copy(update={"signals": None})
    early = decide(ranking=new, preference=short.preference)
    assert early.entries[0].security_id == "S1" and early.preference is None
    waiting = decide(cash=0, preference=short.preference)
    assert waiting.preference.wait == 0
    assert decide(cash=0, preference=waiting.preference).preference is None
    assert decide(cash=0, claims=(claim.model_copy(update={"amount": D(10)}),)).preference is None
    dividend = Claim(security_id="M", kind="dividend", amount=50, remaining=1, source="d")
    assert decide(cash=0, claims=(dividend,)).preference is None


def test_recheck_cannot_override_identity_cooldown_or_rank():
    blocked = Cooldown(slot=0, security_id="S1", age=20)
    first = decide(preference=missed(), cooling=(blocked,))
    assert first.entries[0].slot == 1 and first.entries[0].security_id == "S0"
    reserved = Entry(slot=1, security_id="Z", issuer_id="I1", intended=100)
    for args in (dict(terminal=("S1",)), dict(occupied=(reserved,)), dict(ranking=frame(count=1))):
        other = decide(preference=missed(), **args)
        assert other.entries[0].security_id == "S0" and other.preference is None
    assert not decide(preference=missed(), cash=0).entries
    with pytest.raises(ValueError):
        decide(preference=missed(), ranking=frame(False, 25))


def test_fresh_cohort_and_formed_return_to_cash_stay_distinct():
    assert not decide(cash=10000, ranking=frame(False, 24)).entries
    assert len(decide(cash=10000, ranking=frame(False, 25)).entries) == 20
    assert len(decide(ranking=frame(True, 25)).entries) == 1
    cooling = tuple(Cooldown(slot=i, security_id=f"X{i}", age=0) for i in range(20))
    full = decide(preference=missed(), cooling=cooling)
    assert not full.entries and full.preference is None and full.rank.order


def test_first_payment_rechecks_original_at_current_rank_without_reordering_history():
    credits = (Claim(security_id="M", kind="deal", amount=30, remaining=4),
               Claim(security_id="N", kind="deal", amount=80, remaining=1))
    prior = decide(cash=0, claims=credits)
    assert prior.preference.wait == 0
    now = frame()
    row = now.securities["S0"]
    now.securities["S0"] = row.model_copy(update={"signals": row.signals.model_copy(update={"score": 0})})
    resumed = decide(cash=80, ranking=now, claims=credits[:1], preference=prior.preference)
    assert resumed.rank.order[0] == "S1" and resumed.entries[0].security_id == "S0"
    assert resumed.preference is None
    now.securities["S0"] = row.model_copy(update={"signals": row.signals.model_copy(update={"recent": -0.1})})
    assert decide(ranking=now, preference=prior.preference).entries[0].security_id == "S1"


def test_population_ready_before_first_fill_still_allows_the_initial_cohort():
    ready = frame(True, 25)
    assert len(choose(ready, initialized=False, cash=D(1000), nav=D(1000)).entries) == 20
    assert len(choose(ready, initialized=True, cash=D(1000), nav=D(1000)).entries) == 1
    with pytest.raises(ValueError):
        choose(frame(False, 25), initialized=True, cash=D(1000), nav=D(1000))


def test_terminal_during_wait_permanently_cancels_preference():
    wait = Preference(security_id="S1", reason="deal", wait=2)
    day = decide(cash=0, preference=wait, terminal=("S1",))
    assert not day.entries and day.preference is None
