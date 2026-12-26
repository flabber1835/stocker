"""Synthetic Testudo stops, without an account or market connection."""

from datetime import date
from dataclasses import replace
from decimal import Decimal as D
from math import sqrt

import numpy as np
import pytest
from pydantic import ValidationError

from stocker_batch import testudo_stops as stops
from stocker_batch.ranking import RankedSecurity
from stocker_batch.wealth_v3 import Book, Day, Holding, Market


def history(mark):
    return tuple(float(mark) * (1.01 if i % 2 == 0 else 1.) for i in range(64))


def close(names="ABC", *, prices=None, shares=None, queued="", cash=0):
    today = date(2016, 7, 5)
    lots, rows, marks = [], {}, {}
    for slot, sid in enumerate(names):
        shares_held = shares[slot] if shares else 10
        lots.append(Holding(slot=slot, security_id=sid, issuer_id=sid, shares=shares_held,
                            entry_signal=100, exit_reason="review" if sid in queued else None))
        rows[sid] = RankedSecurity(ticker="T" + sid, issuer_id=sid, raw_close=10)
        marks[sid] = D(str((prices or {}).get(sid, 100)))
    book = Book(session=today, cash=cash, initialized=True, formation_started=True, holdings=tuple(lots))
    day = Day(book, D(cash) + sum(h.shares * 10 for h in lots), (), (), ())
    return day, Market(session=today, securities=rows, signals=marks), {s: history(m) for s, m in marks.items()}


def prior():
    return stops.Group(members=("A", "B", "C"), floor=.80, values=(300., 100., 100.), prices=(100.,) * 3)


def test_stops_use_previous_raw_weights_and_current_signal_returns_even_after_regrouping():
    # A's signal drops by 1/3, for a 20% loss at old weights. Raw prices are unchanged.
    day, market, _ = close(prices={"A": D(200) / 3}, shares=(1, 50, 50))
    groups, hits = stops.update((prior(),), day, market, {})
    assert not groups and hits == {"A", "B", "C"}
    assert all(h.exit_reason is None for h in day.book.holdings)


@pytest.mark.parametrize("price,breach", [(80., True), (80.000000000004, True), (80.00000000002, False)])
def test_floor_comparison_tolerance_and_two_survivors(price, breach):
    # The old C leg and its prior value are both gone. No previous history can be retained.
    args = close("AB", prices={"A": price, "B": price})
    assert stops.update((prior(),), *args) == ((), frozenset("AB" if breach else ""))
    assert stops.update((prior(),), *close("A", prices={"A": 30})) == ((), frozenset())


def test_queued_exit_still_belongs_to_old_basket_but_never_a_new_group():
    day, market, histories = close("ABCD", prices={"A": 60}, queued="A")
    groups, hits = stops.update((prior(),), day, market, histories)
    assert not groups and hits == {"A", "B", "C"}
    assert day.book.holdings[0].exit_reason == "review"
    (fresh,), hits = stops.update((), day, market, histories)
    assert fresh.members == ("B", "C", "D") and not hits


def test_group_arms_with_three_concentrated_legs_and_preserves_state_on_restart():
    # Duplicated B lots are one exposure. Cash contributes to NAV.
    args = close("CBBA", shares=(10, 4, 6, 10), cash=700)
    (group,), hits = stops.update((), *args)
    assert not hits and group.members == ("A", "B", "C")
    assert group.values == (100., 100., 100.) and group.prices == (100.,) * 3
    assert group.floor == pytest.approx(1 - .30 * sqrt(.05 / .30))
    saved = stops.Group.model_validate_json(group.model_dump_json())
    assert saved == group and stops.update((saved,), *args) == ((group,), frozenset())
    with pytest.raises(ValidationError):
        saved.floor = .91


def test_unarmed_unchanged_group_retains_relative_floor_but_new_members_reset_it():
    # Variance of a single dominant weight no longer clears the arming threshold.
    args = close(shares=(98, 1, 1), prices=dict.fromkeys("ABC", 90))
    assert stops.update((), *args) == ((), frozenset())
    (group,), hits = stops.update((prior(),), *args)
    assert not hits and group.floor == pytest.approx(.8 / .9)
    assert group.values == (980., 10., 10.) and group.prices == (90.,) * 3
    assert stops.update((group,), *close("ABD", shares=(98, 1, 1))) == ((), frozenset())


def test_ratcheting_takes_tighter_of_new_width_and_adjusted_previous_floor():
    (fresh,), _ = stops.update((), *close())
    (tightened,), _ = stops.update((prior(),), *close())
    assert tightened == fresh
    (retained,), _ = stops.update((fresh,), *close(prices=dict.fromkeys("ABC", 98)))
    assert retained.floor == pytest.approx(fresh.floor / .98)


