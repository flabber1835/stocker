"""A late distribution proof binds the reviewed close to the original formation."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import MagicMock

import pytest

from stocker_batch import figi_cache, postgres, rc1_actions, rc1_cold_start, rc1_collect, rc1_daily
from stocker_batch import rc1_formation, rc1_handover, rc1_late_distribution as late, rc1_prices, wealth_v3
from stocker_batch import rc1_history, rc1_panel
from stocker_batch.planning import PlanningRefused
from test_figi import asset
from test_figi_cache import NO, YES
from test_rc1_formation import CASH, DAYS, panel
from test_rc1_late_distribution import DELIVERED, ROW, SOURCE, reviewed


PREVIOUS = DAYS[-1]
DAY = PREVIOUS + timedelta(days=1)


@pytest.fixture(scope="module")
def formation():
    data = replace(panel(), bill=Decimal("91.53"))
    data.classifications.update({s.asset.asset_id: YES for s in data.stocks.values()})
    key = str(SOURCE.asset)
    stock = data.stocks[key]
    data.stocks[key] = replace(stock, bars=tuple(b.model_copy(update={"volume": 1.}) for b in stock.bars))
    report = rc1_formation.replay(data, CASH) | {"action_scope": rc1_actions.DELIVERY_SCOPE, "inputs": "4" * 64}
    return data, report, sha256(postgres.canonical_json(report)).hexdigest()


@pytest.mark.parametrize("fault", [None, "receipt", "formation_pin", "report", "scope",
                                   "rehashed_panel", "classification", "already_known", "seed", "files"])
def test_proof_requires_matching_pins_and_reconstructed_panel(monkeypatch, tmp_path, formation, fault):
    data, report, pin = formation
    action = dict(ROW, process_date=str(DAY))
    approval = reviewed(action).model_copy(update={"formation": pin})

    def lookup(party):
        value = asset(party.ticker, party.asset.int, cusip=party.cusip)
        return {k: v for k, v in value.items() if k not in ("tradable", "fractionable")}

    evidence = postgres.canonical_json(dict(
        parent=lookup(SOURCE), distributed=lookup(DELIVERED),
        issuer_filing="https://www.sec.gov/Archives/edgar/data/123/report.htm",
        terms=approval.model_dump(mode="json", exclude={"evidence"})))
    approval = approval.model_copy(update={"evidence": sha256(evidence).hexdigest()})
    entries = {p.asset: figi_cache.Entry(data.stocks[str(p.asset)].asset, DAY, YES, DAY)
               for p in (SOURCE, DELIVERED)}
    if fault == "classification":
        entries[DELIVERED.asset] = replace(entries[DELIVERED.asset], decision=NO)
    monkeypatch.setattr(figi_cache, "read", lambda *_: figi_cache.Catalog(DAY, entries))
    captured = (rc1_prices.Prices((DAY,), {}, {DAY: 101.}),
                rc1_actions.Capture(DAY, DAY, {"spin_offs": [action]}))
    seal = bytes(32) if fault == "receipt" else bytes.fromhex(approval.receipt)
    monkeypatch.setattr(rc1_daily, "verified_receipt", lambda *a, **kw: (captured, seal))

    label = rc1_collect.FORMATION + ("0" * 64 if fault == "formation_pin" else pin)
    # Even a self-consistent, freshly hashed replacement must fail the reconstruction.
    saved = replace(data, bill=Decimal("91.54")) if fault == "rehashed_panel" else data
    book = wealth_v3.Book.model_validate(report["book"])
    digest, payload, *_ = rc1_handover._capture(saved, book, label)
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        (PREVIOUS, True, label, digest, payload), None if fault == "seed" else (CASH,)]

    def calculate(directory, previous, cash, *, verify, evidence):
        assert (directory, previous, cash) == (tmp_path, PREVIOUS, CASH)
        assert verify and evidence is None
        summary = {"sha256": "0" * 64 if fault == "report" else pin}
        result = report | {"action_scope": None} if fault == "scope" else report
        return summary, result, data

    def prior(directory, source, first, last):
        assert (directory, source, first, last) == (tmp_path / "actions", None, DAYS[0], PREVIOUS)
        return rc1_actions.Capture(first, last, {"spin_offs": [ROW]} if fault == "already_known" else {})

    monkeypatch.setattr(rc1_cold_start, "_calculate", calculate)
    monkeypatch.setattr(rc1_cold_start, "_receipt", lambda _: "changed" if fault == "files" else report["inputs"])
    monkeypatch.setattr(rc1_actions, "capture", prior)

    def prove():
        return late.reviewed_proof(db, tmp_path / "daily", DAY, tmp_path, evidence, approval.evidence)

    if fault:
        with pytest.raises(PlanningRefused) as blocked:
            prove()
        assert blocked.value.reason == "RC1_PRIOR_ACTION_CONFLICT"
    else:
        proof = prove()
        assert proof == late.Proof(approval, digest, rc1_collect.input_digest(*captured), evidence)
        assert db.execute.call_args_list[0].args == ("SET TRANSACTION READ ONLY",)
        assert db.execute.call_args.args[1] == (PREVIOUS, digest)
        row = (PREVIOUS, True, label, digest, payload)
        check_correction(db, tmp_path, proof, captured, row)


def check_correction(db, root, proof, captured, row):
    _, state = rc1_collect.restore(db, row)
    previous = rc1_panel.History(None, state.series, state.spy)
    formation = dict(sha256=proof.review.formation, capture=proof.original.hex())
    plan = dict(formation=formation, measurement_state={"prices": {}}, action_tickers={})
    sid = str(SOURCE.asset)
    old = previous.series[SOURCE.asset]

    def apply(p=proof, plan=plan, listings=None):
        return late.correct(db, root, DAY, p, row, previous, plan, {"listings": listings or {}}, captured)

    for changed in [replace(proof, original=b"0"), replace(proof, daily=b"0"),
                    replace(proof, evidence=b"0"),
                    replace(proof, review=proof.review.model_copy(update={"receipt": "0" * 64}))]:
        with pytest.raises(PlanningRefused):
            apply(changed)
    for changed in [dict(action_tickers={sid: "A30"}), dict(measurement_state={"prices": {sid: 10}}),
                    dict(formation=formation | {"capture": "0" * 64})]:
        with pytest.raises(PlanningRefused):
            apply(plan=plan | changed)
    with pytest.raises(PlanningRefused):
        apply(listings={sid: {}})
    with pytest.raises(PlanningRefused):
        late.reviewed_proof(db, root, DAY, root, proof.evidence, "0" * 64)
    events = rc1_history.action_index(captured[1].groups)[SOURCE.ticker]
    with pytest.raises(PlanningRefused):
        rc1_history.confirm_retained(old, events)
    amended = apply()
    cut = amended.series[SOURCE.asset]
    rc1_history.confirm_retained(cut, events)
    assert all(bar is None for bar in cut.bars[:-2]) and cut.bars[-2:] == old.bars[-2:]
    assert old.bars[-3] and amended.series[DELIVERED.asset] is previous.series[DELIVERED.asset]
    record = (proof.review.evidence, proof.evidence.decode())
    rolling = state.model_copy(update={"distribution": record})
    encoded = rolling.model_dump_json()
    assert rc1_collect.Rolling.model_validate_json(encoded).distribution == record
    with pytest.raises(ValueError, match="distribution record mismatch"):
        rc1_collect.Rolling.model_validate_json(encoded.replace(record[0], "0" * 64))
