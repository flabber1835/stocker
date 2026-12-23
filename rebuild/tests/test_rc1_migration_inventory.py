from datetime import date
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import postgres, rc1_migration as migration, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused

CLOSE = date(2026, 12, 18)
DAY = date(2026, 12, 21)
PAPER, SIM, BILL, STOCK = [UUID(int=i) for i in range(1, 5)]
PLAN = dict(close_session=str(CLOSE), target_session=str(DAY), action_account=str(SIM), source="historical",
            formation={"sha256": "a"*64}, resize_snapshot="snapshot")


def inventory(mode="rehearsal"):
    return migration.Inventory(mode=mode, close=str(CLOSE), paper=PAPER, shadow=SIM, bill=BILL,
                               formation_sha256="a"*64, activity_sha256=sha256(postgres.canonical_json([])).hexdigest(),
                               prior_equity="100", cash="11", positions={"A": dict(asset_id=STOCK, shares="1.25")})


def test_equity_precision_does_not_extend_to_shares_or_quotes():
    fields = inventory().model_dump(mode="json")
    value = "1.1234567891"
    with pytest.raises(ValueError):
        migration.Inventory.model_validate(fields | {"positions": {"A": dict(asset_id=STOCK, shares=value)}})
    account = dict(account=PAPER, session=str(DAY), cash="11", prior_equity=value,
                   assets={"A": STOCK}, balances={"A": "1"}, quotes={"A": "1"})
    rc1_targets.Account.model_validate(account)
    for field in ("balances", "quotes"):
        with pytest.raises(ValueError):
            rc1_targets.Account.model_validate(account | {field: {"A": value}})


def test_inventory_requires_exact_scope_and_formation():
    proof = inventory()
    account = rc1_targets.Account(account=PAPER, session=str(DAY), cash="11", prior_equity="100",
                                  assets={"A": STOCK, "BIL": BILL}, balances={"A": "1.25"},
                                  quotes={"A": "75", "BIL": "100"})
    proof.confirm(PLAN, account)
    for update in (dict(source="synthetic"), dict(action_parent="older"), dict(action_account=str(PAPER)),
                   dict(formation={}), dict(resize_snapshot=None), dict(close_session="2026-12-17")):
        with pytest.raises(PlanningRefused):
            proof.confirm(PLAN | update, account)
    for update in (dict(prior_equity="101"), dict(cash="10"), dict(recover_from=str(CLOSE)),
                   dict(reduce_only=True), dict(account=SIM), dict(quotes={"BIL": "100"}),
                   dict(assets={"A": STOCK, "BIL": PAPER}), dict(assets={"A": SIM, "BIL": BILL}),
                   dict(balances={}), dict(balances={"A": "1.250000001"}), dict(balances={"A": "1.25", "BIL": "1"})):
        with pytest.raises(PlanningRefused):
            proof.confirm(PLAN, rc1_targets.Account.model_validate(account.model_dump(mode="json") | update))


def test_fresh_activity_requires_matching_close_and_quiet_weekend(monkeypatch):
    proof = inventory()
    client = Mock(account_id=PAPER)
    read = Mock(return_value=([], ()))
    monkeypatch.setattr(migration.v3_broker, "activity_history", read)
    proof.history(client, DAY)
    assert [c.args[1].day for c in read.call_args_list] == [18, 19, 20]
    for changes in [([{"id": "new"}], (1,))], [([], ()), ([], ()), ([{}], (1,))]:
        read.side_effect = changes
        with pytest.raises(PaperReadBlocked, match="MIGRATION_HISTORY"):
            proof.history(client, DAY)
    with pytest.raises(PaperReadBlocked):
        proof.history(client, date(2026, 12, 22))
    with pytest.raises(PaperReadBlocked):
        proof.history(Mock(account_id=SIM), DAY)


def test_release_cannot_promote_rehearsal_or_another_proposal(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "captures"))
    proof = inventory("handover")
    digest = "c" * 64
    with pytest.raises(PaperReadBlocked):
        proof.released(digest)
    path = tmp_path / "migration-release.json"
    path.write_text(json.dumps(dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_V1", preview_digest=digest)))
    path.chmod(0o600)
    proof.released(digest)
    with pytest.raises(PaperReadBlocked):
        inventory().released(digest)
    with pytest.raises(PaperReadBlocked):
        proof.released("d" * 64)
    path.chmod(0o644)
    with pytest.raises(PaperReadBlocked):
        proof.released(digest)
    path.chmod(0o600)
    path.write_text(json.dumps(dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_V1", preview_digest="wrong")))
    with pytest.raises(PaperReadBlocked):
        proof.released("wrong")
