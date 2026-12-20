from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_backtest, rc1_cold_start as cold, rc1_formation as form, rc1_formation_leaders as leaders
from stocker_batch.planning import PlanningRefused
from test_rc1_cold_start import environment, offline
from test_rc1_formation import CASH, DAYS, D, panel


DAY = DAYS[-2]


@pytest.mark.parametrize("end", [260, 299, 300, 301])
@pytest.mark.parametrize("volume", [0., None])
def test_an_untraded_regular_close_cannot_move_a_prior_leader(end, volume):
    data = panel()
    first = next(rc1_backtest.sessions(data, CASH))
    key = min(first.state.prices.keys() - {e.security_id for e in first.current.book.entries})
    stock = data.stocks[key]
    mark = stock.bars[end].model_copy(update=dict(raw_close=D(200), signal_close=200., volume=volume))
    data.stocks[key] = replace(stock, bars=(*stock.bars[:end], mark, *stock.bars[end + 1:]))
    with pytest.raises(PlanningRefused) as blocked:
        next(row for row in rc1_backtest.sessions(data, CASH) if row.index >= end)
    assert blocked.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"


def terms(asset, kind):
    role, other = leaders.ROLES[kind]
    date = "ex_date" if kind == "spin_offs" else "effective_date"
    return {"id": str(UUID(int=333)), date: str(DAY), role + "_symbol": asset.ticker,
            role + "_cusip": "594918104", other + "_symbol": "DIFFERENT", other + "_cusip": "037833100"}


def identity(asset):
    return {"symbol": asset.ticker, "id": str(asset.asset_id), "exchange": asset.exchange,
            "class": "us_equity", "status": "active", "cusip": "594918104"}


@pytest.mark.parametrize("end", [260, 285, 299])
def test_origin_checks_prior_leaders_without_rewriting_their_rankings(end, tmp_path, monkeypatch):
    data = panel()
    key = str(UUID(int=1))
    stock = data.stocks[key]
    bars = tuple(b.model_copy(update=dict(signal_close=float(100 + i * 2), raw_close=D(100 + i * 2)))
                 for i, b in enumerate(stock.bars))
    data.stocks[key] = replace(stock, bars=bars)
    ranking = form.v3_warmup.ranking
    ranks = {}

    def observe(rows, index):
        ranked, prices = ranking(rows, index)
        ranks[index] = ranked
        return ranked, prices

    monkeypatch.setattr(form.v3_warmup, "ranking", observe)
    base = next(rc1_backtest.sessions(data, CASH))
    original = ranks.copy()
    assert all(key in r.order for r in base.prior.history)
    day = DAYS[end]
    action = dict(terms(stock.asset, "spin_offs"), ex_date=str(day))
    groups = {"spin_offs": [action]}
    data.boundaries.update(form.rc1_history.action_index(groups))
    with pytest.raises(PlanningRefused) as blocked:
        next(rc1_backtest.sessions(data, CASH))
    assert blocked.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
    (tmp_path / "event-links").mkdir()
    client = Mock()
    client.request.return_value = identity(stock.asset)
    proof = leaders.capture(tmp_path, data, groups, object(), client)
    assert proof == leaders.capture(tmp_path, data, groups, None, None)
    data.continuing.update(proof)
    ranks.clear()
    changed = next(rc1_backtest.sessions(data, CASH))
    assert all(ranks[i] == original[i] for i in range(259, end))
    assert all(key not in ranks[i] for i in range(end, 300))
    assert changed.measurements.levels[:end - 258] == base.measurements.levels[:end - 258]
    assert changed.continued == [dict(session=str(day), security=key, action=proof[day, key],
                                      signal=bars[end].signal_close)]
    if end == 299:
        assert changed.prior.history == base.prior.history


@pytest.mark.parametrize("kind", list(leaders.ROLES))
def test_survivor_marks_only_yesterdays_unheld_leader(kind, tmp_path):
    data = panel()
    baseline = form.replay(data, CASH)
    held = {r["security_id"] for r in baseline["book"]["holdings"]}
    key = min(baseline["measurements"]["prices"].keys() - held)
    stock = data.stocks[key]
    actions = {kind: [terms(stock.asset, kind)]}
    data.boundaries.update(form.rc1_history.action_index(actions))
    assert data.histories(424)[key].bars[-1] is None
    with pytest.raises(PlanningRefused):
        form.replay(data, CASH)
    (tmp_path / "event-links").mkdir()
    client = Mock()
    client.request.return_value = identity(stock.asset)
    proof = leaders.capture(tmp_path, data, actions, object(), client)
    assert proof == leaders.capture(tmp_path, data, actions, None, None)
    client.request.assert_called_once_with("/v2/assets/594918104", allow_missing=True)
    data.continuing.update(proof)
    result = form.replay(data, CASH)
    mark, = result["trail"][-2]["continued"]
    assert mark == dict(security=key, action=proof[DAY, key], signal=stock.bars[-2].signal_close)
    assert result["trail"][:-2] == baseline["trail"][:-2]
    assert not result["trail"][-1]["continued"] and key not in result["measurements"]["prices"]
    assert result["trail"][-2]["nav"] == baseline["trail"][-2]["nav"]
    assert result["book"]["holdings"] == baseline["book"]["holdings"]


