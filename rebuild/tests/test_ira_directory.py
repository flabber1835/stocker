"""Synthetic directory expansion, retaining acquisition's original time budget and private checks."""
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from aegis_ira import acquisition, directory, guard, pacing
from test_ira_acquisition import UNION, US, _case
from test_ira_inventory import ASSETS, BILL, MS, NUMBER, START, posting


def _bulk(batch):
    requests = [r for r in batch.replies if r.kind == "asset"]
    simulated = acquisition.Reply("directory", min(r.sent for r in requests), max(r.received for r in requests),
                                  [r.body.copy() for r in reversed(requests)])
    other = tuple(r for r in batch.replies if r.kind != "asset")
    return replace(batch, replies=(*other[:1], simulated, *other[1:]))


def _single():
    return _bulk(_case()["first"])


def _pair(assets=ASSETS, *, pages=1, rows=()):
    case = _case(assets=assets, rows=rows)
    window = pacing.Window(START, START + 2100*MS, pages, len(assets), True, 11 + 2*pages)
    return case | dict(first=_bulk(case["first"]), second=_bulk(case["second"]), window=window)


def _reject(case):
    with pytest.raises(ValueError, match="^Unverified Roth directory$") as error:
        directory.acquire(**case)
    assert error.value.__cause__ is error.value.__context__ is None


def _blocked(batch, assets=ASSETS):
    case = _pair()
    _reject(case | dict(first=batch, assets=assets, window=replace(case["window"], assets=len(assets))))


def _change(batch, **changes):
    return replace(batch, replies=(batch.replies[0], replace(batch.replies[1], **changes), *batch.replies[2:]))


def _unrelated():
    return {"id": str(UUID(int=500)), "symbol": "OTHER", "class": "us_equity", "status": "active",
            "tradable": False, "fractionable": False}


@pytest.mark.parametrize("assets", [(BILL,), ASSETS, UNION])
def test_directory_preserves_order_time_and_all_non_asset_replies(assets):
    case = _case(assets=assets)
    batch = _bulk(case["first"])
    directory_reply = batch.replies[1]
    directory_reply.body.append(_unrelated())
    original = [r.copy() for r in directory_reply.body]
    result = directory._expand(batch, assets)
    chosen = tuple(r for r in result.replies if r.kind == "asset")
    assert [(r.asset, r.body["symbol"]) for r in chosen] == [(a.asset, a.symbol) for a in assets]
    assert all((r.sent, r.received) == (directory_reply.sent, directory_reply.received) for r in chosen)
    assert result.since == batch.since
    assert result.replies == (batch.replies[0], *chosen, *batch.replies[2:])
    assert directory_reply.body == original
    directory_reply.body[0]["tradable"] = False
    assert chosen[-1].body["tradable"] is True
    assert NUMBER not in repr(result) + repr(result.replies)


def test_two_complete_directories_and_clock_preserve_exact_first_request_age():
    case = _pair(UNION)
    first, second = case["first"], case["second"]
    assert len(first.replies) + len(second.replies) + 1 == 13
    second.replies[1].body.reverse()
    result = directory.acquire(**case)
    assert result.observed == START and result.received == START + 1300*MS
    assert len(result.positions) == 21 and result.commitments == 0 and result.settled is None
    assert result.trading is False
    case["now"] += US
    _reject(case)


def test_directory_limit_rejects_even_valid_extra_rows(monkeypatch):
    batch = _single()
    monkeypatch.setattr(directory, "_MAX_ROWS", len(ASSETS))
    assert directory.acquire(**(_pair() | dict(first=batch))).observed == START
    batch.replies[1].body.append(_unrelated())
    _blocked(batch)


@pytest.mark.parametrize("reason", ["missing", "two", "mixed", "empty", "tuple", "unexpected",
                                    "uuid", "reversed", "naive", "old", "slow"])
