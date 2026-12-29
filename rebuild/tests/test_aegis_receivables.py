"""Independent market terms and posting clocks. All account data is absent."""

from copy import deepcopy
from datetime import date
from decimal import Decimal as D
import gzip
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_books as books, aegis_journal as journal, aegis_panel as panel
from stocker_batch import aegis_receivables as rights, rc1_prices, v3_entries
from stocker_batch import aegis_notices
from test_aegis_actions import MISSING, OTHER, PAY, acquired, advance, distribution
from test_aegis_books import CODE, DAY, KEY, PRIOR, capture, frame

FIRST = date(2026, 12, 29)
SECOND = date(2026, 12, 30)
LAST = date(2026, 12, 31)
PRINCIPAL = "deal:S0"
EXTRA = "extra:S0"
PROOF = dict(completed={"T0": (CODE, D("100"))}, entitlements={"T0": (CODE, D("100"), D("2"))})


def special(**update):
    return dict(distribution("2", special=True, foreign=False, payable_date=str(SECOND)), **update)


def retired(rows, owned=True):
    seed, obs = frame(owned)
    seed["prices"] = {"S0": seed["assets"][str(KEY)]["raw"]}
    obs.prices.equities["T0"] = MISSING
    obs.actions = rows
    return seed, obs


def settle(book, when, schedule, ledger):
    return books.delayed_settlement(book, NS(session=when, events=(), quotes={}), schedule, receivables=ledger)


def restart(state):
    return journal.unpack(gzip.compress(journal.serialize(state)))


def follow(state, previous, current, day):
    # No need for another market price for the disappeared target. Strip
    # unrelated synthetic leaders and new entries from the prior full-book fixture.
    prior = state["books"][books.MAIN]
    clean = prior.model_copy(update=dict(book=prior.book.model_copy(update=dict(entries=()))))
    seed = dict(state, assets={}, prices={}, books={books.MAIN: clean})
    obs = NS(receipt=NS(session=day, version="rc1-daily-1"), catalog=NS(session=day, missing=()),
             eligible={}, prices=rc1_prices.Prices((day,), {}, {}), actions=current)
    return panel.roll(seed, obs, previous, entitlements={})


@pytest.mark.parametrize("reverse", [False, True])
def test_split_rights_and_payment_closes(reverse):
    principal = acquired(payable_date=str(SECOND) if reverse else PAY)
    dividend = special(payable_date=PAY if reverse else str(SECOND))
    seed, obs = retired(capture(cash_mergers=[principal], cash_dividends=[dividend]))
    cross = panel.roll(seed, obs, capture(), **PROOF)
    state, close = advance(seed, cross)
    assert state["levels"][-1] == pytest.approx(102 / seed["prices"]["S0"])
    assert state["receivables"].keys() == {EXTRA, PRINCIPAL}
    assert close.op == close.nav == 265
    old = restart(state)["books"][books.MAIN].book
    assert not old.holdings and old.cash == 10
    assert {c.kind: c.amount for c in old.claims} == {"deal": 250, "dividend": 5}
    for when, due in [(FIRST, 0), (SECOND, 250 if reverse else 5), (LAST, 5 if reverse else 250)]:
        paid = settle(old, when, state["delayed"], state["receivables"])
        assert paid.close_credit == due and paid.open_credit == 0
        old = old.model_copy(update=dict(claims=paid.claims, cash=old.cash + due))
        assert books.value(old, {}) == 265
    assert old.cash == 265 and not old.claims


@pytest.mark.parametrize("late_announcement", [True, False])
def test_missing_date_carries_in_nav_across_restart_and_late_terms(late_announcement):
    source = acquired()
    del source["payable_date"]
    undated = special()
    del undated["payable_date"]
    group = capture() if late_announcement else capture(cash_mergers=[source], cash_dividends=[undated])
    seed, obs = retired(group)
    cross = panel.roll(seed, obs, capture(), **PROOF)
    state, close = advance(seed, cross)
    assert state["input_warnings"]["AEGIS_PAYMENT_UNDATED"] == ["T0"]
    assert all(r["payable"] is None for r in state["receivables"].values())
    assert state["delayed"][EXTRA] is None
    later = restart(state)
    book = later["books"][books.MAIN].book
    assert book.cash == 10 and books.value(book, {}) == 265
    saved = journal.serialize(later)
    for day in (FIRST, SECOND, LAST, date(2027, 1, 4), date(2027, 6, 21)):
        result = settle(book, day, later["delayed"], later["receivables"])
        assert result.open_credit == result.close_credit == 0
        assert set(result.claims) == set(book.claims)
    revised = capture(cash_mergers=[acquired(payable_date=str(FIRST))], cash_dividends=[special()])
    terms = follow(later, group, revised, FIRST)
    assert journal.serialize(later) == saved
    assert terms.receivables[PRINCIPAL]["payable"] == str(FIRST)
    assert terms.payments[EXTRA] == str(SECOND)
    paid = settle(book, FIRST, terms.payments, terms.receivables)
    assert paid.close_credit == 250 and paid.open_credit == 0
    assert len(paid.claims) == 1 and paid.claims[0].source == EXTRA
    # A second read of the same validated terms cannot add another merger credit.
    paid = settle(book.model_copy(update=dict(claims=paid.claims)), SECOND, terms.payments, terms.receivables)
    assert paid.close_credit == 5 and not paid.claims