def test_complete_linkage_requires_the_weakest_pair_and_breaks_equal_scores_by_id():
    # A-B and B-C score exactly .50. A-C score zero. Input order favors neither.
    rows = {"C": np.array([-1., 1., 1., 1.]), "B": np.ones(4), "A": np.array([1., -1., 1., 1.])}
    assert stops._clusters(rows) == [("A", "B"), ("C",)]
    rows["A"][1] -= .001
    assert stops._clusters(rows) == [("A",), ("B", "C")]
    # B-C are now the strongest pair and A-C still fall below .50.
    rows["A"][1] = -1.
    rows["C"][0] = -.9
    assert stops._clusters(rows) == [("A",), ("B", "C")]


def test_two_legs_and_missing_or_flat_histories_cannot_create_a_group_stop():
    assert stops.update((), *close("AB")) == ((), frozenset())
    day, market, histories = close()
    full = histories["C"]
    for partial in (full[1:], (100.,) * 64, (*full[:10], None, *full[11:])):
        assert stops.update((), day, market, histories | {"C": partial}) == ((), frozenset())
    for invalid in ((*full, 100.), (*full[:-1], 99.), (0., *full[1:]), (float("nan"), *full[1:])):
        with pytest.raises(ValueError):
            stops.update((), day, market, histories | {"C": invalid})


def test_covariance_uses_63_simple_returns_and_within_group_weights():
    a = [100., 110., 99.] + [99.] * 61
    b = [100., 105., 99.75] + [99.75] * 61
    rows = {"A": stops._returns(a, 99.), "B": stops._returns(b, 99.75)}
    weight, sigma, armed = stops._risk(("A", "B"), rows, {"A": 30., "B": 10.}, 200.)
    assert weight == .2 and not armed
    assert sigma == pytest.approx(.0875 * sqrt(2 / 62))


def test_portfolio_variance_must_clear_twice_the_diagonal_including_tolerance():
    # Identical returns and 4:1:1 weights give exactly 36 = 2 * (16 + 1 + 1).
    rows = {sid: stops._returns(history(100.), 100.) for sid in "ABC"}
    for largest, expected in ((4., False), (4. - 5e-12, False), (4. - 2e-11, True)):
        values = {"A": largest, "B": 1., "C": 1.}
        _, _, armed = stops._risk(tuple(rows), rows, values, 10.)
        assert bool(armed) is expected


def test_width_cap_preserves_budget_including_a_high_volatility_singleton():
    weights = np.array([.60, .30, .10])
    sigma = np.array([.01, .02, .50])
    widths = stops._widths(weights, sigma)
    assert widths[2] == .30 and widths[1] / widths[0] == pytest.approx(2 * sqrt(2))
    assert sum((weights * widths) ** 2) == pytest.approx(.30 ** 2 * .05 * weights.sum())
    for disabled in (np.ones(3), np.array([.01, .02, 0.]), np.array([.01, .02, np.nan])):
        assert stops._widths(weights, disabled) == pytest.approx(.3 * np.sqrt(.05 / weights))
    assert tuple(stops._widths(np.array([.05, .04, .03]), sigma)) == (.30, .30, .30)


def test_a_missing_singleton_disables_redistribution_without_weakening_other_groups():
    day, market, histories = close("ABCD")
    histories["D"] = (None,) * 63 + (100.,)
    (group,), _ = stops.update((), day, market, histories)
    assert group.members == ("A", "B", "C")
    assert group.floor == pytest.approx(1 - .30 * sqrt(.05 / .75))
    histories["D"] = tuple(90. if i % 2 == 0 else 100. for i in range(64))
    (reweighted,), _ = stops.update((), day, market, histories)
    assert reweighted.members == group.members and reweighted.floor > group.floor


def test_corrupt_or_conflicting_group_records_are_rejected():
    group = prior()
    for change in (dict(members=("C", "B", "A")), dict(members=("A", "A", "C")),
                   dict(values=(100.,)), dict(prices=(0., 100., 100.)), dict(floor=1.)):
        with pytest.raises(ValidationError):
            stops.Group(**(group.model_dump() | change))
    with pytest.raises(ValueError, match="two group stops"):
        stops.update((group, group), *close())


def test_wrong_issuer_or_understated_nav_cannot_arm_stops():
    day, market, tracks = close()
    with pytest.raises(ValueError, match="NAV"):
        stops.update((), replace(day, nav=day.nav - 1), market, tracks)
    market.securities["A"] = RankedSecurity(ticker="TA", issuer_id="wrong", raw_close=10)
    with pytest.raises(ValueError, match="prices"):
        stops.update((), day, market, tracks)