def test_one_bounded_timestamped_directory_required(reason):
    batch = _single()
    reply = batch.replies[1]
    if reason == "missing":
        batch = replace(batch, replies=batch.replies[:1] + batch.replies[2:])
    elif reason == "two":
        batch = replace(batch, replies=batch.replies + (reply,))
    elif reason == "mixed":
        batch = replace(batch, replies=batch.replies + (_case()["first"].replies[-1],))
    elif reason == "empty":
        batch = _change(batch, body=[])
    elif reason == "tuple":
        batch = _change(batch, body=tuple(reply.body))
    elif reason == "unexpected":
        batch = replace(batch, replies=batch.replies + (_case()["clock"],))
    elif reason == "uuid":
        batch = _change(batch, asset=BILL.asset)
    elif reason == "reversed":
        batch = _change(batch, received=reply.sent - US)
    elif reason == "naive":
        batch = _change(batch, sent=reply.sent.replace(tzinfo=None))
    elif reason == "old":
        batch = _change(batch, sent=batch.since, received=batch.since + US)
    else:
        batch = _change(batch, received=reply.sent + timedelta(seconds=2) + US)
    _blocked(batch)


@pytest.mark.parametrize("reason", ["missing_bill", "wrong_uuid", "wrong_symbol", "duplicate", "same_symbol",
                                    "same_uuid", "ambiguous_unselected", "unselected_duplicate_id", "incomplete"])
def test_scan_even_after_last_match_and_disallow_ambiguous_directory(reason):
    batch = _single()
    rows = batch.replies[1].body
    if reason == "missing_bill":
        rows.pop(0)
    elif reason == "wrong_uuid":
        rows[0]["id"] = str(UUID(int=511))
    elif reason == "wrong_symbol":
        rows[0]["symbol"] = "WRONG"
    elif reason == "duplicate":
        rows.append(rows[0].copy())
    elif reason == "same_symbol":
        rows.append(dict(_unrelated(), symbol=BILL.symbol))
    elif reason == "same_uuid":
        rows.append(dict(_unrelated(), id=str(BILL.asset)))
    elif reason == "ambiguous_unselected":
        rows.extend((_unrelated(), dict(_unrelated(), id=str(UUID(int=512)))))
    elif reason == "unselected_duplicate_id":
        rows.extend((_unrelated(), dict(_unrelated(), symbol="ANOTHER")))
    else:
        del rows[-1]["fractionable"]
    _blocked(batch)


@pytest.mark.parametrize("patch", [
    {"status": "inactive"}, {"class": "crypto"}, {"fractionable": 1}, {"tradable": 1}, {"tradable": False},
    {"fractionable": False}, {"asset_id": str(UUID(int=502))}, {"asset_class": "us_option"},
])
def test_selected_entries_require_unambiguous_eligibility(patch):
    batch = _single()
    batch.replies[1].body[0].update(patch)
    _blocked(batch)


@pytest.mark.parametrize("patch", [
    {"id": str(UUID(int=0))}, {"id": "A" * 8 + "-0000-0000-0000-000000000001"}, {"id": "1"},
    {"symbol": "bil"}, {"symbol": "BIL "}, {"symbol": None}, {"status": "inactive"}, {"class": "crypto"},
    {"symbol": ""}, {"symbol": "W"*65}, {"symbol": "A\tB"}, {"symbol": "Å"}, {"symbol": "A\x7f"},
    {"asset_id": str(BILL.asset)}, {"asset_id": None}, {"asset_class": "crypto"},
])
def test_extra_rows_must_be_active_with_canonical_identities(patch):
    batch = _single()
    batch.replies[1].body.append(dict(_unrelated(), **patch))
    _blocked(batch)


def test_unrelated_symbols_allow_punctuation_without_case_ambiguity():
    case = _pair()
    for group in ("first", "second"):
        case[group].replies[1].body.append(dict(_unrelated(), symbol="W-X/P+^", asset_class="us_equity",
                                              asset_id=str(UUID(int=500))))
    assert directory.acquire(**case).observed == START
    case["second"].replies[1].body.append(dict(_unrelated(), symbol="w-X/P+^", id=str(UUID(int=501))))
    _reject(case)


