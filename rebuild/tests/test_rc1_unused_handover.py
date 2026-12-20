"""End-of-day statement proof on a first, entirely unattempted handover."""

from datetime import timedelta
import json
from unittest.mock import Mock

import psycopg
import pytest

from deploy import rc1_paper_state
from stocker_batch import execution, paper_coordination as coord, paper_morning, paper_orders, postgres
from stocker_batch import rc1_account_basis, rc1_approval, rc1_resolution, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_migration_preview import DAY, OPEN, database, environment, inputs, warm


@pytest.mark.parametrize("aligned, collision", [(False, False), (True, False), (True, True)])
def test_expired_handover_needs_full_proof_and_cannot_reopen(
        database, disposable_database, disposable_databases, environment, tmp_path, monkeypatch, aligned, collision):
    client, rows, _, _, inventory = warm(database, environment, monkeypatch, aligned=aligned, collision=collision)
    proof = inventory.model_copy(update={"mode": "handover"})
    account, digest = inputs.build(disposable_database, DAY, client, migration=proof)
    tmp_path.chmod(0o700)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "captures"))
    release = tmp_path / "migration-release.json"
    release.write_text(json.dumps(dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_V1", preview_digest=digest)))
    release.chmod(0o600)
    with psycopg.connect(disposable_databases(), autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        coord.initialize(db)
        key = rc1_approval.approve(db, client, disposable_database, DAY, account, digest)["approval_id"]
        selected = rc1_approval.load(db, client.account_id, OPEN, key)
        symbols = sorted(selected.plan.exits) + list(selected.plan.buys)
        assert len(symbols) == (0 if aligned else 22)
        release.unlink()
        fields = dict(session=str(OPEN), reference="closing statement", preview_digest=digest,
                      positions=rows["/v2/positions"], cash=str(account.cash), unattempted=symbols)

        def resolve(**changes):
            return rc1_resolution.resolve(db, client, OPEN, digest, fields | changes)

        with pytest.raises(PaperReadBlocked):
            resolve()
        now = paper_morning.utcnow() + timedelta(days=1)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
        rows["/v2/clock"]["timestamp"] = now.isoformat()
        lookup = Mock(return_value=None)
        monkeypatch.setattr(paper_orders, "lookup_order", lookup)
        with pytest.raises(PaperReadBlocked):
            resolve(cash="1")
        if symbols:
            with pytest.raises(PaperReadBlocked):
                resolve(unattempted=symbols[:-1])
            lookup.return_value = {"status": "accepted"}
            with pytest.raises(PaperReadBlocked):
                resolve()
            lookup.return_value = None
            lookup.reset_mock()
        assert resolve() == {"status": "resolved", "filled": 0}
        assert len({c.args[1] for c in lookup.call_args_list}) == len(symbols)
        assert rc1_resolution.closing(db, selected, key) == (account.cash, account.balances)
        # The next opening must not inherit the handover's dated price evidence.
        future = account.model_copy(update={"session": now.date(), "recover_from": OPEN, "migration": None,
                                            "price_session": None, "quotes": {}})
        basis, _, _ = rc1_account_basis._verified(db, future)
        assert basis["interrupted"] == bool(symbols)
        if symbols:
            assert basis["no_fills"] and basis["exits"]
            rc1_account_basis.confirm(db, future, dict(basis=basis), client)
        else:
            assert len(basis["omitted"]) == int(collision)
            from stocker_batch import rc1_fractional_history
            history = rc1_fractional_history.evidence(db, selected, key)
            assert history and set(history["remaining"].values()) == {"0"}
            ordinary = future.model_copy(update={"recover_from": None, "fractional_history": history})
            proposal = dict(account=ordinary.model_dump(mode="json"), legs=[],
                            issuer_admission=dict(previous=basis["omitted"]))
            rc1_approval.admission(db, ordinary, OPEN, proposal, client=client)
            if collision:
                with pytest.raises(PaperReadBlocked, match="ISSUER_HISTORY"):
                    rc1_approval.admission(db, ordinary, OPEN, dict(proposal, issuer_admission={}), client=client)
        with pytest.raises(PaperReadBlocked):
            resolve()
        with pytest.raises(PaperReadBlocked):
            rc1_supervised.run(db, client, "open", OPEN, digest, disposable_database)
        for table in (execution.INTENTS, coord.CLAIMS, execution.PREFLIGHT):
            assert not db.execute(f"SELECT FROM {table}").fetchall()
        rc1_paper_state.verify(db, client.account_id, database)
        assert all(not call.kwargs for call in client.request.call_args_list)
        if not symbols:
            request = selected.saved["request_id"]
            with db.transaction(force_rollback=True):
                execution.record_preflight(db, OPEN, request, dict(
                    status="no_trade", target_session=str(OPEN), plan_request_id=request,
                    plan_approval_id=key, paper_account_id=str(account.account)))
                with pytest.raises(PaperReadBlocked):
                    rc1_approval.admission(db, ordinary, OPEN, proposal, client=client)
        db.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=rc1_review - 'unused_handover'")
        with pytest.raises(PaperReadBlocked):
            tuple(rc1_resolution._cash_history(db, client.account_id, future.session))
