"""Disconnected synthetic inventory reads only."""
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from aegis_ira import guard, inventory as inv


ACCOUNT = UUID(int=201)
NUMBER = "DUMMY0001"
OLD, NEW, BILL = ASSETS = tuple(guard.Asset(asset=UUID(int=n), symbol=s)
                                for n, s in enumerate(("OLD", "NEW", "BIL"), 1))
START = datetime(2027, 1, 4, 14, 33, tzinfo=UTC)
SINCE = START - timedelta(days=4)
MS = timedelta(milliseconds=1)
ORDER = UUID(int=301)


def read(start=START, *, since=SINCE, rows=()):
    account = dict(id=str(ACCOUNT), account_number=NUMBER, status="ACTIVE", currency="USD", multiplier="1",
                   shorting_enabled=False, trading_blocked=False, transfers_blocked=False, account_blocked=False,
                   trade_suspended_by_user=False, cash="100.00", buying_power="100", short_market_value="0",
                   pending_transfer_in="0", pending_transfer_out="0", accrued_fees="0", intraday_adjustments="0",
                   pending_reg_taf_fees="0", long_market_value="500", equity="600")
    config = dict(fractional_trading=True, suspend_trade=False, max_margin_multiplier="1")
    assets = [{"id": str(a.asset), "symbol": a.symbol, "class": "us_equity", "status": "active",
               "tradable": True, "fractionable": True} for a in ASSETS]
    positions = [dict(asset_id=str(a.asset), symbol=a.symbol, asset_class="us_equity",
                      qty="1.000000001", qty_available="1.000000001", side="long") for a in (OLD, BILL)]
    pages = tuple(inv.Page(None if not i else rows[i - 1]["id"], list(rows[i:i + 100]))
                  for i in range(0, len(rows) + 1, 100))
    return inv.Read(start, start + MS, account, config, assets, positions, [], since, pages)


def pair(first, second=None, **overrides):
    second = second or replace(deepcopy(first), started=first.started + 2 * MS, received=first.started + 3 * MS)
    args = dict(account=ACCOUNT, number=NUMBER, assets=ASSETS, now=second.received,
                since=first.since, transfer_planned=False)
    return inv.compare(first, second, **(args | overrides))


def rejects(*args, **kwargs):
    with pytest.raises(ValueError, match="^Unverified Roth inventory$"):
        pair(*args, **kwargs)


def posting(key, kind="FEE", amount="-0.01"):
    return dict(id=f"synthetic::{key}", activity_type=kind, date="2026-12-31", net_amount=amount,
                created_at="2027-01-02T02:00:00Z", status="executed", currency="USD")


def fill():
    return dict(id="trade::1", activity_type="FILL", order_id=str(ORDER), symbol="OLD", side="sell",
                type="partial_fill", qty="0.25", cum_qty="0.5", leaves_qty="0.5",
                price="19.12458", transaction_time="2027-01-04T14:32:59.227Z")


def test_fee_event_spelling_cannot_replace_or_contradict_rest_subtype():
    event = dict(posting(1), activity_subtype="SEC")
    assert pair(read(rows=[event])).activities[0].subtype is None
    agrees = dict(event, activity_sub_type="SEC")
    assert pair(read(rows=[agrees])).activities[0].subtype == "SEC"
    rejects(read(rows=[dict(event, activity_sub_type="REG")]))


def test_mark_drift_and_unordered_reads_preserve_holding_exit_and_new_target():
    first, second = read(), read(START + 2 * MS)
    second.positions.reverse()
    second.assets.reverse()
    second.account.update(cash="100.0", equity="596.75", long_market_value="496.75")
    second.positions[0].update(current_price="13.98", unrealized_pl="-3.25")
    result = pair(first, second)
    assert [p.asset for p in result.positions] == [OLD.asset, BILL.asset]
    assert result.positions[0].quantity == Decimal("1.000000001")
    assert result.cash == result.power == 100 and result.commitments == 0
    assert result.settled is None and result.trading is False
    assert str(ACCOUNT) not in repr(result) and NUMBER not in repr(first) + result.model_dump_json()
    rejects(first, assets=(BILL, NEW))
    rejects(first, assets=(OLD, OLD, BILL))
    rejects(first, number="FOREIGN0001")
    rejects(first, account=UUID(int=2))


