"""Current instructions after an absence must be derived from a continuous history."""

from datetime import date
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import rc1_account_basis, rc1_approval, rc1_catchup, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_targets import A, N, account, projection
from v3_cycle_case import PRIOR, CLOSE

FIRST = date(2026, 7, 16)


def context(monkeypatch, targets=("1", "0", "1")):
    basis = dict(request_id="0", plan_digest="d", exposure=targets[0], interrupted=False,
                 resizing=None, reduced=False, unfinished={}, omitted={}, exits={}, no_fills=False)
    days = FIRST, PRIOR, CLOSE
    plans = [projection(target, targets[max(0, i - 1)]) | dict(
        source="historical", action_parent=str(i - 1), action_account=str(UUID(int=20)),
        measurement_state={"session": str(day)}, close_session=str(day))
             for i, (day, target) in enumerate(zip(days, targets))]
    snapshot = json.loads(projection(".55")["resize_snapshot"])
    records = [[day, str(i), "d", UUID(int=20),
                json.dumps(snapshot | dict(prior_request_id=str(i - 1), prior_digest="d"))]
               for i, day in enumerate(days)]
    db = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchall=lambda: records, fetchone=lambda: ("2", "d", b"")))
    monkeypatch.setattr(rc1_catchup.disputes, "held", lambda *a: False)
    monkeypatch.setattr(rc1_catchup.v3_cycle, "approved", lambda db, day, key, digest: plans[int(key)])
    monkeypatch.setattr(rc1_account_basis, "read", lambda a: basis)
    monkeypatch.setattr(rc1_targets, "_identities", lambda *a, **kw: {str(s): str(s) for s in (A, N)})
    return db, basis, plans, records


def preview(db, **changes):
    actual = account(**({"recover_from": str(PRIOR)} | changes))
    return rc1_targets._propose(db, CLOSE, actual, require_panel=True)[0]


def test_reversed_controller_does_not_churn_continuing_lots(monkeypatch):
    db, basis, plans, _ = context(monkeypatch)
    for plan in plans:
        plan["shadow_book"]["entries"] = []
        plan["action_tickers"] = {str(A): "A"}
    a = account()
    proposal = preview(db, assets={"A": A, "BIL": a.assets["BIL"]}, quotes={"A": "210", "BIL": "100"})
    assert proposal["legs"] == [] and not proposal["recovery_resize"]
    assert proposal["basis"] == basis
    assert "recover_from" not in a.model_dump(mode="json")
    with pytest.raises(PlanningRefused):
        rc1_targets.propose(db, CLOSE, account(recover_from=str(PRIOR)))


def test_interrupted_unfilled_defense_reverses_without_turnover(monkeypatch):
    db, basis, plans, records = context(monkeypatch)
    records.pop(0)
    basis.update(request_id="1", exposure="0", interrupted=True, no_fills=True,
                 exits={str(A): "A"}, unfinished={"BIL": "2000"})
    for plan in plans:
        plan["shadow_book"]["entries"] = []
        plan["action_tickers"] = {str(A): "A"}
    fields = dict(recover_from=str(CLOSE), assets={"A": A, "BIL": account().assets["BIL"]},
                  quotes={"A": "80", "BIL": "100"})
    result = preview(db, **fields)
    assert not result["recovery_resize"] and result["legs"] == []
    assert result["implemented_exposure"] == "1"
    basis.update(resizing=True, inherited="1")
    assert preview(db, **fields)["legs"] == []
    basis.update(inherited=None)
    assert preview(db, **fields)["recovery_resize"]
    basis.update(no_fills=False)
    assert preview(db, **fields)["recovery_resize"]


