"""Disposable comparison of historical foreign cash rates using synthetic native panels."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from aegis_capture import rate_rule, replay
from stocker_batch import aegis_amendments, aegis_panel, rc1_actions
from stocker_batch.planning import PlanningRefused
from test_aegis_actions import OTHER
from test_aegis_amendments import CASH, EX, NATIVE, PAYABLE, Observation, _capture, _case, _cash
from test_aegis_books import CODE, DAY, KEY, PRIOR, asset, frame


def _changed(*, held=False):
    state, raw = frame(owned=held)
    if not held:
        state["prices"]["S0"] = state["assets"][str(KEY)]["raw"]
    raw.catalog.entries = raw.eligible
    old = _cash(1, str(EX), PAYABLE, rate=Decimal("1"))
    raw.actions = _capture(DAY, [dict(old, rate=Decimal(".832"))])
    return state, Observation(**vars(raw)), _capture(PRIOR, [old])


@pytest.mark.parametrize("currency", ["absent", None, "USD"])
@pytest.mark.parametrize("held", [False, True])
def test_rate_proof_is_historical_even_for_current_price_or_lot(currency, held):
    state, obs, previous = _changed(held=held)
    old, new = previous.groups[CASH][0], obs.actions.groups[CASH][0]
    for row in old, new:
        if currency == "absent":
            del row["currency"]
        else:
            row["currency"] = currency
    original = deepcopy((state, obs, previous))
    proof = Mock(return_value=True)
    with pytest.raises(PlanningRefused) as strict:
        aegis_amendments.screen(state, obs, previous, NATIVE, unheld=proof)
    assert strict.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    proof.assert_not_called()
    actual, reference, audit = rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=proof)
    proof.assert_called_once_with(EX, "S0", "T0")
    assert (state, obs, previous) == original
    assert actual is not reference and actual == reference
    assert actual.assets[str(KEY)]["closes"] == state["assets"][str(KEY)]["closes"][1:] + [50.]
    assert set(actual.quotes) == {"S0"} and not actual.events and not actual.payments and not actual.receivables
    assert audit == [dict(rule="unowned-rate", symbol="T0", ex_date=str(EX),
                          prior=rc1_actions.fingerprint(CASH, old), current=rc1_actions.fingerprint(CASH, new))]


def test_independently_bound_directory_cusip_can_confirm_identity():
    state, obs, previous = _changed()
    del state["assets"][str(KEY)]["cusip"]
    terms = NATIVE | dict(cusips={str(KEY): CODE})
    actual, reference, _ = rate_rule.rate_screen(state, obs, previous, terms, unheld=lambda *_: True)
    assert actual == reference and actual.assets[str(KEY)]["cusip"] == CODE
    assert "cusip" not in state["assets"][str(KEY)]


@pytest.mark.parametrize("proof", [None, False, 1, "NO"])
def test_requires_affirmative_historical_absence(proof):
    with pytest.raises(ValueError):
        rate_rule.rate_screen(*_changed(), NATIVE, unheld=None if proof is None else lambda *_: proof)


@pytest.mark.parametrize("legacy", [dict(entitlements=None), dict(legacy_model=True), dict(legacy_schedule=True)])
def test_only_the_native_schedule_can_compare_rates(legacy):
    proof = Mock(return_value=True)
    with pytest.raises(PlanningRefused) as strict:
        rate_rule.rate_screen(*_changed(), NATIVE | legacy, unheld=proof)
    assert strict.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    proof.assert_not_called()


@pytest.mark.parametrize("amended", [False, True])
def test_original_success_still_wins_inside_private_guest(monkeypatch, amended):
    state, obs, previous = _case(held=True)
    if not amended:
        obs.actions.groups[CASH][0]["special"] = False
    proof = Mock(side_effect=AssertionError("unrelated proof requested"))
    expected = aegis_amendments.screen(state, obs, previous, NATIVE, unheld=proof)
    monkeypatch.setattr(aegis_amendments, "screen", rate_rule.rate_screen)
    assert aegis_amendments.screen(state, obs, previous, NATIVE, unheld=proof) == expected
    assert bool(expected[2]) is amended


def test_unrelated_refusal_is_preserved(monkeypatch):
    failure = PlanningRefused("AEGIS_ISSUER_CONFLICT", "Synthetic")
    monkeypatch.setattr(rate_rule, "_original_screen", Mock(side_effect=failure))
    proof = Mock(return_value=True)
    with pytest.raises(PlanningRefused) as blocked:
        rate_rule.rate_screen(*_changed(), NATIVE, unheld=proof)
    assert blocked.value is failure
    proof.assert_not_called()


@pytest.mark.parametrize("bad", [
    Decimal("0"), Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), Decimal("1e8"), Decimal("1e-19"),
    Decimal("1.00"), "0.75", True,
])
def test_rate_must_be_a_bounded_positive_changed_amount(bad):
    state, obs, previous = _changed()
    obs.actions.groups[CASH][0]["rate"] = bad
    with pytest.raises(ValueError):
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)


@pytest.mark.parametrize("fault", [
    "domestic", "changed_id", "reused_id", "record", "process", "payment", "due", "foreign_currency",
    "absent_to_null", "special", "false_to_zero", "missing_code", "wrong_code", "directory", "alias",
    "issuer", "quarantined", "successor", "unresolved", "pending", "inactive", "truncated",
    "prior_figi", "dormant_figi", "current_figi", "right_ticker", "right_code",
    "dormant_composite", "current_class",
    "peer_ex", "peer_code", "peer_payable", "merger", "second_change",
])
def test_comparison_stops_on_any_other_change_or_uncertain_identity(fault):
    state, obs, previous = _changed()
    terms = NATIVE.copy()
    asset = state["assets"][str(KEY)]
    old, new = previous.groups[CASH][0], obs.actions.groups[CASH][0]
    if fault == "domestic":
        old["foreign"] = new["foreign"] = False
    elif fault == "changed_id":
        new["id"] = str(UUID(int=99))
    elif fault == "reused_id":
        previous.groups[CASH].append(dict(old, symbol="OTHER", cusip=OTHER))
    elif fault == "record":
        old["record_date"] = new["record_date"] = str(PRIOR)
    elif fault == "process":
        new["process_date"] = str(PRIOR)
    elif fault == "payment":
        new["payable_date"] = "2027-01-04"
    elif fault == "due":
        old["payable_date"] = new["payable_date"] = str(DAY)
    elif fault == "foreign_currency":
        old["currency"] = new["currency"] = "EUR"
    elif fault == "absent_to_null":
        del old["currency"]
        new["currency"] = None
    elif fault == "special":
        new["special"] = True
    elif fault == "false_to_zero":
        new["special"] = 0
    elif fault == "missing_code":
        del asset["cusip"]
    elif fault == "wrong_code":
        terms["cusips"] = {str(KEY): OTHER}
    elif fault == "directory":
        obs.eligible[KEY].decision.status = "ineligible"
    elif fault == "alias":
        state["identities"] = {"alias": dict(asset, ticker="OTHER", cusip=OTHER, figi=["a", "b"])}
    elif fault in ("prior_figi", "dormant_figi", "dormant_composite"):
        group = state["assets"] if fault == "prior_figi" else state.setdefault("identities", {})
        group["alias"] = dict(asset, sid="S1", ticker="OTHER", cusip=OTHER)
        if fault == "dormant_composite":
            group["alias"]["figi"] = [asset["figi"][0], "different"]
    elif fault in ("current_figi", "current_class"):
        alias = UUID(int=45)
        item = deepcopy(obs.eligible[KEY])
        if fault == "current_class":
            item.decision.composite = "different"
        item.asset.ticker, item.asset.asset_id = "OTHER", alias
        obs.eligible[alias] = item
        obs.prices.equities["OTHER"] = obs.prices.equities["T0"]
    elif fault == "issuer":
        asset["issuer_conflict"] = "I1"
    elif fault == "quarantined":
        state["identities"] = {"other": dict(asset, sid="S2", issuer="I2", ticker="OTHER", cusip=OTHER,
                                               figi=["a", "b"], issuer_conflict=asset["issuer"])}
    elif fault == "successor":
        asset["issuer_successor"] = "I1"
    elif fault == "unresolved":
        asset["issuer"] = "UNRESOLVED:" + str(KEY)
    elif fault in ("pending", "right_ticker", "right_code"):
        sid = "S0" if fault == "pending" else "S1"
        right = dict(sid=sid, ticker="T0" if fault == "right_ticker" else "OTHER",
                     cusip=CODE if fault == "right_code" else OTHER, family=CASH,
                     effective="2026-12-08", rate="1", payable=None, signature=None)
        state["receivables"] = {"extra:" + sid: right}
    elif fault == "inactive":
        terms["completed"] = {"T0": (CODE, Decimal(2))}
    elif fault == "truncated":
        previous = replace(previous, end=previous.end - timedelta(days=1))
    elif fault == "merger":
        merger = dict(id=str(UUID(int=7)), acquiree_symbol="T0", acquiree_cusip=CODE, acquirer_symbol="OTHER",
                      acquirer_cusip=OTHER, process_date=str(PRIOR), effective_date=str(PRIOR))
        for capture in previous, obs.actions:
            capture.groups["cash_mergers"] = [merger.copy()]
    else:
        peer = _cash(2, str(EX) if fault in ("peer_ex", "peer_code") else str(PRIOR),
                     PAYABLE if fault == "peer_payable" else "2027-01-04")
        if fault == "peer_code":
            peer["symbol"] = "OTHER"
        previous.groups[CASH].append(peer.copy())
        obs.actions.groups[CASH].append(peer.copy())
        if fault == "second_change":
            obs.actions.groups[CASH][-1]["rate"] = Decimal(".25")
    proof = Mock(return_value=True)
    with pytest.raises(ValueError) as blocked:
        rate_rule.rate_screen(state, obs, previous, terms, unheld=proof)
    proof.assert_not_called()
    codes = {"domestic": "14", "record": "15", "peer_ex": "17", "peer_payable": "17",
             "prior_figi": "26", "dormant_figi": "26", "current_figi": "27", "current_class": "27",
             "right_ticker": "28", "right_code": "28"}
    if fault in codes:
        from aegis_capture import replay
        assert replay._substep(blocked.value) == codes[fault]


def test_prior_right_is_never_cleared_by_absence_on_a_later_date():
    state, _, _ = _case(held=True)
    _, obs, previous = _changed()
    proof = Mock(return_value=True)
    with pytest.raises(ValueError):
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=proof)
    proof.assert_not_called()


def test_second_overlapping_conflict_remains_visible_to_both_panels():
    state, obs, previous = _changed()
    peer = _cash(2, str(PRIOR), "2027-01-04")
    previous.groups[CASH].append(peer)
    obs.actions.groups[CASH].append(dict(peer, special=True))
    with pytest.raises(PlanningRefused) as blocked:
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert blocked.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


def test_dual_panel_projection_is_exact_and_economic_divergence_refuses(monkeypatch):
    state, obs, previous = _changed()
    roll = aegis_panel.roll
    rates = []

    def different(seed, record, earlier, **terms):
        rates.append(record.actions.groups[CASH][0]["rate"])
        result = roll(seed, record, earlier, **terms)
        return replace(result, payments={"unexpected": PAYABLE}) if "_amendments" in terms else result

    monkeypatch.setattr(aegis_panel, "roll", different)
    with pytest.raises(ValueError):
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert rates == [Decimal(".832"), Decimal(".832"), Decimal("1")]


def _mixed(*, additional=False):
    state, obs, previous = _case(held=not additional, additional=additional)
    key = UUID(int=42)
    state["assets"][str(key)] = dict(asset(1), cusip=OTHER, figi=["other", "other2"])
    state["prices"]["S1"] = state["assets"][str(key)]["raw"]
    item = deepcopy(obs.eligible[KEY])
    item.asset.asset_id, item.asset.ticker = key, "T1"
    item.decision.composite, item.decision.share_class = "other", "other2"
    obs.eligible[key] = item
    obs.catalog.entries = obs.eligible
    obs.prices.equities["T1"] = obs.prices.equities["T0"]
    old = _cash(41, str(EX), PAYABLE, rate=Decimal("1"), symbol="T1", cusip=OTHER)
    previous = _capture(PRIOR, [*previous.groups[CASH], old])
    obs.actions = _capture(DAY, [*obs.actions.groups[CASH], dict(old, rate=Decimal(".832"))])
    return state, obs, previous


@pytest.mark.parametrize("additional", [False, True])
def test_paired_corrections_need_both_directions_and_keep_native_events(monkeypatch, additional):
    state, obs, previous = _mixed(additional=additional)
    original = deepcopy((state, obs, previous))
    # The installed screen can project the ordinary edit, but the rate remains.
    with pytest.raises(PlanningRefused) as strict:
        aegis_amendments.screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert strict.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    rate = rate_rule._rate_proof(state, obs, previous, NATIVE, lambda *_: True)
    # Projecting only the rate loses the other edit, reproducing the earlier stop.
    with pytest.raises(PlanningRefused) as second:
        aegis_panel.roll(state, obs, previous, _amendments=rate.edits, **NATIVE)
    assert second.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"

    roll = aegis_panel.roll
    native = []

    def observe(seed, record, earlier, **terms):
        edits = terms.get("_amendments")
        if edits and len(edits.audit) == 2:
            assert record is obs and earlier is previous
            native.append(edits)
        return roll(seed, record, earlier, **terms)

    monkeypatch.setattr(aegis_panel, "roll", observe)
    proof = Mock(return_value=True)
    actual, baseline, audit = rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=proof)
    assert actual is not baseline and actual == baseline
    assert (state, obs, previous) == original
    assert [call.args for call in proof.call_args_list if call.args[-1] == "T1"] == [(EX, "S1", "T1")] * 2
    ordinary = aegis_amendments._propose(state, obs, previous, NATIVE, lambda *_: True)
    assert audit == rate.edits.audit + ordinary.audit
    assert [row["rule"] for row in audit] == ["unowned-rate", "unowned-window" if additional else "foreign-special"]
    assert native == [aegis_amendments._Amendments(rate.edits.originals | ordinary.originals, audit)]


def test_another_ordinary_correction_cannot_join_the_pair():
    state, obs, previous = _mixed(additional=True)
    previous.groups[CASH][0]["special"] = True
    with pytest.raises(rate_rule.Refused) as blocked:
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert blocked.value.step is rate_rule.Refusal.ORDINARY_SHAPE


def test_an_unresolved_announcement_is_not_an_overlap_correction():
    state, obs, previous = _mixed()
    previous.groups[CASH].append(_cash(42, "2026-12-30", "2027-01-04", symbol="T1", cusip=OTHER))
    with pytest.raises(PlanningRefused) as blocked:
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert blocked.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    assert (replay._substep(blocked.value), replay._phase(blocked.value)) == ("69", "05")


def test_historical_proof_must_hold_after_projecting_only_the_ordinary_change():
    proof = Mock(side_effect=[True, False])
    with pytest.raises(rate_rule.Refused) as blocked:
        rate_rule.rate_screen(*_mixed(), NATIVE, unheld=proof)
    assert blocked.value.step is rate_rule.Refusal.OWNERSHIP
    assert replay._phase(blocked.value) == "10"
    assert [call.args for call in proof.call_args_list] == [(EX, "S1", "T1")] * 2


@pytest.mark.parametrize("baseline,phase", [(False, "11"), (True, "12")])
def test_failure_in_independent_rate_panel_keeps_its_phase(baseline, phase, monkeypatch):
    state, obs, previous = _mixed()
    roll = aegis_panel.roll
    rate = rate_rule._rate_proof(state, obs, previous, NATIVE, lambda *_: True)
    ordinary = aegis_amendments._propose(state, obs, previous, NATIVE, lambda *_: True)

    def interrupted(seed, record, earlier, **terms):
        special, rate = record.actions.groups[CASH]
        if not special["special"] and (rate["rate"] == 1) == baseline and (baseline or "_amendments" in terms):
            raise ValueError("fixture")
        return roll(seed, record, earlier, **terms)

    monkeypatch.setattr(aegis_panel, "roll", interrupted)
    with pytest.raises(ValueError, match="fixture") as blocked:
        rate_rule._rate_only(state, obs, previous, NATIVE, lambda *_: True, rate, ordinary)
    assert replay._phase(blocked.value) == phase


@pytest.mark.parametrize("fault", ["id", "symbol", "cusip", "listing", "sid", "fingerprint", "ambiguous"])
def test_independently_valid_terms_must_still_be_disjoint(fault):
    state, obs, previous = _mixed()
    rate = rate_rule._rate_proof(state, obs, previous, NATIVE, lambda *_: True)
    ordinary = aegis_amendments._propose(state, obs, previous, NATIVE, lambda *_: True)
    rate_rule._disjoint(state, obs, rate, ordinary)
    original, = rate.edits.originals.values()
    if fault in ("id", "symbol"):
        original[fault] = obs.actions.groups[CASH][0][fault]
    elif fault == "cusip":
        rate = replace(rate, code=CODE)
    elif fault == "listing":
        rate = replace(rate, key=str(KEY))
    elif fault == "sid":
        rate = replace(rate, sid="S0")
    elif fault == "fingerprint":
        ordinary.audit[0]["current"] = rate.edits.audit[0]["current"]
    else:
        state["assets"]["extra"] = state["assets"][str(KEY)].copy()
    with pytest.raises(rate_rule.Refused) as blocked:
        rate_rule._disjoint(state, obs, rate, ordinary)
    assert blocked.value.step is rate_rule.Refusal.COMPETING


@pytest.mark.parametrize("fault", ["audit", "aliased", "divergent", "unexpected_accept", "unexpected_refusal"])
def test_each_projected_input_must_get_exactly_the_expected_ordinary_outcome(monkeypatch, fault):
    state, obs, previous = _mixed()
    screen = rate_rule._original_screen

    def changed(seed, record, earlier, terms, *, unheld):
        if record is not obs:
            special, rate = record.actions.groups[CASH]
            if rate["rate"] == 1:
                assert special["special"] is True
                actual, baseline, audit = screen(seed, record, earlier, terms, unheld=unheld)
                if fault == "audit":
                    return actual, baseline, [dict(audit[0], prior="0" * 64)]
                if fault == "aliased":
                    return actual, actual, audit
                if fault == "divergent":
                    return actual, replace(baseline, payments={"unexpected": PAYABLE}), audit
                return actual, baseline, audit
            assert special["special"] is False
            if fault == "unexpected_accept":
                return object(), None, []
            raise PlanningRefused("TESTUDO_ANNOUNCEMENT_CONFLICT", "Unrelated refusal")
        return screen(seed, record, earlier, terms, unheld=unheld)

    monkeypatch.setattr(rate_rule, "_original_screen", changed)
    if fault == "unexpected_refusal":
        with pytest.raises(PlanningRefused) as blocked:
            rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
        assert blocked.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    else:
        with pytest.raises(rate_rule.Refused) as blocked:
            rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
        expected = rate_rule.Refusal.RATE_PROOF if fault == "unexpected_accept" else rate_rule.Refusal.ORDINARY_PROOF
        assert blocked.value.step is expected


def test_repeated_rate_proof_must_bind_the_same_native_fingerprints(monkeypatch):
    state, obs, previous = _mixed()
    prove = rate_rule._rate_proof

    def changed(seed, record, *args):
        result = prove(seed, record, *args)
        if record is not obs:
            result.edits.audit[0]["prior"] = "0" * 64
        return result

    monkeypatch.setattr(rate_rule, "_rate_proof", changed)
    with pytest.raises(rate_rule.Refused) as blocked:
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=lambda *_: True)
    assert blocked.value.step is rate_rule.Refusal.RATE_PROOF


@pytest.mark.parametrize("leg", ["_ordinary_only", "_rate_only"])
def test_even_two_equal_joint_panels_must_match_each_independent_result(monkeypatch, leg):
    compare = getattr(rate_rule, leg)

    def different(*args):
        return replace(compare(*args), payments={"unexpected": PAYABLE})

    monkeypatch.setattr(rate_rule, leg, different)
    with pytest.raises(rate_rule.Refused) as blocked:
        rate_rule.rate_screen(*_mixed(), NATIVE, unheld=lambda *_: True)
    assert blocked.value.step is rate_rule.Refusal.JOINT_PANEL
