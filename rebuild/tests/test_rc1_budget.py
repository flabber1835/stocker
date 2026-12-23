from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import UUID

import pytest

from stocker_batch import disputes, execution, paper_buy, paper_coordination, paper_orders, paper_sell, rc1_budget
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from test_rc1_approval import journal
from test_rc1_auto_open import MANDATE, continuation


def test_reserve_before_first_dispatch(monkeypatch, journal):
    client, run = continuation(journal, monkeypatch)
    monkeypatch.setattr(rc1_budget, "LIMIT", 11 + 9 + 6 - 1)
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        run()
    assert len(client.accepted) == 2  # supervised predecessor only
    assert client.opening_budget is None


@pytest.mark.parametrize("side", ["sale", "buy"])
def test_exhausted_after_final_read_leaves_no_claim(monkeypatch, journal, side):
    client, run = continuation(journal, monkeypatch)
    module, name = ((paper_sell, "position_shares") if side == "sale" else (paper_buy, "check_new_order"))
    read = getattr(module, name)

    def exhaust(*args, **kwargs):
        value = read(*args, **kwargs)
        client.opening_budget.calls = rc1_budget.LIMIT
        return value

    monkeypatch.setattr(module, name, exhaust)
    result = run()
    assert result["status"] == "blocked" and result["reason"] == "RC1_OPENING_BUDGET_EXHAUSTED"
    expected = 2 if side == "sale" else 3
    assert len(client.accepted) == expected
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == expected


@pytest.mark.parametrize("side", ["sale", "buy"])
def test_withdrawal_during_lock_wait_leaves_no_claim(monkeypatch, journal, side):
    client, run = continuation(journal, monkeypatch)
    dispatch = disputes.dispatch
    permission = Mock(return_value=MANDATE)
    expected = 2 if side == "sale" else 3

    @contextmanager
    def withdraw(*args, **kwargs):
        with dispatch(*args, **kwargs) as held:
            if len(client.accepted) == expected:
                permission.return_value = None
            yield held

    monkeypatch.setattr(disputes, "dispatch", withdraw)
    result = run(authorize=permission)
    assert result["status"] == "blocked" and result["reason"] == "RC1_AUTOMATION_HELD"
    assert len(client.accepted) == expected
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == expected


def test_restart_reserves_only_unfinished_legs_and_final_observation(monkeypatch):
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    plan = SimpleNamespace(exits=range(21), buys=range(20))
    budget = rc1_budget.OpeningBudget()
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        budget.check(plan, 100)
    budget.check(plan, 100, completed=40)
    for done, remaining in ((1, 20*8 + 20*7 + 6), (21, 20*7 + 6), (40, 13), (41, 6)):
        budget.calls = rc1_budget.LIMIT - remaining
        budget.check(plan, 780, completed=done)
        budget.charge()
        with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
            budget.check(plan, 780, completed=done)
    for invalid in (-1, 42):
        with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
            rc1_budget.OpeningBudget().check(plan, 780, completed=invalid)


def test_funded_restart_retains_final_observation_and_confirmation(monkeypatch):
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    plan = SimpleNamespace(exits=range(2), buys=range(20))
    budget = rc1_budget.OpeningBudget()
    budget.check(plan, 60, completed=2, funded_buys=1, reserve_confirmation=True)
    with pytest.raises(PaperReadBlocked):
        budget.check(plan, 18.5, completed=2, funded_buys=1, reserve_confirmation=True)
    with pytest.raises(PaperReadBlocked):
        budget.check(plan, 13, completed=2, funded_buys=0)
    for done, funded in ((1, 1), (4, 1), (2, 21), (2, -1), (2, True), (None, 1)):
        with pytest.raises(PaperReadBlocked):
            budget.check(plan, 840, completed=done, funded_buys=funded)
    with pytest.raises(PaperReadBlocked):
        budget.check(plan, 840, completed=2, fractional=True, funded_buys=1)


def test_reserve_cent_verification_for_each_remaining_purchase(monkeypatch):
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    budget = rc1_budget.OpeningBudget()
    plan = SimpleNamespace(exits=range(21), buys=range(20))
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        budget.check(plan, 840, fractional=True, reserve_confirmation=True)
    budget.calls = rc1_budget.LIMIT - (2 * 15 + 6)
    budget.check(plan, 840, completed=39, funded_buys=20)
    budget.charge()
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        budget.check(plan, 840, completed=39, funded_buys=20)
    budget.calls = rc1_budget.LIMIT - 21
    budget.check(plan, 840, completed=40, funded_buys=20)
    for _ in range(6):
        budget.charge()
    budget.before_fractional_buy(840)
    budget.charge()
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        budget.before_fractional_buy(840)