@pytest.mark.parametrize("table,change", [
    ("account", {"cash": "100.000001"}), ("account", {"buying_power": "99.99"}),
    ("account", {"pending_transfer_in": None}), ("account", {"pending_transfer_out": "1"}),
    ("account", {"pending_reg_taf_fees": "0.005"}), ("account", {"intraday_adjustments": "1"}),
    ("account", {"trade_suspended_by_user": True}), ("account", {"trading_blocked": 0}),
    ("account", {"short_market_value": "-1"}), ("account", {"multiplier": "2"}),
    ("account", {"cash": 100}), ("account", {"cash": "NaN"}), ("account", {"ira_type": "traditional"}),
    ("configuration", {"fractional_trading": False}), ("configuration", {"max_margin_multiplier": "2"}),
    ("positions", {"qty_available": "1"}), ("positions", {"qty": "1.000000002"}),
    ("positions", {"qty": "1.0000000001"}), ("positions", {"side": "short"}),
    ("positions", {"asset_id": str(NEW.asset)}), ("positions", {"account_id": str(NEW.asset)}),
    ("assets", {"fractionable": False}), ("assets", {"id": str(BILL.asset)}),
])
def test_reject_drift_or_invalid_wire_fact(table, change):
    second = read(START + 2 * MS)
    rows = getattr(second, table)
    (rows[0] if isinstance(rows, list) else rows).update(change)
    rejects(read(), second)


def test_match_cannot_make_two_invalid_reads_valid():
    bad = read()
    bad.account.update(account_blocked=True)
    rejects(bad)
    bad = read()
    bad.positions.append(bad.positions[0])
    rejects(bad)
    bad = read()
    bad.assets.pop()
    rejects(bad)
    rejects(read(), now=START + timedelta(seconds=2, microseconds=1))
    rejects(read(), read(START))
    rejects(read(), read(START + 2 * MS, since=SINCE + MS))
    rejects(read(), now=START.replace(tzinfo=None))
    rejects(read(), now=START + 2 * MS)


def test_held_order_and_reserved_shares_never_clear_commitments():
    first = read()
    first.positions[0]["qty_available"] = "0.5"
    assert pair(first).commitments is None
    first.positions[0].pop("qty_available")
    assert pair(first).commitments is None
    first = read()
    first.orders.append(dict(id=str(ORDER), asset_id=str(NEW.asset), side="buy", client_order_id="synthetic",
                             symbol=NEW.symbol, asset_class="us_equity", notional="20.01", filled_qty="0",
                             type="market", time_in_force="day", status="new", extended_hours=False, order_class=""))
    result = pair(first)
    assert result.commitments is None and result.orders[0].notional == Decimal("20.01")
    second = replace(deepcopy(first), started=START + 2 * MS, received=START + 3 * MS)
    second.orders[0]["notional"] = "21"
    rejects(first, second)
    rejects(replace(first, orders=first.orders * 500))


def test_transfers_and_obligations_remain_distinct_from_settlement():
    planned = pair(read(), transfer_planned=True)
    assert planned.transfers == "pending"
    later = pair(read(START + 4 * MS), prior=planned)
    assert later.transfers == "review" and later.commitments is None
    assert pair(read(START + 8 * MS), prior=later).transfers == "review"
    assert pair(read(), transfer_planned=None).transfers == "unknown"
    raw = read()
    raw.account.pop("pending_transfer_out")
    raw.account.pop("pending_transfer_in")
    result = pair(raw)
    assert result.transfers == "unknown" and result.commitments is result.settled is None
    raw.account.update(pending_transfer_in="200")
    assert pair(raw).transfers == "pending"
    for kind in ("CSD", "CSW", "JNLC", "ACATS"):
        result = pair(read(rows=[posting(1, kind)]))
        assert result.transfers == "review" and result.commitments is None
    assert pair(read(rows=[posting(1, "OTHER")])).commitments is None
    for key in ("accrued_fees", "pending_reg_taf_fees", "intraday_adjustments"):
        raw = read()
        del raw.account[key]
        assert pair(raw).commitments is None


