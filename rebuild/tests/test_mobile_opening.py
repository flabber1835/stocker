"""Monitor a synthetic continuation through separate, provisioned PAPER role connections."""

from datetime import timedelta
from unittest.mock import Mock

import psycopg
import pytest

from deploy import mobile
from stocker_batch import disputes, execution, paper_coordination as coord, rc1_supervised
from test_rc1_approval import OPEN, planning_source
from test_rc1_auto_open import NOW, TODAY, continuation
from test_rc1_receipt_history import installation


@pytest.mark.parametrize("stop", [False, True])
def test_progress_requires_a_matching_active_worker(installation, disposable_databases, monkeypatch, stop):
    _, state, shadow = installation
    socket = state / "socket"
    planning_source(disposable_databases, monkeypatch)
    with psycopg.connect(host=str(socket), dbname="paper", user="rc1_paper", autocommit=True,
                         application_name="fixture") as db:
        assert db.execute("SHOW is_superuser").fetchone() == ("off",)
        client, run = continuation(db, monkeypatch)
        db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s WHERE target_session=%s",
                   (NOW - timedelta(days=1), OPEN))
        db.execute("SELECT pg_advisory_lock(%s,%s)", execution.ACCOUNT_LOCK)

        def sample(now=NOW):
            view = mobile._snapshot(client.account_id, shadow.account, socket, clock=lambda: now)
            return view["fills"], view["health"][1]

        previous, healthy = sample()
        assert healthy["ok"] and len(previous) == 2
        attest = rc1_supervised._attest
        request = client.request
        seen = []

        def simulated_request(path, **options):
            if order := options.get("order"):
                seen.append(order["side"])
                assert db.execute(f"SELECT result->>'status' FROM {execution.INTENTS} WHERE client_order_id=%s",
                                  (order["client_order_id"],)).fetchone() == ("unknown",)
                assert not sample()[1]["ok"]
            return request(path, **options)

        def poll(conn, account, key, verified):
            if not verified:
                attest(conn, account, key, False)
            seen.append(verified)
            fills, check = sample()
            assert fills is None and check == dict(name="Alpaca fills", ok=True, detail="Opening in progress",
                                                  activeUntil=(NOW + timedelta(minutes=6)).isoformat())
            if not verified:
                return
            assert not sample(NOW.replace(minute=45))[1]["ok"]
            assert sample(NOW.replace(minute=44))[1]["activeUntil"] == NOW.replace(minute=45).isoformat()
            db.execute("SELECT pg_advisory_unlock(%s,%s)", execution.ACCOUNT_LOCK)
            assert not sample()[1]["ok"]
            db.execute("SELECT pg_advisory_lock(%s,%s)", execution.ACCOUNT_LOCK)
            if stop:
                raise SystemExit()
            attest(conn, account, key, True)

        monkeypatch.setattr(rc1_supervised, "_attest", poll)
        monkeypatch.setattr(client, "request", simulated_request)
        if stop:
            with pytest.raises(SystemExit):
                run()
            assert not sample()[1]["ok"]
        else:
            assert run()["status"] == "verified"
            db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s WHERE target_session=%s", (NOW, TODAY))
            assert len(sample()[0]) == 4
        assert seen == [False, "sell", "buy", True] and db.info.parameter_status("application_name") == "fixture"
    if stop:
        assert not sample()[1]["ok"]


def test_verification_during_poll_requires_one_fresh_verified_snapshot(installation, disposable_databases, monkeypatch):
    _, state, shadow = installation
    socket = state / "socket"
    planning_source(disposable_databases, monkeypatch)
    with psycopg.connect(host=str(socket), dbname="paper", user="rc1_paper", autocommit=True) as db:
        client, run = continuation(db, monkeypatch)
        assert run()["status"] == "verified"
        db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s WHERE target_session=%s",
                   (NOW - timedelta(days=1), OPEN))

        def mark(stamp):
            db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s WHERE target_session=%s", (stamp, TODAY))

        end = NOW + timedelta(seconds=2)
        verified = NOW + timedelta(seconds=1)
        reader = Mock(wraps=mobile.sources.fills)
        monkeypatch.setattr(mobile.sources, "fills", reader)

        def sample(expected_reads, healthy):
            reader.reset_mock()
            view = mobile._snapshot(client.account_id, shadow.account, socket, clock=Mock(side_effect=[NOW, end, end]))
            assert view["health"][1]["ok"] is healthy
            assert (len(view["fills"]) == 4) if healthy else view["fills"] is None
            assert view["observed"] == NOW.isoformat() and reader.call_count == expected_reads

        # Verification commits as the planning journal is being read.
        mark(verified)
        sample(2, True)
        with pytest.raises(ValueError):
            mobile._snapshot(client.account_id, shadow.account, socket,
                             clock=Mock(side_effect=[NOW, end, NOW + timedelta(seconds=90)]))
        mark(end + timedelta(seconds=1))
        sample(2, False)

        # The worker finishes between reading its approval and checking its lock.
        def completed(*args):
            mark(verified)
            return False

        mark(None)
        with monkeypatch.context() as race:
            race.setattr(mobile.sources, "_working", completed)
            sample(2, True)
            mark(None)
            verified = NOW - timedelta(seconds=1)
            sample(2, False)
        mark(None)
        sample(2, False)
        mark(end)
        with db.transaction():
            disputes.record(db, TODAY, "a" * 64, "b" * 64, {})
        sample(1, False)
