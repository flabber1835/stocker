from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import figi, rc1_formation_inputs as data, rc1_reference
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi import asset
from test_figi_cache import DAY, YES, NO


CLOSE = closing_calendar(DAY).session_close(DAY).to_pydatetime()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(data, "now", lambda: CLOSE + timedelta(hours=1))


def listing():
    provider = Mock(spec=["account", "request"])
    provider.request.return_value = [asset("A"), asset("B", 2)]
    return provider


def test_new_start_always_fetches_both_sources_and_never_reuses(tmp_path):
    provider = listing()
    mapper = Mock()
    mapper.lookup.return_value = (YES, NO)
    for name in ["first", "second"]:
        root = tmp_path / name
        rows = data.directory(root, DAY, provider)
        (root / "classifications").mkdir(mode=0o700)
        assert data.classify(root, rows, mapper) == {"eligible": 1, "excluded": 1}
        assert list(data.batches(root, rows)) == [(0, {"A": rows[0]})]
        with pytest.raises(PlanningRefused):
            data.directory(root, DAY, provider)
        saved = data.directory(root, DAY, None, resume=True)
        assert saved == rows and data.classify(root, saved, None)["eligible"] == 1
    assert provider.account.call_count == mapper.lookup.call_count == provider.request.call_count == 2
    provider.request.assert_called_with("/v2/assets?status=active&asset_class=us_equity")


def test_refuse_changed_or_incomplete_classification(tmp_path):
    root = tmp_path / "request"
    rows = data.directory(root, DAY, listing())
    (root / "classifications").mkdir(mode=0o700)
    mapper = Mock()
    mapper.lookup.return_value = (YES,)
    with pytest.raises(PlanningRefused):
        data.classify(root, rows, mapper)
    assert not list((root / "classifications").iterdir())
    mapper.lookup.return_value = (YES, NO)
    data.classify(root, rows, mapper)
    with pytest.raises(PlanningRefused):
        data.classify(root, rows[::-1], mapper)
    record, = (root / "classifications").iterdir()
    record.write_bytes(bytes(32) + record.read_bytes()[32:])
    with pytest.raises(PlanningRefused):
        data.classify(root, rows, mapper)
    assert mapper.lookup.call_count == 2


def test_refuse_foreign_paths_early_or_backdated_directory(tmp_path, monkeypatch):
    provider = listing()
    root = tmp_path / "origin"
    monkeypatch.setattr(data, "now", lambda: CLOSE + timedelta(minutes=19))
    with pytest.raises(PlanningRefused):
        data.directory(root, DAY, provider)
    monkeypatch.setattr(data, "now", lambda: CLOSE + timedelta(days=1))
    with pytest.raises(PlanningRefused):
        data.directory(root, DAY, provider)
    provider.account.assert_not_called()
    monkeypatch.setattr(data, "now", lambda: CLOSE + timedelta(hours=1))
    data.directory(root, DAY, provider)
    (root / "bad").symlink_to(root / "start.gz")
    with pytest.raises(PlanningRefused):
        data.directory(root, DAY, None, resume=True)


