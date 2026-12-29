"""Synthetic identities and sealed-quote fixtures, with actual V3 settlement and book mechanics."""

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_actions as actions, aegis_books as books, aegis_panel as panel
from stocker_batch import ranking, rc1_prices, testudo, v3_entries
from stocker_batch.planning import closing_calendar
from test_aegis_books import CODE, DAY, KEY, PRIOR, asset, capture, frame, terms

OTHER = "594918104"
MISSING = rc1_prices.Quotes(bars=(None,), raw_open=None, signal_open=None)
PAY = "2026-12-31"


def distribution(rate, index=1, **fields):
    row = terms(rate=rate, foreign=True, special=False, record_date=str(DAY), id=str(UUID(int=index)),
                process_date=PAY, payable_date=PAY)
    return dict(row, **fields)


def adj(seed, rate):
    before = D(str(seed["assets"][str(KEY)]["raw"]))
    return {"T0": (before, D(50), before - D(rate), D(50))}


@pytest.mark.parametrize("rows,total", [
    ([distribution("1")], "1"),
    ([distribution(".87", currency="CAD", process_date=PAY, payable_date="2026-12-30")], ".87"),
    ([distribution(".75"), distribution("1.5", 2)], "1.50"),
    ([distribution("1.5", 2), distribution(".75")], "1.50"),
    ([distribution(".8", special=True, foreign=False)], ".8"),
    ([distribution(".75"), distribution("1.5", 2, special=True)], "2.25"),
    ([distribution(".75"), distribution("1.5", 2, payable_date="2026-12-30")], "2.25"),
])
def test_corroborated_gross_rights_are_unique_and_never_spendable_on_ex(rows, total):
    seed, obs = frame()
    obs.actions = capture(cash_dividends=rows)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})
    cross = panel.roll(seed, obs, capture(), adjustments=adj(seed, total))
    book = seed["books"][books.MAIN].book
    market = NS(session=DAY, events=cross.events["S0"], quotes=cross.quotes)
    settled = books.delayed_settlement(book, market, cross.payments)
    assert sum(x.amount for x in settled.claims) == D("2.5") * D(total)
    assert settled.open_credit == settled.close_credit == 0
    assert len(settled.claims) == len({(r["payable_date"], r["special"]) for r in rows})
    assert len(cross.payments) == len(settled.claims)
    assert set(cross.payments.values()) == {r["payable_date"] for r in rows}
    assert not panel.roll(frame(False)[0], obs, capture(), adjustments={}).events


@pytest.mark.parametrize("rows,amount", [
    ([distribution(".75"), distribution("1.5", 2)], "2.25"),
    ([distribution(".75"), distribution("1.5", 2)], ".75"),
    ([distribution(".75"), distribution(".75", 2)], ".75"),
    ([distribution(".749"), distribution(".75", 2)], ".75"),
    ([distribution(".75"), distribution("1.5", 1)], "1.50"),
    ([distribution(".75", currency="CAD")], ".751"),
    ([distribution(".75", foreign=False, currency="CAD")], ".75"),
    ([distribution(".75", wrong_rate=4)], ".75"),
    ([distribution(".75", due_bill_on_date=str(DAY))], ".75"),
    ([distribution(".75", record_date=str(PRIOR))], ".75"),
    ([distribution(".75", cusip=OTHER)], ".75"),
    ([distribution(".75", special=True)], "0"),
])
def test_conflicting_rights_fail_closed(rows, amount):
    seed, obs = frame()
    obs.actions = capture(cash_dividends=rows)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments=adj(seed, amount))


@pytest.mark.parametrize("index", range(4))
def test_adjustment_must_match_both_sealed_closes(index):
    seed, obs = frame()
    obs.actions = capture(cash_dividends=[distribution(".75")])
    data = adj(seed, ".75")["T0"]
    changed = data[:index] + (data[index] + D(".01"),) + data[index + 1:]
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={"T0": changed})


def test_same_adjustment_over_a_different_price_baseline_is_no_proof():
    seed, obs = frame()
    obs.actions = capture(cash_dividends=[distribution(".75")])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={"T0": (D(50), D(50), D("49.25"), D(50))})


