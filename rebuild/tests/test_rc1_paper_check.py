from datetime import date
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_paper_check as check, rc1_targets, v3_broker


def test_ambiguous_account_input_cannot_reach_database(tmp_path, monkeypatch):
    path = tmp_path / "account"
    path.write_text('{"account":null,"account":null}')
    monkeypatch.setattr(check, "_read", Mock(side_effect=AssertionError))
    assert check.run("offline", date(2026, 12, 8), path)["status"] == "blocked"


@pytest.mark.parametrize("fault", ["none", "identity", "equity", "asset", "late_activity", "late_sale"])
def test_observe_twice_without_any_order_request(monkeypatch, fault):
    uid = UUID(int=50)
    account = rc1_targets.Account(account=uid, session="2026-12-09", cash="500", prior_equity="600",
                                  assets={"BIL": UUID(int=1)}, balances={"BIL": "1"}, quotes={})
    broker = Mock(account_id=UUID(int=51) if fault == "identity" else uid)
    broker.account.return_value = check.Equity(
        id=uid, currency="USD", cash="500", last_equity="600" if fault != "equity" else "601",
        account_blocked=False, trading_blocked=False)
    broker.request.return_value = dict(id=str(UUID(int=2 if fault == "asset" else 1)), symbol="BIL",
                                       status="active", tradable=True, fractionable=True, **{"class": "us_equity"})
    monkeypatch.setattr(check.alpaca_paper, "client_from_environment", lambda: broker)
    held = (v3_broker.Position(symbol="BIL", asset_id=UUID(int=1), side="long", qty="1"),)
    observed = Mock(side_effect=[v3_broker.Snapshot(uid, account.session, account.cash, held, ()),
                                 v3_broker.Snapshot(uid, account.session, account.cash,
                                                    () if fault == "late_sale" else held,
                                                    (Mock(),) if fault == "late_activity" else ())])
    monkeypatch.setattr(v3_broker, "observe", observed)
    if fault == "none":
        check._observe(account)
        broker.request.assert_called_once_with("/v2/assets/BIL")
        assert observed.call_count == 2
    else:
        with pytest.raises(check.PaperReadBlocked):
            check._observe(account)
        if fault == "identity":
            broker.account.assert_not_called()
