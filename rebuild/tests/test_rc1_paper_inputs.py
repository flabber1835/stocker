"""Synthetic HTTP evidence against disposable RC1 planning publications."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from stocker_batch import alpaca_data, execution, paper_morning, rc1_paper_inputs as inputs, rc1_preview, v3_broker
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.sentinel_planning import _digest
from test_rc1_handover import CASH, DAY, OPEN, SIM, account, database, environment, handover, prepare
from test_rc1_rehearsal_actions import rehearsal
from test_rc1_admission import reference, COMMON


def broker(monkeypatch, day, assets, *, cash="125000", balances=None):
    calendar = closing_calendar(day)
    opened = calendar.session_open(day).to_pydatetime()
    stamp = opened + timedelta(minutes=2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz)

    monkeypatch.setattr(v3_broker, "datetime", Clock)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: stamp)
    client = PaperClient("test", "test", UUID(int=901))
    rows = {
        "/v2/account": dict(id=str(client.account_id), currency="USD", status="ACTIVE", cash=cash,
                            multiplier="1", buying_power=cash, trade_suspended_by_user=False,
                            last_equity="125000", trading_blocked=False, account_blocked=False),
        "/v2/clock": dict(is_open=True, timestamp=stamp.isoformat(), next_close=calendar.session_close(day).isoformat()),
        "/v2/positions": [dict(symbol=s, asset_id=str(assets[s]), side="long", qty=q)
                          for s, q in (balances or {}).items()],
        "/v2/orders?status=open&limit=500": [],
        f"/v2/account/activities?date={day}&page_size=100": [],
    }
    for symbol, uid in assets.items():
        rows[f"/v2/assets/{symbol}"] = dict(id=str(uid), symbol=symbol, tradable=True, fractionable=True,
                                            status="active", **{"class": "us_equity"})
    client.request = Mock(side_effect=rows.__getitem__)  # No order body or unknown path accepted.
    return client, rows, opened


def market(monkeypatch, symbols, opened):
    bar = dict(t=opened.isoformat(), o=Decimal("100"), v=Decimal(9))
    payload = dict(bars={s: [dict(bar)] for s in symbols}, next_page_token=None)
    source = object.__new__(alpaca_data.MarketData)
    source._get_json = Mock(return_value=payload)
    monkeypatch.setattr(alpaca_data, "MarketData", lambda: source)
    return source._get_json, payload


def test_formation_uses_only_the_published_raw_close(database, disposable_database, environment, monkeypatch):
    from stocker_batch import rc1_approval

    root, panel, digest = prepare(environment, monkeypatch)
    panel.classifications.update({stock.asset.asset_id: COMMON for stock in panel.stocks.values()})
    handover.publish(database, root, DAY, CASH, SIM, digest)
    plan = inputs.v3_cycle.approved(database, OPEN, *database.execute(
        "SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication").fetchone())
    base = account(plan)
    prices = {s.asset.ticker: s.bars[-1].raw_close for s in panel.stocks.values() if s.asset.ticker in base.assets}
    expected = base.model_copy(update={"quotes": prices | {"BIL": panel.bill}, "price_session": DAY})
    client, rows, opened = broker(monkeypatch, OPEN, expected.assets)
    fetch, _ = market(monkeypatch, expected.assets, opened)
    reference(monkeypatch, expected.assets, opened)
    actual, key = inputs.build(disposable_database, DAY, client, shadow_account=SIM)
    assert actual == expected
    reviewed, _ = rc1_preview._current(database, DAY, expected)
    assert key == reviewed["request_id"] and len(reviewed["proposal"]["issuer_admission"]["bindings"]) == 20
    assert key != rc1_preview.preview(database, DAY, base, bind_account=False).saved["request_id"]
    capture, = database.execute("SELECT capture FROM stocker_rebuild.rc1_publication").fetchone()
    assert reviewed["proposal"]["valuation"] == dict(source="prior-close-v1", session=str(DAY), capture=capture.hex())
    fetch.assert_not_called()
    for changes in ({"price_session": OPEN}, {"price_session": None}, {"quotes": base.quotes}, {"quotes": prices},
                    {"reduce_only": True}, {"recover_from": DAY}):
        with pytest.raises(PlanningRefused):
            rc1_preview._current(database, DAY, expected.model_copy(update=changes))
    rows["/v2/clock"]["timestamp"] = (opened + timedelta(seconds=59)).isoformat()
    with pytest.raises(PaperReadBlocked, match="PAPER_MARKET_NOT_OPEN_FOR_SESSION"):
        rc1_approval.admission(database, actual, DAY, reviewed["proposal"], client=client)
    rows["/v2/clock"]["timestamp"] = (opened + timedelta(minutes=2)).isoformat()
    assert not database.execute(f"SELECT FROM {execution.INTENTS}").fetchall()
    rows["/v2/assets/" + next(iter(plan["action_tickers"].values()))]["id"] = str(UUID(int=177))
    with pytest.raises(PlanningRefused):
        inputs.build(disposable_database, DAY, client)


@pytest.mark.parametrize("damage", ["account", "parent", "staged", "frozen"])
def test_wrong_predecessor_blocks_before_paper_reads(rehearsal, monkeypatch, damage):
    r = rehearsal
    opening = closing_calendar(r.day).next_session(r.day).date()
    client, _, _ = broker(monkeypatch, opening, {})
    if damage == "account":
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET account=%s WHERE session < %s",
                     (UUID(int=55), r.day))
    elif damage == "parent":
        # The new projection is internally consistent but its parent is unrelated.
        key, result = r.db.execute("SELECT request_id, result FROM stocker_rebuild.close_runs "
                                   "WHERE target_session=%s", (opening,)).fetchone()
        result["plan"]["action_parent"] = "d" * 64
        result["plan_digest"] = _digest(key, result["plan"])
        r.db.execute("UPDATE stocker_rebuild.close_runs SET result=%s WHERE request_id=%s", (Jsonb(result), key))
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest=%s WHERE session=%s",
                     (result["plan_digest"], r.day))
    elif damage == "staged":
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET request_id="
                     "(SELECT request_id FROM stocker_rebuild.rc1_publication WHERE session=%s)", (r.day,))
    else:
        # Even if both tables agree, the current frozen input names the original digest.
        r.db.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest=%s WHERE session < %s", ("b" * 64, r.day))
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest=%s", ("b" * 64,))
    with pytest.raises(PaperReadBlocked, match="PREDECESSOR_MISMATCH"):
        inputs.build(r.dsn, r.day, client, shadow_account=r.account)
    client.request.assert_not_called()


def test_steady_exposure_uses_paper_positions_and_rechecks_the_account(rehearsal, monkeypatch, disposable_databases):
    r = rehearsal
    opening = closing_calendar(r.day).next_session(r.day).date()
    assets = {t: UUID(sid) for sid, t in r.plan["action_tickers"].items()}
    balances = dict.fromkeys(assets, "1.123456789")
    client, rows, _ = broker(monkeypatch, opening, assets | {"BIL": UUID(int=999)}, cash="44.55", balances=balances)
    monkeypatch.setattr(alpaca_data, "MarketData", Mock(side_effect=AssertionError))
    with pytest.raises(PaperReadBlocked, match="SCOPE_INVALID"):
        inputs.build(r.dsn, r.day, client, shadow_account=UUID(int=123))
    client.request.assert_not_called()
    actual, digest = inputs.build(r.dsn, r.day, client, shadow_account=r.account)
    assert actual.cash == Decimal("44.55") and actual.prior_equity == CASH and actual.quotes == {}
    assert actual.balances == dict.fromkeys(assets, Decimal("1.123456789"))
    assert inputs.check.review(r.dsn, r.day, actual, client, digest)["proposal"]["legs"] == []

    # A matching, quiet simulation is not authority to take over a noncash account.
    import psycopg
    from stocker_batch import paper_coordination as coord, postgres, rc1_approval

    with psycopg.connect(disposable_databases(), autocommit=True) as paper:
        postgres.initialize(paper)
        execution.initialize(paper)
        coord.initialize(paper)
        with pytest.raises(PaperReadBlocked, match="RC1_MIGRATION_REQUIRED"):
            rc1_approval.approve(paper, client, r.dsn, r.day, actual, digest)
        assert not paper.execute(f"SELECT FROM {coord.APPROVALS}").fetchall()
        assert not paper.execute(f"SELECT FROM {execution.PAPER_ACCOUNT}").fetchall()
        from stocker_batch import rc1_supervised
        from test_rc1_approval import historical_baseline

        with monkeypatch.context() as prior:
            historical_baseline(prior, actual)
            rc1_approval.approve(paper, client, r.dsn, r.day, actual, digest)
        with pytest.raises(PaperReadBlocked, match="RC1_MIGRATION_REQUIRED"):
            rc1_supervised.run(paper, client, "open", opening, digest, r.dsn)
        assert not paper.execute(f"SELECT FROM {execution.PREFLIGHT}").fetchall()

    with monkeypatch.context() as changed:
        original = inputs.check.rc1_report._decision
        calls = 0

        def snapshot(db, close, capture):
            nonlocal calls
            calls += 1
            result = original(db, close, capture)
            return result if calls == 1 else dict(result, capture="a" * 64)

        changed.setattr(inputs.check.rc1_report, "_decision", snapshot)
        with pytest.raises(PaperReadBlocked, match="PROPOSAL_CHANGED"):
            inputs.build(r.dsn, r.day, client)
    with monkeypatch.context() as expired:
        expired.setattr(inputs.paper_orders, "past_deadline", lambda deadline: True)
        with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
            inputs.build(r.dsn, r.day, client)

    def change(path):
        if path == "/v2/assets/BIL":
            rows["/v2/positions"][0]["qty"] = "1.1"
        return rows[path]

    client.request.side_effect = change
    with pytest.raises(PaperReadBlocked, match="ACCOUNT_DISCREPANCY"):
        inputs.build(r.dsn, r.day, client)
    r.db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
    client.request.reset_mock()
    with pytest.raises(PaperReadBlocked, match="OFFLINE_REQUIRED"):
        inputs.build(r.dsn, r.day, client)
    client.request.assert_not_called()


@pytest.mark.parametrize("fault", ["duplicate", "missing", "extra", "wrong_minute", "stale", "no_trade", "price", "page"])
def test_ambiguous_opening_marks_block(monkeypatch, fault):
    opened = closing_calendar(OPEN).session_open(OPEN).to_pydatetime()
    assets = {"A": UUID(int=5)}
    _, payload = market(monkeypatch, assets, opened)
    bars = payload["bars"]
    if fault == "page":
        payload["next_page_token"] = "more"
    elif fault == "missing":
        bars.clear()
    elif fault == "extra":
        bars["OTHER"] = bars["A"]
    elif fault == "duplicate":
        bars["A"] *= 2
    else:
        bars["A"][0].update({"wrong_minute": dict(t=(opened + timedelta(minutes=1)).isoformat()),
                             "stale": dict(t=(opened - timedelta(days=1)).isoformat()),
                             "no_trade": dict(v=Decimal(0)), "price": dict(o=Decimal(0))}[fault])
    with pytest.raises((PlanningRefused, PaperReadBlocked)):
        inputs._opening_prices(assets, opened)


@pytest.mark.parametrize("fault", ["identity", "blocked", "negative", "order", "short", "closed", "early", "activity"])
def test_unusable_account_or_clock_blocks(monkeypatch, fault):
    client, rows, opened = broker(monkeypatch, OPEN, {"A": UUID(int=5)}, balances={"A": "1"})
    if fault == "order":
        rows["/v2/orders?status=open&limit=500"].append(dict(id=str(UUID(int=6)), client_order_id="pending",
                                                            symbol="A", side="buy", status="new"))
    elif fault == "short":
        rows["/v2/positions"][0]["side"] = "short"
    elif fault == "activity":
        rows[f"/v2/account/activities?date={OPEN}&page_size=100"].append(
            dict(id="receipt", date=str(OPEN), activity_type="DIV"))
    elif fault == "early":
        rows["/v2/clock"]["timestamp"] = opened.isoformat()
    elif fault == "closed":
        rows["/v2/clock"]["is_open"] = False
    else:
        rows["/v2/account"].update({"identity": dict(id=str(SIM)), "blocked": dict(account_blocked=True),
                                    "negative": dict(cash="-1")}[fault])
    with pytest.raises(PaperReadBlocked):
        inputs._observe(client, OPEN, opened, True)


@pytest.mark.parametrize("first,second", [
    (dict(status="SUSPENDED"), {}),
    ({}, dict(account_blocked=True)),
    ({}, dict(last_equity="125001")),
])
def test_each_account_read_must_be_active_enabled_and_consistent(monkeypatch, first, second):
    client, rows, opened = broker(monkeypatch, OPEN, {})
    account = rows["/v2/account"]
    reads = iter([account | first, account | second])
    client.request.side_effect = lambda path: next(reads) if path == "/v2/account" else rows[path]
    with pytest.raises(PaperReadBlocked):
        inputs._observe(client, OPEN, opened, True)
    assert all(call.args[0] in ("/v2/account", "/v2/clock") for call in client.request.call_args_list)
