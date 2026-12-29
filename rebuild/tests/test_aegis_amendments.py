"""Only narrowly proved, economically neutral late cash terms may pass a native close."""

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import aegis_amendments, aegis_books, aegis_panel, rc1_actions, v3_actions
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_aegis_actions import OTHER
from test_aegis_books import CODE, DAY, KEY, PRIOR, frame, terms

EX = date(2026, 12, 23)
SOURCE = "cash-2026-12-08-123"
PAYABLE = "2026-12-31"
CASH = "cash_dividends"
NATIVE = dict(entitlements={}, adjustments={}, cusips={}, completed={})


@dataclass
class Observation:
    receipt: NS
    catalog: NS
    eligible: dict
    prices: object
    actions: rc1_actions.Capture


def _capture(day, rows):
    start, end = action_window(day, day)
    groups = {CASH: rows}
    rc1_actions._validate(groups, start, end, set(), frozen=True)
    return rc1_actions.Capture(start, end, groups)


def _cash(number, ex_date, payable, **changes):
    return terms(id=str(UUID(int=number)), rate=".50", foreign=True, special=False,
                 ex_date=ex_date, record_date=ex_date, process_date=payable, payable_date=payable,
                 currency="USD") | changes


def _case(*, additional=False, held=False):
    seed, raw = frame(owned=held)
    book = seed["books"][aegis_books.MAIN]
    claim = v3_actions.Claim(security_id="S0", amount="1.25", kind="dividend", source=SOURCE, remaining=1)
    book.book = book.book.model_copy(update=dict(claims=(claim,)))
    seed["delayed"] = {SOURCE: PAYABLE}
    old = [_cash(1, "2026-12-08", PAYABLE)]
    if additional:
        old.append(_cash(2, str(EX), "2027-01-12"))
    previous = _capture(PRIOR, old)
    now = deepcopy(old)
    if additional:
        now.append(_cash(3, str(EX), str(previous.end + timedelta(days=1)), rate=Decimal(".25")))
    else:
        now[0]["special"] = True
    raw.actions = _capture(DAY, now)
    return seed, Observation(**vars(raw)), previous


def _compare(seed, observation, previous, *, unheld=None):
    original = deepcopy((seed, observation, previous))
    with pytest.raises(PlanningRefused) as blocked:
        aegis_panel.roll(seed, observation, previous, **NATIVE)
    assert blocked.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    actual, reference, audit = aegis_amendments.screen(seed, observation, previous, NATIVE, unheld=unheld)
    assert (seed, observation, previous) == original
    assert actual == reference and not actual.events and not actual.payments
    assert actual.assets[str(KEY)]["closes"] == seed["assets"][str(KEY)]["closes"][1:] + [50.]
    assert len(audit) == 1 and audit[0]["symbol"] == "T0"
    assert audit[0]["current"] == rc1_actions.fingerprint(CASH, observation.actions.groups[CASH][-1])
    return actual, audit


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("bound", [True, False])
def test_foreign_flag_preserves_the_exact_existing_claim(held, bound):
    seed, obs, previous = _case(held=held)
    if not bound:
        del seed["assets"][str(KEY)]["cusip"]
    actual, audit = _compare(seed, obs, previous)
    assert actual.assets[str(KEY)].get("cusip") == (CODE if bound else None)
    assert audit[0]["rule"] == "foreign-special"
    assert audit[0]["prior"] == rc1_actions.fingerprint(CASH, previous.groups[CASH][0])
    assert set(actual.quotes) == ({"S0"} if held else set())


