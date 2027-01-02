"""Only disconnected fixture reads. Agreement findings cannot be used for execution."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira import inventory
from aegis_sender import transfer_review as review
from test_ira_inventory import ACCOUNT, ASSETS, MS, NUMBER, OLD, ORDER, read
from test_ira_suspension_study import SCOPE as TEMPLATE, SECOND, START, _step


ORIGIN = TEMPLATE.model_copy(update={"account": ACCOUNT})
NEXT = ORIGIN.model_copy(update={"epoch": UUID(int=4), "opening_plan": "c"*64})
SINCE = START - 360*SECOND


def _sample(previous=None, phase="start", cash="1000", *, scope=ORIGIN, **kwargs):
    step = _step(previous.step if previous else None, phase, cash, scope=scope, **kwargs)
    facts = step.first.facts
    rows, fills = [], []
    for entry in step.ledger:
        if entry.kind in ("BUY", "SELL"):
            uid = ORDER if entry.kind == "BUY" else UUID(int=302)
            side = entry.kind.lower()
            rows.append(dict(id=entry.key, activity_type="FILL", order_id=str(uid), symbol=OLD.symbol,
                             asset_id=str(OLD.asset), side=side, type="fill", qty="1", cum_qty="1",
                             leaves_qty="0", price=str(entry.amount), transaction_time=entry.at.isoformat()))
            fills.append(inventory.FilledOrder(order=uid, asset=OLD.asset, symbol=OLD.symbol, side=side,
                                               quantity=D(1), price=entry.amount, gross=entry.amount,
                                               sent=entry.at - MS, filled=entry.at))
        else:
            net = -entry.amount if entry.kind in ("CSW", "FEE") else entry.amount
            rows.append(dict(id=entry.key, activity_type=entry.kind, created_at=entry.at.isoformat(),
                             status="executed", currency="USD", net_amount=str(net), date="2027-01-04"))
    first = read(step.first.at, since=facts.since, rows=rows)
    first.positions.clear()
    if not facts.no_positions:
        first.positions.append(dict(asset_id=str(OLD.asset), symbol=OLD.symbol, asset_class="us_equity",
                                    qty="1", qty_available="1", side="long"))
    long_value = D(0) if facts.no_positions else D(900)
    first.account.update(cash=cash, buying_power=cash, long_market_value=str(long_value),
                         equity=str(D(cash) + long_value))
    for key, value in (("pending_transfer_in", facts.pending_in), ("pending_transfer_out", facts.pending_out)):
        if value is None:
            del first.account[key]
        else:
            first.account[key] = str(value)
    second = replace(deepcopy(first), started=step.second.at - MS, received=step.second.at)
    return review.Sample(step=step, first=first, second=second, planned=False, fills=tuple(fills))


def _result(*history, **changes):
    args = dict(current=ORIGIN, number=NUMBER, assets=ASSETS, since=SINCE, expected=review.digest(history),
                now=history[-1].second.received)
    result = review.compare(ORIGIN, history, **(args | changes))
    assert result.held is True and result.trading is False
    return result.finding


def test_instruction_order_comes_from_time_even_when_activity_ids_sort_in_reverse():
    start = _sample()
    buy_first = (("z::buy", "BUY", "100"), ("a::sell", "SELL", "100"))
    sell_first = (("z::sell", "SELL", "100"), ("a::buy", "BUY", "100"))
    assert _result(start, _sample(start, "observe", rows=sell_first)) == "stopped"
    assert _result(start, _sample(start, "observe", rows=buy_first)) == "agreement"


@pytest.mark.parametrize("fault", ["queued", "equity", "unposted"])
def test_contradictory_observations_cannot_establish_continuity(fault):
    start = _sample()
    if fault == "unposted":
        pause = _sample(start, "suspend")
        posted = _sample(pause, "transfer", "900", rows=(("t::1", "CSW", "100"),))
        for raw in posted.first, posted.second:
            raw.pages[0].rows[0]["date"] = "2099-01-01"
        assert _result(start, pause, posted) == "stopped"
        return
    buy = _sample(start, "observe", "100", rows=(("order::1", "BUY", "900"),), no_positions=False)
    buy.second.account.update(long_market_value="901", equity="1001")
    assert _result(start, buy) == "agreement"
    if fault == "queued":
        order, = buy.fills
        buy = buy.model_copy(update={"fills": (order.model_copy(update={"sent": start.second.received}),)})
    else:
        buy.second.account.update(equity="-1")
    assert _result(start, buy) == "stopped"


def test_unavailable_amounts_stay_unknown_to_execution():
    missing = _sample()
    assert _result(missing) == "agreement"
    strict = inventory.compare(missing.first, missing.second, account=ACCOUNT, number=NUMBER, assets=ASSETS,
                               now=missing.second.received, since=SINCE, transfer_planned=False)
    assert strict.transfers == "unknown" and strict.commitments is strict.settled is None
    assert _result(_sample(pending_in=D(0), pending_out=D(0))) == "explicit_zero"
    assert _result(missing, now=START + 2*SECOND) == "agreement"
    assert _result(missing, now=START + 2*SECOND + MS) == "stopped"
    assert _result(missing, now=START) == "stopped"
    assert _result(missing, since=SINCE + MS) == "stopped"
    assert _result(missing, number="OTHER0001") == "stopped"
    for key, value in (("account", UUID(int=99)), ("mandate", "d"*64),
                       ("opening_plan", "a"*64), ("epoch", UUID(int=90))):
        assert _result(missing, current=ORIGIN.model_copy(update={key: value})) == "stopped"


@pytest.mark.parametrize("change", [
    {"pending_transfer_in": "0"}, {"pending_transfer_out": "0"}, {"pending_transfer_out": "0.01"},
    {"pending_transfer_in": None, "pending_transfer_out": None}, {"cash": "999.99", "equity": "999.99"},
    {"buying_power": "999.99"}, {"accrued_fees": "0.01"}, {"pending_reg_taf_fees": None},
    {"intraday_adjustments": "-1"}, {"id": str(UUID(int=13))},
])
def test_paired_wire_conflicts_stop_even_if_the_separate_journal_is_clean(change):
    start = _sample()
    start.second.account.update(change)
    assert _result(start) == "stopped"
    start.first.account.update(change)
    assert _result(start) == "stopped"


def test_order_commitment_and_owner_failures_stop_before_any_inference():
    start = _sample()
    for planned in (None, True):
        assert _result(start.model_copy(update={"planned": planned})) == "stopped"
    for change in (dict(no_automatic_transfers=False), dict(wait_for_suspension=False),
                   dict(at=START - 300*SECOND), dict(settled=D("999.99"))):
        owner = start.step.owner.model_copy(update=change)
        assert _result(start.model_copy(update={"step": start.step.model_copy(update={"owner": owner})})) == "stopped"
    for raw in start.first, start.second:
        raw.orders.append(dict(id=str(ORDER), asset_id=str(OLD.asset), side="buy", client_order_id="held",
                               symbol=OLD.symbol, asset_class="us_equity", notional="5", filled_qty="0",
                               type="market", time_in_force="day", status="new", extended_hours=False, order_class=""))
    assert _result(start) == "stopped"


def test_restart_replays_orders_postings_and_the_entire_retained_observation():
    start = _sample()
    buy = _sample(start, "observe", "100", rows=(("exec::1", "BUY", "900"),), no_positions=False)
    assert _result(start, buy) == "agreement"
    sale = _sample(buy, "observe", "1020.99",
                   rows=(("exec::2", "SELL", "920"), ("fee::1", "FEE", ".01"), ("div::1", "DIV", "1")))
    history = (start, buy, sale)
    pin = review.digest(history)
    restored = tuple(review.Sample.model_validate_json(s.model_dump_json()) for s in history)
    assert _result(*restored, expected=pin) == "agreement"
    assert _result(*restored[1:], expected=pin) == "stopped"
    assert _result(*restored[:2], expected=pin) == "stopped"
    # Equal account facts alone cannot replace earlier evidence in the retained digest.
    restored[0].second.account["cash"] = "1000.00"
    assert _result(*restored) == "agreement"
    assert _result(*restored, expected=pin) == "stopped"
    assert _result(start, buy.model_copy(update={"fills": ()})) == "stopped"
    for raw in sale.first, sale.second:
        raw.pages[0].rows[1]["net_amount"] = "-0.02"
        raw.pages[0].rows[2]["net_amount"] = "1.01"
    assert _result(*history) == "stopped"
    for raw in buy.first, buy.second:
        raw.positions[0].update(qty="2", qty_available="2")
    assert _result(start, buy) == "stopped"


def test_hidden_transfer_is_indistinguishable_until_visible_then_a_clean_retry_stays_stopped():
    start = _sample()
    observation = _sample(start, "observe")
    # Whether a movement exists outside both sources is unknowable in this identical trace.
    assert _result(start, observation) == "agreement"
    assert _result(start, _sample(start, "observe", "999.99")) == "stopped"
    assert _result(start, _sample(start, "observe", since=start.second.received + MS)) == "stopped"
    for bad in (_sample(start, "stop"), _sample(start, "observe", pending_out=D(1)),
                _sample(start, "observe", pending_in=D(0)), _sample(start, "observe", orders_resolved=False)):
        clean = _sample(bad, "observe", pending_in=D(0), pending_out=D(0))
        assert _result(start, bad, clean) == "stopped"


@pytest.mark.parametrize("kind,cash", [("CSD", "1100"), ("CSW", "900")])
def test_transfer_requires_acknowledged_suspension_then_posting_then_new_owner_epoch(kind, cash):
    start = _sample()
    movement = (("transfer::1", kind, "100"),)
    assert _result(start, _sample(start, "transfer", cash, rows=movement)) == "stopped"
    pause = _sample(start, "suspend")
    assert _result(start, pause) == "suspended"
    posted = _sample(pause, "transfer", cash, rows=movement)
    history = start, pause, posted
    assert _result(*history) == "reconciled"
    assert _result(*history, _sample(posted, "resume", cash)) == "stopped"
    resumed = _sample(posted, "resume", cash, scope=NEXT)
    assert _result(*history, resumed) == "stopped"
    assert _result(*history, resumed, current=NEXT) == "agreement"
    for raw in posted.first, posted.second:
        raw.pages[0].rows[0]["status"] = "pending"
    assert _result(*history, resumed, current=NEXT) == "stopped"
