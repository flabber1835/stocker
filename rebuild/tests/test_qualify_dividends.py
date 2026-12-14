from datetime import date
from decimal import Decimal
import json
import sys
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch.alpaca_data import DATA_ORIGIN
from stocker_batch.alpaca_paper import PAPER_BINDINGS
from tools.qualify_dividends import DividendProbe, main


FIRST = date(2026, 11, 24)
LAST = date(2026, 12, 11)
CLAIM = dict(symbol="AAA", id=str(UUID(int=1)), ex_date="2026-11-24",
             process_date="2026-12-29", payable_date="2026-12-29", rate=Decimal("0.57"))


def page(*rows, token=None):
    return {"corporate_actions": {"cash_dividends": list(rows)}, "next_page_token": token}


@pytest.fixture
def probe(monkeypatch):
    for name in PAPER_BINDINGS[:2]:
        monkeypatch.setenv(name, "fixture")
    return DividendProbe()


def test_published_payment_after_cutoff_and_separate_same_day_event(probe, monkeypatch, capsys):
    special = dict(CLAIM, id=str(UUID(int=2)), special=True, process_date="2026-12-10", payable_date="2026-12-10")
    later = dict(CLAIM, id=str(UUID(int=3)), ex_date="2026-12-12")

    def fetch(origin, path, params):
        assert (origin, path) == (DATA_ORIGIN, "/v1/corporate-actions")
        assert params["types"] == "cash_dividend" and params["data_quality"] == "all"
        assert params["symbols"] == "AAA"
        if "page_token" not in params:
            return page(special, token="more")
        assert params["page_token"] == "more"
        return page(CLAIM, later) if params["end"] >= CLAIM["process_date"] else page()

    requests = Mock(side_effect=fetch)
    monkeypatch.setattr(DividendProbe, "_get_json", staticmethod(requests))
    monkeypatch.setattr(sys, "argv", ["probe", str(FIRST), str(LAST), "AAA", "AAA"])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["outside_original_window"] == [CLAIM["id"]]
    assert result["candidates"] == [dict(special, rate="0.57"), dict(CLAIM, rate="0.57")]
    assert result["process_dates"] == ["2026-11-17", "2027-03-11"]
    assert requests.call_count == 2


def test_early_processing_and_empty_second_batch(probe):
    earlier = dict(CLAIM, process_date="2026-11-17")
    probe._get_json = Mock(side_effect=[page(earlier), {"corporate_actions": {}, "next_page_token": None}])
    result = probe.observe(FIRST, LAST, {"AAA"} | {f"B{i}" for i in range(200)})
    assert result["candidates"] == [earlier]
    assert result["outside_original_window"] == [CLAIM["id"]]
    assert probe._get_json.call_count == 2


@pytest.mark.parametrize("invalid", [
    page(CLAIM), page(dict(CLAIM, id=str(UUID(int=2))), token="more"),
    page(token="next"), page(token=1), {}, {"corporate_actions": {}},
    {"corporate_actions": {"stock_dividends": []}, "next_page_token": None},
    page(dict(CLAIM, id=None)), page(dict(CLAIM, id=str(UUID(int=2)), symbol="BBB")),
    page(dict(CLAIM, id=str(UUID(int=2)), process_date="2027-03-12")),
    page(dict(CLAIM, id=str(UUID(int=2)), ex_date=None)),
])
def test_invalid_later_page_never_returns_partial_evidence(probe, invalid):
    probe._get_json = Mock(side_effect=[page(CLAIM, token="more"), invalid])
    with pytest.raises(ValueError):
        probe.observe(FIRST, LAST, {"AAA"})


def test_invalid_window_or_symbol_does_not_fetch(probe):
    probe._get_json = Mock()
    with pytest.raises(ValueError):
        probe.observe(LAST, FIRST, {"AAA"})
    with pytest.raises(ValueError):
        probe.observe(FIRST, LAST, {"AAA,BBB"})
    probe._get_json.assert_not_called()


def test_unbounded_continuation_stops_without_partial_data(probe, monkeypatch):
    monkeypatch.setattr("tools.qualify_dividends.MAX_PAGES", 1)
    probe._get_json = Mock(return_value=page(CLAIM, token="next"))
    with pytest.raises(ValueError, match="page limit"):
        probe.observe(FIRST, LAST, {"AAA"})
    assert probe._get_json.call_count == 1
