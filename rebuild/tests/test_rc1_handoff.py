"""An end-to-end native formation across two journals, with no real transport."""

from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import alpaca_paper, execution, paper_coordination, paper_open, postgres
from stocker_batch import rc1_collect, rc1_panel, rc1_preview, rc1_project, rc1_reconcile, rc1_targets
from stocker_batch import v3_broker, v3_feed, v3_posting, v3_statement
from test_rc1_admission import common_start, reference
from test_rc1_panel import following
from test_rc1_prices import NOW
from test_v3_feed import listing, feed
from test_v3_history import initialize


class Broker:
    account_id = UUID(int=901)

    def __init__(self, session, assets, *, price=70, interrupt=11):
        self.price = Decimal(price)
        self.interrupt = interrupt
        self.session = session
        self.assets = assets
        self.accepted, self.held, self.lookups = {}, {}, []
        self.cash = Decimal(0)
        self.status, self.last_equity = "ACTIVE", "2000"
        self.timestamp = f"{session}T09:32:00-05:00"

    def account(self, model=alpaca_paper.PaperAccount):
        return model.model_validate(dict(id=self.account_id, currency="USD", cash=str(self.cash),
                                         status=self.status, last_equity=self.last_equity,
                                         trading_blocked=False, account_blocked=False, trade_suspended_by_user=False))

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
        assert path == "/v2/orders"
        symbol, oid = order["symbol"], order["client_order_id"]
        assert oid not in self.accepted
        if order["side"] == "buy":
            cost = Decimal(order["notional"])
            assert 0 < cost <= self.cash
            self.cash -= cost
            qty = (cost / self.price).quantize(Decimal(".000000001"), rounding=ROUND_DOWN)
            self.held[symbol] = self.held.get(symbol, Decimal(0)) + qty
        else:
            assert order["side"] == "sell"
            qty = Decimal(order["qty"])
            assert 0 < qty <= self.held[symbol]
            self.cash += qty * self.price
            self.held[symbol] -= qty
            if not self.held[symbol]:
                del self.held[symbol]
        self.accepted[oid] = dict(order, status="filled", filled_qty=str(qty),
                                  filled_avg_price=str(self.price), id=str(UUID(int=1000 + len(self.accepted))),
                                  filled_at=self.timestamp)
        if len(self.accepted) == self.interrupt:
            raise SystemExit(74)
        return self.accepted[oid]

    def snapshot(self):
        activities = [dict(id=f"fill-{self.session}-{i}", order_id=order["id"],
                           qty=order["filled_qty"], symbol=order["symbol"],
                           activity_type="FILL", side=order["side"], price=order["filled_avg_price"],
                           transaction_time=order["filled_at"])
                      for i, order in enumerate(self.accepted.values()) if order["filled_at"] == self.timestamp]
        return v3_broker.Snapshot(self.account_id, self.session, self.cash, tuple(self.positions()),
                                  v3_broker.capture(self.session, activities))


