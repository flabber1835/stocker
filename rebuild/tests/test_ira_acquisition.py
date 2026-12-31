"""Synthetic, fully timestamped pairs. No system clock, network, keys or account calls."""
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from aegis_ira import acquisition as acq, guard, inventory
from test_ira_inventory import ACCOUNT, ASSETS, BILL, MS, NUMBER, START, fill, posting, read


US = timedelta(microseconds=1)
UNION = tuple(guard.Asset(asset=UUID(int=i+10), symbol=f"{side}{i:02}")
              for i, side in enumerate(["OLD"] * 20 + ["NEW"] * 20)) + (BILL,)


def _batch(start, assets, since, rows):
    raw = read(start, since=since, rows=rows)
    positions = [dict(raw.positions[0], asset_id=str(a.asset), symbol=a.symbol)
                 for a in (*assets[:len(assets) // 2], BILL)]
    replies = [
        acq.Reply("account", start + 50*MS, start + 100*MS, raw.account),
        acq.Reply("configuration", start + 10*MS, start + 200*MS, raw.configuration),
        acq.Reply("positions", start + 30*MS, start + 150*MS, positions),
        acq.Reply("orders", start + 50*MS, start + 200*MS, []),
    ]
    replies.extend(acq.Reply("activities", start + (i*50 + 100)*MS, start + (i*50 + 140)*MS, page)
                   for i, page in enumerate(raw.pages))
    # The first asset is the earliest request and the last reply. Tuple order is not time order.
    replies.extend(acq.Reply("asset", start + i*MS, start + (600-i)*MS,
                             dict(raw.assets[0], id=str(a.asset), symbol=a.symbol), a.asset)
                   for i, a in enumerate(assets))
    return acq.Batch(since, tuple(replies))


def _case(start=START, assets=ASSETS, rows=()):
    since = start - timedelta(days=4)
    body = dict(is_open=True, timestamp=(start + 1400*MS).isoformat(),
                next_open="2027-01-05T09:30:00-05:00", next_close="2027-01-04T16:00:00-05:00")
    return dict(first=_batch(start, assets, since, rows), second=_batch(start + 700*MS, assets, since, rows),
                clock=acq.Reply("clock", start + 1300*MS, start + 1500*MS, body),
                account=ACCOUNT, number=NUMBER, assets=assets, close=date(2026, 12, 31), opening=date(2027, 1, 4),
                since=since, now=start + 2000*MS, transfer_planned=False)


def _edit(case, group, target, *, index=0, **changes):
    batch = case[group]
    rows = list(batch.replies)
    i = [i for i, r in enumerate(rows) if r.kind == target][index]
    rows[i] = replace(rows[i], **changes)
    case[group] = replace(batch, replies=tuple(rows))


def _blocked(case):
    with pytest.raises(ValueError, match="^Unverified Roth acquisition$") as blocked:
        acq.acquire(**case)
    assert blocked.value.__context__ is None


def test_two_full_batches_including_exits_new_targets_and_bill_keep_original_age():
    case = _case(assets=UNION)
    case["second"] = replace(case["second"], replies=case["second"].replies[::-1])
    account = next(r.body for r in case["second"].replies if r.kind == "account")
    account.update(equity="612", long_market_value="512")
    result = acq.acquire(**case)
    assert len(case["first"].replies) == len(case["second"].replies) == 46
    assert result.observed == START and result.received == START + 1300*MS
    assert {p.asset for p in result.positions} == {a.asset for a in (*UNION[:20], BILL)}
    assert result.commitments == 0 and result.settled is None and result.trading is False
    assert NUMBER not in repr(case["first"]) + repr(case["first"].replies) + repr(result)


def test_budget_covers_decision_delay_after_clock_receipt():
    case = _case()
    assert acq.acquire(**case).observed == case["now"] - 2000*MS
    case["now"] += US
    _blocked(case)


@pytest.mark.parametrize("group,kind", [("first", "asset"), ("first", "orders"), ("first", "activities")])
def test_no_request_or_page_restarts_the_budget(group, kind):
    case = _case()
    _edit(case, group, kind, sent=START - US)
    _blocked(case)


def test_clock_cannot_overlap_final_asset_even_within_two_seconds():
    case = _case(assets=UNION)
    _edit(case, "second", "asset", index=40, received=case["clock"].sent + US)
    _blocked(case)


def test_full_pair_and_decision_in_one_opening_window():
    begin = START - timedelta(minutes=1)
    end = begin + timedelta(minutes=13)
    assert acq.acquire(**_case(begin)).observed == begin
    _blocked(_case(begin - US))
    assert acq.acquire(**_case(end - 2000*MS - US)).observed < end
    _blocked(_case(end - 2000*MS))
    _blocked(_case() | {"close": date(2026, 12, 30)})
    _blocked(_case() | {"opening": date(2027, 1, 5)})


def test_early_close_uses_exchange_calendar_and_next_trading_day():
    start = datetime(2026, 11, 27, 14, 33, tzinfo=UTC)
    case = _case(start) | {"close": date(2026, 11, 25), "opening": start.date()}
    case["clock"].body.update(next_close="2026-11-27T13:00:00-05:00", next_open="2026-11-30T14:30:00Z")
    assert acq.acquire(**case).observed == start
    case["clock"].body["next_close"] = "2026-11-27T16:00:00-05:00"
    _blocked(case)


@pytest.mark.parametrize("change", [
    {"is_open": False}, {"is_open": 1}, {"timestamp": "2027-01-04T14:33:01.299999999Z"},
    {"timestamp": "2027-01-04T14:33:01.500000001Z"}, {"timestamp": "2027-01-04T14:33:01.4"},
    {"next_open": "2027-01-05T14:30:00.000000001Z"}, {"next_close": "2027-01-04T20:59:59Z"},
])
def test_bad_broker_clock_or_bells(change):
    case = _case()
    case["clock"].body.update(change)
    _blocked(case)


@pytest.mark.parametrize("reason", ["clock_future", "clock_reversed", "missing_clock", "overlap",
                                    "reversed", "naive", "unknown", "duplicate", "missing", "since"])
def test_all_replies_timed_present_unique_and_in_sequence(reason):
    case = _case()
    batch, clock = case["first"], case["clock"]
    if reason == "clock_future":
        case["clock"] = replace(clock, received=case["now"] + US)
    elif reason == "clock_reversed":
        case["clock"] = replace(clock, sent=clock.received + US)
    elif reason == "missing_clock":
        case["clock"] = replace(clock, kind="configuration")
    elif reason == "overlap":
        _edit(case, "first", "positions", received=START + 700*MS + US)
    elif reason == "reversed":
        _edit(case, "first", "account", received=START + 49*MS)
    elif reason == "naive":
        _edit(case, "second", "configuration", received=START.replace(tzinfo=None))
    elif reason == "unknown":
        _edit(case, "second", "orders", kind="quotes")
    elif reason == "duplicate":
        case["first"] = replace(batch, replies=batch.replies + (batch.replies[0],))
    elif reason == "missing":
        case["first"] = replace(batch, replies=batch.replies[1:])
    else:
        case["first"] = replace(batch, since=batch.since - US)
    _blocked(case)


@pytest.mark.parametrize("reason", ["wrong_request", "swapped_rows", "not_eligible", "missing", "duplicate",
                                    "no_bill", "too_many", "identity", "cash_drift"])
def test_complete_expected_universe_and_stable_facts(reason):
    case = _case(assets=UNION)
    batch = case["second"]
    if reason == "wrong_request":
        _edit(case, "second", "asset", asset=UNION[1].asset)
    elif reason == "swapped_rows":
        # Each response still appears exactly once, but two went to the wrong requests.
        first, second = [r.body for r in batch.replies if r.kind == "asset"][:2]
        _edit(case, "second", "asset", index=0, body=second)
        _edit(case, "second", "asset", index=1, body=first)
    elif reason == "not_eligible":
        batch.replies[-1].body["fractionable"] = False
    elif reason == "missing":
        case["second"] = replace(batch, replies=batch.replies[:-1])
    elif reason == "duplicate":
        case["second"] = replace(batch, replies=batch.replies + (batch.replies[-1],))
    elif reason == "no_bill":
        case = _case(assets=UNION[:-1])
        for group in ("first", "second"):
            case[group].replies[2].body.pop()
    elif reason == "too_many":
        case = _case(assets=(*UNION, ASSETS[0]))
    elif reason == "identity":
        batch.replies[0].body["id"] = str(UNION[0].asset)
    else:
        batch.replies[0].body["cash"] = "100.01"
    _blocked(case)


def test_pages_require_ordered_requests_matching_cursor_and_timely_rows():
    rows = [posting(i) for i in range(101)]
    case = _case(rows=rows)
    assert len(acq.acquire(**case).posted_fees) == 101
    _edit(case, "first", "activities", index=1, sent=START + 140*MS - US)
    _blocked(case)
    case = _case(rows=rows)
    _edit(case, "second", "activities", index=1, body=inventory.Page("other::cursor", rows[100:]))
    _blocked(case)
    rows[0]["created_at"] = "2027-01-04T14:33:00.140000001Z"
    _blocked(_case(rows=rows))


def test_fill_must_exist_by_its_own_page_receipt():
    trade = dict(fill(), transaction_time="2027-01-04T14:33:00.140000000Z")
    rows = [trade, *(posting(i) for i in range(100))]
    assert len(acq.acquire(**_case(rows=rows)).activities) == 101
    # The second page and final asset reply both arrive after this timestamp.
    trade["transaction_time"] = "2027-01-04T14:33:00.140000001Z"
    _blocked(_case(rows=rows))


def test_missing_fields_remain_unknown_and_rolling_activity_is_counted_once():
    def sample(start):
        case = _case(start, rows=[posting(1)])
        for group in ("first", "second"):
            account = case[group].replies[0].body
            del account["pending_transfer_in"], account["accrued_fees"]
        return case

    first = acq.acquire(**sample(START))
    assert first.transfers == "unknown" and first.accrued_fees is first.commitments is None
    assert len(first.posted_fees) == 1
    second = acq.acquire(**sample(START + 3000*MS), prior=first)
    assert second.posted_fees == () and second.seen_ids == first.seen_ids
    assert second.settled is second.commitments is None