def test_backdated_notice_does_not_credit_a_previous_session():
    seed, obs = retired(capture())
    cross = panel.roll(seed, obs, capture(), **PROOF)
    state, _ = advance(seed, cross)
    now = capture(cash_mergers=[acquired(payable_date=str(DAY))])
    later = follow(state, obs.actions, now, FIRST)
    paid = settle(state["books"][books.MAIN].book, FIRST, state["delayed"], later.receivables)
    assert paid.close_credit == 250 and not paid.open_credit and paid.claims[0].amount == 5
    assert state["receivables"][PRINCIPAL]["payable"] is None


def test_delayed_undated_records_bind_without_releasing_either_component():
    seed, obs = retired(capture())
    state, _ = advance(seed, panel.roll(seed, obs, capture(), **PROOF))
    records = capture(cash_mergers=[acquired(payable_date=None)], cash_dividends=[special(payable_date=None)])
    first = follow(state, obs.actions, records, FIRST)
    assert all(r["signature"] and r["payable"] is None for r in first.receivables.values())
    book = state["books"][books.MAIN].book
    accrued = settle(book, FIRST, first.payments, first.receivables)
    assert not accrued.close_credit and not accrued.open_credit and len(accrued.claims) == 2
    first_state = dict(state, receivables=first.receivables)
    valid = capture(cash_mergers=[acquired()], cash_dividends=[special()])
    ledger, changes, _, _ = rights.update(first_state, records, valid)
    assert changes == {EXTRA: str(SECOND)}
    paid = settle(book, SECOND, changes, ledger)
    assert paid.close_credit == 5 and not paid.open_credit
    with pytest.raises(ValueError):
        rights.update(dict(state, receivables=ledger), valid, capture(cash_mergers=[acquired(payable_date=str(FIRST))]))


def test_credit_requires_the_bound_schedule_and_principal_lock():
    seed, obs = retired(capture())
    cross = panel.roll(seed, obs, capture(), **PROOF)
    state, _ = advance(seed, cross)
    book = state["books"][books.MAIN].book
    with pytest.raises(ValueError):
        settle(book, FIRST, {EXTRA: str(FIRST)}, state["receivables"])
    del cross.receivables[PRINCIPAL]
    with pytest.raises(ValueError):
        advance(seed, cross)


def test_both_due_on_effective_close_are_not_opening_cash():
    seed, obs = retired(capture(cash_mergers=[acquired(payable_date=str(DAY))],
                                cash_dividends=[special(payable_date=str(DAY))]))
    cross = panel.roll(seed, obs, capture(), **PROOF)
    market = NS(session=DAY, events=cross.events["S0"], quotes={})
    paid = books.delayed_settlement(seed["books"][books.MAIN].book, market, cross.payments,
                                    receivables=cross.receivables)
    assert not paid.open_credit and paid.close_credit == 255 and not paid.claims
    state, _ = advance(seed, cross)
    assert "receivables" not in state and not state["delayed"]


def test_new_payment_clock_for_an_ordinary_dividend_after_disposal():
    seed, obs = frame()
    obs.actions = capture(cash_dividends=[distribution(".5", foreign=False)])
    cross = panel.roll(seed, obs, capture(), entitlements={})
    ex = NS(session=DAY, events=cross.events["S0"], quotes=cross.quotes)
    prior = seed["books"][books.MAIN].book
    accrual = books.delayed_settlement(prior, ex, cross.payments, receivables=cross.receivables)
    sold = prior.model_copy(update=dict(holdings=(), claims=accrual.claims))
    assert not settle(sold, SECOND, cross.payments, {}).close_credit
    due = settle(sold, LAST, cross.payments, {})
    assert not due.open_credit and due.close_credit == D("1.25")
    old = settle(sold, LAST, cross.payments, None)
    assert old.open_credit == D("1.25") and not old.close_credit


def test_pending_entry_cannot_earn_either_payment():
    seed, obs = retired(capture(cash_mergers=[acquired()]), owned=False)
    pos = seed["books"][books.MAIN]
    entry = v3_entries.Entry(security_id="S0", issuer_id="I0", slot=0, intended=5)
    pos.book = pos.book.model_copy(update=dict(entries=(entry,)))
    cross = panel.roll(seed, obs, capture(), **PROOF)
    state, close = advance(seed, cross)
    assert not cross.receivables and not cross.payments
    assert not state["books"][books.MAIN].book.claims and close.nav == 10


