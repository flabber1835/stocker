from datetime import date
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, v3_feed
from stocker_batch.planning import PlanningRefused
from test_v3_feed import CASH, DAY, listing


def response(*rows, token=None):
    return dict(corporate_actions=dict(cash_dividends=list(rows)), next_page_token=token)


def test_full_market_pages_supply_held_actions_and_persist_exact_rates(tmp_path):
    other = dict(CASH, symbol="YY", cusip="999999999", id=str(UUID(int=9)))
    source = Mock()
    source._get_json.side_effect = [response(other, token="two"), response(CASH), response()]
    captured = rc1_actions.capture(tmp_path, source, DAY, DAY)
    assert source._get_json.call_count == 3
    requests = [call.args[2] for call in source._get_json.call_args_list]
    assert requests[1]["page_token"] == "two"
    assert requests[0]["end"] == "2026-12-31"
    assert requests[2]["start"] == "2027-01-01" and "page_token" not in requests[2]
    saved = rc1_actions.capture(tmp_path, source, DAY, DAY)
    assert captured == saved
    observed, = v3_feed.observe(saved, DAY, {"held": listing()})
    assert observed.event.per_share == CASH["rate"]
    earlier = date(2026, 11, 23)
    with pytest.raises(PlanningRefused):
        v3_feed.observe(saved, earlier, {"held": listing(earlier)})
    assert source._get_json.call_count == 3


@pytest.mark.parametrize("pages", [
    [response(CASH, token="a"), response(CASH, token="a")],
    [response(CASH, token="a"), response(CASH)],
    [response(dict(CASH, process_date="2026-11-01"))],
    [response(dict(CASH, symbol=None))],
    [dict(corporate_actions={})],
    [dict(corporate_actions={}, next_page_token=None, error="service busy")],
    [dict(response(), errors=["partial"])],
    [response(CASH, token="a"), dict(response(), errors=["failed"])],
    [response(token="a")],
])
def test_partial_or_unidentified_events_never_publish(tmp_path, pages):
    source = Mock()
    source._get_json.side_effect = [*pages, response()]
    with pytest.raises(PlanningRefused):
        rc1_actions.capture(tmp_path, source, DAY, DAY)
    assert not list(tmp_path.glob("*.gz"))