def test_rolling_late_fee_is_separate_from_accrual_and_counted_once():
    raw = read(rows=[fill()])
    raw.account.update(accrued_fees="0.01", pending_reg_taf_fees="0.01")
    prior = pair(raw)
    assert prior.commitments is None and prior.posted_fees == ()
    assert prior.new_activities[0].order == ORDER and prior.new_activities[0].quantity == Decimal("0.25")
    fee = dict(posting(1), date="2027-01-04", created_at="2027-01-05T01:03:04Z", activity_sub_type="CAT")
    following = START + timedelta(days=1)
    current = read(following, since=START - timedelta(minutes=1), rows=[fee, fill()])
    current.account.update(cash="99.99", buying_power="99.99")
    current.positions.pop(0)
    posted = pair(current, prior=prior)
    assert posted.cash == Decimal("99.99") and posted.commitments == 0 and posted.transfers == "clear"
    assert posted.new_activities == posted.posted_fees and len(posted.posted_fees) == 1
    assert posted.posted_fees[0].net == Decimal("-0.01") and posted.posted_fees[0].order is None
    replay = replace(current, started=following + 4 * MS, received=following + 5 * MS)
    assert pair(replay, prior=posted).new_activities == ()
    rejects(replace(replay, pages=(inv.Page(None, [fill()]),)), prior=posted)
    fee["net_amount"] = "-0.09"
    rejects(replay, prior=posted)


def test_exclusive_cursor_and_trailing_window_require_provable_coverage():
    prior = pair(read(rows=[posting(1)]))
    after = START + timedelta(days=1)
    rejects(read(after, since=START + timedelta(hours=1)), prior=prior)
    rejects(read(after), prior=prior)
    assert pair(read(after, since=START - timedelta(seconds=1)), prior=prior).activities == ()
    moved = dict(posting(1), created_at="2027-01-05T01:00:00Z")
    rejects(read(after, since=START - timedelta(seconds=1), rows=[moved]), prior=prior)
    no_stamp = posting(2)
    del no_stamp["created_at"]
    rejects(read(after, since=START - timedelta(seconds=1)), prior=pair(read(rows=[no_stamp])))


def test_cursor_must_precede_the_earliest_read_of_the_previous_pair():
    prior = pair(read())
    after = START + timedelta(days=1)
    assert prior.observed < prior.received
    rejects(read(after, since=prior.observed), prior=prior)
    rejects(read(after, since=prior.observed + MS), prior=prior)
    pair(read(after, since=prior.observed - MS), prior=prior)


def test_submicrosecond_posting_cannot_expire_before_its_true_creation_time():
    cursor = datetime(2027, 1, 3, tzinfo=UTC)
    fee = dict(posting(1), created_at="2027-01-03T00:00:00.000000001Z")
    first = pair(read(rows=[fee]))
    after = START + timedelta(days=1)
    rejects(read(after, since=cursor), prior=first)
    retained = pair(read(after, since=cursor, rows=[fee]), prior=first)
    assert retained.activities == first.activities and retained.new_activities == ()
    assert pair(read(after, since=cursor + timedelta(microseconds=1)), prior=first).activities == ()
    exact = dict(fee, created_at="2027-01-03T00:00:00.000000000Z")
    rejects(read(after, since=cursor, rows=[exact]))
    rollover = dict(fee, created_at="2027-01-02T23:59:59.999999999Z")
    assert pair(read(after, since=cursor), prior=pair(read(rows=[rollover]))).activities == ()


@pytest.mark.parametrize("event,field", [(posting(1), "created_at"), (fill(), "transaction_time")])
def test_nanosecond_receipt_bound_and_exact_raw_identity(event, field):
    def with_time(fraction):
        return {**event, field: f"2027-01-04T14:33:00.{fraction}+00:00"}

    pair(read(rows=[with_time("001000000")]))
    rejects(read(rows=[with_time("001000001")]))
    rejects(read(rows=[with_time("000000001")]), read(START + 2 * MS, rows=[with_time("000000002")]))


def test_fee_identity_stays_consumed_after_its_details_leave_the_window():
    day = timedelta(days=1)
    first = pair(read(rows=[posting(1)]))
    second = pair(read(START + day, since=START - MS), prior=first)
    assert second.activities == second.posted_fees == ()
    assert second.seen_ids == first.seen_ids and len(second.seen_ids) == 1
    assert "synthetic::1" not in second.model_dump_json()
    later = dict(posting(1), created_at="2027-01-06T01:00:00Z", net_amount="-0.75")
    third = read(START + 2 * day, since=START + day - MS, rows=[later])
    rejects(third, prior=second)
    later["id"] = "synthetic::2"
    current = pair(third, prior=second)
    assert len(current.seen_ids) == 2 and current.new_keys == ("synthetic::2",)