def test_principal_alone_never_proves_held_terminal_cash():
    seed, obs = retired(capture(cash_mergers=[acquired()]))
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), entitlements={})
    # A dated unowned leader remains usable with an explicit uncertainty flag.
    seed, obs = retired(capture(cash_mergers=[acquired()]), owned=False)
    state, close = advance(seed, panel.roll(seed, obs, capture(), entitlements={}))
    assert state["input_warnings"]["AEGIS_LEADER_CASH_UNVERIFIED"] == ["T0"]
    assert close.nav == 10


@pytest.mark.parametrize("fault", ["currency", "identity", "wrong_rate", "source", "duplicate", "foreign",
                                   "regular", "negative", "mismatch", "separate", "unbound"])
def test_disputed_or_ambiguous_extra_payment_stops(fault):
    change = {"currency": {"currency": "CAD"}, "identity": {"cusip": OTHER}, "wrong_rate": {"rate": D("1")},
              "source": {"id": acquired()["id"]}, "foreign": {"foreign": True}, "regular": {"special": False}}
    rows = [special(**change.get(fault, {}))]
    if fault == "duplicate":
        rows.append(special(id=str(UUID(int=13))))
    previous = capture()
    if fault == "separate":
        previous = capture(cash_dividends=[special(ex_date=str(PRIOR), id=str(UUID(int=13)))])
        rows.extend(previous.groups["cash_dividends"])
    seed, obs = retired(capture(cash_mergers=[acquired()], cash_dividends=rows))
    alt = {"negative": {"T0": (CODE, D(100), D(-1))}, "mismatch": {"T0": (OTHER, D(100), D(2))},
           "unbound": {}}.get(fault, PROOF["entitlements"])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, previous, completed=PROOF["completed"], entitlements=alt)


@pytest.mark.parametrize("changes", [dict(rate=D(101)), dict(acquiree_cusip=OTHER), dict(currency="EUR"),
                                     dict(id=str(UUID(int=25))), dict(payable_date=str(PRIOR))])
def test_filter_may_only_add_the_missing_payment_date(changes):
    prior = capture(cash_mergers=[acquired(payable_date=None)])
    seed, obs = retired(prior)
    state, _ = advance(seed, panel.roll(seed, obs, capture(), **PROOF))
    with pytest.raises(ValueError):
        rights.update(state, prior, capture(cash_mergers=[acquired(**changes)]))
    valid = acquired()
    with pytest.raises(ValueError):
        rights.update(state, prior, capture(cash_mergers=[valid, valid]))


@pytest.mark.parametrize("absent", [True, False])
@pytest.mark.parametrize("retained_only", [True, False])
def test_effective_schedule_completes_an_undated_notice_once(absent, retained_only):
    principal, dividend = acquired(payable_date=None), special(payable_date=None)
    if absent:
        del principal["payable_date"], dividend["payable_date"]
    prior = capture(cash_mergers=[principal], cash_dividends=[dividend])
    seed, obs = retired(capture(cash_mergers=[acquired()], cash_dividends=[special()]))
    seed["announcements"], _ = aegis_notices.track(seed, PRIOR, seed["assets"], capture(), prior)
    saved = deepcopy(seed)
    earlier = capture() if retained_only else prior
    cross = panel.roll(seed, obs, earlier, **PROOF)
    assert seed == saved
    assert principal.get("payable_date") is dividend.get("payable_date") is None
    assert not cross.announcements
    with pytest.raises(ValueError, match="announced terms"):
        panel.roll(seed, obs, earlier, legacy_schedule=True, **PROOF)
    state, close = advance(seed, cross)
    assert close.nav == 265
    assert state["receivables"][PRINCIPAL]["payable"] == PAY
    assert state["receivables"][EXTRA]["payable"] == str(SECOND)
    assert len(restart(state)["books"][books.MAIN].book.claims) == 2


@pytest.mark.parametrize("old", [
    dict(rate=D(101)), dict(currency="EUR"), dict(acquiree_cusip=OTHER), dict(id=str(UUID(int=17))),
    dict(payable_date=str(FIRST)), dict(process_date=str(FIRST)), dict(effective_date=str(FIRST)),
])
def test_effective_enrichment_does_not_erase_changed_terms(old):
    prior = capture(cash_mergers=[acquired(**({"payable_date": None} | old))])
    seed, obs = retired(capture(cash_mergers=[acquired()]))
    seed["announcements"], _ = aegis_notices.track(seed, PRIOR, seed["assets"], capture(), prior)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, prior, **PROOF)
