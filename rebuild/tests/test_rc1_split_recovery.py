"""A confirmed split before the last verified opening survives a later interruption."""

from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_account_basis, rc1_approval, rc1_collect, rc1_preview, rc1_resolution, rc1_targets
from stocker_batch.planning import PlanningRefused
from test_rc1_catchup import FIRST, context, preview
from test_rc1_targets import A, BILL, N
from v3_cycle_case import CLOSE, PRIOR

REPLACEMENT = UUID(int=37)


def scenario(monkeypatch, *, remap=A, since=FIRST, targets=("1", "0", "0")):
    resolver = rc1_targets._identities
    db, basis, plans, records = context(monkeypatch, targets)
    monkeypatch.setattr(rc1_targets, "_identities", resolver)
    entries, series, assets = {}, {}, {"BIL": BILL}
    for sid, name in [(A, "A"), (N, "N")]:
        key = REPLACEMENT if sid == remap else sid
        assets[name] = key
        asset = SimpleNamespace(asset_id=key, ticker=name)
        entries[key] = SimpleNamespace(asset=asset, decision=SimpleNamespace(status="eligible"), since=since)
        series[key] = SimpleNamespace(asset=asset, valid_through=CLOSE, valid_from=FIRST,
                                      permanent_id=sid if key != sid else None)
    monkeypatch.setattr(rc1_collect, "latest", lambda _: (CLOSE, None, None, b""))
    monkeypatch.setattr(rc1_collect, "restore", lambda *_: (SimpleNamespace(entries=entries),
                                                          SimpleNamespace(series=series)))
    return db, basis, plans, records, assets


def interrupted_basis(monkeypatch, proposal):
    """Read the frozen approval after a reviewed unsent sale left the whole position."""
    selected = rc1_preview._compile(proposal, bind_account=False)
    previous = rc1_targets.Account.model_validate(proposal["account"])
    day = previous.session
    current = previous.model_copy(update=dict(recover_from=day, session=day + timedelta(days=1)))
    review = dict(unsent={"security_id": "A"}, unattempted={"purchase": "BIL"})
    db = Mock()
    db.execute.side_effect = [SimpleNamespace(fetchone=lambda: (day, "key", review)),
                              SimpleNamespace(fetchone=lambda: None), []]
    with monkeypatch.context() as history:
        history.setattr(rc1_account_basis.coord, "dedicated", lambda _: True)
        history.setattr(rc1_account_basis.disputes, "paper_held", lambda *_: False)
        history.setattr(rc1_approval, "pending", lambda _: [])
        history.setattr(rc1_approval, "load", lambda *_: selected)
        history.setattr(rc1_resolution, "closing", lambda *_: (previous.cash, previous.balances))
        return rc1_account_basis._verified(db, current)[0]


@pytest.mark.parametrize("obsolete", [False, True])
def test_recovery_binds_preexisting_split_and_retries_an_obsolete_sale(monkeypatch, obsolete):
    db, basis, plans, _, assets = scenario(monkeypatch)
    if obsolete:
        plans[-1]["shadow_book"]["holdings"] = []
        plans[-1]["action_tickers"] = {str(N): "N"}
    proposal = preview(db, assets=assets)
    sale, bill = proposal["legs"]
    assert sale == dict(symbol="A", asset_id=str(REPLACEMENT), starting_shares="16", shares="16", retain="0")
    assert bill["notional"] == "2000" and bill["symbol"] == "BIL"
    with pytest.raises(PlanningRefused):
        preview(db, assets=assets | {"A": A})
    interrupted = interrupted_basis(monkeypatch, proposal)
    assert interrupted["exits"] == {str(REPLACEMENT): "A"}
    basis.update(interrupted=True, exits=interrupted["exits"])
    if obsolete:
        for item in plans:
            item["shadow_book"]["holdings"] = []
            item["action_tickers"] = {str(N): "N"}
        with pytest.raises(PlanningRefused):
            preview(db, assets=assets)
        basis["obsolete_security_ids"] = {str(REPLACEMENT): str(N)}
        with pytest.raises(PlanningRefused):
            preview(db, assets=assets)
        basis["obsolete_security_ids"] = interrupted["obsolete_security_ids"]
        assert basis["obsolete_security_ids"] == {str(REPLACEMENT): str(A)}
    assert preview(db, assets=assets)["legs"][0] == sale


@pytest.mark.parametrize("remap", [A, N])
def test_reductions_allow_old_split_on_held_or_unrelated_name(monkeypatch, remap):
    db, basis, _, records, assets = scenario(monkeypatch, remap=remap, targets=("1", "1", "0.55"))
    records.pop(0)
    basis.update(request_id="1")
    proposal = preview(db, assets=assets, recover_from=None, reduce_only=True)
    assert proposal["legs"] == [dict(symbol="A", asset_id=str(assets["A"]), starting_shares="16",
                                     shares="7.2", retain="8.8")]
    assert proposal["deferred_buys"][0]["asset_id"] == str(assets["N"])
    with pytest.raises(PlanningRefused):
        preview(db, assets=assets | {"A": UUID(int=41)}, recover_from=None, reduce_only=True)


@pytest.mark.parametrize("reduce_only", [False, True])
@pytest.mark.parametrize("fault", ["interval", "event"])
def test_new_identity_or_split_during_the_gap_still_blocks(monkeypatch, reduce_only, fault):
    since = (CLOSE if reduce_only else PRIOR) if fault == "interval" else FIRST
    db, basis, _, records, assets = scenario(monkeypatch, since=since, targets=("1", "1", "0"))
    if reduce_only:
        records.pop(0)
        basis.update(request_id="1")
    if fault == "event":
        snapshot = json.loads(records[-1][-1])
        snapshot["market"]["events"] = [dict(kind="split")]
        records[-1][-1] = json.dumps(snapshot)
    with pytest.raises(PlanningRefused):
        preview(db, assets=assets, reduce_only=reduce_only, recover_from=None if reduce_only else str(PRIOR))


def test_omission_uses_broker_identity_but_excludes_the_permanent_key(monkeypatch):
    db, basis, plans, _, assets = scenario(monkeypatch, targets=("1", "1", "1"))
    for plan in plans:
        plan["shadow_book"]["entries"] = []
        plan["action_tickers"] = {str(A): "A"}
    basis["omitted"] = {"A": str(REPLACEMENT)}
    del assets["N"]
    p = preview(db, balances={}, assets=assets, quotes={"A": "100", "BIL": "100"})
    assert not p["legs"]
    assert p["issuer_admission"]["omitted"] == basis["omitted"]
    basis["omitted"]["A"] = str(A)
    with pytest.raises(PlanningRefused):
        preview(db, balances={}, assets=assets, quotes={"A": "100", "BIL": "100"})