def test_repair_of_incomplete_exit_remembers_the_obsolete_security(monkeypatch):
    db, basis, plans, _ = context(monkeypatch, ("0", "0", "0"))
    basis.update(interrupted=True, resizing=True, exits={str(A): "A"})
    for plan in plans:
        plan["shadow_book"]["holdings"] = []
        plan["action_tickers"] = {str(N): "N"}
    assert preview(db)["legs"][0]["shares"] == "16"
    plans[1]["shadow_book"]["holdings"] = projection("0")["shadow_book"]["holdings"]
    plans[1]["action_tickers"] = projection("0")["action_tickers"]
    with pytest.raises(PlanningRefused):
        preview(db)


def test_missed_defense_uses_latest_exposure_once(monkeypatch):
    db, _, _, _ = context(monkeypatch, ("1", "0", "0"))
    p = preview(db)
    assert p["recovery_resize"] and p["funding"]
    assert p["legs"] == rc1_targets._size(projection("0"), account())


def test_obsolete_holding_keeps_its_own_verified_identity(monkeypatch):
    db, _, plans, _ = context(monkeypatch, ("1", "0", "0"))
    plans[-1]["shadow_book"]["holdings"] = []
    plans[-1]["action_tickers"] = {str(N): "N"}
    p = preview(db)
    assert p["legs"][0]["asset_id"] == str(A) and p["legs"][0]["shares"] == "16"
    with pytest.raises(PlanningRefused):
        preview(db, assets=account().assets | {"A": UUID(int=99)})


def test_partial_ordinary_admission_is_capped_even_after_repeated_repair(monkeypatch):
    db, basis, plans, records = context(monkeypatch, ("1", "1", "1"))
    records.pop(0)
    basis.update(request_id="1")
    for plan in plans:
        plan["shadow_book"]["entries"] = []
        plan["action_tickers"] = {str(A): "A"}
    fields = dict(recover_from=str(CLOSE), assets={"A": A, "BIL": account().assets["BIL"]},
                  quotes={"A": "100", "BIL": "100"}, balances={"A": "1"})
    with pytest.raises(PlanningRefused):
        preview(db, **fields)
    basis.update(interrupted=True, unfinished={"A": "4.95"}, resizing=False)
    assert preview(db, **fields)["legs"][0]["notional"] == "4.95"
    basis.update(resizing=True)
    assert preview(db, **fields)["recovery_resize"]


@pytest.mark.parametrize("error", ["parent", "digest", "baseline", "gap", "dispute", "issuer", "reentry", "split", "deferred"])
def test_refuse_unproven_paths(monkeypatch, error):
    db, basis, plans, records = context(monkeypatch, ("1", "0", "0"))
    if error == "parent":
        plans[1]["action_parent"] = "other"
    elif error == "digest":
        records[1][-1] = json.dumps(json.loads(records[1][-1]) | dict(prior_digest="wrong"))
    elif error == "baseline":
        basis["plan_digest"] = "alien"
    elif error == "gap":
        records.pop(1)
    elif error == "dispute":
        monkeypatch.setattr(rc1_catchup.disputes, "held", lambda *a: True)
    elif error == "issuer":
        plans[1]["shadow_book"]["holdings"][0]["issuer_id"] = "another"
    elif error == "reentry":
        plans[1]["shadow_book"]["holdings"] = []
    elif error == "split":
        records[1][-1] = json.dumps(json.loads(records[1][-1]) | dict(market=dict(events=[dict(kind="split")])))
    else:
        plans[1]["deferred"] = [{}]
    with pytest.raises(PlanningRefused):
        preview(db)


@pytest.mark.parametrize("row", [(PRIOR, None, None), (CLOSE, dict(terminal={"status": "partial"}), None),
                                  (CLOSE, None, "true"), (CLOSE, dict(unattempted={"one": "A"}), None)])
def test_ordinary_supervision_cannot_skip_repair(row):
    db = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: row))
    a = account()
    with pytest.raises(PaperReadBlocked, match="RECOVERY_REQUIRED"):
        rc1_approval.admission(db, a, CLOSE, dict(legs=[], account=a.model_dump(mode="json")))
