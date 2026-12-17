from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import UUID

import pytest

from stocker_batch import execution, paper_buy, paper_coordination, paper_sell, rc1_budget
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from test_rc1_approval import journal
from test_rc1_auto_open import continuation


def test_reserve_before_first_dispatch(monkeypatch, journal):
    client, run = continuation(journal, monkeypatch)
    monkeypatch.setattr(rc1_budget, "LIMIT", 8 + 7 + 6 - 1)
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