def test_identity_limit_and_incomplete_prior_history_fail_closed():
    first = pair(read(rows=[posting(1)]))
    next_read = read(START + 4 * MS, rows=[posting(1)])
    rejects(next_read, prior=first.model_copy(update=dict(seen_ids=())))
    rejects(next_read, prior=first.model_copy(update=dict(seen_ids=first.seen_ids * 2)))
    full = tuple(f"{i:064x}" for i in range(inv._MAX_IDS))
    saturated = pair(read()).model_copy(update=dict(seen_ids=full))
    rejects(next_read, prior=saturated)


def test_activity_pages_must_reach_short_final_page_with_unique_ids():
    rows = [posting(i) for i in range(100)]
    raw = read(rows=rows)
    assert len(raw.pages) == 2 and len(pair(raw).activities) == 100
    assert len(pair(raw, read(START + 2 * MS, rows=rows[::-1])).new_activities) == 100
    rejects(replace(raw, pages=raw.pages[:1]))
    rejects(replace(raw, pages=(raw.pages[0], inv.Page("wrong::token", []))))
    rejects(read(rows=[*rows, rows[0]]))
    rejects(read(rows=[*rows, dict(rows[0], net_amount="-2")]))
    rejects(read(rows=[dict(rows[0], status="pending")]))
    rejects(read(rows=[dict(rows[0], status=None)]))
    rejects(read(rows=[dict(fill(), asset_id=str(NEW.asset))]))
    rejects(read(rows=[dict(fill(), qty="-0.01")]))
    rejects(read(rows=[dict(fill(), account_id=str(ACCOUNT))]), read(START + 2 * MS, rows=[fill()]))
    rejects(read(rows=[dict(fill(), transaction_time="2027-01-04T14:33:01Z")]))


def split(order=ORDER, asset=OLD, side="sell"):
    # Sorted history puts the terminal row first. The partial is at dispatch, the final fill
    # one nanosecond before observation. Rounding both components early gives a wrong total.
    expected = inv.FilledOrder(order=order, asset=asset.asset, symbol=asset.symbol, side=side,
                               quantity=Decimal(1), price=Decimal("20.01"), gross=Decimal("20.01"),
                               sent=START - MS, filled=START, offset_ns=-1)
    common = dict(activity_type="FILL", asset_id=str(asset.asset), symbol=asset.symbol,
                  order_id=str(order), side=side)
    first = dict(common, id=f"trade::z{order.int}", type="partial_fill", qty="0.25", cum_qty="0.25",
                 leaves_qty="0.75", price="19.98", transaction_time=expected.sent.isoformat())
    last = dict(common, id=f"trade::a{order.int}", type="fill", qty="0.75", cum_qty="1",
                leaves_qty="0", price="20.02", transaction_time="2027-01-04T14:32:59.999999999Z")
    return expected, first, last


def unmatched(snapshot, orders):
    with pytest.raises(ValueError, match="^Unreconciled simulated fill$"):
        inv.verify_fills(snapshot, orders)


def test_absent_client_and_order_times_preserve_existing_images():
    order, first, last = split()
    snapshot = pair(read(rows=[first, last]))
    assert {"client", "order_times", "first_fill_by"}.isdisjoint(order.model_dump(mode="json"))
    assert all("client" not in row for row in snapshot.model_dump(mode="json")["activities"])
    assert inv.verify_fills(snapshot, (order,)) is None


@pytest.mark.parametrize("present", [(), (0,), (1,), (0, 1)])
def test_each_supplied_client_must_match_the_expected_order(present):
    order, *rows = split()
    client = "R512-" + "a" * 43
    expected = order.model_copy(update=dict(client=client))
    for i in present:
        rows[i]["client_order_id"] = client
    snapshot = pair(read(rows=rows))
    assert sum(row.client == client for row in snapshot.activities) == len(present)
    assert inv.verify_fills(snapshot, (expected,)) is None
    if present:
        # Even two identical peer echoes cannot establish the journal's client ID.
        unmatched(snapshot, (order,))
        unmatched(snapshot, (order.model_copy(update=dict(client=client.upper())),))
        for i in present:
            changed = deepcopy(rows)
            changed[i]["client_order_id"] = "another-order"
            unmatched(pair(read(rows=changed)), (expected,))


@pytest.mark.parametrize("invalid", [None, "", " ", "a b", "a\n", "x" * 49, True, 1, []])
def test_explicit_invalid_fill_client_is_not_an_omission(invalid):
    rejects(read(rows=[dict(fill(), client_order_id=invalid)]))


