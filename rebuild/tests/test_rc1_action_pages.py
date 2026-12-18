"""An external receipt digest and complete pagination are both required."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from unittest.mock import Mock, call
from uuid import UUID

import pytest

from stocker_batch import alpaca_data, postgres, rc1_actions, rc1_action_pages as pages
from stocker_batch.planning import PlanningRefused


FIRST, LAST = date(2025, 2, 3), date(2025, 2, 5)
NOW = datetime(2025, 2, 6, tzinfo=timezone.utc)
ROW = dict(id=str(UUID(int=1)), process_date=str(FIRST), ex_date="2025-01-23",
           symbol="BUY", cusip="594918104", rate=Decimal("0.4500"))
OTHER = dict(ROW, id=str(UUID(int=2)), process_date=str(LAST))


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "pages"
    folder.mkdir(mode=0o700)
    return folder


def response(*rows, token=None):
    return dict(corporate_actions=dict(cash_dividends=list(rows)), next_page_token=token)


def source():
    market = Mock()
    market._get_json.side_effect = [response(ROW, token="next"), response(OTHER)]
    return market


def test_exact_scope_timing_and_offline_replay(root, monkeypatch):
    market = source()
    ticks = [NOW + timedelta(seconds=i) for i in range(5)]
    with monkeypatch.context() as patch:
        patch.setattr(pages.inputs, "now", Mock(side_effect=ticks))
        digest = pages.collect(root, market, FIRST, LAST)
    path, = root.iterdir()
    raw = path.read_bytes()
    assert digest == sha256(raw).hexdigest() and not path.stat().st_mode & 0o077
    record = json.loads(raw)
    query = dict(start=str(FIRST), end=str(LAST), data_quality="all", limit=1000)
    requests = [query, dict(query, page_token="next")]
    for pos, item in enumerate(record["pages"]):
        assert item["query"] == requests[pos]
        assert item["started"] == ticks[2 * pos].isoformat()
        assert item["received"] == ticks[2 * pos + 1].isoformat()
        assert item["sha256"] == sha256(postgres.canonical_json(item["payload"])).hexdigest()
    assert record["pages"][-1]["payload"]["next_page_token"] is None
    expected = dict(cash_dividends=[ROW, OTHER])
    assert record["coverage"] == dict(complete=True, pages=2, rows=dict(cash_dividends=2),
                                      groups_sha256=rc1_actions.fingerprint("groups", expected))
    recovered = pages.replay(root, FIRST, LAST, digest)
    assert recovered == rc1_actions.Capture(FIRST, LAST, expected)
    assert str(recovered.groups["cash_dividends"][0]["rate"]) == "0.4500"
    with pytest.raises(PlanningRefused):
        pages.collect(root, market, FIRST, LAST)
    with pytest.raises(PlanningRefused):
        pages.replay(root, FIRST, LAST, "0" * 64)
    assert market._get_json.call_args_list == [
        call(alpaca_data.DATA_ORIGIN, rc1_actions.PATH, params) for params in requests]


@pytest.mark.parametrize("change", [
    lambda doc: doc.update(version="future"),
    lambda doc: doc.update(origin="other"),
    lambda doc: doc["coverage"].update(complete=False),
    lambda doc: doc["coverage"].update(groups_sha256="0" * 64),
    lambda doc: doc["pages"].pop(),
    lambda doc: doc["pages"].append(doc["pages"][-1]),
    lambda doc: doc["pages"][0].update(sha256="0" * 64),
    lambda doc: doc["pages"][0]["query"].update(start=str(LAST)),
    lambda doc: doc["pages"][1]["query"].update(page_token="wrong"),
    lambda doc: doc["pages"][1].update(started="2025-02-01T12:00:00+00:00"),
    lambda doc: doc["pages"][1].update(received="2099-02-01T12:00:00+00:00"),
    lambda doc: doc["pages"][0].update(started="2025-02-01T12:00:00"),
    lambda doc: doc["pages"][0].update(started="2025-02-01T12:00:00-05:00"),
    lambda doc: doc["pages"][0]["payload"].update(errors=[]),
])
def test_even_a_rehashed_record_must_reproduce_the_chain(root, change):
    digest = pages.collect(root, source(), FIRST, LAST)
    path, = root.iterdir()
    doc = json.loads(path.read_bytes())
    change(doc)
    raw = postgres.canonical_json(doc)
    path.write_bytes(raw)
    for supplied in (digest, sha256(raw).hexdigest()):
        with pytest.raises(PlanningRefused):
            pages.replay(root, FIRST, LAST, supplied)


@pytest.mark.parametrize("final", [
    dict(response(), errors=["incomplete"]), dict(response(), error="unavailable"), response(ROW),
    response(dict(OTHER, process_date="2025-02-06")), response(OTHER, token="next"),
    dict(corporate_actions={"unknown": [OTHER]}, next_page_token=None),
    dict(corporate_actions={}, next_page_token=None, code=500, message="partial"),
    dict(corporate_actions={}), response(dict(OTHER, rate={"$amount": "1.00"})),
])
def test_bad_terminal_page_cannot_publish_a_partial_window(root, final):
    market = source()
    market._get_json.side_effect = [response(ROW, token="next"), final]
    with pytest.raises(PlanningRefused):
        pages.collect(root, market, FIRST, LAST)
    assert not list(root.iterdir())


def test_interruption_then_quiet_window_requires_fresh_complete_evidence(root):
    market = source()
    market._get_json.side_effect = [response(ROW, token="next"), TimeoutError, response()]
    with pytest.raises(TimeoutError):
        pages.collect(root, market, FIRST, LAST)
    with pytest.raises(PlanningRefused):
        pages.replay(root, FIRST, LAST, "a" * 64)
    assert not list(root.iterdir())
    digest = pages.collect(root, market, FIRST, LAST)
    assert pages.replay(root, FIRST, LAST, digest).groups == dict(cash_dividends=[])
    assert market._get_json.call_count == 3


def test_invalid_clock_and_caps_never_publish(root, monkeypatch):
    clock = Mock(side_effect=[NOW, NOW - timedelta(seconds=1)])
    with monkeypatch.context() as patch:
        patch.setattr(pages.inputs, "now", clock)
        with pytest.raises(PlanningRefused):
            pages.collect(root, source(), FIRST, LAST)
    with pytest.raises(TypeError):
        pages.collect(root, source(), FIRST, LAST, clock=lambda: NOW)
    for name in ("MAX_BYTES", "MAX_PAGES"):
        with monkeypatch.context() as patch:
            patch.setattr(pages, name, 1)
            with pytest.raises(PlanningRefused):
                pages.collect(root, source(), FIRST, LAST)
    assert not list(root.iterdir())


@pytest.mark.parametrize("marker", ["start.gz", "paired.json", "request.json", "inputs.sha256"])
def test_private_root_outside_any_sealed_study(root, marker):
    market = source()
    root.chmod(0o755)
    with pytest.raises(PlanningRefused):
        pages.collect(root, market, FIRST, LAST)
    root.chmod(0o700)
    (root.parent / marker).touch()
    with pytest.raises(PlanningRefused):
        pages.collect(root, market, FIRST, LAST)
    market._get_json.assert_not_called()
