"""No action delivery may silently cross the scope of an RC1 decision."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import postgres, rc1_actions, rc1_auto_review, rc1_cold_start, rc1_history, rc1_leaders, v3_feed
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_v3_feed import CASH, DAY, feed, listing


def reorg(*movements, day=DAY):
    return dict(id=str(UUID(int=900)), symbol="PARENT", process_date=str(DAY),
                effective_date=str(day), stock_movements=list(movements))


def captured(*movements, day=DAY):
    groups = dict(reorganizations=[reorg(*movements, day=day)])
    return rc1_actions.Capture(*action_window(DAY, DAY), groups)


@pytest.mark.parametrize("move", [dict(symbol="XY"), dict(symbol="", cusip="123456789"),
                                  dict(symbol="OTHER", cusip="123456789")])
def test_delivery_blocks_held_and_automatic_reviews_by_either_hint(move):
    source = captured(dict(symbol="ZZ"), move)
    original = deepcopy(source)
    with pytest.raises(PlanningRefused):
        v3_feed.observe(source, DAY, {"s": listing()})
    with pytest.raises(PlanningRefused):
        list(rc1_auto_review._scoped(source, {"XY": listing().cusip}))
    assert source == original


def test_unrelated_delivery_and_future_delivery_leave_dated_observation_alone():
    other = captured(dict(symbol="ZZ", cusip="999999999"))
    assert list(rc1_auto_review._scoped(other, {"XY": listing().cusip})) == []
    future = captured(dict(cusip=listing().cusip), day=DAY + timedelta(days=1))
    for source in (other, future):
        assert v3_feed.observe(source, DAY, {"s": listing()}) == ()


@pytest.mark.parametrize("family,row", [
    ("cash_dividends", dict(CASH, symbol="OLD")),
    ("unit_splits", dict(id=CASH["id"], old_symbol="OLD", new_symbol="NEW", alternate_cusip=listing().cusip,
                         process_date=str(DAY), effective_date=str(DAY))),
])
def test_conflicting_top_level_cusip_cannot_look_like_an_empty_review(family, row):
    source = rc1_actions.Capture(*action_window(DAY, DAY), {family: [row]})
    with pytest.raises(PlanningRefused):
        v3_feed.observe(source, DAY, {"s": listing()})


@pytest.mark.parametrize("rename", [False, True])
def test_weekend_event_on_original_listing_blocks_before_retirement_or_rename(rename):
    monday = DAY - timedelta(days=1)
    row = reorg(dict(symbol="OLD"), day=monday - timedelta(days=2))
    groups = dict(reorganizations=[row])
    renames = ()
    if rename:
        renames = (v3_feed.Rename(security_id="s", effective=str(monday), previous="OLD",
                                  provider_id=CASH["id"], reference="review"),)
        groups["name_changes"] = [dict(id=CASH["id"], old_symbol="OLD", new_symbol="XY",
                                       process_date=str(monday), old_cusip=listing().cusip, new_cusip=listing().cusip)]
    source = rc1_actions.Capture(*action_window(monday, monday), groups)
    with pytest.raises(PlanningRefused) as blocked:
        v3_feed.observe(source, monday, {"s": listing(monday, ticker="XY" if rename else "OLD")}, renames=renames)
    assert blocked.value.reason == "RC1_ACTION_DATE_INVALID"


@pytest.mark.parametrize("reader", ["held", "provider", "leaders", "history"])
def test_contradictory_dates_cannot_hide_a_delivery(reader):
    source = captured(dict(symbol="XY"))
    tomorrow = DAY + timedelta(days=1)
    source.groups["reorganizations"][0]["ex_date"] = str(tomorrow)
    assert rc1_history.action_index(source.groups, scope=None)["PARENT"][0].session == tomorrow
    with pytest.raises(PlanningRefused):
        if reader == "leaders":
            rc1_leaders._index(source.groups, str(DAY))
        elif reader == "history":
            rc1_history.action_index(source.groups)
        else:
            market = source if reader == "held" else feed(**source.groups)
            v3_feed.observe(market, DAY, {"s": listing()})


@pytest.mark.parametrize("family", ["rights_distributions", "spin_offs"])
@pytest.mark.parametrize("later_ex", [False, True])
def test_distribution_date_conflict_is_checked_before_filtering(family, later_ex):
    tomorrow = DAY + timedelta(days=1)
    row = dict(id=CASH["id"], source_symbol="XY", new_symbol="XYZ", process_date=str(DAY),
               ex_date=str(tomorrow if later_ex else DAY), effective_date=str(DAY if later_ex else tomorrow))
    source = rc1_actions.Capture(*action_window(DAY, DAY), {family: [row]})
    with pytest.raises(PlanningRefused):
        rc1_actions._validate(source.groups, source.start, source.end, set())
    rc1_actions._validate(source.groups, source.start, source.end, set(), frozen=True)
    assert rc1_history.action_index(source.groups, scope=None)["XY"][0].session == (tomorrow if later_ex else DAY)
    with pytest.raises(PlanningRefused):
        rc1_history.action_index(source.groups)
    with pytest.raises(PlanningRefused):
        rc1_leaders._index(source.groups, str(DAY))
    with pytest.raises(PlanningRefused):
        list(rc1_auto_review._scoped(source, {"XY": listing().cusip}))
    for market in (source, feed(**source.groups)):
        with pytest.raises(PlanningRefused):
            v3_feed.observe(market, DAY, {"s": listing()})

    row.update(effective_date=str(tomorrow), ex_date=str(tomorrow), payable_date=str(tomorrow + timedelta(days=2)))
    rc1_actions._validate(source.groups, source.start, source.end, set())
    assert rc1_history.action_index(source.groups)["XY"][0].session == tomorrow
    assert v3_feed.observe(source, DAY, {"s": listing()}) == ()


@pytest.mark.parametrize("family", ["cash_mergers", "stock_mergers", "stock_and_cash_mergers"])
@pytest.mark.parametrize("reader", ["history", "leaders", "provider", "captured"])
def test_later_ex_date_cannot_hide_a_merger_when_acquiree_is_outside_the_book(family, reader):
    row = dict(id=CASH["id"], acquiree_symbol="OTHER", acquirer_symbol="XY", process_date=str(DAY),
               effective_date=str(DAY), ex_date=str(DAY + timedelta(days=1)))
    groups = {family: [row]}
    with pytest.raises(PlanningRefused):
        if reader == "history":
            rc1_history.action_index(groups)
        elif reader == "leaders":
            rc1_leaders._index(groups, str(DAY))
        else:
            source = feed(**groups) if reader == "provider" else rc1_actions.Capture(*action_window(DAY, DAY), groups)
            v3_feed.observe(source, DAY, {"s": listing()})
    row["ex_date"] = str(DAY)
    assert rc1_history.action_index(groups)["XY"][0].session == DAY


def test_cusip_only_delivery_uses_a_prior_reverse_split_without_a_new_symbol():
    split = dict(symbol="XY", old_cusip="999999999", new_cusip=listing().cusip,
                 ex_date=str(DAY - timedelta(days=1)), old_rate=2, new_rate=1)
    groups = dict(reverse_splits=[split], reorganizations=[reorg(dict(cusip=listing().cusip))])
    before, delivery = rc1_history.action_index(groups)["XY"]
    assert before.ratio == .5 and delivery.session == DAY and delivery.ratio is None
    split["new_symbol"] = "NEW"
    index = rc1_history.action_index(groups)
    assert index["NEW"][-1] == delivery and delivery not in index["XY"]


@pytest.mark.parametrize("move", [{}, {"symbol": " XY"}, {"other": "XY"}, {"cusip": ["123456789"]}])
def test_ambiguous_movement_cannot_make_a_quiet_session(move):
    with pytest.raises(PlanningRefused):
        v3_feed.observe(captured(move), DAY, {"s": listing()})


@pytest.mark.parametrize("kind,row", [
    ("cash_dividends", CASH),
    ("forward_splits", dict(symbol="XY", ex_date=str(DAY), old_rate=1, new_rate=2)),
    ("spin_offs", dict(source_symbol="XY", new_symbol="NEW", ex_date=str(DAY))),
])
def test_unsupported_family_cannot_transfer_history_rules_to_a_delivery(kind, row):
    groups = {kind: [dict(row, stock_movements=[dict(symbol="OTHER")])]}
    with pytest.raises(PlanningRefused):
        rc1_history.action_index(groups)
    assert rc1_history.action_index(groups, scope=None).keys() == rc1_history.action_index({kind: [row]}).keys()


def test_reviewed_rename_cannot_hide_a_delivery():
    rename = v3_feed.Rename(security_id="s", effective=str(DAY), previous="OLD",
                            provider_id=CASH["id"], reference="review")
    row = dict(id=CASH["id"], old_symbol="OLD", new_symbol="XY", process_date=str(DAY),
               old_cusip=listing().cusip, new_cusip=listing().cusip)
    market = feed(name_changes=[row])
    assert v3_feed.observe(market, DAY, {"s": listing()}, renames=(rename,)) == ()
    row["stock_movements"] = [dict(symbol="OTHER")]
    with pytest.raises(PlanningRefused):
        v3_feed.observe(market, DAY, {"s": listing()}, renames=(rename,))


@pytest.mark.parametrize("gap", [False, True])
@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("party,field", [
    ("source", "ticker"), ("source", "cusip"), ("successor", "ticker"), ("successor", "cusip"),
    (None, None),
])
def test_leader_exchange_checks_both_parties_before_lookup(automatic, party, field, gap, monkeypatch):
    day = DAY - timedelta(days=int(gap))
    stamp = datetime.combine(day, datetime.min.time(), timezone.utc).replace(hour=22)
    monkeypatch.setattr(rc1_leaders, "datetime", Mock(now=Mock(return_value=stamp)))
    before = day - timedelta(days=3 if gap else 1)
    source = listing(before, issuer_id="SID:" + str(UUID(int=1)))
    target = listing(day, asset_id=UUID(int=2), ticker="NEXT", cusip="999999999", issuer_id="SID:" + str(UUID(int=2)))
    event = dict(id=str(UUID(int=3)), process_date=str(day), effective_date=str(day), payable_date=str(day),
                 acquiree_symbol=source.ticker, acquiree_cusip=source.cusip, acquiree_rate=Decimal(1),
                 acquirer_symbol=target.ticker, acquirer_cusip=target.cusip, acquirer_rate=Decimal(1))
    review = rc1_leaders.Exchange(reference="confirmed", provider_id=event["id"], source=source, successor=target)
    name = str(source.asset_id)
    plan = dict(measurement_state=dict(prices={name: 100.}), action_tickers={}, close_session=str(before))
    prior = SimpleNamespace(raw_close=Decimal(100), signal_close=100., session=before)
    previous = {source.asset_id: SimpleNamespace(asset=source, permanent_id=None, bars=(prior,))}
    item = SimpleNamespace(asset=target, decision=SimpleNamespace(status="eligible"), since=day, observed=day)
    catalog = SimpleNamespace(session=day, entries={target.asset_id: item})
    last = SimpleNamespace(raw_close=Decimal(110), session=day, volume=1)
    prices = SimpleNamespace(equities={target.ticker: SimpleNamespace(bars=(last,))})
    move = {"symbol": "OTHER"} if not party else {
        "symbol" if field == "ticker" else field: getattr(getattr(review, party), field)}
    groups = dict(stock_mergers=[event], reorganizations=[reorg(move, day=before + timedelta(days=1))])
    reader = Mock()
    reader._get_json.side_effect = [
        {"class": "us_equity", "status": status, "symbol": row.ticker, "id": str(row.asset_id)}
        for row, status in ((source, "inactive"), (target, "active"))]
    args = plan, previous, catalog, prices, groups, () if automatic else (review,), reader
    # A prepared exchange has its own pin. Recheck scope from that saved evidence too.
    frozen = rc1_leaders.Exchange.model_validate(review.model_dump(mode="json")) if automatic else review
    if party:
        with pytest.raises(PlanningRefused):
            rc1_leaders.check_exchange_scope(groups, str(before), day, (frozen,))
        with pytest.raises(PlanningRefused):
            rc1_leaders.terminal_marks(*args)
        reader._get_json.assert_not_called()
    else:
        rc1_leaders.check_exchange_scope(groups, str(before), day, (frozen,))
        assert rc1_leaders.terminal_marks(*args)[0] == {name: 110.}
        assert reader._get_json.call_count == (2 if automatic else 0)


@pytest.mark.parametrize("move", [dict(symbol="XY"), dict(cusip="123456789")])
def test_history_retains_one_delivery_boundary_without_looking_ahead(move):
    row = reorg(move, move)
    groups = dict(reorganizations=[row], cash_dividends=[CASH])
    index = rc1_history.action_index(groups)
    assert index["XY"] == index["PARENT"]
    boundary, = index["XY"]
    assert boundary.identity == rc1_actions.fingerprint("reorganizations", row)
    later = dict(CASH, symbol="LATER", ex_date=str(DAY + timedelta(days=1)))
    assert "LATER" not in rc1_history.action_index(dict(groups, cash_dividends=[later]))


def test_frozen_history_uses_the_original_boundary_reader(tmp_path):
    report = tmp_path / "formation.json"
    saved = dict(version="rc1-formation-4", inputs="sealed")
    report.write_bytes(postgres.canonical_json(saved))
    _, original = rc1_cold_start._reader(2, report, "sealed")
    _, current = rc1_cold_start._reader(2, None, "sealed")
    groups = captured(dict(symbol="XY")).groups
    assert set(rc1_history.action_index(groups, scope=original)) == {"PARENT"}
    assert set(rc1_history.action_index(groups, scope=current)) == {"PARENT", "XY"}
    report.write_bytes(postgres.canonical_json(dict(saved, action_scope="unknown")))
    with pytest.raises(PlanningRefused):
        rc1_cold_start._reader(2, report, "sealed")