@pytest.mark.parametrize("balance, amount, residual", [
    ("125000", "6250", "0"),
    ("100001.28", "5000.06", "0.08"),
])
def test_native_formation_matches_recovered_paper_batch(disposable_databases, tmp_path, monkeypatch,
                                                        balance, amount, residual):
    offline, execution_dsn = disposable_databases(), disposable_databases()
    catalog, prices, verified = common_start()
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
        rc1_collect.figi_cache.initialize(db)
        rc1_collect.collect(offline, tmp_path, prior, NOW, intervals=intervals)
        simulated = UUID(int=902)
        first = rc1_project.project(db, prior, simulated, Decimal(balance))
        tickers = first["plan"]["action_tickers"]
        assets = {ticker: UUID(sid) for sid, ticker in tickers.items()} | {"BIL": UUID(int=900)}
        broker = Broker(day, assets)
        broker.cash = Decimal(balance)
        broker.last_equity = balance
        account = rc1_targets.Account(account=broker.account_id, session=str(day), prior_equity=balance,
                                      cash=balance, assets=assets, balances={}, quotes={})
        from stocker_batch import rc1_paper_check

        path = tmp_path / "private.json"
        marks = {}
        rc1_targets._identities(db, prior, rc1_collect.latest(db)[3], first["plan"],
                                require_panel=True, prices=marks)
        priced = account.model_copy(update={"price_session": prior, "quotes": marks})
        path.write_text(priced.model_dump_json())
        with monkeypatch.context() as offline_only:
            offline_only.setattr(alpaca_paper, "client_from_environment", Mock(side_effect=AssertionError))
            offline_only.delenv("STOCKER_RC1_DIRECTORY", raising=False)
            assert rc1_paper_check.run(offline, prior, path)["reason"] == "RC1_ISSUER_REFERENCE_INVALID"
            reference(offline_only, assets, NOW)
            report = rc1_paper_check.run(offline, prior, path)
            assert report["status"] == "preview" and report["evidence"] == "operator_only", report
            assert len(report["legs"]) == 20 and str(account.account) not in str(report)
            assert Decimal(report["buys"]) == Decimal(amount) * 20 and report["shortfall"] == "0"
            assert report["funding"] == "fractional-posted-v2"
            path.write_text(priced.model_copy(update={"account": simulated}).model_dump_json())
            assert rc1_paper_check.run(offline, prior, path)["reason"] == "RC1_ACCOUNT_SCOPE_INVALID"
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
            assert len(broker.held) == 20 and all(Decimal(o["notional"]) == Decimal(amount) for o in broker.accepted.values())
            directory = {s: listing(day, ticker=t, asset_id=UUID(s), issuer_id="SID:" + s, cusip=t.zfill(9))
                         for s, t in tickers.items()}
            statement = v3_statement.Statement(account=broker.account_id, session=str(prior), cash=balance)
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
        assert round(cash, 2) == settled.cash == Decimal(residual)
        rc1_collect.collect(offline, tmp_path, day, NOW + timedelta(days=1))
        second = rc1_project.project(db, day, simulated)
        assert second["plan"]["target_core_exposure"] == "1"
        assert not second["plan"]["shadow_book"]["entries"]
        assert not any(h["exit_reason"] for h in second["plan"]["shadow_book"]["holdings"])
        assert {h["security_id"] for h in second["plan"]["shadow_book"]["holdings"]} == set(tickers)
        assert rc1_project.project(db, day, simulated) == second
        assert rc1_collect.rc1_prices.capture.call_count == 2
        assert rc1_collect.rc1_actions.capture.call_count == 2


def test_forced_sentinel_path_preserves_the_reduction_and_posts_each_trade_once(disposable_database):
    from test_rc1_targets import A, BILL, projection

    assets = {"A": A, "BIL": BILL}
    broker = Broker(date(2026, 12, 7), assets, price=100, interrupt=1)
    broker.held, broker.cash = {"A": Decimal(16)}, Decimal(400)
    prior = v3_statement.Statement(account=broker.account_id, session=str(broker.session), cash="400")
    before = "1"
    with psycopg.connect(disposable_database, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)
        for i, (target, positions, cash, orders) in enumerate([
            ("0.55", {"A": Decimal("8.8"), "BIL": 9}, 220, 2),
            ("0", {"BIL": 20}, 0, 4),
            ("0", {"BIL": 20}, 0, 4),
            ("1", {"A": 16}, 400, 6),
        ]):
            day = broker.session + timedelta(days=1)
            broker.session = day
            broker.timestamp = f"{day}T09:32:00-05:00"
            case = projection(target, before)
            case["shadow_book"].update(entries=[], session=str(prior.session))
            case.update(action_tickers={str(A): "A"}, target_session=str(day))
            account = rc1_targets.Account(account=broker.account_id, session=str(day), prior_equity="2000",
                                          cash=str(prior.cash), assets=assets,
                                          balances={s: str(v) for s, v in broker.held.items()},
                                          quotes={"A": "100", "BIL": "100"})
            proposal = dict(session=str(day), account=account.model_dump(mode="json"), exposure=target,
                            legs=rc1_targets._size(case, account), request_id=str(i) * 64, plan_digest="c" * 64)
            selected = rc1_preview._compile(proposal, bind_account=i == 0)
            key = selected.saved["request_id"]
            postgres.save_result(db, key, selected.saved, target=day, payload=proposal)
            approval = paper_coordination.approve(db, selected.saved, broker.account_id, day)
            def run():
                return paper_open.execute_approved(db, broker, db, day, selected, approval)
            if not i:
                with pytest.raises(SystemExit, match="74"):
                    run()
                original, = broker.accepted
                assert broker.held == {"A": Decimal("8.8")}
            receipt = run()
            assert receipt["status"] == ("no_trade" if before == target else "reconciled")
            assert run() == receipt and broker.lookups == [original]
            assert len(broker.accepted) == orders and broker.held == positions and broker.cash == cash
            directory = {s: listing(day, ticker=s, asset_id=a) for s, a in assets.items()}
            statement = rc1_reconcile.reconcile(db, db, selected, approval, prior, broker.snapshot(), directory)
            assert statement.cash == cash and len(statement.seen) == orders
            before, prior = target, statement
