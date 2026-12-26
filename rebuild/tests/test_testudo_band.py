from datetime import date
from decimal import Decimal as D, localcontext

import pytest

from stocker_batch.ranking import RankedSecurity
from stocker_batch.testudo_band import Band, propose
from stocker_batch.v3_actions import CashDeal, Claim, Split, TerminalNotice, settle
from stocker_batch.v3_choice import Preference
from stocker_batch.v3_entries import Entry, Holding, Quote
from stocker_batch.v3_pending import Right
from stocker_batch.wealth_v3 import Book
from test_v3_pending_book import notice


def book(names="AB"):
    lots = tuple(Holding(slot=i, security_id=s, issuer_id=s, shares=10, entry_signal=12,
                         age=132, reviewed=True, peak=40) for i, s in enumerate(names))
    return Book(session=date(2026, 11, 30), cash=0, initialized=True, formation_started=True, holdings=lots)


def marks(*prices):
    return {s: RankedSecurity(ticker=s, issuer_id=s, raw_close=p) for s, p in zip("ABCD", prices)}


def test_first_permitted_close_and_strict_one_way_threshold():
    prior = book()
    assert propose(prior, marks(8, 2), D(100), 125) is None
    for excess in ("0", ".000000009"):
        assert propose(prior, marks(D("5.75") + D(excess), D("4.25") - D(excess)), D(100), 126) is None
    # Same binary subtraction as the study, just above the tolerated boundary.
    assert 0.575000001 - 0.5 > 0.075 + 1e-9
    assert propose(prior, marks("5.750000010", "4.249999990"), D(100), 126)
    plan = propose(prior, marks("5.750000011", "4.249999989"), D(100), 126)
    assert plan.order == ("A", "B") and plan.weights == (0.5750000011, 0.4249999989)
    claim = Claim(kind="deal", security_id="Z", amount=100, remaining=1)
    funded = prior.model_copy(update={"cash": D(200), "claims": (claim,)})
    assert propose(funded, marks(8, 2), D(400), 127) is None


def test_only_clean_books_can_schedule_adjustments():
    prior = book()
    first, second = prior.holdings
    entry = Entry(slot=2, security_id="C", issuer_id="C", intended=4)
    pending = Right(notice=notice(), shares=2)
    cases = (book("A"), book("AA"), prior.model_copy(update={"entries": (entry,)}),
             prior.model_copy(update={"preference": Preference(reason="miss", security_id="C", wait=1)}),
             prior.model_copy(update={"pending": (pending,), "version": "stocker.wealth-core-v3/2"}),
             prior.model_copy(update={"holdings": (first.model_copy(update={"exit_reason": "stop"}), second)}))
    for candidate in cases:
        assert propose(candidate, marks(8, 2), D(100), 126) is None


def test_restarted_band_uses_split_shares_raw_opens_and_only_its_own_net_proceeds():
    prior = book("ABCD")
    saved = propose(prior, marks(8, 4, 3, 1), D(160), 126)
    plan = Band.model_validate_json(saved.model_dump_json())
    assert plan.weights == (0.5, 0.25, 0.1875, 0.0625)
    quotes = {s: Quote(raw_open=p, signal_open=300) for s, p in zip("ABCD", ("50.05", "22", "7", "37.50"))}
    due = Claim(kind="dividend", security_id="Z", source="id", amount=700, remaining=1)
    settled = settle(prior.holdings, (due,), (Split(security_id="A", ratio=2),))
    assert settled.open_credit == 700
    with localcontext() as ctx:
        ctx.prec = 8
        updated, dust = plan.execute(settled.holdings, quotes, settled)
    # Sell 10 at 50.05. After both fees, split 499.50 in a 1:3 ratio.
    assert [lot.shares for lot in updated] == [10, 10, D("27.839285714"), D("19.99")]
    assert dust == D("0.000000002002")
    for before, after in zip(settled.holdings, updated):
        assert after.model_copy(update={"shares": before.shares}) == before
    assert saved.execute(settled.holdings, quotes, settled) == (updated, dust)


def test_one_nanoshare_sale_boundary_preserves_the_study_fraction():
    prior = book()
    a, b = prior.holdings
    lots = (a.model_copy(update={"shares": D(7)}), b)
    plan = propose(prior.model_copy(update={"holdings": lots}), marks(10, 3), D(100), 126)
    quotes = {s: Quote(raw_open=10, signal_open=10) for s in "AB"}
    adjusted, dust = plan.execute(lots, quotes, settle(lots, (), ()))
    # The binary fraction (0.7 - 0.5) / 0.7 trims just under two shares.
    assert adjusted[0].shares == D("5.000000001")
    assert 0 <= dust < D("0.00000001001")


def test_no_partial_adjustment_on_missing_open_changed_names_release_or_terminal():
    lots = book().holdings
    plan = propose(book(), marks(8, 2), D(100), 126)
    quotes = {s: Quote(raw_open=8, signal_open=8) for s in "ABC"}
    plain = settle(lots, (), ())
    assert plan.execute(lots, {"A": quotes["A"]}, plain) == (lots, 0)
    changed = book("AC").holdings
    assert plan.execute(changed, quotes, plain) == (changed, 0)
    terminated = settle(lots, (), (TerminalNotice(security_id="A"),))
    assert plan.execute(lots, quotes, terminated) == (lots, 0)
    released = settle(book("ABC").holdings, (), (CashDeal(security_id="C", cash_per_share=1),))
    assert plan.execute(released.holdings, quotes, released) == (lots, 0)
    unrelated = settle(lots, (), (TerminalNotice(security_id="C"),))
    assert plan.execute(lots, quotes, unrelated)[0][0].shares == D("6.25")


def test_invalid_closing_marks_capital_and_saved_weights_fail_closed():
    for rows, nav in ((marks(8), 100), (marks(8, None), 100), (marks(8, 2), 0), (marks(8, 2), 99)):
        with pytest.raises(ValueError):
            propose(book(), rows, D(nav), 126)
    for order, weights in (("AA", (.8, .2)), ("AB", (.8,)), ("AB", (.8, .3)),
                           ("AB", (.5, .5)), ("AB", (float("nan"), .2))):
        with pytest.raises(ValueError):
            Band(order=tuple(order), weights=weights)
