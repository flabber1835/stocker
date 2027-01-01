"""Two synthetic, investment-aware observation batches outside the dispatch window."""
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira import acquisition, guard, pacing, reentry_reads as reads
from test_ira_acquisition import US, _batch
from test_ira_directory import _bulk
from test_ira_inventory import ACCOUNT, ASSETS, BILL, MS, NUMBER, ORDER, posting


SINCE = datetime(2026, 12, 31, 21, tzinfo=UTC)
CUTOFF = datetime(2027, 1, 4, 14, 45, tzinfo=UTC)
CLOSE = CUTOFF.replace(hour=21, minute=0)
NEXT = datetime(2027, 1, 5, 14, 30, tzinfo=UTC)
PLAN = guard.Plan(account=ACCOUNT, close=SINCE.date(), opening=CUTOFF.date(), lineage="a" * 64,
                  capital=D(600), exposure=D(".5"), cash=D(100), power=D(100), settled=D(100),
                  reuse_posted=False, commitments=D(0), lines=tuple(
                      guard.Line(asset=a.asset, symbol=a.symbol, raw_close=D(100), buy=D(0), sell=D(0),
                                 start=D("1.000000001") if a.symbol != "NEW" else D(0)) for a in ASSETS))


def _case(start=CUTOFF):
    def orders(at):
        return reads.AllOrders(SINCE, at + 100*MS, at + 600*MS, [])

    second = start + 700*MS
    stamp = start + 1400*MS
    closing = CLOSE if start < CLOSE else NEXT.replace(hour=21, minute=0)
    clock = acquisition.Reply("clock", start + 1300*MS, start + 1500*MS,
                              dict(is_open=start < CLOSE, timestamp=stamp.isoformat(),
                                   next_open=NEXT.isoformat(), next_close=closing.isoformat()))
    pair = reads.Pair(_bulk(_batch(start, ASSETS, SINCE, ())), _bulk(_batch(second, ASSETS, SINCE, ())),
                      orders(start), orders(second), clock,
                      pacing.Window(start, start + 2000*MS, 1, 3, True, 15), False)
    return pair, dict(plan=PLAN, number=NUMBER, bill=BILL, earliest=start, now=pair.window.end)


def _reject(pair, **args):
    with pytest.raises(ValueError, match="^Unverified Roth reentry reads$") as error:
        reads.verify(pair, **args)
    assert error.value.__cause__ is error.value.__context__ is None


def _body(batch, kind):
    return next(r.body for r in batch.replies if r.kind == kind)


@pytest.mark.parametrize("kind", ["account", "configuration", "positions", "orders", "directory", "activities"])
def test_retiming_an_old_reply_does_not_supply_independent_evidence(kind):
    pair, args = _case()
    original = _body(pair.first, kind)
    assert _body(pair.second, kind) == original
    reads.verify(pair, **args)
    replies = tuple(replace(r, body=original) if r.kind == kind else r for r in pair.second.replies)
    _reject(replace(pair, second=replace(pair.second, replies=replies)), **args)


@pytest.mark.parametrize("kind", ["directory", "positions", "activities"])
def test_new_containers_with_reused_nested_rows_are_not_fresh(kind):
    pair, args = _case()
    first, second = (_body(batch, kind) for batch in (pair.first, pair.second))
    if kind == "activities":
        first, second = first.rows, second.rows
        first.append(posting(1))
        second.append(posting(1))
    reads.verify(pair, **args)
    second[0] = first[0]
    _reject(pair, **args)


def test_aliases_across_endpoints_include_clock_and_both_order_histories():
    pair, args = _case()
    _reject(replace(pair, first_orders=replace(pair.first_orders, rows=_body(pair.second, "orders"))), **args)
    _reject(replace(pair, second_orders=replace(pair.second_orders, rows=pair.first_orders.rows)), **args)
    pair.second_orders.rows.append({"metadata": {"details": []}})
    pair.clock.body["metadata"] = {"details": []}
    reads.verify(pair, **args)
    pair.clock.body["metadata"]["details"] = pair.second_orders.rows[0]["metadata"]["details"]
    _reject(pair, **args)


