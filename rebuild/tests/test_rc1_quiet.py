"""Offline proof of the separate, unscheduled quiet receipt path."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from unittest.mock import Mock, patch

import pytest

from deploy import paper_host
from stocker_batch import disputes, execution, paper_coordination as coord, paper_morning, paper_open, paper_orders
from stocker_batch import rc1_approval, rc1_auto_open, rc1_paper_check as check, rc1_preview, rc1_quiet as quiet
from stocker_batch import rc1_resolution, v3_cycle
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import MANDATE, NOW, TODAY
from test_rc1_delayed_fees import fee, scenario


def prepare(db, monkeypatch, *, fees=False):
    client, history, _ = scenario(db, monkeypatch)
    late = NOW + timedelta(hours=1)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: late)
    client.timestamp = late.isoformat()
    if fees:
        history[TODAY] = [fee("REG", "-0.33"), fee("CAT")]
        client.cash -= Decimal("0.34")
    plan = dict(action_tickers={"asset": "A"}, resize_snapshot=None, shadow_book=dict(entries=[], holdings=[]))
    legs = []
    monkeypatch.setattr(v3_cycle, "approved", lambda *args: plan)
    source = ("c" * 64, "d" * 64, MANDATE.shadow, "capture")

    def proposal(account):
        body = dict(account=account.model_dump(mode="json"), session=str(TODAY), exposure="0.55",
                    request_id=source[0], plan_digest=source[1], legs=legs)
        return rc1_preview._compile(body, bind_account=False).saved

    @contextmanager
    def publication(dsn, previous, close, day, paper, shadow, *, account=None):
        assert (dsn, close, day, paper, shadow) == ("planning", OPEN, TODAY, MANDATE.paper, MANDATE.shadow)
        yield None, source, proposal(account) if account else None

    monkeypatch.setattr(check, "publication", publication)
    monkeypatch.setattr(check, "_read", lambda dsn, day, account, parent: proposal(account))
    monkeypatch.setattr(paper_open, "execute_approved", lambda *a, **kw: pytest.fail("order executor reached"))
    original = client.request

    def get(path, **kwargs):
        assert "order" not in kwargs
        return original(path, **kwargs)

    monkeypatch.setattr(client, "request", get)
    return client, plan, legs, history


def invoke(db, client, action="quiet", authorize=lambda db: MANDATE):
    return quiet.run(db, client, "planning", MANDATE, authorize, action)


def unchanged(db):
    assert not coord.find_session_approval(db, MANDATE.paper, TODAY)
    assert not db.execute(f"SELECT FROM {execution.PREFLIGHT} WHERE target_session=%s", (TODAY,)).fetchall()
    assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (2,)
    assert db.execute(f"SELECT count(*) FROM {coord.CLAIMS}").fetchone() == (2,)


@pytest.mark.parametrize("fees", [False, True])
def test_check_then_record_exact_quiet_opening(journal, monkeypatch, fees):
    client, _, _, _ = prepare(journal, monkeypatch, fees=fees)
    with monkeypatch.context() as dry:
        proof = quiet._proof

        def read_only(db, *args):
            assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
            return proof(db, *args)

        dry.setattr(quiet, "_proof", read_only)
        dry.setattr(rc1_approval, "approve", lambda *a, **kw: pytest.fail("dry run attempted approval"))
        assert invoke(journal, client, "quiet-check") == dict(status="quiet", filled=0)
    unchanged(journal)
    assert invoke(journal, client) == dict(status="verified", opening=str(TODAY), filled=0)
    key = coord.find_session_approval(journal, client.account_id, TODAY).approval_id
    selected = rc1_approval.load(journal, client.account_id, TODAY, key)
    assert rc1_resolution.closing(journal, selected, key) == (client.cash, client.held)
    account = selected.saved["proposal"]["account"]
    assert ("cash_review" in account) == fees
    assert journal.execute(f"SELECT result->>'status' FROM {execution.PREFLIGHT} "
                           "WHERE target_session=%s", (TODAY,)).fetchall() == [("no_trade",)]
    with pytest.raises(PaperReadBlocked, match="ALREADY_APPROVED"):
        invoke(journal, client)
    assert len(client.accepted) == 2


@pytest.mark.parametrize("fault", ["entry", "exit", "resize", "carry", "leg", "clock", "cash", "activity", "prior"])
def test_quiet_refuses_unproved_or_nonempty_opening(journal, monkeypatch, fault):
    client, plan, legs, history = prepare(journal, monkeypatch)
    if fault == "entry":
        plan["shadow_book"]["entries"].append({})
    if fault == "exit":
        plan["shadow_book"]["holdings"].append(dict(exit_reason="stop"))
    if fault == "resize":
        plan["resize_snapshot"] = "resize"
    if fault == "carry":
        monkeypatch.setattr(rc1_auto_open.rc1_fractional_history, "verified", lambda *a: {"remaining": {"A": "0"}})
    if fault == "leg":
        legs.append(dict(symbol="A", starting_shares="8.8", notional="100", asset_id=str(client.assets["A"])))
    if fault == "clock":
        client.timestamp = NOW.isoformat()
    if fault == "cash":
        client.cash += 1
    if fault == "activity":
        history[TODAY] = [dict(id="extra", activity_type="DIV", date=str(TODAY), net_amount="1")]
    if fault == "prior":
        journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=NULL")
    with pytest.raises(PaperReadBlocked):
        invoke(journal, client)
    unchanged(journal)


@pytest.mark.parametrize("fault", ["authority", "deadline", "late_activity", "at_commit"])
def test_guard_at_receipt_and_verification_rolls_back_approval(journal, monkeypatch, fault):
    client, _, _, history = prepare(journal, monkeypatch, fees=True)
    seen = []

    def authorize(db):
        if db.execute(f"SELECT 1 FROM {execution.PREFLIGHT} WHERE target_session=%s", (TODAY,)).fetchone():
            with check._planning_connection("planning") as source:
                assert not source.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", disputes.REVIEW_LOCK).fetchone()[0]
            seen.append(True)
            if fault == "authority":
                return None
            if fault == "at_commit" and db.execute(f"""
                SELECT 1 FROM {coord.APPROVALS} WHERE target_session=%s AND rc1_verified_at IS NOT NULL
            """, (TODAY,)).fetchone():
                return None
            if fault == "deadline":
                monkeypatch.setattr(paper_orders, "monotonic", lambda: float("inf"))
            if fault == "late_activity":
                history[TODAY].pop()
        return MANDATE

    with pytest.raises(PaperReadBlocked):
        invoke(journal, client, authorize=authorize)
    assert seen
    unchanged(journal)


def test_early_close_and_opening_window_do_not_overlap(monkeypatch):
    day = date(2026, 12, 24)
    mandate = replace(MANDATE, first=day, last=day)
    for hour, minute, allowed in [(14, 44, False), (14, 45, True), (17, 59, True), (18, 0, False)]:
        now = datetime(2026, 12, 24, hour, minute, tzinfo=timezone.utc)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
        if allowed:
            assert quiet.window(mandate)[0] == day
            with pytest.raises(PaperReadBlocked):
                rc1_auto_open.window(mandate)
        else:
            with pytest.raises(PaperReadBlocked):
                quiet.window(mandate)


@pytest.mark.parametrize("action,status", [("quiet-check", "quiet"), ("quiet", "verified")])
def test_host_routes_only_explicit_quiet_commands(monkeypatch, tmp_path, action, status):
    shadow = {"STOCKER_PLANNING_DSN": "planning", "STOCKER_RC1_DIRECTORY": "private"}
    monkeypatch.setattr(paper_host.shadow_host, "inspect", lambda *a: (shadow, "pin"))
    monkeypatch.setattr(paper_host, "_policy", lambda *a: MANDATE)
    monkeypatch.setattr(paper_host, "_settings", lambda *a: ("journal", {}))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW + timedelta(hours=1))
    start = Mock(return_value=dict(status=status, filled=0))
    monkeypatch.setattr(paper_orders, "run_paper_session", start)
    with patch.dict(os.environ):
        assert paper_host.main([action, "revision", str(tmp_path), "pin"]) == 0
        assert paper_host.main(["run", "revision", str(tmp_path), "pin"]) == 1
    start.assert_called_once()
    assert start.call_args.args[1] is quiet.run and start.call_args.args[-1] == action
    assert start.call_args.kwargs == dict(supervised=True, wait_for_lock=False)