def test_evidence_gate_and_exclusions(tmp_path, monkeypatch):
    rows = figi.inventory([asset(f"T{k}", k) for k in range(1, 31)])
    stocks = {a.ticker: a for a in rows}
    days, close = data.axis(DAY)
    assert len(days) == 426 and days[-1] == DAY
    monkeypatch.setattr(data, "batches", lambda *_: [(0, stocks)])
    dates = {s: days[133] for s in stocks}
    dividends = [{"T2": ("123456789", days[120])}]
    monkeypatch.setattr(data, "identifiers", lambda *_: (dates, {"T1"}, dividends))
    monkeypatch.setattr(rc1_reference.Reader, "read", lambda *_: asset("OTHER", 100))
    monkeypatch.setattr(data.ev, "matches", lambda *_: False)
    check = Mock(side_effect=lambda reader, axis, items, proposed, end: proposed)
    monkeypatch.setattr(rc1_reference, "confirmed", check)
    proof, conflicts = data.evidence(tmp_path, days, close, rows, None, object(), None)
    assert conflicts == {"T1", "T2"}
    assert len(proof) == 28 and conflicts.isdisjoint(proof)
    assert check.call_args.args[-1] == close + timedelta(minutes=5)
    assert data.evidence(tmp_path, days, close, rows, None, None, None) == (proof, conflicts)
    dates.update({f"T{k}": days[134] for k in range(2, 7)})
    with pytest.raises(PlanningRefused) as error:
        data.evidence(tmp_path, days, close, rows, None, None, None)
    assert error.value.reason == "RC1_FORMATION_INVALID"
    other = tmp_path / "new"
    other.mkdir()
    with pytest.raises(PlanningRefused) as error:
        data.evidence(other, days, close, rows, None, object(), None)
    assert error.value.reason == "RC1_LISTING_HISTORY_REQUIRED"


def test_benchmark_domains_and_offline_requests(tmp_path):
    (tmp_path / "quotes").mkdir()
    days, close = data.axis(DAY)
    reader = data.Bars(tmp_path, DAY, None)
    with pytest.raises(PlanningRefused):
        data.benchmarks(reader, days, close)
    source = Mock()
    source.historical_rows.side_effect = lambda symbols, axis, kind, end: {
        next(iter(symbols)): {d: {"c": Decimal("1")} for d in axis}}
    assert len(data.benchmarks(source, days, close)["SPY"]) == 426
    assert [c.args[2] for c in source.historical_rows.call_args_list] == ["all", "raw"]
    source.historical_rows.side_effect = lambda *_: {"SPY": {}}
    with pytest.raises(PlanningRefused):
        data.benchmarks(source, days, close)


def test_all_expiries_and_replay_are_scoped(tmp_path):
    from test_rc1_online import call

    days, _ = data.axis(DAY)
    rows = [asset("A"), asset("B", 2), asset("C", 3)]
    actors = figi.inventory(rows)
    (tmp_path / "contracts").mkdir(mode=0o700)
    requests = []

    def page(origin, path, params):
        assert params["show_deliverables"] == "true" and params["status"] == "inactive"
        expiry = params["expiration_date"]
        requests.append(expiry)
        return dict(option_contracts=[call(rows[len(requests) - 1], expiry)], next_page_token=None)

    source = Mock()
    source._get_json.side_effect = page
    actions = Mock(groups={})
    saved = data.identifiers(tmp_path, days, actors, actions, source)
    assert len(set(requests)) == 3 and requests == sorted(requests)
    assert [str(saved[0][s]) for s in ("A", "B", "C")] == requests
    assert data.identifiers(tmp_path, days, actors, actions, None) == saved


def test_equity_requests_are_bound_to_adjustment_and_page(tmp_path):
    source = Mock()
    rows = data.directory(tmp_path / "run", DAY, listing())
    root = tmp_path / "run"
    (root / "classifications").mkdir(mode=0o700)
    (root / "quotes").mkdir(mode=0o700)
    mapper = Mock()
    mapper.lookup.return_value = (YES, NO)
    data.classify(root, rows, mapper)
    days, close = data.axis(DAY)
    bar = dict(c=Decimal(12), v=Decimal(400), o=Decimal(11), t=str(DAY) + "T05:00:00Z")
    source._get_json.return_value = dict(next_page_token=None, bars={"A": [bar]})
    market = data.Bars(root, DAY, source)
    first = list(data.equities(root, market, rows, days, close))
    assert len(first) == 1 and first[0][1].bars[-1].raw_close == 12
    assert [c.args[2]["adjustment"] for c in source._get_json.call_args_list] == ["raw", "split"]
    assert all(c.args[2]["asof"] == "-" for c in source._get_json.call_args_list)
    assert list(data.equities(root, data.Bars(root, DAY, None), rows, days, close)) == first