@pytest.mark.parametrize("start", [CUTOFF, CLOSE - 2000*MS - US, CLOSE, NEXT - 2000*MS - US])
def test_valid_session_and_after_hours_keep_age_and_unknown_settlement(start):
    pair, args = _case(start)
    _body(pair.second, "account").update(equity="604", long_market_value="504")
    result = reads.verify(pair, **args)
    assert result.observed == start and result.since == SINCE and result.commitments == 0
    assert len(result.positions) == 2 and not result.trading and result.settled is None
    assert NUMBER not in repr(pair) + repr(pair.first_orders) + repr(result)


@pytest.mark.parametrize("start", [CUTOFF - US, CLOSE - 2000*MS, CLOSE - 100*MS, NEXT - 2000*MS, NEXT])
def test_no_early_reentry_or_straddled_bell(start):
    pair, args = _case(start)
    _reject(pair, **args)


def test_caller_interval_reservation_age_and_final_clock():
    pair, args = _case()
    _reject(pair, **(args | dict(earliest=CUTOFF + US)))
    _reject(pair, **(args | dict(now=pair.clock.received - US)))
    _reject(replace(pair, window=replace(pair.window, start=CUTOFF + US)), **args)
    _reject(replace(pair, window=replace(pair.window, end=args["now"] - US)), **args)
    _reject(replace(pair, window=replace(pair.window, end=args["now"] + US)),
            **(args | dict(now=args["now"] + US)))
    _reject(replace(pair, clock=replace(pair.clock, sent=pair.clock.sent - US)), **args)
    _reject(replace(pair, second=pair.first), **args)


@pytest.mark.parametrize("start", [CUTOFF, CLOSE])
@pytest.mark.parametrize("fault", ["open", "next_open", "next_close", "timestamp", "late_ns"])
def test_calendar_and_clock_must_agree_at_both_bells(start, fault):
    pair, args = _case(start)
    row = pair.clock.body
    if fault == "open":
        row["is_open"] = not row["is_open"]
    elif fault == "late_ns":
        row["timestamp"] = pair.clock.received.strftime("%Y-%m-%dT%H:%M:%S.%f001Z")
    else:
        row[fault] = (datetime.fromisoformat(row[fault]) - 101*MS).isoformat()
    _reject(pair, **args)


@pytest.mark.parametrize("name", ["first_orders", "second_orders"])
def test_sweep_is_complete_all_status_and_inside_its_own_batch(name):
    pair, args = _case()
    orders = getattr(pair, name)
    for change in (dict(after=SINCE + US), dict(status="open"), dict(limit=499), dict(limit=500.0),
                   dict(rows=[{} for _ in range(500)]), dict(rows=[None]), dict(rows=()),
                   dict(sent=orders.sent - US), dict(received=orders.received + US),
                   dict(received=orders.sent), dict(sent=orders.sent.replace(tzinfo=None))):
        _reject(replace(pair, **{name: replace(orders, **change)}), **args)


def test_prior_close_is_not_chosen_by_the_reader():
    pair, args = _case()
    wrong = SINCE + US
    _reject(replace(pair, first=replace(pair.first, since=wrong), second=replace(pair.second, since=wrong),
                    first_orders=replace(pair.first_orders, after=wrong),
                    second_orders=replace(pair.second_orders, after=wrong)), **args)
    _reject(pair, **(args | dict(plan=PLAN.model_copy(update={"opening": NEXT.date()}))))


@pytest.mark.parametrize("change", [dict(calls=14), dict(calls=151), dict(calls=15.0), dict(bulk=False),
                                    dict(pages=2), dict(pages=True), dict(assets=2)])
def test_reserve_both_histories_in_addition_to_open_orders(change):
    pair, args = _case()
    _reject(replace(pair, window=replace(pair.window, **change)), **args)


