"""Account observations after one Max fill. No order endpoint is available."""

from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import paper_orders, rc1_budget, rc1_fractional_power
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked


@pytest.fixture
def opening(monkeypatch):
    clock = SimpleNamespace(now=0.)

    def sleep(delay):
        clock.now += delay

    for module in (paper_orders, rc1_budget):
        monkeypatch.setattr(module, "monotonic", lambda: clock.now)
        monkeypatch.setattr(module, "sleep", sleep)
    inner = PaperClient("offline", "offline", UUID(int=3))
    guard = Mock()
    client = paper_orders.GuardedClient(inner, guard)
    client.max_confirmation = True
    rows = []

    def observe(path, *, order, allow_missing):
        assert path == "/v2/account" and order is None and not allow_missing
        return dict(id=str(inner.account_id), currency="USD", status="ACTIVE", last_equity="1000",
                    cash="100", buying_power="100", multiplier="1", trading_blocked=False,
                    account_blocked=False, trade_suspended_by_user=False) | rows.pop(0)

    monkeypatch.setattr(inner, "_request", observe)
    with rc1_budget.limited(inner):
        yield client, rows, clock


def _wait(client, deadline=30):
    rc1_fractional_power.wait_for_posting(client, D(1000), D(100), D("50.01"), deadline)


@pytest.mark.parametrize("change", [dict(cash="50.01"), dict(buying_power="50.01")])
def test_wait_charges_each_read_and_allows_either_posting_order(opening, change):
    client, rows, clock = opening
    rows.extend([{}, change, dict(cash="50.01", buying_power="49.01")])
    _wait(client)
    assert clock.now == 4.5 and client.opening_budget.calls == 3
    assert client.guard.call_count == 3 and not rows


@pytest.mark.parametrize("bad", [
    dict(cash="50"), dict(buying_power="51.02"), dict(multiplier="2"),
    dict(last_equity="999"), dict(id=str(UUID(int=4))), dict(account_blocked=True),
    dict(cash="50.01", buying_power="49.0099"), dict(buying_power="99.99"),
])
def test_never_wait_out_an_unexplained_transition(opening, bad):
    client, rows, _ = opening
    rows.extend([bad, dict(cash="50.01", buying_power="50.01")])
    with pytest.raises(PaperReadBlocked):
        _wait(client)
    assert client.opening_budget.calls == 1


@pytest.mark.parametrize("posted", [dict(cash="50.01"), dict(buying_power="50.01")])
def test_posted_field_cannot_revert(opening, posted):
    client, rows, _ = opening
    rows.extend([posted, {}, dict(cash="50.01", buying_power="50.01")])
    with pytest.raises(PaperReadBlocked):
        _wait(client)
    assert client.opening_budget.calls == 2


def test_stale_deadline_request_cap_and_authority_are_independent(opening):
    client, rows, clock = opening
    rows.extend([{}] * 4)
    with pytest.raises(PaperReadBlocked, match="RC1_ACCOUNT_DISCREPANCY"):
        _wait(client)
    assert clock.now == 9 and client.opening_budget.calls == 4
    rows.append({})
    with pytest.raises(PaperReadBlocked, match="PAPER_MARKET_WINDOW_ELAPSED"):
        _wait(client, clock.now + 1.5)
    assert clock.now == 9.5 and client.opening_budget.calls == 5
    rows.append({})
    client.guard.side_effect = [None, PaperReadBlocked("RC1_AUTOMATION_HELD")]
    with pytest.raises(PaperReadBlocked, match="RC1_AUTOMATION_HELD"):
        _wait(client)
    client.guard.side_effect = None
    assert clock.now == 11 and client.opening_budget.calls == 6
    client.opening_budget.calls = rc1_budget.LIMIT - 1
    rows.append({})
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_BUDGET_EXHAUSTED"):
        _wait(client)
    assert clock.now == 11.5 and client.opening_budget.calls == rc1_budget.LIMIT


def test_no_wait_for_lookup_or_other_openings(opening):
    client, _, _ = opening
    _wait(client, None)
    del client.max_confirmation
    client.client.max_confirmation = True
    _wait(client)
    _wait(client.client)
    assert client.opening_budget.calls == 0
    client.guard.assert_not_called()


def test_unobserved_twenty_for_twenty_rotation_exceeds_limit(opening):
    client, _, _ = opening
    plan = SimpleNamespace(exits=range(20), buys=range(20))
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_BUDGET_EXHAUSTED"):
        client.opening_budget.check(plan, 780, fractional=True, reserve_confirmation=True, posting=True)


@pytest.mark.parametrize("check,reads", [("sale", 11), ("buy", 16), ("plan", 36)])
def test_reserve_includes_posting_and_history(opening, check, reads):
    client, _, _ = opening
    budget = client.opening_budget
    budget.history_reads = 3
    plan = SimpleNamespace(exits=["A", "B"], buys=["C"])

    def reserve():
        if check == "sale":
            budget.before_max_sale(780)
        elif check == "buy":
            budget.before_fractional_buy(780, posting=True)
        else:
            # One sale in the verified prefix, one remaining sale and one buy.
            budget.check(plan, 780, completed=1, fractional=True, reserve_confirmation=True, posting=True)

    budget.calls = rc1_budget.LIMIT - reads - budget.history_reads
    reserve()
    budget.calls += 1
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_BUDGET_EXHAUSTED"):
        reserve()
