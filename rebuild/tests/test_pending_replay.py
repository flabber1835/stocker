"""Exercise the opt-in replay with the frozen ranking, book and notice readers."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from stocker_batch import rc1_actions, rc1_formation_dividends as dividends, rc1_history, wealth_v3
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_entries import Entry, Holding
from stocker_batch.v3_pending import Notice, Release
from test_adr_notices import CODE, archive, notice
from test_rc1_formation import D, DAYS
from test_rc1_formation_dividends import BEFORE, EX, case, prices
from test_rc1_grouped_dividends import group
from test_review_dividends import classify, notices
from tools import pending_replay, review_dividends, spin_replay


def _book(key, day=BEFORE, *, buying=False, exiting=False):
    seat = dict(security_id=key, issuer_id=f"SID:{key}", slot=0)
    lots = () if buying else (Holding(**seat, shares=2, entry_signal=500, exit_reason="stop" if exiting else None),)
    entries = (Entry(**seat, intended=1000),) if buying else ()
    return wealth_v3.Book(session=day, cash=2000 if buying else 0, formation_started=True,
                          initialized=True, holdings=lots, entries=entries)


def _read(panel, book, histories, *, day=EX, adapter=pending_replay, spin=None):
    end = panel.days.index(day)
    previous = SimpleNamespace(session=book.session, prices={})
    plan = SimpleNamespace(parent=spin, day=day if spin else EX + timedelta(days=1))
    return adapter.market(panel, end, panel.histories(end), book, previous, plan, histories=histories)


@pytest.mark.parametrize("kind", ["ADR", "GDR", "NY Reg Shrs"])
def test_depositary_group_keeps_the_original_evidence_and_marks(case, kind):
    panel, key, row, proof = case
    row["record_date"] = str(EX)
    classify(panel, key, kind)
    book = _book(key)
    frozen = deepcopy(panel.events)
    original, marks = _read(replace(panel, events={}), book, {}, adapter=spin_replay)
    market, window = _read(panel, book, {})
    event, = market.events
    assert isinstance(event, Notice) and event.confirmed_price
    assert event.sources[0].fingerprint == rc1_actions.fingerprint("cash_dividends", row)
    assert event.prices == rc1_actions.fingerprint("sip", [
        [proof.ticker, str(d), proof.raw[d], proof.adjusted[d]] for d in (BEFORE, EX)])
    assert market.model_copy(update={"events": ()}) == original and marks == window
    assert panel.events == frozen
    result = wealth_v3.advance(book, market).book
    assert result.pending[0].shares == 2 and not result.claims and not result.cash
    purchasing = _book(key, buying=True)
    opened = wealth_v3.advance(purchasing, _read(panel, purchasing, {})[0])
    assert opened.bought and not opened.book.pending and not opened.book.claims


@pytest.mark.parametrize("grouped", [False, True])
def test_fully_confirmed_before_ex_date_preserves_original_market_and_book(case, group, grouped):
    if grouped:
        panel, key, one, two, proof = group
        panel.foreign[EX, key] = proof
        histories = {key: notices(.25, .75)}
    else:
        panel, key, _, _ = case
        histories = {key: notices(1)}
    classify(panel, key)
    for _, row, _ in panel.events[EX, key]:
        row.update(record_date=str(EX), foreign=True)
    book = _book(key)
    original = _read(panel, book, histories, adapter=spin_replay)
    reviewed = _read(panel, book, histories)
    assert reviewed == original
    expected = wealth_v3.advance(book, original[0])
    assert wealth_v3.advance(book, reviewed[0]) == expected
    assert len(expected.book.claims) == (2 if grouped else 1) and not expected.book.pending


@pytest.mark.parametrize("evidence", [notices(1, publish=EX), notices(1.11), notices(1, status="Initial")])
def test_same_day_provisional_or_net_terms_stay_pending(case, evidence):
    panel, key, row, _ = case
    row["record_date"] = str(EX)
    classify(panel, key)
    market, _ = _read(panel, _book(key), {key: evidence})
    event, = market.events
    assert isinstance(event, Notice) and event.confirmed_price


@pytest.mark.parametrize("foreign", [True, False])
def test_ambiguous_group_retains_every_observation_and_the_full_price_check(group, foreign):
    panel, key, one, two, proof = group
    classify(panel, key)
    for row, flag in ((one, True), (two, foreign)):
        row.update(record_date=str(EX), foreign=flag, rate=D("0.5"))
    panel.foreign[EX, key] = proof
    histories = {key: notices(1, status="Initial")}
    book = _book(key)
    with pytest.raises(PlanningRefused):
        _read(panel, book, histories, adapter=spin_replay)
    market, _ = _read(panel, book, histories)
    event, = market.events
    assert not event.confirmed_price and len(event.sources) == 2
    assert histories.keys() == {key} and len(panel.events[EX, key]) == 2
    del proof.adjusted[DAYS[-6]]
    with pytest.raises(PlanningRefused):
        _read(panel, book, histories)


def test_later_announcement_releases_only_a_prior_owned_right_even_after_sale(case):
    panel, key, row, proof = case
    prior, ex, announced, later, last = DAYS[-5:]
    classify(panel, key)
    row.update(record_date=str(ex), ex_date=str(ex), payable_date=str(last))
    panel.events[ex, key] = panel.events.pop((EX, key))
    panel.foreign.clear()
    panel.foreign[ex, key] = dividends.Prices(proof.ticker, {prior: prices(D(521)), ex: prices(D(522))},
                                             {prior: prices(D(520)), ex: prices(D(522))})
    initial = dict(notice(), recordDate=f"{ex}T00:00:00.000Z", paymentDate=f"{last}T00:00:00.000Z")
    final = dict(initial, sequenceNo=2, status="Final", announcementDate=f"{announced}T00:00:00.000Z")
    history = archive(initial, final, stamp=f"{last}T23:00:00+00:00")
    histories = {key: review_dividends.Evidence(CODE, history)}
    original = _book(key, prior, exiting=True)
    market, _ = _read(panel, original, histories, day=ex)
    assert _read(panel, original, {}, day=ex)[0] == market
    sold = wealth_v3.advance(original, market)
    assert sold.sold and not sold.book.holdings and sold.book.pending
    held = wealth_v3.Book.model_validate_json(sold.book.model_dump_json())
    same_day, _ = _read(panel, held, histories, day=announced)
    assert not same_day.events
    carried = wealth_v3.advance(held, same_day).book
    assert not _read(panel, carried, {}, day=later)[0].events
    with pytest.raises(PlanningRefused):
        _read(panel, carried, {key: replace(histories[key], cusip="000000018")}, day=later)
    dated, _ = _read(panel, carried, histories, day=later)
    release, = dated.events
    assert isinstance(release, Release) and release.proof == history.approval and release.known == announced
    resolved = wealth_v3.advance(carried, dated).book
    assert not resolved.pending and resolved.claims[0].amount == 2
    assert not _read(panel, resolved, histories, day=last)[0].events


def test_ordinary_foreign_equity_is_unchanged_and_quiet_scope_is_checked(case):
    panel, key, row, _ = case
    classify(panel, key, "Common Stock")
    book = _book(key)
    assert _read(panel, book, {}) == _read(panel, book, {}, adapter=spin_replay)
    classify(panel, key)
    panel.events.clear()
    with pytest.raises(PlanningRefused) as stop:
        _read(panel, book, {key: notices(1)})
    assert stop.value.reason == "ADR_COVERAGE_UNPROVEN"


@pytest.mark.parametrize("fault", ["history", "cusip", "identity", "classification", "record",
                                   "structural", "spin", "price", "split", "earlier", "foreign"])
def test_invalid_or_conflicting_evidence_cannot_be_deferred(case, fault):
    panel, key, row, proof = case
    row["record_date"] = str(EX)
    histories = {key: notices(1)}
    classify(panel, key)
    if fault == "history":
        histories[key] = review_dividends.Evidence(CODE, archive(notice(), stamp=f"{EX}T23:00:00+00:00"))
    elif fault == "cusip":
        histories[key] = replace(histories[key], cusip="000000018")
    elif fault == "identity":
        panel.events[EX, key] = [("cash_dividends", row, False)]
    elif fault == "classification":
        panel.classifications.clear()
    elif fault == "record":
        row.pop("record_date")
    elif fault == "structural":
        panel.events[EX, key].append(("reverse_splits", {}, True))
    elif fault == "price":
        del proof.adjusted[EX]
    elif fault == "split":
        panel.boundaries[proof.ticker] = (rc1_history.Boundary(session=EX, ratio=1.5),)
    elif fault == "earlier":
        row.update(ex_date=str(BEFORE))
    elif fault == "foreign":
        row["foreign"] = False
    with pytest.raises(PlanningRefused):
        _read(panel, _book(key), histories, spin=key if fault == "spin" else None)