@pytest.mark.parametrize("fault", [
    "domestic", "numeric_flag", "rate", "currency", "payment", "identifier", "symbol", "invalid_cusip",
    "listing_code", "claim_date", "missing_claim", "grouped_claim", "due", "peer", "peer_symbol", "peer_code",
])
def test_foreign_flag_does_not_hide_a_change_to_payment_or_identity(fault):
    seed, obs, previous = _case(held=True)
    before, now = previous.groups[CASH][0], obs.actions.groups[CASH][0]
    book = seed["books"][aegis_books.MAIN]
    if fault == "domestic":
        before["foreign"] = now["foreign"] = False
    elif fault == "numeric_flag":
        now["special"] = 1
    elif fault == "rate":
        now["rate"] = Decimal(".51")
    elif fault == "currency":
        now["currency"] = "EUR"
    elif fault == "payment":
        seed["delayed"][SOURCE] = "2027-01-04"
    elif fault == "identifier":
        now["id"] = str(UUID(int=8))
    elif fault == "symbol":
        now["symbol"] = "OTHER"
    elif fault == "invalid_cusip":
        before["cusip"] = now["cusip"] = "037833101"
        del seed["assets"][str(KEY)]["cusip"]
    elif fault == "listing_code":
        seed["assets"][str(KEY)]["cusip"] = OTHER
    elif fault == "claim_date":
        before["ex_date"] = now["ex_date"] = "2026-12-07"
    elif fault == "missing_claim":
        seed["delayed"].clear()
        book.book = book.book.model_copy(update=dict(claims=()))
    elif fault == "grouped_claim":
        source = "cash-" + now["id"]
        seed["delayed"] = {source: PAYABLE}
        claim = book.book.claims[0].model_copy(update=dict(source=source))
        book.book = book.book.model_copy(update=dict(claims=(claim,)))
    elif fault == "due":
        seed["delayed"][SOURCE] = str(DAY)
        for row in (before, now):
            row.update(process_date=str(DAY), payable_date=str(DAY))
    else:
        peer = dict(before, id=str(UUID(int=7)), symbol="OTHER" if fault == "peer_code" else "T0",
                    cusip=OTHER if fault == "peer_symbol" else CODE)
        for capture in (previous, obs.actions):
            capture.groups[CASH].append(peer.copy())
    with pytest.raises(ValueError):
        aegis_amendments.screen(seed, obs, previous, NATIVE)


def test_new_distribution_at_window_edge_requires_separate_ex_date_ownership_proof():
    seed, obs, previous = _case(additional=True)
    proof = Mock(return_value=True)
    actual, audit = _compare(seed, obs, previous, unheld=proof)
    proof.assert_called_once_with(EX, "S0", "T0")
    assert audit[0]["rule"] == "unowned-window" and audit[0]["ex_date"] == str(EX)
    assert not actual.quotes and seed["delayed"] == {SOURCE: PAYABLE}


@pytest.mark.parametrize("bound", [{str(KEY): OTHER}, {str(UUID(int=7)): CODE}])
def test_cash_classification_must_agree_with_independent_bindings(bound):
    seed, obs, previous = _case(held=True)
    del seed["assets"][str(KEY)]["cusip"]
    with pytest.raises(ValueError):
        aegis_amendments.screen(seed, obs, previous, dict(NATIVE, cusips=bound))


def test_separate_dates_may_need_both_comparisons_in_one_close():
    seed, obs, previous = _case(additional=True)
    previous.groups[CASH][0]["special"] = True
    proof = Mock(return_value=True)
    snapshot = deepcopy((seed, obs, previous))
    actual, reference, audit = aegis_amendments.screen(seed, obs, previous, NATIVE, unheld=proof)
    assert actual == reference and (seed, obs, previous) == snapshot
    assert [item["rule"] for item in audit] == ["foreign-special", "unowned-window"]
    proof.assert_called_once_with(EX, "S0", "T0")


def test_a_valid_flag_change_must_not_suppress_an_unrelated_domestic_change():
    seed, obs, previous = _case(held=True)
    domestic = _cash(9, "2026-12-21", PAYABLE, foreign=False)
    previous.groups[CASH].append(domestic)
    obs.actions.groups[CASH].append(dict(domestic, rate=Decimal(".51")))
    with pytest.raises(PlanningRefused) as blocked:
        aegis_amendments.screen(seed, obs, previous, NATIVE)
    assert blocked.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


@pytest.mark.parametrize("answer", [None, False, 1, "unverified"])
def test_flat_today_is_insufficient_without_affirmative_historical_evidence(answer):
    seed, obs, previous = _case(additional=True)
    proof = None if answer is None else Mock(return_value=answer)
    with pytest.raises(ValueError):
        aegis_amendments.screen(seed, obs, previous, NATIVE, unheld=proof)


