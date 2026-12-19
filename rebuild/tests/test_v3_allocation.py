from decimal import Decimal as D

import pytest

from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_allocation import transition
from stocker_batch.wealth_v3 import Book
from v3_cycle_case import CLOSE


def book(**changes):
    lot = dict(slot=0, security_id="A", issuer_id="one", shares="8", entry_signal="100")
    entry = dict(slot=1, security_id="N", issuer_id="two", intended="50")
    data = dict(session=CLOSE, cash="200", formation_started=True, initialized=True, holdings=[lot], entries=[entry])
    return Book.model_validate(data | changes)


def size(target, posted, positions, **changes):
    inputs = dict(book=book(), nav=D(1000), exposure=D(target), marks={"A": D(100)}, cash=D(posted),
                  balances={sid: D(q) for sid, q in positions.items()},
                  quotes={"A": D(100), "BIL": D(100), "N": D(80)})
    return transition(**(inputs | changes))


def test_change_uses_actual_equity_and_leaves_unallocated_core_in_cash():
    # The account is twice the size of the shadow book.
    assert size(".55", 400, {"A": 16}) == [
        dict(security_id="A", opening_price="100", shares="7.2", retain="8.8"),
        dict(security_id="N", opening_price="80", notional="55", starting_shares="0"),
        dict(security_id="BIL", opening_price="100", notional="900", starting_shares="0"),
    ]
    assert size("1", 165, {"A": "8.8", "BIL": 9}) == [
        dict(security_id="BIL", opening_price="100", shares="9", retain="0"),
        dict(security_id="A", opening_price="100", notional="676", starting_shares="8.8"),
        dict(security_id="N", opening_price="80", notional="97.25", starting_shares="0"),
    ]


def test_defense_and_reentry_do_not_lose_shadow_names():
    assert size("0", 110, {"A": "4.4", "BIL": "4.5"}, marks={}, quotes={"A": D(100), "BIL": D(100)}) == [
        dict(security_id="A", opening_price="100", shares="4.4", retain="0"),
        dict(security_id="BIL", opening_price="100", notional="550", starting_shares="4.5"),
    ]
    assert size("0", 0, {"BIL": 10}) == []
    sells, kept, new = size(".55", 0, {"BIL": 10})
    assert (sells["shares"], sells["retain"]) == ("5.5", "4.5")
    assert (kept["security_id"], kept["notional"], new["notional"]) == ("A", "440", "27.5")


def test_migration_nets_existing_entries_and_obsolete_positions_once():
    # $1,000 equity. A and N already match their $800 and $50 targets.
    quotes = {s: D(100) for s in ("A", "N", "OLD", "BIL")}
    positions = {"A": 8, "N": ".5", "OLD": "1.000000001", "BIL": ".25"}
    outside = frozenset({"N", "OLD"})
    assert size("1", "24.9999999", positions, quotes=quotes, reviewed_outside=outside) == [
        dict(security_id="BIL", opening_price="100", shares="0.25", retain="0"),
        dict(security_id="OLD", opening_price="100", shares="1.000000001", retain="0"),
    ]
    sales, increase = size("1", 100, {"A": "8.75", "N": ".25"}, quotes=quotes,
                           reviewed_outside=frozenset({"N"}))
    assert (sales["security_id"], sales["shares"], sales["retain"]) == ("A", "0.75", "8")
    assert (increase["security_id"], increase["starting_shares"], increase["notional"]) == ("N", "0.25", "25")
    for wrong in (frozenset(), {"OLD"}, outside | {"absent"}, outside | {"BIL"}, outside | {"A"}):
        with pytest.raises(PlanningRefused):
            size("1", "24.9999999", positions, quotes=quotes, reviewed_outside=wrong)
    with pytest.raises(PlanningRefused, match="valuation"):
        size("1", 25, positions, reviewed_outside=outside)


def test_migration_defense_counts_obsolete_equity_once():
    sale, increase = size("0", 0, {"OLD": "0.125", "BIL": "4.5"}, marks={},
                          quotes={"OLD": D(400), "BIL": D(100)}, reviewed_outside=frozenset({"OLD"}))
    assert (sale["security_id"], sale["shares"], sale["retain"]) == ("OLD", "0.125", "0")
    assert (increase["security_id"], increase["notional"], increase["starting_shares"]) == ("BIL", "50", "4.5")
    assert size(".55", "82.5", {"A": "4.4", "N": ".34375", "BIL": "4.5"},
                reviewed_outside=frozenset({"N"})) == []


def test_only_continuing_lots_count_and_sale_rounds_retained_shares_down():
    lot = book().holdings[0]
    other = lot.model_copy(update={"slot": 2, "exit_reason": "stop"})
    orders = size(".55", 10, {"A": 11}, book=book(holdings=[lot, other]),
                  nav=D(2000), quotes={"A": D(90), "BIL": D(100), "N": D(80)})
    assert orders[0] == dict(security_id="A", opening_price="90", shares="8.555555556", retain="2.444444444")
    assert orders[1]["notional"] == "13.75"


@pytest.mark.parametrize("changes", [
    {"balances": {"foreign": D(1)}}, {"balances": {"N": D(1)}}, {"quotes": {"A": D(100)}},
    {"marks": {}}, {"nav": D(820)}, {"cash": D(0), "balances": {}},
    {"book": book(entries=[dict(slot=1, security_id="BIL", issuer_id="two", intended="50")])},
])
def test_ambiguous_or_incomplete_account_cannot_resize(changes):
    with pytest.raises(PlanningRefused):
        size(".55", 200, {"A": 8}, **changes)


@pytest.mark.parametrize("exposure", ["1", "0.55"])
def test_historical_resize_preserves_continuing_names_and_caps_new_admission(exposure):
    # $980 continuing and a $50 nominal admission have to fit in $1,000.
    orders = size(exposure, 1000, {}, marks={"A": D("122.5")}, cap_entries=True)
    amounts = {leg["security_id"]: D(leg["notional"]) for leg in orders}
    assert amounts["A"] == D(980) * D(exposure)
    assert amounts["N"] == D(20) * D(exposure)
    assert amounts.get("BIL", 0) == 1000 * (1 - D(exposure))
    assert sum(amounts.values()) == 1000
    with pytest.raises(PlanningRefused, match="budget"):
        size(exposure, 1000, {}, marks={"A": D("126")}, cap_entries=True)