def test_no_new_claim_without_room_to_verify_debit(monkeypatch, journal):
    from test_rc1_posted_open import OPEN, prepare
    from stocker_batch import rc1_supervised

    broker, digest = prepare(monkeypatch, journal, "202", "101", "101")
    check = paper_buy.check_new_order

    def almost_spent(*args, **kwargs):
        deadline = check(*args, **kwargs)
        broker.opening_budget.calls = rc1_budget.LIMIT - 14
        return deadline

    monkeypatch.setattr(paper_buy, "check_new_order", almost_spent)
    with rc1_budget.limited(broker):
        guarded = paper_orders.GuardedClient(broker, lambda: None)
        result = rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")
    assert result.get("reason") == "RC1_OPENING_BUDGET_EXHAUSTED"
    assert not broker.accepted
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert not journal.execute(f"SELECT FROM {table}").fetchall()


def test_twenty_sales_and_one_buy_use_observed_time(monkeypatch):
    clock = Mock(return_value=0)
    monkeypatch.setattr(rc1_budget, "monotonic", clock)
    plan = SimpleNamespace(exits=range(20), buys={"BIL": "100000"})
    budget = rc1_budget.OpeningBudget()
    for _ in range(107):
        budget.charge()
    clock.return_value = 107
    budget.check(plan, 780)
    clock.return_value = 321
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        budget.check(plan, 780)


def test_handover_budget_covers_full_replacement_and_is_never_nested(monkeypatch):
    client = SimpleNamespace(opening_budget=None)
    plan = SimpleNamespace(exits=range(21), buys=range(20))
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    with pytest.raises(PaperReadBlocked, match="AUTOMATION_HELD"):
        with rc1_budget.limited(paper_orders.GuardedClient(client, lambda: None)):
            pytest.fail("a wrapper cannot meter the underlying transport")
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        with rc1_budget.limited(client):
            first = client.opening_budget
            with pytest.raises(PaperReadBlocked, match="AUTOMATION_HELD"):
                with rc1_budget.limited(client):
                    pytest.fail("nested request allowance")
            assert client.opening_budget is first
            first.calls = rc1_budget.LIMIT - (21*8 + 20*7 + 6)
            first.check(plan, 780)
            first.charge()
            first.check(plan, 780)
    assert client.opening_budget is None


def test_acknowledged_replacement_reserves_read_and_wait_budget(monkeypatch):
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    plan = SimpleNamespace(exits=range(21), buys=range(20))
    budget = rc1_budget.OpeningBudget()
    budget.calls = 55
    budget.check(plan, 840, reserve_confirmation=True)
    full = 21 * 11 + 20 * 9 + 6
    with pytest.raises(PaperReadBlocked):
        budget.check(plan, full * .5 + 41 * 4 + 10, reserve_confirmation=True)
    budget.check(plan, full * .5 + 41 * 4 + 11, reserve_confirmation=True)
    with pytest.raises(PaperReadBlocked):
        budget.before_fractional_buy(15 * .5 + 4 + 10)
    budget.calls = rc1_budget.LIMIT - full + 1
    with pytest.raises(PaperReadBlocked):
        budget.check(plan, 840, reserve_confirmation=True)
    budget.check(plan, 840, completed=1, reserve_confirmation=True)


def test_supervised_guard_does_not_poll_or_submit_on_withdrawal(monkeypatch):
    client = SimpleNamespace(request=Mock(side_effect=AssertionError("no transport")))
    guard = Mock(side_effect=PaperReadBlocked("withdrawn"))
    guarded = paper_orders.GuardedClient(client, guard, poll=False)
    result = dict(status="unknown", broker_order_id="one", broker_status="new", reason="RECONCILIATION_REQUIRED")
    monkeypatch.setattr(paper_orders, "sleep", lambda _: pytest.fail("supervised lookup must be explicit"))
    assert paper_orders.confirm_acknowledged(guarded, float("inf"), result, None) is result
    guard.assert_not_called()
    with pytest.raises(PaperReadBlocked, match="withdrawn"):
        paper_orders.submit_order(guarded, float("inf"), {})
    guard.assert_called_once()
    client.request.assert_not_called()


def test_pace_reads_and_count_failed_requests_without_retry(monkeypatch):
    client = PaperClient("test", "test", UUID(int=1))
    client.opening_budget = rc1_budget.OpeningBudget()
    monkeypatch.setattr(rc1_budget, "LIMIT", 3)
    monkeypatch.setattr(rc1_budget, "monotonic", lambda: 0)
    waits = []
    monkeypatch.setattr(rc1_budget, "sleep", waits.append)
    sender = Mock(side_effect=[HTTPError("test", 404, "", {}, None), HTTPError("test", 429, "", {}, None),
                               HTTPError("test", 429, "", {}, None)])
    monkeypatch.setattr(client._opener, "open", sender)
    assert client.request("/test", allow_missing=True) is None
    for order in (None, {}):
        with pytest.raises(PaperReadBlocked, match="BROKER_UNAVAILABLE"):
            client.request("/test", order=order)
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        client.request("/test")
    assert waits == [0.5] and sender.call_count == 3