def test_earliest_positive_order_report_bounds_the_first_component():
    order, first, last = split()
    first["transaction_time"] = "2027-01-04T14:32:59.999500002Z"
    snapshot = pair(read(rows=[last, first]))
    t, ns = guard.fill_time(first["transaction_time"])
    for bound in [(t, ns), (t, ns + 1), (order.filled, order.offset_ns)]:
        expected = order.model_copy(update=dict(first_fill_by=bound))
        assert inv.verify_fills(snapshot, (expected,)) is None
    for bound in [(t, ns - 1), (order.filled, 0), (t, True), (t.replace(tzinfo=None), ns)]:
        unmatched(snapshot, (order.model_copy(update=dict(first_fill_by=bound)),))


def test_each_order_time_is_bounded_by_dispatch_and_first_component_to_the_nanosecond():
    order, first, last = split()
    first["transaction_time"] = "2027-01-04T14:32:59.999500002Z"
    snapshot = pair(read(rows=[last, first]))
    sent = (order.sent, 0)
    first_fill = guard.fill_time(first["transaction_time"])
    for times in [(sent,), (first_fill,), (sent, first_fill), (first_fill, sent)]:
        expected = order.model_copy(update=dict(order_times=times))
        assert inv.verify_fills(snapshot, (expected,)) is None
    # Both invalid times are still earlier than the final execution.
    for invalid in [(order.sent, -1), (first_fill[0], first_fill[1] + 1)]:
        for times in [(invalid,), (invalid, sent), (sent, invalid)]:
            unmatched(snapshot, (order.model_copy(update=dict(order_times=times)),))


@pytest.mark.parametrize("times", [
    ((START - MS, 0),) * 3, ((START - MS, True),), ((START - MS, 1),), ((START - MS, -1000),),
    (((START - MS).replace(tzinfo=None), 0),),
    (((START - MS).astimezone(timezone(timedelta(hours=-8))), 0),),
])
def test_invalid_copied_order_times_are_rechecked(times):
    order, first, last = split()
    unmatched(pair(read(rows=[first, last])), (order.model_copy(update=dict(order_times=times)),))


def test_match_interleaved_orders_by_id_and_cumulative_quantity_including_same_instant():
    sale, a, b = split()
    buy, c, d = split(UUID(int=302), NEW, "buy")
    later, e, f = split(UUID(int=303))
    buy = buy.model_copy(update=dict(offset_ns=0, price=Decimal("10.01"), gross=Decimal("10.01")))
    c.update(price="10.04", transaction_time=START.isoformat())
    d.update(price="10.00", transaction_time=START.isoformat())
    rows = [d, b, e, c, f, a]
    snapshot = pair(read(rows=rows), read(START + 2 * MS, rows=rows[::-1]))
    assert inv.verify_fills(snapshot, (later, sale, buy)) is None
    assert str(ORDER) not in repr(sale)
    # Move a partial between orders for the same asset. Aggregate economics are unchanged.
    a["order_id"] = e["order_id"]
    unmatched(pair(read(rows=rows)), (later, sale, buy))


@pytest.mark.parametrize("price,gross", [("19.985", "19.98"), ("19.995", "20.00")])
def test_single_fill_rounds_half_even_once(price, gross):
    order, _, last = split()
    last.update(price=price, qty="1")
    order = order.model_copy(update=dict(price=Decimal(price), gross=Decimal(gross)))
    assert inv.verify_fills(pair(read(rows=[last])), (order,)) is None


def test_split_fill_exact_product_beyond_default_decimal_precision():
    order, first, last = split()
    price = "1234567890.123456789123"
    first.update(qty="1", cum_qty="1", leaves_qty="0.000000001", price=price)
    last.update(qty="0.000000001", cum_qty="1.000000001", price=price)
    order = order.model_copy(update=dict(quantity=Decimal(last["cum_qty"]), price=Decimal(price),
                                         gross=Decimal("1234567891.36")))
    assert inv.verify_fills(pair(read(rows=[first, last])), (order,)) is None
    # One nanoshare differs by 1e-12 per share. The gross cents and default 28-digit products agree.
    last.update(price="1234567890.123456789124")
    unmatched(pair(read(rows=[first, last])), (order,))


