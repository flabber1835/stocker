"""Fresh evidence cannot be supplied by the retrospective buyer review."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

import test_cash_buyer_study as sample
from stocker_batch import rc1_actions, rc1_cash_continuity as buyer, rc1_cold_start as cold, rc1_history
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi_cache import YES
from test_rc1_cold_start import offline
from test_rc1_formation import CASH, DAYS, D, panel
from test_rc1_formation_leaders import identity
from test_rc1_online import ROWS


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    close = closing_calendar(DAYS[-1]).session_close(DAYS[-1]).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    monkeypatch.setattr(buyer, "sleep", lambda _: None)


@pytest.mark.parametrize("end", [260, 299, 300, 425])
def test_fresh_market_response_qualifies_one_actual_return_then_replays_offline(tmp_path, monkeypatch, end):
    day = DAYS[end]
    asset = sample.ASSET
    row = dict(sample.DEAL, effective_date=str(day), process_date=str(day))
    monkeypatch.setattr(sample, "DAY", day)
    monkeypatch.setattr(sample, "DEAL", row)
    root = tmp_path / "fresh"
    client, source, mapper = Mock(), Mock(), Mock()
    lookups = []

    def get(path, **params):
        if path.startswith("/v2/assets/"):
            assert path == "/v2/assets/" + row["acquirer_cusip"] and params == {"allow_missing": True}
            lookups.append(path)
            return identity(asset)
        assert path.startswith("/v2/assets")
        return ROWS

    client.request.side_effect = get
    mapper.lookup.side_effect = lambda batch: (YES,) * len(batch)
    source._get_json.side_effect = sample._page
    cold.acquire(root, DAYS[-1], CASH, client, source, mapper)
    assert len(lookups) == 1
    seal = cold._receipt(root)
    offline(monkeypatch)
    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("network"))
    report, result, data = cold._calculate(root, DAYS[-1], CASH, verify=False, evidence=None)
    assert cold.qualify(root, DAYS[-1], CASH, verify=True) == dict(report, status="verified")
    key = str(asset.asset_id)
    assert data.histories(end)[key].bars[-1] is None
    mark = dict(action=rc1_actions.fingerprint("cash_mergers", row), security=key, signal=550.)
    if end < 300:
        mark["session"] = str(day)
    assert [m for r in result["trail"] for m in r["continued"]] == [mark]
    price = 100 + max(299, end)
    expected = price / (price - 40) * (24 + 550 / (100 + end)) / 25 - 1
    assert result["trail"][max(0, end - 299)]["observation"]["recent_r40"] == pytest.approx(expected, abs=1e-13)
    assert seal == cold._receipt(root) and len(lookups) == 1


def example(tmp_path):
    data = panel()
    buyer.inputs._save(tmp_path / "start.gz", dict(session=str(DAYS[-1]), received=buyer.inputs.now().isoformat()))
    (tmp_path / "event-links").mkdir()
    row = dict(sample.DEAL)
    data.boundaries.update(rc1_history.action_index({"cash_mergers": [row]}))
    client = Mock()
    client.request.return_value = identity(sample.ASSET)
    return data, row, client


@pytest.mark.parametrize("fault", ["buyer", "prior", "partial", "malformed", "alias", "delivery", "target", "removal",
                                   "dividend", "terms", "payment_date", "evidence", "no_lookup", "wrong_stock"])
def test_only_unambiguous_buyer_can_receive_a_mark(tmp_path, fault):
    data, row, client = example(tmp_path)
    groups = dict(cash_mergers=[row])
    other = dict(id=str(UUID(int=942)), process_date=str(DAYS[-1]))
    if fault in {"buyer", "prior", "partial", "malformed"}:
        other.update(acquiree_symbol="OTHER", effective_date=str(DAYS[-2 if fault == "prior" else -1]))
        if fault == "partial":
            other.update(acquirer_cusip="02079K305")
        if fault == "malformed":
            other.update(acquirer_symbol="DIFFERENT", acquirer_cusip="invalid", acquiree_cusip="02079K305")
        groups["cash_mergers"].append(other)
    elif fault == "alias":
        groups["name_changes"] = [dict(other, old_symbol="OLD", new_symbol=sample.ASSET.ticker)]
    elif fault == "delivery":
        groups["reorganizations"] = [dict(other, effective_date=str(DAYS[-1]), symbol="OTHER",
                                           stock_movements=[dict(cusip=row["acquirer_cusip"])])]
    elif fault == "removal":
        groups["worthless_removals"] = [dict(other, symbol="TARGET", cusip=row["acquiree_cusip"])]
    elif fault in {"target", "dividend"}:
        name = "TARGET" if fault == "target" else sample.ASSET.ticker
        groups["cash_dividends"] = [dict(other, symbol=name, ex_date=str(DAYS[-2]))]
    elif fault in {"terms", "payment_date"}:
        row.update(dict(rate=D(0)) if fault == "terms" else dict(payable_date=str(DAYS[-2])))
        data.boundaries.update(rc1_history.action_index(groups))
    elif fault == "no_lookup":
        client.request.return_value = None
    elif fault == "wrong_stock":
        client.request.return_value["id"] = str(UUID(int=8))
    else:
        client.request.return_value["error"] = "partial"
    original = deepcopy(groups)
    assert not buyer.capture(tmp_path, data, groups, object(), client)
    assert not buyer.capture(tmp_path, data, groups, None, None)
    assert groups == original and not data.continuing
    if fault not in {"evidence", "wrong_stock", "no_lookup"}:
        client.request.assert_not_called()


@pytest.mark.parametrize("missing", [False, True])
def test_retrospective_sidecar_cannot_replace_a_saved_buyer_answer(tmp_path, missing):
    from test_qualify_cash_buyer import SEAL, receipt
    from tools import qualify_cash_buyer

    root = tmp_path / "capture"
    root.mkdir(mode=0o700)
    data, row, client = example(root)
    client.request.return_value = None if missing else dict(identity(sample.ASSET), id=str(UUID(int=99)))
    groups = dict(cash_mergers=[row])
    assert not buyer.capture(root, data, groups, object(), client)
    extra = tmp_path / "external"
    proofs = receipt(extra, SEAL, row, sample.ASSET)
    capture = rc1_actions.Capture(*sample.alpaca_data.action_window(DAYS[0], DAYS[-1]), groups)
    with pytest.raises(PlanningRefused, match="buyer roles"):
        qualify_cash_buyer._prepare(root, data, capture, SEAL, extra, proofs)


@pytest.mark.parametrize("conflict", ["date", "acquisition"])
def test_resume_uses_original_receipt_and_rejects_a_conflicting_scope(tmp_path, conflict):
    data, row, client = example(tmp_path)
    groups = dict(cash_mergers=[row])
    assert not buyer.capture(tmp_path, data, groups, None, None)
    proof = buyer.capture(tmp_path, data, groups, object(), client)
    assert proof and buyer.capture(tmp_path, data, groups, object(), client) == proof
    client.request.assert_called_once()
    file, = (tmp_path / "event-links").glob("buyer-*.gz")
    if conflict == "acquisition":
        file = tmp_path / "start.gz"
    saved = buyer.inputs._load(file)
    if conflict == "acquisition":
        saved["received"] = (buyer.inputs.now() - timedelta(seconds=1)).isoformat()
    else:
        saved["scope"]["events"][0]["previous"] = str(DAYS[-3])
    file.unlink()
    buyer.inputs._save(file, saved)
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, None, None)


def test_one_dated_identity_lookup_covers_two_separate_uses(tmp_path):
    data, row, client = example(tmp_path)
    other = dict(row, id=str(UUID(int=77)), effective_date=str(DAYS[-4]), process_date=str(DAYS[-4]),
                 acquiree_symbol="FIRST", acquiree_cusip="02079K305")
    groups = dict(cash_mergers=[row, other])
    data.boundaries.update(rc1_history.action_index(groups))
    expected = {(DAYS[i], str(sample.ASSET.asset_id)): rc1_actions.fingerprint("cash_mergers", event)
                for i, event in ((-1, row), (-4, other))}
    assert buyer.capture(tmp_path, data, groups, object(), client) == expected
    assert buyer.capture(tmp_path, data, groups, None, None) == expected
    client.request.assert_called_once()
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, dict(cash_mergers=[row]), None, None)
