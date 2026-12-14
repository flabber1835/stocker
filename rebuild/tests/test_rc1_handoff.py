"""An end-to-end native formation across two journals, with no real transport."""

from datetime import timedelta
from decimal import Decimal, ROUND_DOWN
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import alpaca_paper, execution, paper_coordination, paper_open, postgres
from stocker_batch import rc1_collect, rc1_panel, rc1_preview, rc1_project, rc1_reconcile, rc1_targets
from stocker_batch import v3_broker, v3_feed, v3_posting, v3_statement
from test_rc1_panel import start, following
from test_rc1_prices import NOW
from test_v3_feed import listing, feed
from test_v3_history import initialize


class Broker:
    account_id = UUID(int=901)

    def __init__(self, session, assets):
        self.session = session
        self.assets = assets
        self.accepted, self.held, self.lookups = {}, {}, []
        self.cash = Decimal("125000")
        self.timestamp = f"{session}T09:32:00-05:00"

    def account(self, model=alpaca_paper.PaperAccount):
        return model.model_validate(dict(id=self.account_id, currency="USD", cash=str(self.cash),
                                         trading_blocked=False, account_blocked=False))

    def open_orders(self):
        return []

    def positions(self):
        return [v3_broker.Position(symbol=symbol, asset_id=self.assets[symbol], side="long", qty=str(q))
                for symbol, q in self.held.items()]

    def request(self, path, *, order=None, allow_missing=False):
        if path == "/v2/clock":
            return dict(is_open=True, timestamp=self.timestamp, next_close=f"{self.session}T16:00:00-05:00")
        if path.startswith("/v2/assets/"):
            symbol = path.split("/")[-1]
            return dict(symbol=symbol, id=str(self.assets[symbol]), status="active", tradable=True,
                        fractionable=True, **{"class": "us_equity"})
        if path.startswith("/v2/orders:by_client_order_id?"):
            oid = path.split("=")[-1]
            if oid in self.accepted:
                self.lookups.append(oid)
            return self.accepted.get(oid)
        assert path == "/v2/orders" and order["side"] == "buy"
        symbol, oid = order["symbol"], order["client_order_id"]
        assert oid not in self.accepted and symbol not in self.held
        cost = Decimal(order["notional"])
        assert cost == 6250 and cost <= self.cash
        self.cash -= cost
        self.held[symbol] = (cost / 70).quantize(Decimal(".000000001"), rounding=ROUND_DOWN)
        self.accepted[oid] = dict(order, status="filled", filled_qty=str(self.held[symbol]),
                                  filled_avg_price="70", id=str(UUID(int=1000 + len(self.held))),
                                  filled_at=self.timestamp)
        if len(self.held) == 11:
            raise SystemExit(74)
        return self.accepted[oid]

    def snapshot(self):
        activities = [dict(id=f"fill-{i}", order_id=order["id"], qty=order["filled_qty"], symbol=order["symbol"],
                           activity_type="FILL", side="buy", price="70", transaction_time=self.timestamp)
                      for i, order in enumerate(self.accepted.values())]
        return v3_broker.Snapshot(self.account_id, self.session, self.cash, tuple(self.positions()),
                                  v3_broker.capture(self.session, activities))