def test_ordinary_dividend_checks_supplement_when_present_and_permits_subcent_rounding():
    seed, obs = frame()
    row = distribution(".25", foreign=False)
    obs.actions = capture(cash_dividends=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments=adj(seed, "1.25"))
    for evidence in ({}, adj(seed, ".25")):
        cross = panel.roll(seed, obs, capture(), adjustments=evidence)
        assert cross.events["S0"][0].per_share == D(".25")
    obs.actions = capture(cash_dividends=[distribution(".003", foreign=False)])
    assert panel.roll(seed, obs, capture(), adjustments=adj(seed, "0")).events["S0"][0].per_share == D(".003")


def test_fractional_price_adjustment_requires_distribution_schedule_for_a_split():
    seed, obs = frame()
    row = terms(new_rate=D("1156"), old_rate=D("1000"))
    obs.actions = capture(forward_splits=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})
    obs.actions = capture(forward_splits=[dict(row, old_rate=D(2), new_rate=D(3),
                                                record_date=str(PRIOR), payable_date=str(DAY))])
    assert panel.roll(seed, obs, capture(), adjustments={}).events["S0"][0].ratio == D("1.5")
    obs.actions = capture(forward_splits=[dict(row, old_rate=D(1), new_rate=D(2))])
    assert panel.roll(seed, obs, capture(), adjustments={}).events["S0"][0].ratio == D(2)


def acquired(**change):
    return dict(dict(acquiree_symbol="T0", acquiree_cusip=CODE, effective_date=str(DAY),
                     id=str(UUID(int=5)), process_date=PAY, payable_date=PAY, rate=D("100")), **change)


def child(seed, obs):
    key = UUID(int=17)
    seed["assets"][str(key)] = dict(asset(1), cusip=OTHER)
    obs.eligible[key] = NS(asset=NS(asset_id=key, ticker="T1"), decision=obs.eligible[KEY].decision)
    obs.prices.equities["T1"] = obs.prices.equities["T0"]


def advance(seed, cross):
    other = {str(i): asset(i) for i in range(10, 35)}
    if not seed["prices"]:
        seed["prices"] = {"S10": other["10"]["raw"]}
    order = ranking.durable_leadership(books.ranked(other, PRIOR))
    history = tuple(ranking.RankDay(session=str(d.date()), order=order)
                    for d in closing_calendar(DAY).sessions_window(PRIOR, -4))
    book = seed["books"][books.MAIN].book.model_copy(update={"history": history})
    seed["books"][books.MAIN] = testudo.Portfolio(profile="testudo/1", groups=(), band=None, book=book)
    seed.update(spy=[1.] * 253, delayed={}, levels=[1.] * 41, stops=[0] * 19)
    cross.assets.update(other)
    context = NS(state=NS(session=DAY, model_dump=lambda **kwargs: {}), gap=1., safe=1., spy=0.,
                 vol=0., spy_index=1., rates=False)
    return books.advance(seed, NS(expected=lambda day: ()), cross, context)


@pytest.mark.parametrize("removed", [False, True])
def test_cash_merger_of_main_leader_and_delayed_settlement(removed):
    seed, obs = frame()
    seed["prices"] = {"S0": seed["assets"][str(KEY)]["raw"]}
    obs.actions = capture(cash_mergers=[acquired()])
    if removed:
        obs.eligible.clear()
        obs.prices.equities.clear()
    else:
        obs.prices.equities["T0"] = MISSING
    cross = panel.roll(seed, obs, capture(), adjustments={}, completed={"T0": (CODE, D("100"))})
    assert not cross.quotes and not cross.assets
    state, close = advance(seed, cross)
    book = state["books"][books.MAIN].book
    assert state["levels"][-1] == pytest.approx(100 / seed["prices"]["S0"])
    assert "S0" not in state["prices"] and not book.holdings and book.cooling[0].security_id == "S0"
    assert close.nav == close.op == 260 and book.cash == 10 and not state["delayed"]
    claim, = book.claims
    assert (claim.kind, claim.amount, claim.remaining) == ("deal", 250, 2)
    market = NS(session=date(2026, 12, 29), events=(), quotes={})
    settled = books.delayed_settlement(book, market, {})
    assert settled.claims[0].remaining == 1 and settled.close_credit == 0
    market.session = date(2026, 12, 30)
    paid = books.delayed_settlement(book.model_copy(update={"claims": settled.claims}), market, {})
    assert not paid.claims and paid.close_credit == 250 and paid.open_credit == 0


