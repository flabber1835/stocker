"""Reconcile independent terms without overriding cash, prices or the sealed inputs."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

from stocker_batch import figi, rc1_formation as formation
from stocker_batch.planning import PlanningRefused
from test_adr_notices import CODE, archive, notice
from test_rc1_formation_dividends import BEFORE, EX, D, case
from test_rc1_grouped_dividends import group
from tools import paired_dividends, review_dividends as review, spin_replay


def classify(panel, key, kind="ADR"):
    decision = figi.Decision(status="eligible", kind=kind, broad=figi.TYPES[kind])
    panel.classifications[panel.stocks[key].asset.asset_id] = decision
    return decision


def notices(*amounts, publish=BEFORE, status="Final", payable=EX):
    versions = []
    for i, amount in enumerate(amounts, 1):
        first = notice(str(i), amount=amount)
        first.update(recordDate=f"{EX}T00:00:00.000Z", paymentDate=f"{payable}T00:00:00.000Z")
        versions.append(first)
        if status != "Initial":
            versions.append(dict(first, sequenceNo=2, status=status, announcementDate=f"{publish}T00:00:00.000Z"))
    return review.Evidence(CODE, archive(*versions, stamp=f"{EX}T23:00:00+00:00"))


def market(panel, key, history, pending=False):
    lots = (SimpleNamespace(security_id=key),)
    prior = SimpleNamespace(session=BEFORE, holdings=() if pending else lots, entries=lots if pending else ())
    plan = SimpleNamespace(parent=key, day=EX + timedelta(days=1))
    end = len(panel.days) - 1
    return spin_replay.market(panel, end, panel.histories(end), prior, prior, plan, histories=history)[0]


def test_preserve_each_source_and_original_price_check(group):
    panel, key, one, two, proof = group
    classify(panel, key)
    for row in (one, two):
        row.update(record_date=str(EX), **{"foreign": True})
    panel.foreign[EX, key] = proof
    evidence = {key: notices(.75, .25)}
    expected = tuple(formation._actions(panel, EX, key))
    assert market(panel, key, evidence).events == expected
    assert paired_dividends.project(panel, EX, key, histories=evidence).bar_rate() == 1.
    del proof.adjusted[BEFORE]
    with pytest.raises(PlanningRefused):
        market(panel, key, evidence)


@pytest.mark.parametrize("fault", ["missing", "estimate", "amendment", "same_day", "net", "missing_payment",
                                   "wrong_date", "record", "duplicate", "foreign_flag", "no_class", "unsupported"])
def test_no_authorization_from_prices_alone(case, fault):
    panel, key, row, _ = case
    row["record_date"] = str(EX)
    if fault != "no_class":
        classify(panel, key, "GDR" if fault == "unsupported" else "ADR")
    histories = {key: notices(1)}
    if fault == "missing":
        histories.clear()
    elif fault == "estimate":
        histories[key] = notices(1, status="Initial")
    elif fault == "amendment":
        histories[key] = notices(1, status="Amended")
    elif fault == "same_day":
        histories[key] = notices(1, publish=EX)
    elif fault == "net":
        histories[key] = notices(1.11)
    elif fault == "missing_payment":
        histories[key] = notices(1, .5)
    elif fault == "wrong_date":
        histories[key] = notices(1, payable=EX + timedelta(days=10))
    elif fault == "record":
        del row["record_date"]
    elif fault == "duplicate":
        histories[key] = notices(1, 1)
    elif fault == "foreign_flag":
        row["foreign"] = False
    for pending in (False, True):
        with pytest.raises(PlanningRefused):
            market(panel, key, histories, pending)
    with pytest.raises(PlanningRefused):
        paired_dividends.project(panel, EX, key, histories=histories)


@pytest.mark.parametrize("change", [
    {"declaration_date": str(EX + timedelta(days=1))}, {"declaration_date": "invalid"},
    {"rate": D("1.0000000000000000000000")},
])
def test_strict_single_terms(case, change):
    panel, key, row, _ = case
    classify(panel, key)
    row.update(record_date=str(EX), **change)
    with pytest.raises(PlanningRefused):
        market(panel, key, {key: notices(1)})


def test_missing_group_in_a_supplied_history_cannot_pass_as_quiet(case):
    panel, key, row, _ = case
    classify(panel, key)
    panel.events.clear()
    histories = {key: notices(1)}
    review.require(panel, BEFORE, key, histories)
    for pending in (False, True):
        with pytest.raises(PlanningRefused) as stop:
            market(panel, key, histories, pending)
        assert stop.value.reason == "ADR_COVERAGE_UNPROVEN"


def test_one_works_net_is_another_works_gross(group):
    panel, key, first, second, _ = group
    classify(panel, key)
    for row, rate in ((first, "0.445"), (second, "0.555")):
        row.update(rate=D(rate), record_date=str(EX), **{"foreign": True})
    with pytest.raises(PlanningRefused) as stop:
        review.require(panel, EX, key, {key: notices(.445, .555)})
    assert stop.value.reason == "ADR_GROSS_MISMATCH"


def test_restored_evidence_and_ordinary_foreign_shares(case):
    panel, key, row, _ = case
    classify(panel, key, "Common Stock")
    assert market(panel, key, {}).events == tuple(formation._actions(panel, EX, key))
    with pytest.raises(PlanningRefused):
        market(panel, key, {key: notices(1)})
    row["record_date"] = str(EX)
    classify(panel, key)
    evidence = {key: notices(1)}
    assert market(panel, key, evidence) == market(panel, key, {key: replace(evidence[key])})


def test_only_exact_frozen_listings_can_be_rejoined(case):
    panel, key, _, _ = case
    asset = panel.stocks[key].asset
    decision = classify(panel, key)
    panel = replace(panel, stocks={key: panel.stocks[key]}, classifications={})
    with patch.object(review.cold, "_receipt", return_value="sealed"), patch.object(
            review.inputs, "directory", return_value=(asset,)), patch.object(review.inputs, "_classified_batches") as groups:
        groups.return_value = [(0, {asset.ticker: (asset, decision)})]
        assert review.classified(None, panel, "sealed").classifications == {asset.asset_id: decision}
        assert not panel.classifications
        with pytest.raises(PlanningRefused):
            review.classified(None, panel, "wrong")
        for changed in (asset.model_copy(update={"asset_id": UUID(int=900)}),
                        asset.model_copy(update={"ticker": asset.ticker + "B"})):
            groups.return_value = [(0, {changed.ticker: (changed, decision)})]
            with pytest.raises(PlanningRefused):
                review.classified(None, panel, "sealed")