@pytest.mark.parametrize("failure", ["second", "ticker", "collision", "role", "cusip", "bad_id", "pay", "asset"])
def test_ambiguous_or_unmatched_action_provides_no_price(tmp_path, failure):
    data = panel()
    key = next(iter(data.stocks))
    asset = data.stocks[key].asset
    row = terms(asset, "spin_offs")
    groups = {"spin_offs": [row]}
    data.boundaries.update(form.rc1_history.action_index(groups))
    client = Mock()
    answer = identity(asset)
    client.request.return_value = answer
    if failure == "second":
        groups["spin_offs"].append(dict(row, id=str(UUID(int=444))))
    elif failure == "ticker":
        answer["symbol"] = "DIFFERENT"
    elif failure == "collision":
        data.boundaries[asset.ticker] *= 2
    elif failure == "role":
        row["source_symbol"], row["new_symbol"] = row["new_symbol"], row["source_symbol"]
    elif failure == "cusip":
        row["new_cusip"] = row["source_cusip"]
    elif failure == "bad_id":
        row["new_cusip"] = "037833101"
    elif failure == "pay":
        data.events[DAY, key] = [("cash_dividends", {}, True)]
    elif failure == "asset":
        answer["id"] = str(UUID(int=3000))
    (tmp_path / "event-links").mkdir()
    assert not leaders.capture(tmp_path, data, groups, object(), client)


@pytest.mark.parametrize("failure", ["held", "pending", "basis", "volume", "missing", "previous", "stale", "stale_pair"])
def test_never_fill_invalid_or_owned_prices(failure):
    data = panel()
    key = next(iter(data.stocks))
    stock = data.stocks[key]
    data.continuing[DAY, key] = "a" * 64
    prev = SimpleNamespace(session=DAYS[-3], prices={key: stock.bars[-3].signal_close})
    window = Mock(session=DAY, prices={})
    lot = SimpleNamespace(security_id=key)
    book = SimpleNamespace(holdings=[lot] if failure == "held" else [],
                           entries=[lot] if failure == "pending" else [])
    if failure in ("stale", "stale_pair"):
        prev.session = DAYS[-4]
    if failure == "stale_pair":
        prior = stock.bars[-3].model_copy(update={"session": prev.session})
        stock = replace(stock, bars=(*stock.bars[:-3], prior, *stock.bars[-2:]))
    if failure == "previous":
        prev.prices[key] += 1
    today = stock.bars[-2]
    if failure == "volume":
        today = today.model_copy(update={"volume": 0})
    if failure == "basis":
        today = today.model_copy(update={"raw_close": today.raw_close * D("2")})
    if failure == "missing":
        today = None
    data.stocks[key] = replace(stock, bars=(*stock.bars[:-2], today, stock.bars[-1]))
    with pytest.raises(PlanningRefused):
        leaders.complete(data, 424, prev, window, book)


def test_supplement_bound_to_old_receipt_and_offline_replay(environment, monkeypatch):
    root, client, source, mapper, _ = environment
    extra = root.with_name("support")
    cold.acquire(root, DAYS[-1], CASH, client, source, mapper)
    receipt = cold._receipt(root)
    summary = cold.supplement(root, DAYS[-1], CASH, extra, client, source)
    assert summary["inputs"] == receipt == cold._receipt(root)
    assert summary["evidence"] == cold._receipt(extra)
    with pytest.raises(PlanningRefused):
        cold.supplement(root, DAYS[-1], CASH, extra, client, source)
    offline(monkeypatch)
    with pytest.raises(PlanningRefused):
        cold.run(root, DAYS[-1], CASH, evidence=extra)
    first = cold.run(root, DAYS[-1], CASH, resume=True, evidence=extra)
    checked = cold.run(root, DAYS[-1], CASH, verify=True, evidence=extra)
    assert first["sha256"] == checked["sha256"] and cold._receipt(root) == receipt
    (extra / "origin.sha256").write_bytes(b"0" * 64)
    with pytest.raises(PlanningRefused):
        cold._bind(root, extra, receipt)
    with pytest.raises(PlanningRefused):
        cold.run(root, DAYS[-1], CASH, verify=True, evidence=extra)
