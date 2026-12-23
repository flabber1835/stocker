"""Private disposable journals. No order transport is available."""

from datetime import datetime, timedelta
import json

import psycopg
import pytest

from deploy import rc1_paper_state
from stocker_batch import execution, paper_coordination, paper_open, paper_orders, paper_sell, postgres
from stocker_batch import rc1_alignment, rc1_approval, rc1_auto_open, rc1_budget, rc1_migration, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar, PlanningRefused
from test_rc1_migration_preview import database, environment, warm, inputs, DAY, OPEN, SIM
from test_rc1_paper_inputs import broker


@pytest.mark.parametrize("aligned, outside, late", [
    (True, False, False), (False, False, False), (False, True, False),
    (True, False, True), (False, True, True),
])
def test_exclusive_first_opening_under_real_lock_without_order_transport(
        database, disposable_database, disposable_databases, environment, tmp_path, monkeypatch, aligned, outside, late):
    planning, journal = disposable_database, disposable_databases()
    assert planning != journal
    with psycopg.connect(journal, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)
    client, rows, closes, _, proof = warm(database, environment, monkeypatch, aligned=aligned, outside=outside)
    if aligned or outside:
        rows["/v2/account"]["last_equity"] = "125000.01234567891"
        proof = rc1_migration.Inventory.model_validate(
            proof.model_dump(mode="json") | {"prior_equity": rows["/v2/account"]["last_equity"]})
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    tmp_path.chmod(0o700)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "captures"))
    release = tmp_path / "migration-release.json"

    def require_intact_panel(action):
        # Damage the source bytes without changing the published digest.
        payload, = database.execute("SELECT payload FROM stocker_rebuild.rc1_panel").fetchone()
        database.execute("UPDATE stocker_rebuild.rc1_panel SET payload=%s", (payload + b" ",))
        try:
            with pytest.raises(PlanningRefused) as blocked:
                action()
            assert blocked.value.reason == "RC1_COLLECTION_CONFLICT"
        finally:
            database.execute("UPDATE stocker_rebuild.rc1_panel SET payload=%s", (payload,))

    def locked(db, paper):
        account = rows["/v2/account"]
        if not aligned:
            for field, value in (("multiplier", "2"), ("buying_power", "0"),
                                 ("trade_suspended_by_user", True), ("trade_suspended_by_user", "false")):
                with monkeypatch.context() as invalid:
                    invalid.setitem(account, field, value)
                    with pytest.raises(PaperReadBlocked):
                        inputs.build(planning, DAY, paper, migration=proof)
            for field in ("buying_power", "multiplier", "trade_suspended_by_user"):
                with monkeypatch.context() as missing:
                    missing.delitem(account, field)
                    with pytest.raises(PaperReadBlocked):
                        inputs.build(planning, DAY, paper, migration=proof)
        rehearsal, key = inputs.build(planning, DAY, paper, migration=proof)
        with pytest.raises(PlanningRefused, match="rehearsal"):
            rc1_approval.approve(db, paper, planning, DAY, rehearsal, key)
        if late:
            stamp = closing_calendar(OPEN).session_open(OPEN).to_pydatetime() + timedelta(hours=1)

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return stamp.astimezone(tz)

            monkeypatch.setattr(inputs.v3_broker, "datetime", Clock)
            monkeypatch.setattr(inputs.paper_morning, "utcnow", lambda: stamp)
            rows["/v2/clock"]["timestamp"] = stamp.isoformat()
            with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
                inputs.build(planning, DAY, paper, migration=proof)
        current, digest = inputs.build(planning, DAY, paper, migration=proof.model_copy(update={"mode": "handover"}))
        assert key != digest and current.quotes == closes

        def approve():
            return rc1_approval.approve(db, paper, planning, DAY, current, digest)

        def opening():
            return rc1_supervised.run(db, paper, "open", OPEN, digest, planning)

        with pytest.raises(PaperReadBlocked, match="NOT_RELEASED"):
            approve()
        assert not db.execute(f"SELECT FROM {paper_coordination.APPROVALS}").fetchall()
        release.write_text(json.dumps(dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_V1", preview_digest=digest)))
        release.chmod(0o600)
        if late:
            with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
                approve()
            permit = dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_LATE_V2", preview_digest=digest,
                          start_utc=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
            release.write_text(json.dumps(permit))
            with monkeypatch.context() as skew:
                skew.setitem(rows["/v2/clock"], "timestamp", (stamp - timedelta(seconds=1)).isoformat())
                with pytest.raises(PaperReadBlocked, match="NOT_OPEN_FOR_SESSION"):
                    approve()
            assert not db.execute(f"SELECT FROM {execution.PAPER_ACCOUNT}").fetchall()
            # The broker is 59 seconds ahead. The insert consumes its last second.
            with monkeypatch.context() as slowed:
                original = paper_coordination.approve
                elapsed = 0

                def slow_commit(*args):
                    nonlocal elapsed
                    result = original(*args)
                    elapsed += 2
                    return result

                stamp += timedelta(minutes=14)
                slowed.setattr(paper_orders, "monotonic", lambda: elapsed)
                slowed.setattr(paper_coordination, "approve", slow_commit)
                slowed.setitem(rows["/v2/clock"], "timestamp", (stamp + timedelta(seconds=59)).isoformat())
                with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
                    approve()
                stamp -= timedelta(minutes=14)
                assert elapsed == 2
                assert not db.execute(f"SELECT FROM {execution.PAPER_ACCOUNT}").fetchall()
                assert not db.execute(f"SELECT FROM {paper_coordination.APPROVALS}").fetchall()
        require_intact_panel(approve)
        if aligned:
            # A binding cannot exist on its own, even on a reserved journal.
            with db.transaction(force_rollback=True):
                assert paper_coordination.reserve_rc1(db)
                db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
                with pytest.raises(PaperReadBlocked, match="JOURNAL_IN_USE"):
                    approve()
        else:
            # A slow write can finish outside the window despite valid earlier reads.
            original = paper_coordination.approve
            with monkeypatch.context() as step:
                def delayed(*args):
                    key = original(*args)
                    end = closing_calendar(OPEN).session_close(OPEN).to_pydatetime()
                    step.setattr(rc1_supervised.paper_morning, "utcnow", lambda: end)
                    return key

                step.setattr(paper_coordination, "approve", delayed)
                with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
                    approve()
        for table in (execution.PAPER_ACCOUNT, postgres.TABLE, paper_coordination.APPROVALS):
            assert not db.execute(f"SELECT FROM {table}").fetchall()
        if not aligned:
            with monkeypatch.context() as changed:
                changed.setitem(account, "multiplier", "2")
                with pytest.raises(PaperReadBlocked, match="BUYING_POWER_INVALID"):
                    approve()
            assert not db.execute(f"SELECT FROM {paper_coordination.APPROVALS}").fetchall()
        approved = approve()
        assert approved["status"] == "approved" and approve() == approved
        selected = rc1_approval.load(db, client.account_id, OPEN, approved["approval_id"])
        proposal = selected.saved["proposal"]
        saved = proposal["account"]
        assert saved["prior_equity"] == saved["migration"]["prior_equity"] == account["last_equity"]
        plan = inputs.v3_cycle.approved(database, OPEN, proposal["request_id"], proposal["plan_digest"])
        with pytest.raises(rc1_alignment.Incomplete, match="OPENING_MARKS_MISSING"):
            rc1_alignment._prices(database, current, plan, proposal, SIM)
        release.chmod(0o644)
        with pytest.raises(PaperReadBlocked, match="NOT_RELEASED"):
            opening()
        release.chmod(0o600)
        require_intact_panel(opening)
        if not aligned:
            assert len(proposal["legs"]) == 22
            with monkeypatch.context() as changed:
                changed.setitem(account, "buying_power", "0")
                outcome = opening()
                assert outcome["status"] == "blocked" and outcome["reason"] == "RC1_BUYING_POWER_INVALID"
                assert not db.execute(f"SELECT FROM {execution.INTENTS}").fetchall()
                assert not db.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall()
            with monkeypatch.context() as limit:
                limit.setattr(rc1_budget, "LIMIT", 1)
                with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
                    opening()

            # Exercise the real first sale right through its last position read.
            position = paper_sell.position_shares

            def withdraw_during_read(*args):
                shares = position(*args)
                release.chmod(0o644)
                return shares

            with monkeypatch.context() as step:
                step.setattr(paper_orders, "lookup_order", lambda *_: None)
                step.setattr(paper_sell, "position_shares", withdraw_during_read)
                outcome = opening()
                assert outcome["status"] == "blocked" and outcome["reason"] == "RC1_MIGRATION_NOT_RELEASED"
                assert not db.execute(f"SELECT FROM {execution.INTENTS}").fetchall()
                assert not db.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall()
            release.chmod(0o600)

            def withdraw(connection, guarded, *args, **kwargs):
                assert isinstance(guarded, paper_orders.GuardedClient) and guarded.poll
                if late:
                    assert isinstance(guarded, paper_orders.LateHandoverClient)
                    opened = closing_calendar(OPEN).session_open(OPEN).to_pydatetime()
                    inputs._check_clock(guarded, OPEN, opened, resize=True)
                    changed = (stamp - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    release.write_text(json.dumps(permit | {"start_utc": changed}))
                    with pytest.raises(PaperReadBlocked, match="NOT_RELEASED"):
                        guarded.guard()
                    release.write_text(json.dumps(permit))
                # A definite acknowledgement can finish without restarting the
                # handover. Only read calls are available in this fixture.
                waits, lookups = [], []
                ack = dict(status="unknown", reason="RECONCILIATION_REQUIRED", broker_order_id="one",
                           broker_status="accepted", client_order_id="first")
                with monkeypatch.context() as check:
                    check.setattr(paper_orders, "sleep", waits.append)
                    check.setattr(paper_orders, "lookup_order", lambda _, oid: lookups.append(oid) or "filled")
                    assert paper_orders.confirm_acknowledged(
                        guarded, kwargs["submission_deadline"], ack,
                        lambda saved, raw: dict(status="reconciled", evidence=raw)
                    ) == dict(status="reconciled", evidence="filled")
                assert waits == [1] and lookups == ["first"]
                release.unlink()
                paper_orders.submit_order(guarded, kwargs["submission_deadline"], {})
                pytest.fail("withdrawal must precede transport")

            monkeypatch.setattr(paper_open, "execute_approved", withdraw)
            with pytest.raises(PaperReadBlocked, match="NOT_RELEASED"):
                opening()
            assert paper.opening_budget is None
            return
        assert proposal["legs"] == []
        # A release can be withdrawn while the quiet receipt is waiting to be written.
        record = paper_open.record_preflight

        def withdraw_at_insert(*args):
            record(*args)
            release.chmod(0o644)

        with monkeypatch.context() as step:
            step.setattr(paper_open, "record_preflight", withdraw_at_insert)
            outcome = opening()
            assert outcome["status"] == "blocked" and outcome["reason"] == "RC1_MIGRATION_NOT_RELEASED"
        assert not db.execute(f"SELECT FROM {execution.PREFLIGHT}").fetchall()
        assert db.execute(f"SELECT rc1_verified_at FROM {paper_coordination.APPROVALS}").fetchall() == [(None,)]
        release.chmod(0o600)
        assert opening()["status"] == "verified"
        report = rc1_alignment.report(journal, planning, OPEN, OPEN)
        assert report["status"] == "incomplete" and report["sessions"][0]["reason"] == "OPENING_MARKS_MISSING"
        with pytest.raises(PaperReadBlocked, match="JOURNAL_IN_USE"):
            opening()
        release.unlink()
        assert rc1_supervised.run(db, paper, "verify", OPEN, digest)["filled"] == 0
        assert db.execute(f"SELECT result->>'status' FROM {execution.PREFLIGHT}").fetchall() == [("no_trade",)]
        next_day = closing_calendar(OPEN).next_session(OPEN).date()
        next_client, next_rows, _ = broker(monkeypatch, next_day, current.assets, cash=str(current.cash),
                                          balances={s: str(q) for s, q in current.balances.items()})
        next_rows[f"/v2/account/activities?date={OPEN}&page_size=100"] = []
        policy = rc1_auto_open.Mandate(paper.account_id, SIM, proof.bill, next_day, next_day)
        previous = rc1_auto_open._previous(db, next_client, planning, policy, next_day, OPEN)
        assert previous.cash == current.cash and len(previous.positions) == 20
        next_rows["/v2/positions"].pop()
        with pytest.raises(PaperReadBlocked):
            rc1_auto_open._previous(db, next_client, planning, policy, next_day, OPEN)

    paper_orders.run_paper_session(journal, locked, supervised=True)
    assert all(not c.kwargs and len(c.args) == 1 for c in client.request.call_args_list)
    with psycopg.connect(journal) as db:
        assert not db.execute(f"SELECT FROM {execution.INTENTS}").fetchall()
        assert not db.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall()
        rc1_paper_state.verify(db, client.account_id, database)
