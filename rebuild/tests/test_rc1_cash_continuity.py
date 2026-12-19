"""Fresh evidence cannot be supplied by the retrospective buyer review."""

from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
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


def inactive(row):
    return dict(identity(sample.ASSET), symbol=row["acquiree_symbol"], cusip=row["acquiree_cusip"],
                id=str(UUID(int=999)), status="inactive")


def competing(row, end):
    from test_rc1_cash_scope import OTHER

    removal = dict(id=str(UUID(int=940)), symbol=row["acquiree_symbol"], cusip=row["acquiree_cusip"],
                   process_date=str(DAYS[end + 2]))
    omitted = dict(OTHER, effective_date=str(DAYS[end - 1]), process_date=str(DAYS[end]),
                   payable_date=str(DAYS[end]))
    second = dict(omitted, id=str(UUID(int=938)), acquiree_symbol="ANOTHER",
                  acquiree_cusip="023135106", effective_date=str(DAYS[end]))
    return dict(cash_mergers=[row, omitted, second], worthless_removals=[removal])


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    close = closing_calendar(DAYS[-1]).session_close(DAYS[-1]).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    monkeypatch.setattr(buyer, "sleep", lambda _: None)


@pytest.mark.parametrize("end", [260, 277, 299, 300, 425])
def test_fresh_market_response_qualifies_one_actual_return_then_replays_offline(tmp_path, monkeypatch, end):
    day = DAYS[end]
    asset = sample.ASSET
    row = dict(sample.DEAL, effective_date=str(day), process_date=str(day))
    overlaps = end == 277
    if overlaps:
        row["payable_date"] = str(DAYS[end + 1])
    monkeypatch.setattr(sample, "DAY", day)
    monkeypatch.setattr(sample, "DEAL", row)
    root = tmp_path / "fresh"
    client, source, mapper = Mock(), Mock(), Mock()
    lookups = []

    def get(path, **params):
        if path.startswith("/v2/assets/"):
            assert params == {"allow_missing": True}
            lookups.append(path)
            if overlaps and path == "/v2/assets/" + row["acquiree_cusip"]:
                return inactive(row)
            assert path == "/v2/assets/" + row["acquirer_cusip"]
            return identity(asset)
        assert path.startswith("/v2/assets")
        return ROWS

    client.request.side_effect = get
    mapper.lookup.side_effect = lambda batch: (YES,) * len(batch)
    def page(origin, path, params):
        data = sample._page(origin, path, params)
        if overlaps and path == rc1_actions.PATH and data["corporate_actions"]["cash_mergers"]:
            data["corporate_actions"] = competing(row, end)
        return data

    source._get_json.side_effect = page
    cold.acquire(root, DAYS[-1], CASH, client, source, mapper)
    assert len(lookups) == 1 + overlaps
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
    assert seal == cold._receipt(root) and len(lookups) == 1 + overlaps


def example(tmp_path):
    data = panel()
    stamp = buyer.inputs.now().isoformat()
    buyer.inputs._save(tmp_path / "start.gz", dict(session=str(DAYS[-1]), received=stamp, started=stamp,
                                                  identity=[buyer.inputs._identity(s.asset) for s in data.stocks.values()]))
    (tmp_path / "event-links").mkdir(mode=0o700)
    row = dict(sample.DEAL)
    data.boundaries.update(rc1_history.action_index({"cash_mergers": [row]}))
    client = Mock()
    client.request.return_value = identity(sample.ASSET)
    return data, row, client


def acquisition(root):
    data, row, client = example(root)
    row.update(process_date=str(DAYS[-2]), effective_date=str(DAYS[-3]), payable_date=str(DAYS[-2]))
    groups = competing(row, -3)
    data.boundaries.update(rc1_history.action_index(groups))
    return data, groups, client, inactive(row)