def test_native_formation_matches_recovered_paper_batch(disposable_databases, tmp_path, monkeypatch):
    offline, execution_dsn = disposable_databases(), disposable_databases()
    catalog, prices, verified = start()
    prior = catalog.session
    current, daily = following(rc1_panel.assemble(catalog, prices, {}, verified=verified))
    day = current.session
    for source in (prices, daily):
        source.equities["BIL"] = source.equities["A0"]
    intervals = rc1_collect.Intervals(
        reference="test roster", session=str(prior),
        listings={k: dict(asset=a, first=str(d)) for k, (a, d, _) in verified.items()})
    monkeypatch.setattr(rc1_collect, "MarketData", Mock())
    monkeypatch.setattr(rc1_collect.rc1_prices, "capture", Mock(side_effect=[prices, daily]))
    monkeypatch.setattr(rc1_collect.rc1_actions, "capture", Mock(return_value=Mock(groups={})))
    monkeypatch.setattr(rc1_collect.figi_cache, "read", lambda db, d: catalog if d == prior else current)

    with psycopg.connect(offline, autocommit=True) as db:
        initialize(db)
        rc1_collect.initialize(db)
        rc1_collect.collect(offline, tmp_path, prior, NOW, intervals=intervals)
        simulated = UUID(int=902)
        first = rc1_project.project(db, prior, simulated, Decimal("125000"))
        tickers = first["plan"]["action_tickers"]
        assets = {ticker: UUID(sid) for sid, ticker in tickers.items()} | {"BIL": UUID(int=900)}
        broker = Broker(day, assets)
        account = rc1_targets.Account(account=broker.account_id, session=str(day), prior_equity="125000",
                                      cash="125000", assets=assets, balances={}, quotes={})
        selected = rc1_preview.preview(db, prior, account, bind_account=True)
        key = selected.saved["request_id"]
        assert len(selected.plan.buys) == 20
        with psycopg.connect(execution_dsn, autocommit=True) as orders:
            postgres.initialize(orders)
            execution.initialize(orders)
            paper_coordination.initialize(orders)
            postgres.save_result(orders, key, selected.saved, target=day, payload=selected.saved["proposal"])
            approval = paper_coordination.approve(orders, selected.saved, broker.account_id, day)
            with pytest.raises(SystemExit, match="74"):
                paper_open.execute_approved(orders, broker, orders, day, selected, approval)
            assert len(broker.accepted) == 11
            eleventh = list(broker.accepted)[-1]
        with psycopg.connect(execution_dsn, autocommit=True) as orders:
            result = paper_open.execute_approved(orders, broker, orders, day, selected, approval)
            assert result["status"] == "reconciled" and len(result["orders"]) == 20
            assert paper_open.execute_approved(orders, broker, orders, day, selected, approval) == result
            assert len(broker.accepted) == 20 and broker.lookups == [eleventh]
            directory = {s: listing(day, ticker=t, asset_id=UUID(s), issuer_id="SID:" + s, cusip=t.zfill(9))
                         for s, t in tickers.items()}
            statement = v3_statement.Statement(account=broker.account_id, session=str(prior), cash="125000")
            settled = rc1_reconcile.reconcile(orders, orders, selected, approval, statement, broker.snapshot(),
                                             {r.ticker: r for r in directory.values()})
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,70)", [(s,) for s in tickers])
        review = v3_feed.DistributionReview(reference="observed", session=str(day), listings=directory,
                                           ordinary={}, unresolved=())
        v3_posting.prepare(db, feed(), day, first["request_id"], first["plan_digest"], directory,
                           distributions=review)
        receipt = execution.run_simulated_open(offline, day, v3_digest=first["plan_digest"])
        assert receipt["status"] == "reconciled"
        simulated_holdings = dict(db.execute("SELECT security_id,shares FROM stocker_sim.positions"))
        assert simulated_holdings == {str(assets[k]): v for k, v in broker.held.items()}
        cash, = db.execute("SELECT balance FROM stocker_sim.cash").fetchone()
        assert round(cash, 2) == settled.cash == 0
        rc1_collect.collect(offline, tmp_path, day, NOW + timedelta(days=1))
        second = rc1_project.project(db, day, simulated)
        assert second["plan"]["target_core_exposure"] == "1"
        assert not second["plan"]["shadow_book"]["entries"]
        assert not any(h["exit_reason"] for h in second["plan"]["shadow_book"]["holdings"])
        assert {h["security_id"] for h in second["plan"]["shadow_book"]["holdings"]} == set(tickers)
        assert rc1_project.project(db, day, simulated) == second
        assert rc1_collect.rc1_prices.capture.call_count == 2
        assert rc1_collect.rc1_actions.capture.call_count == 2
