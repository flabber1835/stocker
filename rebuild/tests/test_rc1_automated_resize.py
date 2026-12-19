"""A real automatic resize on a disposable RC1 host with no external transport."""

from decimal import Decimal
from io import BytesIO
import json
import os
from urllib.error import HTTPError
from urllib.request import OpenerDirector
from unittest.mock import Mock, patch
from uuid import UUID

import psycopg
import pytest

from deploy import paper_host, rc1_paper_state, shadow_host
from stocker_batch import execution, paper_orders, rc1_approval, rc1_auto_open, rc1_daily
from stocker_batch import rc1_budget, rc1_paper_inputs, rc1_project, rc1_supervised
from stocker_batch.alpaca_paper import PAPER_ORIGIN, PaperClient
from stocker_batch.planning import closing_calendar
from test_rc1_handoff import Broker
from test_rc1_paper_inputs import broker, market
from test_rc1_receipt_history import installation
from test_rc1_restart import recover
from test_shadow_host import SHA, bundle


def _shock(r, monkeypatch):
    r.next()

    def bars(symbols, days, adjustment, close):
        def bar(symbol, day):
            price = Decimal(400 if day < r.day or symbol == "BIL" else 320)
            return dict(o=price, c=price, v=Decimal(1000000))
        return {s: {d: bar(s, d) for d in days} for s in symbols}

    provider = Mock()
    provider.historical_rows.side_effect = bars
    provider._get_json.return_value = dict(corporate_actions={}, next_page_token=None)
    with monkeypatch.context() as capture:
        capture.setattr(rc1_daily, "MarketData", lambda: provider)
        rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    (r.root / "reviews" / f"{r.day}.json").write_text(json.dumps(r.review))
    assert recover(r, True)["replayed"] == 1
    assert rc1_project.project(r.db, r.day, r.account)["plan"]["target_core_exposure"] == "0"


def test_automated_defense_waits_for_first_sale(installation, monkeypatch):
    pg, state, r = installation
    release = bundle(state.parent, pg)
    _, pin = shadow_host.inspect(release, state, SHA)
    journal = shadow_host.settings(state / "paper.env")["STOCKER_PAPER_DSN"]
    monkeypatch.setattr(OpenerDirector, "open", lambda *a, **kw: pytest.fail("unexpected transport"))
    assert recover(r, True)["replayed"] == 4
    assets = {t: UUID(sid) for sid, t in r.plan["action_tickers"].items()}
    balances = dict.fromkeys(assets, "15.625")
    assets["BIL"] = UUID(int=999)
    day = closing_calendar(r.day).next_session(r.day).date()
    baseline, _, _ = broker(monkeypatch, day, assets, cash="0", balances=balances)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: baseline)

    def supervised(db, client):
        account, digest = rc1_paper_inputs.build(r.dsn, r.day, client, shadow_account=r.account)
        from test_rc1_approval import historical_baseline
        historical_baseline(monkeypatch, account)
        assert rc1_approval.approve(db, client, r.dsn, r.day, account, digest)["status"] == "approved"
        return rc1_supervised.run(db, client, "open", day, digest, r.dsn)

    assert paper_orders.run_paper_session(journal, supervised, supervised=True)["filled"] == 0
    _shock(r, monkeypatch)
    assert r.day == day
    opening = closing_calendar(day).next_session(day).date()
    _, rows, opened = broker(monkeypatch, opening, assets)
    rows["/v2/account"]["last_equity"] = "100000"
    rows[f"/v2/account/activities?date={day}&page_size=100"] = []
    fetch, payload = market(monkeypatch, assets, opened)
    for symbol, series in payload["bars"].items():
        series[0]["o"] = Decimal(400 if symbol == "BIL" else 320)

    ledger = Broker(opening, assets, price=320, interrupt=None)
    ledger.held = {s: Decimal(q) for s, q in balances.items()}
    client = PaperClient("test", "test", ledger.account_id)
    posted, lookups = [], []
    pending = None

    def http(request, *, timeout):
        nonlocal pending
        assert request.full_url.startswith(PAPER_ORIGIN + "/v2/")
        path = request.full_url.removeprefix(PAPER_ORIGIN)
        if request.get_method() == "POST":
            assert path == "/v2/orders" and pending is None
            order = json.loads(request.data)
            posted.append(order["client_order_id"])
            if len(posted) == 1:
                assert order["side"] == "sell"
                pending = order
                data = dict(order, id=str(UUID(int=1000)), status="accepted", filled_qty="0")
            else:
                ledger.price = Decimal(400 if order["symbol"] == "BIL" else 320)
                data = ledger.request(path, order=order)
        elif pending and path.startswith("/v2/orders:by_client_order_id?"):
            assert path.endswith("=" + pending["client_order_id"])
            lookups.append(pending["client_order_id"])
            if len(lookups) == 1:
                data = dict(pending, id=str(UUID(int=1000)), status="partially_filled",
                            filled_qty="1", filled_avg_price="320")
            else:
                data = ledger.request("/v2/orders", order=pending)
                pending = None
        elif path == "/v2/account":
            data = dict(rows[path], cash=str(ledger.cash))
        elif path == "/v2/positions":
            data = [dict(symbol=s, qty=str(q), side="long", asset_id=str(assets[s])) for s, q in ledger.held.items()]
        elif path == f"/v2/account/activities?date={opening}&page_size=100":
            data = [json.loads(a.content) for a in ledger.snapshot().activity]
            if data:
                first = data[0]
                data[:1] = [dict(first, qty="1"), dict(first, id="remainder", qty="14.625")]
        elif path in rows:
            data = rows[path]
        else:
            data = ledger.request(path)
            if data is None:
                raise HTTPError(request.full_url, 404, "absent", {}, None)
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(client._opener, "open", http)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    monkeypatch.setattr(paper_orders, "sleep", lambda seconds: None)
    waits = []
    monkeypatch.setattr(rc1_budget, "sleep", waits.append)
    mandate = rc1_auto_open.Mandate(client.account_id, r.account, assets["BIL"], opening, opening)
    mock_env = dict.fromkeys(shadow_host.BINDINGS, "test")
    mock_env["STOCKER_ALPACA_PAPER_ACCOUNT_ID"] = str(client.account_id)
    monkeypatch.setattr(paper_host, "_policy", lambda *a: mandate)
    monkeypatch.setattr(paper_host, "_settings", lambda *a: (journal, mock_env))
    with patch.dict(os.environ, {}, clear=True):
        assert paper_host.run(release, state, SHA, pin) == dict(status="verified", filled=21)
        assert client.opening_budget is None and waits
        assert paper_host.run(release, state, SHA, pin) == dict(status="existing")
    assert lookups == [posted[0], posted[0]] and len(posted) == len(set(posted)) == 21
    assert ledger.held == {"BIL": 250} and ledger.cash == 0
    assert fetch.call_count == 1
    with psycopg.connect(journal) as db:
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (21,)
        rc1_paper_state.verify(db, client.account_id, r.db)
