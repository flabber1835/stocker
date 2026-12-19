"""Offline-only price qualification. The original study remains a negative control."""

from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_buyer_evidence as evidence, rc1_cold_start as cold
from stocker_batch import rc1_formation as form
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_rc1_cold_start import environment, offline
from test_rc1_formation import CASH, DAYS, D, panel
from test_rc1_formation_leaders import identity
from tools import qualify_cash_buyer as buyer


DAY, PRIOR = DAYS[-1], DAYS[-2]
SEAL = "a" * 64


@pytest.fixture(autouse=True)
def after_close(monkeypatch):
    monkeypatch.setattr(cold.inputs, "now", lambda: datetime(2026, 12, 15, 22, tzinfo=timezone.utc))


@pytest.fixture(scope="module")
def baseline():
    return form.replay(panel(), CASH)


def case(data, baseline, *, held=False):
    owned = {lot["security_id"] for lot in baseline["book"]["holdings"]}
    unheld = baseline["measurements"]["prices"].keys() - owned
    key = min(owned if held else unheld)
    asset = data.stocks[key].asset
    row = dict(id=str(UUID(int=941)), effective_date=str(DAY), process_date=str(DAY),
               acquirer_symbol=asset.ticker, acquirer_cusip="594918104",
               acquiree_symbol="TARGET", acquiree_cusip="037833100")
    groups = dict(cash_mergers=[row])
    data.boundaries.update(form.rc1_history.action_index(groups))
    return key, row, groups


def receipt(path, seal, row, asset):
    path.mkdir(mode=0o700)
    return {row["id"]: evidence.capture(path, seal, row, asset, lambda _: identity(asset))}


def test_frozen_panel_and_new_study_have_distinct_authority(environment, baseline, monkeypatch):
    root, client, source, mapper, reader = environment
    data = reader.return_value
    key, row, groups = case(data, baseline)
    stock = data.stocks[key]
    moved = stock.bars[-1].model_copy(update={"raw_close": D(550), "signal_close": 550.0})
    data.stocks[key] = replace(stock, bars=(*stock.bars[:-1], moved))
    market = Mock()
    market._get_json.side_effect = lambda origin, path, params: dict(
        corporate_actions=groups if params["start"] <= str(DAY) <= params["end"] else {}, next_page_token=None)

    def load(*args, scope=None):
        if len(args) == 5:
            rc1_actions.capture(root / "actions", market, DAYS[0], DAY)
        else:
            assert scope == "delivery-v2"
        return data

    reader.side_effect = load
    cold.acquire(root, DAY, CASH, client, source, mapper)
    seal = cold._receipt(root)
    extra = root.with_name("extra")
    proofs = receipt(extra, seal, row, stock.asset)
    offline(monkeypatch)
    with pytest.raises(PlanningRefused) as old:
        form.replay(data, CASH)
    assert old.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
    with pytest.raises(PlanningRefused):
        buyer.replay(root, DAY, CASH, "b" * 64, extra, proofs)
    study = buyer.replay(root, DAY, CASH, seal, extra, proofs)
    result = study["result"]
    assert study["inputs"] == cold._receipt(root) == seal and study["receipts"] == proofs
    assert not (root / cold.REPORT).exists() and not data.continuing
    assert data.histories(425)[key].bars[-1] is None
    assert key not in result["measurements"]["prices"]
    assert result["trail"][:-1] == baseline["trail"][:-1]
    assert result["trail"][-1]["continued"] == [
        dict(action=rc1_actions.fingerprint("cash_mergers", row), security=key, signal=550.)]
    for field in ("holdings", "entries", "claims", "cash"):
        assert result["book"][field] == baseline["book"][field]
    levels = baseline["measurements"]["levels"]
    count = 25
    leaders = [str(UUID(int=i)) for i in range(1, count + 1)]
    assert list(baseline["measurements"]["prices"]) == leaders
    assert list(result["measurements"]["prices"]) == [
        k for k in [*leaders, str(UUID(int=26))] if k != key]
    expected = levels[-2] * (1 + ((550 / 524 - 1) + (count - 1) * (525 / 524 - 1)) / count)
    assert result["measurements"]["levels"][-1] == pytest.approx(expected, rel=1e-14)


@pytest.mark.parametrize("failure", [
    "overlap", "nested", "target", "unknown", "earlier_unknown", "previous_owner",
    "prior_mismatch", "saved", "absent", "basis", "gap", "missing", "boundary", "duplicate",
])
def test_evidence_alone_cannot_override_a_conflict(tmp_path, baseline, failure):
    data = panel()
    key, row, groups = case(data, baseline)
    stock = data.stocks[key]
    path = tmp_path / "extra"
    proofs = receipt(path, SEAL, row, stock.asset)
    other = dict(id=str(UUID(int=942)), process_date=str(DAY))
    if failure in ("overlap", "target", "previous_owner", "prior_mismatch"):
        day = PRIOR if failure in ("previous_owner", "prior_mismatch") else DAY
        name = "TARGET" if failure == "target" else stock.asset.ticker
        other.update(ex_date=str(day), symbol=name,
                     cusip="037833100" if failure in ("previous_owner", "target") else "594918104")
        groups["cash_dividends"] = [other]
        if day == PRIOR:
            data.events[day, key] = [("cash_dividends", other, failure != "prior_mismatch")]
    elif failure == "nested":
        groups["reorganizations"] = [dict(other, effective_date=str(DAY), symbol="OTHER",
                                          stock_movements=[dict(cusip="594918104")])]
    elif failure in ("unknown", "earlier_unknown"):
        groups["cash_mergers"].append(dict(other, acquiree_symbol="OTHER",
                                            effective_date=str(PRIOR if failure == "earlier_unknown" else DAY)))
    elif failure == "saved":
        client = Mock()
        client.request.return_value = dict(identity(stock.asset), id=str(UUID(int=843)))
        (tmp_path / "event-links").mkdir()
        saved = buyer.rc1_reference.Reader(tmp_path / "event-links", DAY, object(), client)
        saved.read(buyer.alpaca_paper.PAPER_ORIGIN, "/v2/assets/594918104", None)
    elif failure == "absent":
        proofs.clear()
    elif failure == "gap":
        data.stocks[key] = replace(stock, first=DAY)
    elif failure in ("basis", "missing"):
        bar = stock.bars[-1].model_copy(update={"signal_close": 530.}) if failure == "basis" else None
        data.stocks[key] = replace(stock, bars=(*stock.bars[:-1], bar))
    elif failure == "boundary":
        data.boundaries.clear()
    else:
        groups["cash_mergers"].append(row.copy())
    capture = rc1_actions.Capture(*action_window(DAYS[0], DAY), groups)
    with pytest.raises(PlanningRefused):
        buyer._prepare(tmp_path, data, capture, SEAL, path, proofs)
    assert not data.continuing


def test_a_held_buyer_still_needs_an_ordinary_mark(tmp_path, baseline):
    data = panel()
    key, row, groups = case(data, baseline, held=True)
    path = tmp_path / "extra"
    proofs = receipt(path, SEAL, row, data.stocks[key].asset)
    capture = rc1_actions.Capture(*action_window(DAYS[0], DAY), groups)
    candidate, approved = buyer._prepare(tmp_path, data, capture, SEAL, path, proofs)
    with pytest.raises(PlanningRefused) as blocked:
        form.replay(candidate, CASH)
    assert blocked.value.reason == "RC1_FORMATION_MARK_REQUIRED"
    with pytest.raises(PlanningRefused):
        buyer._consumed(baseline, approved)