def test_external_completion_cancels_pending_admission_and_accepts_unheld_disappearance():
    for entered in (True, False):
        seed, obs = frame(False)
        obs.prices.equities["T0"] = MISSING
        if entered:
            p = seed["books"][books.MAIN]
            entry = v3_entries.Entry(security_id="S0", issuer_id="I0", slot=0, intended=3)
            p.book = p.book.model_copy(update={"entries": (entry,)})
        del seed["assets"][str(KEY)]["cusip"]
        completed = {"T0": (CODE, D("52")), "UNTRACKED": (OTHER, D("12"))}
        with pytest.raises(ValueError):
            panel.roll(seed, obs, capture(), completed=completed)
        cross = panel.roll(seed, obs, capture(), completed=completed, cusips={str(KEY): CODE})
        assert not cross.assets and not cross.quotes and cross.events.keys() == {"S0"}
        state, close = advance(seed, cross)
        book = state["books"][books.MAIN].book
        assert close.nav == 10 and not book.holdings and not book.claims and not book.cooling


@pytest.mark.parametrize("fault", ["bar", "amount", "currency", "id", "date", "payment", "extra", "duplicate",
                                   "conflict", "cusip", "wrong_rate", "wrong_code", "unproven", "identity"])
def test_merger_conflict_does_not_cancel_or_credit(fault):
    seed, obs = frame()
    row = acquired(**{"amount": {"rate": D(0)}, "currency": {"currency": "EUR"}, "id": {"id": str(UUID(int=0))},
                      "date": {"effective_date": str(PRIOR)}, "payment": {"payable_date": str(PRIOR)},
                      "extra": {"contingent": True}, "cusip": {"acquiree_cusip": OTHER}}.get(fault, {}))
    if fault != "bar":
        obs.prices.equities["T0"] = MISSING
    obs.actions = capture(cash_mergers=[row])
    completed = {}
    if fault == "duplicate":
        obs.actions.groups["cash_mergers"].append(dict(row, id=str(UUID(int=6))))
    if fault == "conflict":
        obs.actions.groups["cash_dividends"] = [distribution(".75")]
    if fault == "unproven":
        obs.actions = capture()
    if fault == "identity":
        seed["assets"][str(KEY)]["issuer"] = "UNRESOLVED:key"
    if fault == "wrong_rate":
        completed["T0"] = (CODE, D("99"))
    if fault == "wrong_code":
        completed["T0"] = (OTHER, D("100"))
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), completed=completed)


@pytest.mark.parametrize("cash", [None, D("4")])
def test_exchange_converts_once_and_marks_old_leader_at_contractual_ratio(cash):
    seed, obs = frame()
    child(seed, obs)
    obs.prices.equities["T0"] = MISSING
    row = acquired(acquirer_symbol="T1", acquirer_cusip=OTHER, acquiree_rate=D(1), acquirer_rate=D(".5"))
    del row["rate"]
    row["payable_date"] = str(DAY)
    if cash:
        row["cash_rate"] = cash
    obs.actions = capture(**{"stock_and_cash_mergers" if cash else "stock_mergers": [row]})
    seed["prices"] = {"S0": seed["assets"][str(KEY)]["raw"]}
    cross = panel.roll(seed, obs, capture(), adjustments={})
    assert cross.quotes.keys() == {"S1"} and cross.events.keys() == {"S0"}
    state, close = advance(seed, cross)
    book = state["books"][books.MAIN].book
    lot, = book.holdings
    assert (lot.security_id, lot.issuer_id, lot.shares, lot.slot) == ("S1", "I1", 1, 0)
    assert state["input_warnings"]["AEGIS_FRACTION_ESTIMATE"] == ["T0"]
    assert book.cash == D("22.25") + (cash or 0) * D("2.5")
    assert close.op == float(book.cash) + 49 and close.nav == float(book.cash) + 50
    assert state["levels"][-1] == pytest.approx((25 + float(cash or 0)) / seed["prices"]["S0"])


