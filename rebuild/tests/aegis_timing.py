"""One virtual clock and an offline transport. Leave PaperClient accounting and pacing intact."""

from datetime import date, datetime, timedelta
from decimal import Decimal as D, ROUND_DOWN
import json
from uuid import UUID

from stocker_batch import aegis_paper, execution, paper_buy, paper_morning, paper_orders, paper_sell
from stocker_batch import rc1_budget, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperClient
from stocker_batch.planning import closing_calendar

# Dec 29 intent-to-completion intervals, seconds. Excludes pauses between supervised batches.
EMPIRICAL = (19.129, 62.288, 4.098, .860, .925, 1.057, 3.175, 2.322, 1.225, 1.752,
             .599, 2.859, .931, 2.019, 1.718, 6.459, 1.019, 4.577, .546, 1.520)


class TimedBroker:
    def __init__(self, monkeypatch, broker):
        self.patch, self.broker = monkeypatch, broker
        self.client = PaperClient("offline", "offline", broker.account_id)
        monkeypatch.setattr(self.client, "_request", self._request)
        monkeypatch.setattr(broker, "snapshot", self._snapshot)
        for module in (paper_morning, paper_orders, rc1_budget, rc1_supervised):
            monkeypatch.setattr(module, "monotonic", lambda: self.elapsed)
        for module in (aegis_paper, paper_orders, rc1_budget):
            monkeypatch.setattr(module, "sleep", self.wait)
        for module in (paper_buy, paper_sell):
            monkeypatch.setattr(module, "finish", self._receipt)
            monkeypatch.setattr(module, "intent_block", self._before_intent)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now().astimezone(tz)

        monkeypatch.setattr(v3_broker, "datetime", Clock)

    def start(self, *, delays=(), prices=None, latency=.1, posting=0., cash_lag=0., lag_side=None,
              partial=False, startup=0., skew=0., first_intent=0., spacing=0.):
        """Start a session at 09:32 ET. All latency, startup and posting inputs are in seconds."""
        self.delays, self.prices, self.partial = delays or (0.,), prices or {}, partial
        self.latency, self.posting, self.cash_lag, self.lag_side = latency, posting, cash_lag, lag_side
        self.skew, self.elapsed = skew, startup
        self.first_intent, self.spacing = first_intent, spacing
        self.post_times, self.proof_times = [], []
        self.posted, self.next_request = True, 0.
        self.calls, self.posts, self.activity, self.events = [], [], [], []
        self.charges = {}
        self.partials = self.stale = 0
        self.cash_at = self.power_at = 0.
        day = self.broker.session
        calendar = closing_calendar(day)
        self.origin = calendar.session_open(day).to_pydatetime() + timedelta(minutes=2)
        self.close = calendar.session_close(day).isoformat()
        self.patch.setattr(paper_morning, "utcnow", self.now)
        self.wait(0)

    def now(self):
        return self.origin + timedelta(seconds=self.elapsed)

    def _receipt(self, connection, result):
        saved = execution.finish(connection, result)
        if saved["status"] == "reconciled":
            self.proof_times.append(self.elapsed)
        return saved

    def _before_intent(self, client):
        # Pad only the unmodelled part of observed intervals, before authority and capacity checks.
        earliest = self.proof_times[-1] + self.spacing if self.proof_times else self.first_intent
        self.wait(max(0., earliest - self.elapsed))
        return paper_orders.intent_block(client)

    def wait(self, seconds):
        self.elapsed += seconds
        self.broker.timestamp = self.now().isoformat()
        while self.events and self.events[0][0] <= self.elapsed:
            self._fill(*self.events.pop(0))

    def _post(self, order):
        broker = self.broker
        oid = order["client_order_id"]
        assert oid not in broker.accepted and not self.events
        assert self.posted and self.elapsed < 780
        symbol = order["symbol"]
        self.price = self.prices.get(symbol, broker.price)
        self.before = broker.cash
        if order["side"] == "buy":
            cost = D(order["notional"])
            assert 0 < cost <= broker.cash
            qty = (cost / self.price).quantize(D(".000000001"), rounding=ROUND_DOWN)
        else:
            qty = D(order["qty"])
            assert order["side"] == "sell" and 0 < qty <= broker.held[symbol]
        broker.accepted[oid] = dict(order, id=str(UUID(int=1000 + len(broker.accepted))),
                                    status="new", filled_qty="0", filled_at=None, filled_avg_price=None)
        delay = self.delays[len(self.posts) % len(self.delays)]
        self.posts.append(order)
        self.post_times.append(self.elapsed)
        if self.partial and delay:
            half = (qty / 2).quantize(D(".000000001"), rounding=ROUND_DOWN)
            assert 0 < half < qty
            self.events.append((self.elapsed + delay / 2, oid, half, False))
        self.events.append((self.elapsed + delay, oid, qty, True))

    def _fill(self, at, oid, qty, final):
        broker = self.broker
        row = broker.accepted[oid]
        symbol, side = row["symbol"], row["side"]
        delta = qty - D(row["filled_qty"])
        direction = 1 if side == "buy" else -1
        broker.held[symbol] = broker.held.get(symbol, D(0)) + direction * delta
        if not broker.held[symbol]:
            del broker.held[symbol]
        broker.cash = self.before - direction * round(qty * self.price, 2)
        self.posted = False
        if final and self.lag_side in (None, side):
            self.cash_at, self.power_at = at + self.cash_lag, at + self.posting
        stamp = (self.origin + timedelta(seconds=at)).isoformat()
        row.update(status="filled" if final else "partially_filled", filled_qty=str(qty),
                   filled_avg_price=str(self.price), filled_at=stamp)
        self.activity.append(dict(id=f"fill-{broker.session}-{len(self.activity)}", order_id=row["id"],
                                  qty=str(delta), symbol=symbol, activity_type="FILL", side=side,
                                  price=str(self.price), transaction_time=stamp))

    def _snapshot(self):
        b = self.broker
        return v3_broker.Snapshot(b.account_id, b.session, b.cash, tuple(b.positions()),
                                  v3_broker.capture(b.session, self.activity))

    def _request(self, path, *, order, allow_missing):
        budget = self.client.opening_budget
        self.charges[budget] = self.charges.get(budget, 0) + 1
        assert budget is not None and budget.calls == self.charges[budget] <= 512
        assert self.elapsed + 1e-9 >= self.next_request
        self.next_request = self.elapsed + (.5 if order is None else 0.)
        self.calls.append(path)
        b = self.broker
        if order is not None:
            assert path == "/v2/orders"
            self._post(order)
        self.wait(self.latency)
        if path == "/v2/clock":
            return dict(is_open=True, timestamp=(self.now() - timedelta(seconds=self.skew)).isoformat(),
                        next_close=self.close)
        if path == "/v2/account":
            cash = self.before if self.elapsed < self.cash_at else b.cash
            power = self.before if self.elapsed < self.power_at else b.cash
            self.posted = cash == power == b.cash
            self.stale += not self.posted
            return dict(id=str(b.account_id), currency="USD", cash=str(cash), equity=b.last_equity,
                        status="ACTIVE", last_equity=b.last_equity, trading_blocked=False, account_blocked=False,
                        trade_suspended_by_user=False, buying_power=str(power), multiplier="1")
        if path == "/v2/positions":
            return [dict(symbol=s, qty=str(q), asset_id=str(b.assets[s]), side="long") for s, q in b.held.items()]
        if path.startswith("/v2/orders?status=open"):
            return [dict(row) for row in b.accepted.values() if row["status"] != "filled"]
        if path.startswith("/v2/account/activities?date="):
            day = date.fromisoformat(path.split("=")[1].split("&")[0])
            return self.activity.copy() if day == b.session else [json.loads(a.content) for a in b.history.get(day, ())]
        if order is not None:
            row = b.accepted[order["client_order_id"]]
        else:
            row = b.request(path, allow_missing=allow_missing)
        if row and row["status"] == "partially_filled":
            self.partials += 1
        return dict(row) if row else None
