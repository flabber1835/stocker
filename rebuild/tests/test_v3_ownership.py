from decimal import Decimal as D

import pytest

from stocker_batch.v3_choice import Cooldown
from stocker_batch.v3_entries import Holding, Quote
from stocker_batch.v3_ownership import observe, sell, tick


def position(**changes):
    return Holding(**{"slot": 2, "security_id": "Z", "issuer_id": "IZ", "shares": "1.25",
                      "entry_signal": 90, "peak": 100, "age": 118, **changes})


def test_entry_open_and_first_owned_peak_have_different_jobs():
    first = observe(position(age=0, peak=None), D(60), qualified=False, entered=True)
    assert first.age == 0 and first.peak == 60 and first.entry_signal == 90
    assert first.exit_reason is None and not first.reviewed
    later = observe(first, D(80), qualified=False)
    assert later.age == 1 and later.peak == 80


def test_stop_is_inclusive_and_beats_review_even_for_a_leader():
    for qualified in (True, False):
        stopped = observe(position(), D(70), qualified=qualified)
        assert stopped.exit_reason == "stop" and not stopped.reviewed
        rebound = observe(stopped, D(120), qualified=True)
        assert rebound.exit_reason == "stop" and rebound.peak == 120
    assert observe(position(), D("70.000000001"), qualified=False).exit_reason == "review"


def test_review_defers_then_passes_once_or_sells_only_underwater_nonleader():
    deferred = observe(position(), None, qualified=False)
    assert deferred.age == 119 and not deferred.reviewed and not deferred.exit_reason
    failed = observe(deferred, D("89.999"), qualified=False)
    assert failed.exit_reason == "review"
    for mark, eligible in [(90, False), (89, True)]:
        passed = observe(deferred, D(mark), qualified=eligible)
        assert passed.reviewed and not passed.exit_reason
        assert observe(passed, D(80), qualified=False).exit_reason is None
        assert observe(passed, D(69), qualified=False).exit_reason == "stop"


def test_sale_drains_transformed_quantity_once_and_cools_both_keys():
    pending = position(exit_reason="stop", shares="0.000000001")
    quote = Quote(raw_open="7", signal_open="21")
    with pytest.raises(ValueError, match="opening"):
        sell((pending,), {}, ())
    assert sell((pending,), {}, ("Z",)) == ((pending,), (), D(0))
    survivors, sold, credit = sell((pending,), {"Z": quote}, ())
    assert not survivors and sold == (pending,) and credit == D("0.000000006993")
    assert sell(survivors, {"Z": quote}, ())[2] == 0
    cooling = tick((), ((2, "Z"),))
    assert cooling == (Cooldown(slot=2, security_id="Z"),)
    for age in range(1, 21):
        cooling = tick(cooling, ())
        assert cooling[0].age == age
    assert tick(cooling, ()) == ()


def test_deferred_first_signal_can_only_set_the_first_peak():
    missing = observe(position(age=0, peak=None), None, qualified=False, entered=True)
    priced = observe(missing, D(20), qualified=False)
    assert priced.age == 1 and priced.peak == 20 and not priced.exit_reason
    with pytest.raises(ValueError, match="signal"):
        observe(priced, D(0), qualified=False)


def test_sale_uses_every_held_lot_only_when_its_own_exit_is_due():
    first = position(slot=1, exit_reason="review")
    second = position(slot=2, exit_reason="stop", shares=2)
    third = position(slot=3)
    quote = Quote(raw_open="40", signal_open="120")
    kept, sold, credit = sell((first, second, third), {"Z": quote}, ())
    assert sold == (first, second) and kept == (third,)
    assert credit == D("129.87")