def test_undated_cash_needs_corroboration_even_with_an_effective_session_and_no_quote():
    seed, obs = frame()
    obs.prices.equities["T0"] = MISSING
    row = acquired()
    del row["payable_date"]
    obs.actions = capture(cash_mergers=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})
    cross = panel.roll(seed, obs, capture(), completed={"T0": (CODE, D(100))})
    assert cross.events["S0"][0].cash_per_share == 100


@pytest.mark.parametrize("symbol", ["T0", "OTHER"])
def test_competing_next_day_merger_holds_even_when_amount_is_unchanged(symbol):
    seed, obs = frame()
    obs.prices.equities["T0"] = MISSING
    second = acquired(id=str(UUID(int=7)), effective_date="2026-12-29", acquiree_symbol=symbol)
    obs.actions = capture(cash_mergers=[acquired(), second])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})


def test_cash_buyer_keeps_shares_and_never_receives_target_proceeds():
    seed, obs = frame()
    obs.actions = capture(cash_mergers=[acquired(acquiree_symbol="OTHER", acquiree_cusip=OTHER,
                                                acquirer_symbol="T0", acquirer_cusip=CODE)])
    cross = panel.roll(seed, obs, capture(), adjustments={})
    assert not cross.events and cross.assets[str(KEY)]["closes"][-2:] == [asset()["raw"], 50.]


def spinoff(**fields):
    return dict(dict(source_symbol="T0", source_cusip=CODE, new_symbol="T1", new_cusip=OTHER, id=str(UUID(int=5)),
                     source_rate=D(1), new_rate=D(1), ex_date=str(DAY), process_date=str(DAY),
                     payable_date=str(DAY), record_date=str(PRIOR)), **fields)


def test_repeated_parent_can_supply_a_price_only_leader_return_and_cannot_create_a_child():
    seed, obs = frame(False)
    seed["prices"] = {"S0": asset()["raw"]}
    obs.actions = capture(spin_offs=[spinoff(new_symbol="T0", new_cusip=CODE)])
    cross = panel.roll(seed, obs, capture(), adjustments={})
    assert not cross.events and cross.assets[str(KEY)]["closes"] == asset()["closes"][1:] + [50.]
    state, _ = advance(seed, cross)
    assert state["levels"][-1] == pytest.approx(50 / asset()["raw"])
    with pytest.raises(ValueError):
        panel.roll(frame()[0], obs, capture(), adjustments={})


def test_child_distribution_sells_whole_units_and_prices_fraction_at_open():
    seed, obs = frame()
    child(seed, obs)
    obs.actions = capture(spin_offs=[spinoff()])
    cross = panel.roll(seed, obs, capture(), adjustments={})
    state, _ = advance(seed, cross)
    book = state["books"][books.MAIN].book
    lot, = book.holdings
    assert lot.security_id == "S0" and lot.entry_signal == 50 and lot.shares == D("2.5")
    assert state["input_warnings"]["AEGIS_FRACTION_ESTIMATE"] == ["T0"]
    assert book.cash == 10 + D(".999") * 2 * 49 + D(".5") * 49


@pytest.mark.parametrize("change", [dict(new_rate=1), dict(new_rate=D("-1")), dict(new_cusip=CODE),
                                    dict(payable_date=PAY), dict(source_cusip=OTHER), dict(source_rate=D(3))])
def test_no_implicit_child_rounding_or_unverified_delivery(change):
    with pytest.raises(ValueError):
        actions.spin(asset(), DAY, spinoff(**change), dict(asset(1), cusip=OTHER), D(49))