@pytest.mark.parametrize("change", [
    dict(status="active"), dict(symbol="OLD"), dict(cusip="594918104"), dict(exchange="OTC"),
    dict(id=str(UUID(int=2))), dict(id=str(UUID(int=0))), {"class": "crypto"}, dict(error=True), None,
])
def test_absent_target_requires_independent_inactive_response(tmp_path, change):
    data, groups, client, answer = acquisition(tmp_path)
    # The directory still includes this listing even when screening removed it.
    data.stocks.pop(str(UUID(int=2)))
    client.request.side_effect = [identity(sample.ASSET), None if change is None else answer | change]
    assert not buyer.capture(tmp_path, data, groups, object(), client)
    assert client.request.call_count == 2
    assert not buyer.capture(tmp_path, data, groups, None, None)


def test_target_cannot_be_a_benchmark(tmp_path):
    data, groups, client, answer = acquisition(tmp_path)
    assert not buyer.capture(tmp_path, data, groups, object(), client, {answer["symbol"]})
    client.request.assert_called_once()


@pytest.mark.parametrize("conflict", [dict(id=str(UUID(int=1001))), dict(exchange="ARCA")])
def test_an_existing_conflicting_target_lookup_cannot_be_replaced(tmp_path, monkeypatch, conflict):
    data, groups, client, answer = acquisition(tmp_path)
    assert answer | conflict != answer
    monkeypatch.setattr(buyer.rc1_reference, "sleep", lambda _: None)
    client.request.side_effect = [answer | conflict, identity(sample.ASSET), answer]
    reader = buyer.rc1_reference.Reader(tmp_path / "event-links", DAYS[-1], object(), client)
    reader.read(buyer.alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + answer["cusip"], None)
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, object(), client)
    assert client.request.call_count == 3


def test_target_response_is_bound_to_the_same_acquisition_and_overlaps(tmp_path):
    data, groups, client, answer = acquisition(tmp_path)
    client.request.side_effect = [identity(sample.ASSET), answer]
    approved = buyer.capture(tmp_path, data, groups, object(), client)
    assert approved and buyer.capture(tmp_path, data, groups, object(), client) == approved
    assert client.request.call_count == 2
    assert buyer.capture(tmp_path, data, groups, None, None) == approved
    groups["cash_mergers"][1]["rate"] += D(1)
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, None, None)
    groups["cash_mergers"][1]["rate"] -= D(1)
    file, = (tmp_path / "event-links").glob("removed-*.gz")
    saved = buyer.inputs._load(file)
    saved["scope"]["acquisition"] = "0" * 64
    file.unlink()
    buyer.inputs._save(file, saved)
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, None, None)


def test_original_receipt_stays_readable_and_cannot_be_mixed_or_upgraded(tmp_path):
    data, row, client = example(tmp_path)
    groups = dict(cash_mergers=[row])
    fp = rc1_actions.fingerprint("cash_mergers", row)
    key = str(sample.ASSET.asset_id)
    code = row["acquirer_cusip"]
    scope = dict(events=[dict(session=str(DAYS[-1]), previous=str(DAYS[-2]), action=fp)],
                 security=key, through=str(DAYS[-1]), origin=buyer.alpaca_paper.PAPER_ORIGIN,
                 path="/v2/assets/" + code, acquisition=sha256((tmp_path / "start.gz").read_bytes()).hexdigest())
    buyer.inputs._save(buyer.lookup_path(tmp_path, code), dict(scope=scope, received=buyer.inputs.now().isoformat(),
                                                              response=identity(sample.ASSET)))
    raw = buyer.postgres.canonical_json([(str(DAYS[-1]), key, fp)])
    (tmp_path / "buyer-close-v1").write_bytes(sha256(raw).hexdigest().encode())
    assert buyer.capture(tmp_path, data, groups, None, None) == {(DAYS[-1], key): fp}
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, object(), client)
    client.request.assert_not_called()
    (tmp_path / "buyer-close-v2").touch()
    with pytest.raises(PlanningRefused):
        buyer.capture(tmp_path, data, groups, None, None)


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