@pytest.mark.parametrize("fault", [
    "held", "leader", "entry", "no_code", "wrong_code", "figi", "in_window", "missing_peer", "changed_peer",
    "same_date_claim", "terminal", "reused_id", "unrelated", "dormant", "short_window", "process_mismatch",
])
def test_window_extension_never_excuses_other_conflicts_or_economic_exposure(fault):
    seed, obs, previous = _case(additional=True, held=fault == "held")
    rows = obs.actions.groups[CASH]
    book = seed["books"][aegis_books.MAIN]
    if fault == "leader":
        seed["prices"]["S0"] = seed["assets"][str(KEY)]["raw"]
    elif fault == "entry":
        book.book = book.book.model_copy(update=dict(entries=(NS(security_id="S0"),)))
    elif fault == "no_code":
        del seed["assets"][str(KEY)]["cusip"]
    elif fault == "wrong_code":
        rows[-1]["cusip"] = OTHER
    elif fault == "figi":
        obs.eligible[KEY].decision.share_class = "changed"
    elif fault == "in_window":
        rows[-1].update(process_date=str(previous.end), payable_date=str(previous.end))
    elif fault == "missing_peer":
        previous.groups[CASH].pop()
        rows.pop(1)
    elif fault == "changed_peer":
        rows[1]["rate"] = Decimal(".75")
    elif fault == "same_date_claim":
        source = f"cash-{EX}-123"
        seed["delayed"] = {source: rows[1]["payable_date"]}
        claim = book.book.claims[0].model_copy(update=dict(source=source))
        book.book = book.book.model_copy(update=dict(claims=(claim,)))
    elif fault == "terminal":
        claim = v3_actions.Claim(security_id="S0", amount=1, kind="deal", remaining=1)
        book.book = book.book.model_copy(update=dict(claims=(claim,)))
        seed["delayed"].clear()
    elif fault == "reused_id":
        previous.groups[CASH].append(_cash(3, "2026-12-10", PAYABLE, symbol="OTHER", cusip=OTHER))
    elif fault == "unrelated":
        rows[0]["rate"] = Decimal(".51")
    elif fault == "dormant":
        seed["identities"] = {str(UUID(int=54)): dict(ticker="OTHER", sid="X", cusip=CODE)}
    elif fault == "short_window":
        previous = replace(previous, end=previous.end - timedelta(days=1))
    elif fault == "process_mismatch":
        rows[-1]["payable_date"] = str(previous.end + timedelta(days=2))
    with pytest.raises(ValueError):
        aegis_amendments.screen(seed, obs, previous, NATIVE, unheld=lambda *_: True)


def test_unchanged_evidence_does_not_request_ownership_or_record_an_amendment():
    seed, obs, previous = _case(additional=True)
    obs.actions.groups[CASH].pop()
    actual, reference, audit = aegis_amendments.screen(
        seed, obs, previous, NATIVE, unheld=Mock(side_effect=AssertionError("proof was unnecessary")))
    assert actual == aegis_panel.roll(seed, obs, previous, **NATIVE)
    assert reference is None and audit == []


@pytest.mark.parametrize("legacy", [dict(entitlements=None), dict(legacy_model=True), dict(legacy_schedule=True)])
def test_legacy_closes_keep_their_original_comparison(legacy):
    seed, obs, previous = _case()
    with pytest.raises(PlanningRefused) as blocked:
        aegis_amendments.screen(seed, obs, previous, NATIVE | legacy)
    assert blocked.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


def test_economic_difference_in_one_comparison_pass_must_block(monkeypatch):
    seed, obs, previous = _case()
    roll = aegis_panel.roll

    def different(*args, **kwargs):
        result = roll(*args, **kwargs)
        if "_amendments" in kwargs:
            return replace(result, payments={SOURCE: "2027-01-06"})
        return result

    monkeypatch.setattr(aegis_panel, "roll", different)
    with pytest.raises(ValueError):
        aegis_amendments.screen(seed, obs, previous, NATIVE)
