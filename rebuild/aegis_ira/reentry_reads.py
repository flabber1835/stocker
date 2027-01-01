"""Validate a private, post-cutoff synthetic read pair. Never authorize a dispatch."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from stocker_batch.planning import closing_calendar
from . import acquisition, directory, guard, inventory, pacing, reentry_orders


@dataclass(frozen=True, repr=False)
class AllOrders:
    after: datetime
    sent: datetime
    received: datetime
    rows: list[dict]
    status: str = "all"
    limit: int = 500


@dataclass(frozen=True, repr=False)
class Pair:
    first: acquisition.Batch
    second: acquisition.Batch
    first_orders: AllOrders
    second_orders: AllOrders
    clock: acquisition.Reply
    window: pacing.Window
    transfer_planned: bool | None


def _check(ok):
    if not ok:
        raise ValueError("Invalid reentry input")


def _independent(pair):
    # Check the raw containers. Directory expansion copies the selected rows.
    seen = set()
    for reply in (*pair.first.replies, *pair.second.replies, pair.clock):
        body = reply.body.rows if reply.kind == "activities" else reply.body
        reentry_orders._independent(body, seen)
    for sweep in pair.first_orders, pair.second_orders:
        reentry_orders._independent(sweep.rows, seen)


def _batch(batch, orders, window, assets, since, start, end, after):
    received = directory._raw(batch, window, start, end)
    account, = (r for r in batch.replies if r.kind == "account")
    _check(type(orders) is AllOrders and guard._utc(orders.after) and orders.after == after and batch.since == since
           and guard._utc(orders.sent) and guard._utc(orders.received)
           and account.received <= orders.sent < orders.received <= received
           and type(orders.status) is str and orders.status == "all"
           and type(orders.limit) is int and orders.limit == 500
           and type(orders.rows) is list and len(orders.rows) < orders.limit
           and all(type(row) is dict for row in orders.rows))
    result = acquisition._read(directory._expand(batch, assets), {a.asset for a in assets})
    # Posting retains the order UUID but not these optional wire fields.
    for page in result.pages:
        for row in page.rows:
            if row["activity_type"] == "FEE":
                _check(row.get("asset_class", "us_equity") == "us_equity")
                if "client_order_id" in row:
                    client = row["client_order_id"]
                    _check(type(client) is str and client and
                           [order.get("client_order_id") for order in orders.rows
                            if order.get("id") == row["order_id"]] == [client])
    return result


def _clock(clock, calendar, opening, started, now):
    close = calendar.session_close(opening).to_pydatetime()
    following = calendar.next_session(opening)
    next_open = calendar.session_open(following).to_pydatetime()
    market_open = started < close
    expected_close = close if market_open else calendar.session_close(following).to_pydatetime()
    _check(now < (close if market_open else next_open))
    row = clock.body
    _check(type(row) is dict and row["is_open"] is market_open
           and acquisition._stamp(row["next_open"]) == (next_open, False)
           and acquisition._stamp(row["next_close"]) == (expected_close, False))
    stamp, remainder = acquisition._stamp(row["timestamp"])
    _check(clock.sent <= stamp <= clock.received and not (remainder and stamp == clock.received))


def finish(pair: Pair, plan: guard.Plan, observed: datetime, now: datetime, final: datetime) -> None:
    """Include the caller's reconciliation and tentative confirmation in the original read budget."""
    try:
        _, cutoff = guard.opening_window(plan.close, plan.opening)
        _check(guard._utc(observed) and guard._utc(now) and guard._utc(final)
               and observed == min(r.sent for r in pair.first.replies)
               and max(cutoff, pair.window.start) <= observed <= pair.clock.sent
               and pair.clock.received <= now <= final <= pair.window.end
               and final - observed <= guard.EVIDENCE_AGE)
        _clock(pair.clock, closing_calendar(plan.close), plan.opening, observed, final)
        return
    except Exception:
        pass
    raise ValueError("Expired Roth reentry reads")


def verify(pair: Pair, *, plan: guard.Plan, number: str, bill: guard.Asset,
           earliest: datetime, now: datetime, quiet=False) -> inventory.Snapshot:
    """Verify timing, scope and account facts. The caller independently reconciles orders and fills."""
    try:
        _check(type(pair) is Pair and pair.transfer_planned is False and guard._utc(earliest) and guard._utc(now))
        plan = guard.Plan.model_validate(plan)
        bill = guard.Asset.model_validate(bill)
        bills = [line.asset for line in plan.lines if line.symbol == guard.BILL]
        _check(bill.symbol == guard.BILL and (not bills or bills == [bill.asset]))
        assets = tuple(line for line in plan.lines if line.symbol != guard.BILL) + (bill,)
        calendar = closing_calendar(plan.close)
        since = calendar.session_close(plan.close).to_pydatetime()
        _, cutoff = guard.opening_window(plan.close, plan.opening)
        window, clock = pair.window, pair.clock
        _check(type(window) is pacing.Window and window.bulk is True and window.assets == len(assets)
               and type(window.calls) is int
               and pacing.read_cost(window.assets, window.pages, bulk=True) + 2 <= window.calls <= pacing._LIMIT
               and guard._utc(window.start) and guard._utc(window.end)
               and cutoff <= earliest <= now <= window.end)
        acquisition._timed(clock)
        _check(clock.kind == "clock" and clock.received <= now)
        _check(type(quiet) is bool)
        # Include a canceled or rejected order stamped exactly at the prior bell.
        after = since - timedelta(seconds=1) if quiet else since
        first = _batch(pair.first, pair.first_orders, window, assets, since, max(earliest, window.start),
                       clock.sent, after)
        second = _batch(pair.second, pair.second_orders, window, assets, since, first.received, clock.sent, after)
        _independent(pair)
        _clock(clock, calendar, plan.opening, first.started, now)
        result = inventory.compare(first, second, account=plan.account, number=number, assets=assets,
                                   now=now, since=since, transfer_planned=False)
        _check(result.commitments == plan.commitments == 0)
        if quiet:
            _check(clock.body["is_open"] is True and not pair.first_orders.rows
                   and not pair.second_orders.rows and not result.activities)
        return result
    except Exception:
        pass
    raise ValueError("Unverified Roth reentry reads")
