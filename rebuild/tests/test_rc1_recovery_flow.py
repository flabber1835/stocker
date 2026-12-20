"""Supervised repair of a missed exposure change on two disposable databases."""

from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import Mock
from urllib.request import OpenerDirector
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, paper_coordination as coord, paper_orders, postgres
from stocker_batch import rc1_alignment, rc1_approval, rc1_daily, rc1_paper_check, rc1_paper_inputs, rc1_project
from stocker_batch import rc1_resolution, rc1_supervised, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_automated_resize import _shock
from test_rc1_handoff import Broker
from test_rc1_paper_inputs import broker, market
from test_rc1_restart import counts, recover, sealed


def _missed_session(r, monkeypatch):
    shock = r.day
    r.next()

    def bars(symbols, days, adjustment, close):
        def bar(symbol, day):
            price = Decimal(400 if day < shock or symbol == "BIL" else 320)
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
    plan = rc1_project.project(r.db, r.day, r.account)["plan"]
    assert plan["close_session"] == str(r.day) and plan["target_core_exposure"] == "0"


def test_missed_defense_uses_latest_open_and_rechecks_gap(sealed, disposable_databases, monkeypatch):
    r = sealed
    journal = disposable_databases()
    monkeypatch.setenv("STOCKER_PAPER_DSN", journal)
    monkeypatch.setattr(OpenerDirector, "open", lambda *a, **kw: pytest.fail("unexpected transport"))
    with psycopg.connect(journal, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        coord.initialize(db)
    assert recover(r, True)["replayed"] == 4
    assets = {t: UUID(sid) for sid, t in r.plan["action_tickers"].items()}
    balances = dict.fromkeys(assets, "15.625")
    assets["BIL"] = UUID(int=999)
    cal = closing_calendar(r.day)
    prior = cal.next_session(r.day).date()
    baseline, _, _ = broker(monkeypatch, prior, assets, cash="0", balances=balances)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: baseline)

    def establish(db, client):
        start, digest = rc1_paper_inputs.build(r.dsn, r.day, client, shadow_account=r.account)
        from test_rc1_approval import historical_baseline
        historical_baseline(monkeypatch, start)
        approved = rc1_approval.approve(db, client, r.dsn, r.day, start, digest)
        result = rc1_supervised.run(db, client, "open", prior, digest, r.dsn)
        assert result["status"] == "verified" and result["filled"] == 0
        return approved["approval_id"]

    previous = paper_orders.run_paper_session(journal, establish, supervised=True)
    _shock(r, monkeypatch)
    assert r.day == prior
    _missed_session(r, monkeypatch)
    shadow = counts(r)
    opening = cal.next_session(r.day).date()
    client, rows, opened = broker(monkeypatch, opening, assets)
    fetch, payload = market(monkeypatch, assets, opened)
    for symbol, series in payload["bars"].items():
        series[0]["o"] = Decimal(400 if symbol == "BIL" else 304)
    rows["/v2/account"]["last_equity"] = "100000"
    for offset in range((opening - prior).days):
        rows[f"/v2/account/activities?date={prior + timedelta(days=offset)}&page_size=100"] = []
    ledger = Broker(opening, assets, price=304, interrupt=None)
    ledger.held = {s: Decimal(q) for s, q in balances.items()}

    def request(path, *, order=None, allow_missing=False):
        if order is not None:
            if order["side"] == "buy":
                assert order["symbol"] == "BIL" and not ledger.held and ledger.cash == 95000
                assert order["notional"] == "94999"
                ledger.price = Decimal(400)
            return ledger.request(path, order=order)
        if path == "/v2/account":
            return dict(rows[path], cash=str(ledger.cash), buying_power=str(ledger.cash), multiplier="1")
        if path == "/v2/positions":
            return [dict(symbol=s, qty=str(q), side="long", asset_id=str(assets[s])) for s, q in ledger.held.items()]
        if path == f"/v2/account/activities?date={opening}&page_size=100":
            return [json.loads(a.content) for a in ledger.snapshot().activity]
        if path.startswith("/v2/orders:by_client_order_id?"):
            return ledger.request(path, allow_missing=allow_missing)
        return rows[path]

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    account = rc1_targets.Account(account=client.account_id, session=str(opening), prior_equity="100000",
                                  recover_from=str(prior), cash="0", balances=balances, assets=assets,
                                  quotes=dict.fromkeys(balances, "304") | {"BIL": "400"})
    saved = rc1_paper_check._read(r.dsn, r.day, account)
    proposal, digest = saved["proposal"], saved["request_id"]
    assert proposal["basis"]["approval_id"] == previous
    assert proposal["exposure"] == "0" and proposal["recovery_resize"] is True
    assert {leg["symbol"]: leg["shares"] for leg in proposal["legs"] if "shares" in leg} == balances
    assert {leg["symbol"]: leg["notional"] for leg in proposal["legs"] if "notional" in leg} == {"BIL": "95000"}

    def approve():
        return paper_orders.run_paper_session(journal, rc1_approval.approve, r.dsn, r.day, account, digest,
                                              supervised=True)

    def dispatch():
        return paper_orders.run_paper_session(journal, rc1_supervised.run, "open", opening, digest, r.dsn,
                                              supervised=True)

    with monkeypatch.context() as revised:
        revised.setitem(payload["bars"]["BIL"][0], "o", Decimal(401))
        with pytest.raises(PaperReadBlocked, match="RC1_OPENING_PRICES_CHANGED"):
            approve()
    gap = rows[f"/v2/account/activities?date={r.day}&page_size=100"]
    late = dict(id="late", activity_type="DIV", date=str(r.day), net_amount="0.01")
    gap.append(late)
    with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_UNPROVEN"):
        approve()
    gap.clear()
    key = approve()["approval_id"]
    gap.append(late)
    with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_UNPROVEN"):
        dispatch()
    assert not ledger.accepted
    gap.clear()
    result = dispatch()
    assert fetch.call_count == 5
    assert result["status"] == "verified" and result["filled"] == len(ledger.accepted) == 21
    assert ledger.held == {"BIL": Decimal("237.4975")} and ledger.cash == 1
    with psycopg.connect(journal, autocommit=True) as db:
        assert coord.find_session_approval(db, client.account_id, r.day) is None
        selected = rc1_approval.load(db, client.account_id, opening, key)
        assert rc1_resolution.closing(db, selected, key) == (ledger.cash, ledger.held)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(r.root))

    def first_open():
        return rc1_alignment.report(journal, r.dsn, prior, prior)["sessions"][0]

    assert first_open()["status"] == "aligned"
    original, = r.db.execute("SELECT quotes FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (prior,)).fetchone()
    r.db.execute("""UPDATE stocker_rebuild.rc1_rehearsal
                    SET quotes = jsonb_set(quotes, '{BIL}', '"401"') WHERE session=%s""", (prior,))
    assert first_open()["reason"] == "OPENING_MARKS_MISMATCH"
    r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET quotes=%s WHERE session=%s", (Jsonb(original), prior))
    assert first_open()["status"] == "aligned"
    item, = rc1_alignment.report(journal, r.dsn, opening, opening)["sessions"]
    assert item["status"] == "gap" and item["recover_from"] == str(prior)
    bill = next(row for row in item["positions"] if row["symbol"] == "BIL")
    assert bill["reason"] == "order reserve" and bill["gap_usd"] == "-1"
    assert item["basis"] == "restarted" and item["wealth_gap_usd"] is None
    assert item["sessions_to_alignment"] is None
    unknown, restored = rc1_alignment.report(journal, r.dsn, r.day, opening)["sessions"]
    assert unknown["reason"] == "APPROVAL_MISSING" and restored == item
    assert counts(r) == shadow and len(ledger.accepted) == 21
