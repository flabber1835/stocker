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
    broker.account.return_value = v3_broker.OpeningAccount(
        id=uid, currency="USD", status="ACTIVE", cash="500", last_equity="600" if fault != "equity" else "601",
        account_blocked=False, trade_suspended_by_user=False, trading_blocked=False)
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


def test_observed_input_uses_only_the_pinned_account():
    client = Mock(account_id=UUID(int=9))
    fields = dict(session="2026-12-09", cash="500", prior_equity="500", assets={}, balances={}, quotes={})
    assert check.read_account(fields, client).account == client.account_id
    assert "account" not in fields
    with pytest.raises(ValueError):
        check.read_account(fields, None)
    with pytest.raises(check.PaperReadBlocked, match="PAPER_ACCOUNT_MISMATCH"):
        check.read_account(dict(fields, account=UUID(int=8)), client)
    client.account.assert_not_called()


@pytest.mark.parametrize("fault,reason", [
    ("none", None), ("identity", "PAPER_ACCOUNT_MISMATCH"), ("session", "RC1_OPENING_SESSION_MISMATCH"),
    ("selection", "RC1_PREVIEW_DIGEST_MISMATCH"), ("changed", "RC1_PROPOSAL_CHANGED"),
    ("holdings", "RC1_ACCOUNT_DISCREPANCY"),
])
def test_review_checks_selection_before_observation_and_rechecks_after(monkeypatch, fault, reason):
    day = date(2026, 12, 8)
    client = Mock(account_id=UUID(int=200))
    account = rc1_targets.Account(account=UUID(int=1) if fault == "identity" else client.account_id,
                                  session="2026-12-10" if fault == "session" else "2026-12-09",
                                  cash="500", prior_equity="500", assets={}, balances={}, quotes={})
    saved = dict(request_id="a" * 64, status="preview", proposal={"legs": []})
    second = dict(saved, proposal={"legs": [{}]}) if fault == "changed" else saved
    read = Mock(side_effect=[saved, second])
    observe = Mock(side_effect=check.PaperReadBlocked(reason) if fault == "holdings" else None)
    monkeypatch.setattr(check, "_read", read)
    monkeypatch.setattr(check, "_observe", observe)
    monkeypatch.setattr(check.alpaca_paper, "client_from_environment", Mock(side_effect=AssertionError))
    digest = "b" * 64 if fault == "selection" else saved["request_id"]
    if reason:
        with pytest.raises(check.PaperReadBlocked, match=reason):
            check.review("planning", day, account, client, digest)
    else:
        assert check.review("planning", day, account, client, digest) == saved
    if fault in {"identity", "session", "selection"}:
        observe.assert_not_called()
    else:
        observe.assert_called_once_with(account, client)
    assert read.call_count == {"identity": 0, "session": 0, "selection": 1, "holdings": 1}.get(fault, 2)
