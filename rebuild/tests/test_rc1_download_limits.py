"""Market collection must prove completeness inside a bounded download."""

from decimal import Decimal
from io import BytesIO
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import alpaca_data, rc1_actions as actions
from stocker_batch.planning import PlanningRefused
from test_rc1_actions import CASH, DAY, response


@pytest.mark.parametrize("extra,remaining,reason", [
    (b"", 0, None), (b" ", 0, "ALPACA_DATA_INVALID_RESPONSE"), (b"", 2, "ALPACA_DATA_UNAVAILABLE"),
])
def test_response_is_bounded_before_decimal_decode(monkeypatch, extra, remaining, reason):
    raw = b'{"amount":0.4500}'
    monkeypatch.setattr(alpaca_data, "MAX_RESPONSE_BYTES", len(raw), raising=False)
    stream = BytesIO(raw + extra)
    stream.length = remaining
    stream.read = Mock(wraps=stream.read)
    reader = alpaca_data.MarketData.__new__(alpaca_data.MarketData)
    reader._key_id = reader._secret = "unused"
    reader._opener = Mock()
    reader._opener.open.return_value = stream
    if reason:
        with pytest.raises(PlanningRefused) as refused:
            reader._get_json(alpaca_data.DATA_ORIGIN, actions.PATH, {})
        assert refused.value.reason == reason
    else:
        result = reader._get_json(alpaca_data.DATA_ORIGIN, actions.PATH, {})
        assert result["amount"].as_tuple() == Decimal("0.4500").as_tuple()
    stream.read.assert_called_once_with(len(raw) + 1)
    assert stream.closed


@pytest.mark.parametrize("limit,value,reads", [
    ("MAX_PAGES", 1, 1), ("MAX_ROWS", 1, 2), ("MAX_BYTES", 350, 2),
])
def test_later_page_exhausts_budget_without_publishing(tmp_path, monkeypatch, limit, value, reads):
    monkeypatch.setattr(actions, limit, value, raising=False)
    source = Mock()
    other = dict(CASH, id=str(UUID(int=81)))
    source._get_json.side_effect = [response(CASH, token="more"), response(other), response()]
    with pytest.raises(PlanningRefused):
        actions.capture(tmp_path, source, DAY, DAY)
    assert source._get_json.call_count == reads
    assert not list(tmp_path.glob("*.gz"))


def test_duplicate_event_stops_before_any_more_requests(tmp_path):
    source = Mock()
    source._get_json.side_effect = [response(CASH, token="a"), response(CASH, token="b"), response()]
    with pytest.raises(PlanningRefused):
        actions.capture(tmp_path, source, DAY, DAY)
    assert source._get_json.call_count == 2
    assert not list(tmp_path.glob("*.gz"))


@pytest.mark.parametrize("ticks", [[0, 0, 900], [0, 0, 1, 900]])
def test_expired_budget_stops_between_pages_or_after_a_slow_read(tmp_path, monkeypatch, ticks):
    monkeypatch.setattr(actions, "monotonic", Mock(side_effect=ticks), raising=False)
    source = Mock()
    source._get_json.side_effect = [response(CASH, token="a"), response(), response()]
    with pytest.raises(PlanningRefused):
        actions.capture(tmp_path, source, DAY, DAY)
    assert source._get_json.call_count == 1
    assert not list(tmp_path.glob("*.gz"))