def test_bad_expected_identity_cannot_verify_itself():
    batch = _single()
    _blocked(batch, ())
    _blocked(batch, ASSETS[:-1])
    _blocked(batch, (*ASSETS, BILL))
    _blocked(batch, (*ASSETS, guard.Asset(asset=UUID(int=502), symbol=BILL.symbol)))
    _blocked(_bulk(_case(assets=(*UNION, ASSETS[0]))["first"]), (*UNION, ASSETS[0]))


@pytest.mark.parametrize("reason", ["cached", "overlap", "clock", "account", "page", "drift"])
def test_expanded_pair_still_runs_complete_acquisition_guard(reason):
    case = _pair(pages=2, rows=[posting(i) for i in range(101)])
    first, second = case["first"], case["second"]
    if reason == "cached":
        second = _change(second, sent=first.replies[1].sent, received=first.replies[1].received)
    elif reason == "overlap":
        first = _change(first, received=second.replies[1].sent + US)
    elif reason == "clock":
        second = _change(second, received=case["clock"].sent + US)
    elif reason == "account":
        second.replies[1].body[0]["account_id"] = str(UUID(int=502))
    elif reason == "page":
        second = replace(second, replies=second.replies[:-1])
    else:
        second.replies[0].body["cash"] = "100.01"
    _reject(case | dict(first=first, second=second))


def _no_expansion(monkeypatch):
    monkeypatch.setattr(directory, "_expand", lambda *args: pytest.fail("raw reservation check was skipped"))


@pytest.mark.parametrize("group", ["first", "second"])
def test_zero_duration_directory_cannot_be_reused_at_batch_boundary(group):
    case = _pair()
    boundary = START + 650*MS
    case[group] = _change(case[group], sent=boundary, received=boundary)
    _reject(case)
    other = "second" if group == "first" else "first"
    case[other] = _change(case[other], sent=boundary, received=boundary)
    _reject(case)


@pytest.mark.parametrize("group", ["first", "second"])
def test_bulk_reservation_rejects_mixed_modes_before_expanding_either_batch(monkeypatch, group):
    case = _pair(UNION)
    _no_expansion(monkeypatch)
    _reject(case | {group: _case(assets=UNION)[group]})
    raw = case[group].replies
    spare = replace(case["window"], pages=2, calls=15)
    _reject(case | {group: replace(case[group], replies=raw + (_case(assets=UNION)[group].replies[-1],)),
                    "window": spare})


@pytest.mark.parametrize("group", ["first", "second"])
def test_each_batch_must_fit_its_page_allowance_even_with_extra_calls(monkeypatch, group):
    case = _pair(pages=2, rows=[posting(i) for i in range(101)])
    assert len(directory.acquire(**case).posted_fees) == 101
    short = _pair()
    short[group] = case[group]
    short["window"] = replace(short["window"], calls=16)
    _no_expansion(monkeypatch)
    _reject(short)


@pytest.mark.parametrize("change", [
    {"bulk": False}, {"bulk": 1}, {"assets": 2}, {"pages": True}, {"pages": 0}, {"pages": 17},
    {"calls": 12}, {"calls": 151}, {"calls": 13.0}, {"pages": 2, "calls": 14},
    {"start": START - US}, {"start": START + US}, {"end": START + 1999*MS},
    {"end": START + timedelta(minutes=12)}, {"end": START.replace(tzinfo=None)}, {"end": START - US},
])
def test_window_limits_are_enforced_before_directory_expansion(change, monkeypatch):
    case = _pair()
    _no_expansion(monkeypatch)
    _reject(case | dict(window=replace(case["window"], **change)))


def test_unused_pages_remain_reserved_and_raw_clock_must_fit(monkeypatch):
    case = _pair(pages=3)
    case["window"] = replace(case["window"], calls=150, end=case["now"])
    assert directory.acquire(**case).observed == START
    _no_expansion(monkeypatch)
    _reject(case | dict(clock=replace(case["clock"], received=case["now"] + US)))
