"""Two isolated journals and an HTTP double, with the production preview builder."""

from datetime import datetime, timedelta
from decimal import Decimal
from io import BytesIO
import json
from urllib.error import HTTPError
from uuid import UUID

import psycopg
import pytest

from deploy import rc1_paper_state
from stocker_batch import alpaca_data, execution, paper_coordination, paper_morning, paper_orders, postgres
from stocker_batch import rc1_approval, rc1_auto_open, rc1_paper_inputs, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PAPER_ORIGIN, PaperClient
from stocker_batch.planning import closing_calendar
from test_rc1_handoff import Broker
from test_rc1_admission import common_catalog, reference
from test_rc1_rehearsal_actions import Rehearsal


@pytest.mark.parametrize("collision", [False, True])
def test_supervised_formation_then_automated_quiet_opening(
        common_catalog, disposable_databases, tmp_path, monkeypatch, collision):
    planning, journal = disposable_databases(), disposable_databases()
    with psycopg.connect(journal, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)

    with psycopg.connect(planning, autocommit=True) as db:
        shadow = Rehearsal(db, planning, tmp_path, monkeypatch)
        close = shadow.day
        shadow.next()
        first = shadow.day
        calendar = closing_calendar(first)
        second = calendar.next_session(first).date()
        assets = {ticker: UUID(sid) for sid, ticker in shadow.plan["action_tickers"].items()}
        assets["BIL"] = UUID(int=999)
        broker = Broker(first, assets, price=400, interrupt=None)
        broker.cash = Decimal("125000")
        client = PaperClient("test", "test", broker.account_id)
        now = calendar.session_open(first).to_pydatetime() + timedelta(minutes=2)
        reference(monkeypatch, assets, now, collision=collision)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)

        def http(request, *, timeout):
            assert request.full_url.startswith(PAPER_ORIGIN + "/v2/")
            path = request.full_url.removeprefix(PAPER_ORIGIN)
            if request.get_method() == "POST":
                assert now.date() == first and path == "/v2/orders"
                data = broker.request(path, order=json.loads(request.data))
            elif path == "/v2/account":
                data = dict(id=str(client.account_id), status="ACTIVE", currency="USD", cash=str(broker.cash),
                            multiplier="1", buying_power=str(broker.cash),
                            last_equity="125000", trading_blocked=False, account_blocked=False, trade_suspended_by_user=False)
            elif path == "/v2/clock":
                data = dict(timestamp=now.isoformat(), is_open=True, next_close=calendar.session_close(now.date()).isoformat())
            elif path == "/v2/positions":
                data = [dict(symbol=s, qty=str(q), side="long", asset_id=str(assets[s])) for s, q in broker.held.items()]
            elif path == f"/v2/account/activities?date={first}&page_size=100":
                data = [json.loads(a.content) for a in broker.snapshot().activity]
            elif path in ("/v2/orders?status=open&limit=500", f"/v2/account/activities?date={second}&page_size=100"):
                data = []
            else:
                data = broker.request(path)
                if data is None:
                    raise HTTPError(request.full_url, 404, "absent", {}, None)
            return BytesIO(json.dumps(data).encode())

        monkeypatch.setattr(client._opener, "open", http)
        monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
        monkeypatch.setattr(v3_broker, "datetime", Clock)
        monkeypatch.setattr(alpaca_data, "MarketData", lambda: pytest.fail("unexpected price request"))

        def supervised(orders, paper):
            account, digest = rc1_paper_inputs.build(planning, close, paper, shadow_account=shadow.account)
            assert rc1_approval.approve(orders, paper, planning, close, account, digest)["status"] == "approved"
            return rc1_supervised.run(orders, paper, "open", first, digest, planning)

        result = paper_orders.run_paper_session(journal, supervised, supervised=True)
        if collision:
            omitted = set(assets) - set(broker.held) - {"BIL"}
            assert len(omitted) == 1 and omitted <= set(sorted(set(assets) - {"BIL"})[:2])
            assert broker.cash > 0
        else:
            assert broker.cash == 20
        extra = dict(issuer_omissions=sorted(omitted)) if collision else {}
        assert result == dict(status="verified", opening=str(first), filled=20 - collision, **extra)
        assert len(broker.accepted) == 20 - collision
        assert shadow.close() == "1"
        assert len(shadow.plan["shadow_book"]["holdings"]) == 20

    now = calendar.session_open(second).to_pydatetime() + timedelta(minutes=2)
    mandate = rc1_auto_open.Mandate(client.account_id, shadow.account, assets["BIL"], second, second)

    def scheduled():
        monkeypatch.setattr("stocker_batch.rc1_budget.sleep", lambda seconds: None)
        return paper_orders.run_paper_session(journal, rc1_auto_open.opening, planning, mandate,
                                              lambda _: mandate, rc1_paper_inputs.build, supervised=True)

    assert scheduled() == dict(status="verified", opening=str(second), filled=0, **extra)
    assert scheduled() == dict(status="existing")
    assert len(broker.accepted) == 20 - collision
    with psycopg.connect(journal) as db:
        assert db.execute(f"SELECT target_session, result->>'status' FROM {execution.PREFLIGHT} "
                          "ORDER BY target_session").fetchall() == [(first, "funding"), (second, "no_trade")]
        with psycopg.connect(planning) as shadow_db:
            rc1_paper_state.verify(db, client.account_id, shadow_db)
        if collision:
            prior = paper_coordination.find_session_approval(db, client.account_id, second)
            proposal = rc1_approval.load(db, client.account_id, second, prior.approval_id).saved["proposal"]
            account = rc1_paper_inputs.rc1_targets.Account.model_validate(proposal["account"])
            rc1_approval.admission(db, account, second, proposal)
            db.execute(f"DELETE FROM {execution.PREFLIGHT} WHERE target_session=%s", (second,))
            with pytest.raises(rc1_approval.PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
                rc1_approval.admission(db, account, second, proposal)