def test_full_universe_including_independently_pinned_bill_and_account():
    pair, args = _case()
    _reject(pair, **(args | dict(number=NUMBER + "X")))
    _reject(pair, **(args | dict(plan=PLAN.model_copy(update={"account": UUID(int=999)}))))
    _reject(pair, **(args | dict(bill=BILL.model_copy(update={"asset": UUID(int=999)}))))
    no_bill = PLAN.model_copy(update={"lines": tuple(l for l in PLAN.lines if l.symbol != "BIL")})
    for batch in pair.first, pair.second:
        _body(batch, "positions").pop()
    reads.verify(pair, **(args | dict(plan=no_bill)))
    _body(pair.second, "directory").pop(0)  # BIL is first in the reversed directory.
    _reject(pair, **(args | dict(plan=no_bill)))


def test_even_a_stable_pair_cannot_clear_unknown_or_reserved_funds():
    pair, args = _case()
    for planned in (None, True, 0):
        _reject(replace(pair, transfer_planned=planned), **args)
    for amount in (None, D("0.01")):
        _reject(pair, **(args | dict(plan=PLAN.model_copy(update={"commitments": amount}))))
    for change in (dict(accrued_fees="0.01"), dict(pending_reg_taf_fees=None),
                   dict(intraday_adjustments="1"), dict(pending_transfer_in=None), dict(pending_transfer_out="1")):
        pair, args = _case()
        for batch in pair.first, pair.second:
            _body(batch, "account").update(change)
        _reject(pair, **args)
    pair, args = _case()
    for batch in pair.first, pair.second:
        _body(batch, "positions")[0]["qty_available"] = "1"
    _reject(pair, **args)


@pytest.mark.parametrize("fault", [dict(asset_class="crypto"), dict(asset_class=None),
                                   dict(client_order_id=None), dict(client_order_id="other")])
def test_fee_scope_survives_conversion_to_posting(fault):
    pair, args = _case()
    for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
        sweep.rows.append(dict(id=str(ORDER), client_order_id="synthetic"))
        fee = dict(posting(1), order_id=str(ORDER), asset_class="us_equity", client_order_id="synthetic",
                   date="2027-01-04", created_at=CUTOFF.isoformat())
        _body(batch, "activities").rows.append(fee)
    assert reads.verify(pair, **args).posted_fees[0].order == ORDER
    for batch in pair.first, pair.second:
        _body(batch, "activities").rows[0].update(fault)
    _reject(pair, **args)


def test_tentative_confirmation_must_fit_original_budget_and_reservation():
    pair, args = _case()
    now = args["now"] - 100*MS
    observed = reads.verify(pair, **(args | dict(now=now))).observed
    reads.finish(pair, PLAN, observed, now, args["now"])
    for final in (now - US, now.replace(tzinfo=None), pair.window.end + US):
        with pytest.raises(ValueError):
            reads.finish(pair, PLAN, observed, now, final)
    longer = replace(pair, window=replace(pair.window, end=pair.window.end + US))
    with pytest.raises(ValueError):
        reads.finish(longer, PLAN, observed, now, longer.window.end)
    with pytest.raises(ValueError):
        reads.finish(longer, PLAN, observed + US, now, longer.window.end)
    shorter = replace(pair, window=replace(pair.window, end=now))
    with pytest.raises(ValueError):
        reads.finish(shorter, PLAN, observed, now, now + US)


@pytest.mark.parametrize("bell", [CLOSE, NEXT])
def test_reconciliation_cannot_straddle_a_bell_after_verified_read(bell):
    pair, args = _case(bell - 2000*MS)
    now = bell - US
    observed = reads.verify(pair, **(args | dict(now=now))).observed
    reads.finish(pair, PLAN, observed, now, now)
    with pytest.raises(ValueError):
        reads.finish(pair, PLAN, observed, now, bell)
