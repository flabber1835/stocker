"""A blocked purchase cannot erase a separately approved, known full exit."""

from decimal import Decimal
import json
from urllib.request import OpenerDirector
from uuid import UUID

import psycopg
import pytest

from deploy import opening_watch, rc1_paper_state
from stocker_batch import execution, paper_coordination as coord, paper_orders, postgres
from stocker_batch import rc1_admission, rc1_approval, rc1_auto_open, rc1_paper_check, rc1_paper_inputs
from stocker_batch import rc1_resolution, rc1_supervised, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_automated_resize import _shock
from test_rc1_handoff import Broker
from test_rc1_paper_inputs import broker
from test_rc1_restart import counts, recover, sealed


def test_current_defensive_exit_without_bill_marks_survives_restart(sealed, disposable_databases, monkeypatch):
    r = sealed
    journal = disposable_databases()
    monkeypatch.setenv("STOCKER_PAPER_DSN", journal)
    with psycopg.connect(journal, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        coord.initialize(db)
    monkeypatch.setattr(OpenerDirector, "open", lambda *a, **kw: pytest.fail("unexpected transport"))
    monkeypatch.setattr(rc1_admission, "_reference", lambda: pytest.fail("an exit needs no purchase evidence"))
    assert recover(r, True)["replayed"] == 4
    assets = {t: UUID(sid) for sid, t in r.plan["action_tickers"].items()}
    balances = dict.fromkeys(assets, "15.625")
    assets["BIL"] = UUID(int=999)
    cal = closing_calendar(r.day)
    day = cal.next_session(r.day).date()
    prior, _, _ = broker(monkeypatch, day, assets, cash="0", balances=balances)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: prior)

    def establish(db, client):
        start, digest = rc1_paper_inputs.build(r.dsn, r.day, client, shadow_account=r.account)
        from test_rc1_approval import historical_baseline
        historical_baseline(monkeypatch, start)
        assert rc1_approval.approve(db, client, r.dsn, r.day, start, digest)["status"] == "approved"
        return rc1_supervised.run(db, client, "open", day, digest, r.dsn)

    assert paper_orders.run_paper_session(journal, establish, supervised=True)["filled"] == 0
    _shock(r, monkeypatch)
    assert r.day == day
    shadow = counts(r)
    opening = cal.next_session(day).date()
    client, rows, _ = broker(monkeypatch, opening, assets)
    rows["/v2/account"]["last_equity"] = "100000"
    rows[f"/v2/account/activities?date={day}&page_size=100"] = []
    rows["/v2/assets/BIL"]["tradable"] = False
    ledger = Broker(opening, assets, price=320, interrupt=1)
    ledger.held = {ticker: Decimal(qty) for ticker, qty in balances.items()}

    def request(path, *, order=None, allow_missing=False):
        if order is not None:
            assert path == "/v2/orders" and order["side"] == "sell" and order["symbol"] in balances
            return ledger.request(path, order=order)
        if path == "/v2/account":
            return dict(rows[path], cash=str(ledger.cash))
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
                                  reduce_only=True, cash="0", balances=balances, assets=assets, quotes={})
    saved = rc1_paper_check._read(r.dsn, day, account)
    digest = saved["request_id"]
    assert len(saved["proposal"]["legs"]) == 20
    deferred, = saved["proposal"]["deferred_buys"]
    assert deferred["symbol"] == "BIL" and "notional" not in deferred

    def approve():
        return paper_orders.run_paper_session(journal, rc1_approval.approve, r.dsn, day, account, digest,
                                              supervised=True)

    sale = rows["/v2/assets/" + next(iter(balances))]
    with monkeypatch.context() as disabled:
        disabled.setitem(sale, "tradable", False)
        with pytest.raises(PaperReadBlocked):
            approve()
    assert not ledger.accepted
    key = approve()["approval_id"]

    def run(action):
        return paper_orders.run_paper_session(journal, rc1_supervised.run, action, opening, digest, r.dsn,
                                              supervised=True)

    with monkeypatch.context() as changed:
        changed.setitem(sale, "id", str(UUID(int=99999999)))
        with pytest.raises(PaperReadBlocked):
            run("open")
    with monkeypatch.context() as changed:
        changed.setitem(rows, f"/v2/account/activities?date={day}&page_size=100",
                        [dict(id="late", activity_type="DIV", date=str(day), net_amount="0.01")])
        with pytest.raises(PaperReadBlocked):
            run("open")
    assert not ledger.accepted
    with pytest.raises(SystemExit):
        run("open")
    oid, = ledger.accepted
    with pytest.raises(PaperReadBlocked):
        run("open")
    assert run("recover")["client_order_id"] == oid
    completed = ledger.accepted[oid]["symbol"]
    rows[f"/v2/assets/{completed}"]["tradable"] = False
    with monkeypatch.context() as stopped:
        stopped.setitem(rows[f"/v2/assets/{min(ledger.held)}"], "fractionable", False)
        with pytest.raises(PaperReadBlocked, match="RC1_ASSET_DISCREPANCY"):
            run("open")
    assert list(ledger.accepted) == [oid]
    assert run("open")["status"] == "verified"
    assert len(ledger.accepted) == 20 and ledger.lookups == [oid]
    assert not ledger.held and ledger.cash == Decimal("100000")
    with psycopg.connect(journal, autocommit=True) as db:
        selected = rc1_approval.load(db, client.account_id, opening, key)
        assert rc1_resolution.closing(db, selected, key) == (ledger.cash, {})
        assert db.execute(f"SELECT count(*) FROM {coord.CLAIMS}").fetchone() == (20,)
        rc1_paper_state.verify(db, client.account_id, r.db)
        period = rc1_auto_open.Mandate(client.account_id, r.account, assets["BIL"], day, opening)
        now = cal.session_close(opening).to_pydatetime()
        db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s", (now,))
        notice = opening_watch.missing(db, period, [day, opening], now)
        assert notice is not None and notice == opening_watch.RestartRequired(opening)
    following = cal.next_session(opening).date()
    policy = rc1_auto_open.Mandate(client.account_id, r.account, assets["BIL"], following, following)
    broker(monkeypatch, following, assets)
    with pytest.raises(PaperReadBlocked, match="RC1_SUPERVISED_START_REQUIRED"):
        paper_orders.run_paper_session(journal, rc1_auto_open.opening, r.dsn, policy, lambda _: policy,
                                       rc1_paper_inputs.build, supervised=True)
    assert len(ledger.accepted) == 20 and counts(r) == shadow