def test_match_closed_history_exactly_including_empty_and_duplicate_keys():
    order, first, last = split()
    empty = pair(read())
    assert inv.verify_fills(empty, ()) is None
    unmatched(empty, (order,))
    snapshot = pair(read(rows=[first, last]))
    for orders in ((), (order, order), [order]):
        unmatched(snapshot, orders)
    for rows in ([first], [last], [first, last, posting(1)], [first, last, dict(last, id="trade::extra")]):
        unmatched(pair(read(rows=rows)), (order,))
    end, start = snapshot.activities
    duplicate = start.model_copy(update=dict(key=end.key))
    unmatched(snapshot.model_copy(update=dict(activities=(end, duplicate))), (order,))


@pytest.mark.parametrize("reserved", [ACCOUNT, OLD.asset])
def test_matching_trade_ids_cannot_alias_account_or_asset(reserved):
    order, first, last = split(reserved)
    unmatched(pair(read(rows=[first, last])), (order,))


def test_interior_partial_cannot_precede_previous_partial_by_one_nanosecond():
    order, first, last = split()
    first.update(transaction_time="2027-01-04T14:32:59.999500002Z")
    middle = dict(first, id="trade::mid", cum_qty="0.5", leaves_qty="0.5", price=last["price"])
    last.update(qty="0.5")
    assert inv.verify_fills(pair(read(rows=[last, middle, first])), (order,)) is None
    middle.update(transaction_time="2027-01-04T14:32:59.999500001Z")
    unmatched(pair(read(rows=[last, middle, first])), (order,))


@pytest.mark.parametrize("change", [
    dict(kind="DIV"), dict(key=""), dict(price=Decimal("20.0200000000000")),
    dict(created=START.replace(tzinfo=None)),
    dict(executed=START.astimezone(timezone(timedelta(hours=-8)))),
])
def test_copied_fill_cannot_bypass_wire_checks(change):
    order, first, last = split()
    snapshot = pair(read(rows=[first, last]))
    end, start = snapshot.activities
    unmatched(snapshot.model_copy(update=dict(activities=(end.model_copy(update=change), start))), (order,))


@pytest.mark.parametrize("index,change", [
    (0, dict(asset_id=None)), (1, dict(side="buy")), (0, dict(order_id=str(UUID(int=999)))),
    (0, dict(cum_qty="0.26", leaves_qty="0.74")), (1, dict(cum_qty="0.99")),
    (0, dict(leaves_qty="0.74")), (1, dict(leaves_qty="0.000000001")),
    (0, dict(type="fill")), (1, dict(type="partial_fill")),
    (0, dict(price="19.980000000001")), (1, dict(qty="0.749999999")),
    (0, dict(transaction_time="2027-01-04T14:32:59.998999999Z")),  # Ceiling equals dispatch.
    (0, dict(transaction_time="2027-01-04T14:33:00Z")),  # One ns after the terminal execution.
    (1, dict(transaction_time="2027-01-04T14:32:59.999999998Z")),
])
def test_reject_inconsistent_split_activity(index, change):
    order, *rows = split()
    rows[index].update(change)
    unmatched(pair(read(rows=rows)), (order,))


@pytest.mark.parametrize("change", [
    dict(order=UUID(int=999)), dict(symbol="NEW"), dict(asset=NEW.asset), dict(side="buy"),
    dict(price=Decimal("20.010000000000000001")), dict(gross=Decimal("20.02")),
    dict(quantity=Decimal("1.000000001")), dict(offset_ns=0), dict(offset_ns=-1000),
    dict(sent=START), dict(filled=START.replace(tzinfo=None)),
    dict(sent=(START - MS).astimezone(timezone(timedelta(hours=1)))),
])
def test_reject_mismatched_filled_order(change):
    order, first, last = split()
    unmatched(pair(read(rows=[first, last])), (order.model_copy(update=change),))


def test_zero_partial_cannot_pad_a_complete_execution():
    order, first, last = split()
    snapshot = pair(read(rows=[first, last]))
    end, start = snapshot.activities
    extra = start.model_copy(update=dict(key="trade::zero", quantity=Decimal(0)))
    unmatched(snapshot.model_copy(update=dict(activities=(start, extra, end))), (order,))


def test_matched_final_event_cannot_postdate_start_of_observation():
    order, first, last = split()
    last.update(transaction_time="2027-01-04T14:33:00.000000001Z")
    order = order.model_copy(update=dict(filled=START + timedelta(microseconds=1), offset_ns=-999))
    unmatched(pair(read(rows=[first, last])), (order,))
