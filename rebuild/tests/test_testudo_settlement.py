"""Offline broker observations for Testudo settlement and lost acknowledgements."""

from dataclasses import replace
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import testudo_execution as sizing, testudo_settlement as book, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_testudo_execution import inputs


class Broker:
    def __init__(self, account):
        self.account = account
        self.balances = account.balances.copy()
        self.cash = account.cash
        self.rows = []
        self.commands = set()

    def observe(self):
        day = self.account.session
        positions = tuple(v3_broker.Position(symbol=s, asset_id=self.account.assets[s], side="long", qty=str(q))
                          for s, q in self.balances.items())
        return v3_broker.Snapshot(self.account.account, day, self.cash, positions,
                                  v3_broker.capture(day, self.rows))

    def fill(self, command, price=D(1)):
        assert command.identifier not in self.commands
        self.commands.add(command.identifier)
        order = UUID(int=len(self.commands))
        name = command.symbol
        sale = command.side == "sell"
        units = command.amount if sale else command.amount / price
        self.cash += round(units * price, 2) * (1 if sale else -1)
        self.balances[name] = self.balances.get(name, D(0)) + units * (-1 if sale else 1)
        if not self.balances[name]:
            del self.balances[name]
        self.rows.append(dict(id=f"fill-{order}", activity_type="FILL", symbol=name, side=command.side,
                              client_order_id=command.identifier,
                              asset_id=str(command.asset), order_id=str(order), qty=str(units), price=str(price),
                              transaction_time=f"{self.account.session}T15:00:00Z"))
        return book.Fill(command=command, order=order, status="filled", shares=str(units), price=str(price))


def begin(**options):
    args = inputs(**options)
    proposal = sizing.prepare(**args)
    broker = Broker(args["account"])
    return proposal, broker, book.Progress(digest=proposal.digest)


def step(proposal, broker, previous, fill=None):
    return book.settle(proposal, previous, broker.observe(), multiplier=D(1), power=broker.cash, fill=fill)


@pytest.mark.parametrize(("scenario", "price", "orders"), [
    (dict(initial=True), D(1), 4), ({}, D(40), 2), (dict(band=True), D(40), 3), (dict(band=True), D(".01"), 1)])
def test_one_identity_and_one_outstanding_command(scenario, price, orders):
    proposal, broker, previous = begin(**scenario)
    state = step(proposal, broker, previous)
    while state.pending:
        assert step(proposal, broker, state) == state
        fill = broker.fill(state.pending, price if state.pending.side == "sell" else D(1))
        with pytest.raises((ValueError, PaperReadBlocked)):
            step(proposal, broker, state)
        state = step(proposal, broker, state, fill)
    assert len(broker.commands) == orders and state.complete and not state.remaining
    assert state == step(proposal, broker, state)
    if scenario.get("band"):
        assert broker.cash >= 100


@pytest.mark.parametrize("fault", ["partial", "extra_cash", "wrong_fill", "asset", "unexpected", "foreign",
                                    "id", "absent_id"])
def test_no_funding_without_exact_sale_and_independent_evidence(fault):
    proposal, broker, previous = begin(band=True)
    state = step(proposal, broker, previous)
    response = broker.fill(state.pending, D(40))
    if fault == "partial":
        broker.rows[0]["qty"] = "1"
    if fault == "extra_cash":
        broker.cash += D(".01")
    if fault == "wrong_fill":
        response = response.model_copy(update={"order": UUID(int=987)})
    if fault == "asset":
        broker.rows[0]["asset_id"] = str(UUID(int=74))
    if fault == "id":
        broker.rows[0]["client_order_id"] = "unrelated"
    if fault == "absent_id":
        broker.rows[0].pop("client_order_id")
    if fault == "unexpected":
        broker.rows.append(dict(broker.rows[0], id="other", order_id=str(UUID(int=22))))
    if fault == "foreign":
        broker.account = broker.account.model_copy(update={"account": UUID(int=729)})
    with pytest.raises((ValueError, PaperReadBlocked)):
        step(proposal, broker, state, response)


def test_frozen_limit_and_exact_command():
    proposal, broker, previous = begin(band=True)
    state = step(proposal, broker, previous)
    state = step(proposal, broker, state, broker.fill(state.pending, D(40)))
    assert state.pending.side == "buy"
    observed = broker.observe()
    duplicate = replace(observed, positions=observed.positions + observed.positions[:1])
    with pytest.raises(PaperReadBlocked):
        book.settle(proposal, state, duplicate, multiplier=D(1), power=broker.cash)
    assert book.settle(proposal, state, broker.observe(), multiplier=D(1), power=broker.cash - 1) == state
    response = broker.fill(state.pending)
    wrong = response.command.model_copy(update={"identifier": "wrong"})
    with pytest.raises(ValueError):
        step(proposal, broker, state, response.model_copy(update={"command": wrong}))
    with pytest.raises(ValueError):
        book.settle(proposal, state, replace(broker.observe(), positions=()), multiplier=D(1), power=broker.cash,
                    fill=response)


def test_zero_affordable_ordinary_purchase_carries_its_budget():
    args = inputs()
    account = args["account"].model_copy(update={"cash": D(0)})
    proposal = sizing.prepare(**(args | dict(account=account, buying_power=D(0))))
    broker = Broker(account)
    state = step(proposal, broker, book.Progress(digest=proposal.digest))
    done = step(proposal, broker, state, broker.fill(state.pending, D(".01")))
    assert done.complete and done.remaining == proposal.plan.buys and done.remaining
