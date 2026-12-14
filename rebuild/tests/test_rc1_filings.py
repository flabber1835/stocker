from datetime import date
from io import BytesIO
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from stocker_batch import rc1_filings as filings
from stocker_batch.planning import PlanningRefused

DAY = date(2025, 10, 23)
CIK = "0001805526"
ACCESSION = "0001213900-25-101206"


def document(name="notice.htm", **values):
    data = dict(ciks=[CIK], adsh=ACCESSION, file_date="2025-10-22", form="8-K") | values
    return {"_id": data["adsh"] + ":" + name, "_source": data}


def page(url, rows=()):
    params = parse_qs(urlparse(url).query)
    assert params["forms"] == ["8-K,6-K"]
    assert params["startdt"] == ["2025-09-22"] and params["enddt"] == ["2025-10-22"]
    assert "ciks" not in params
    filters = [{"terms": {"root_forms": ["8-K", "6-K"]}},
               {"range": {"file_date": {"gte": "2025-09-22", "lte": "2025-10-22"}}}]
    query = dict(must=[{"match_phrase": {"doc_text": params["q"][0].strip('"')}}],
                 must_not=[], should=[], filter=filters)
    return {"timed_out": False, "_shards": dict(successful=50, total=50, failed=0),
            "query": {"from": 0, "query": {"bool": query}},
            "hits": {"total": {"value": len(rows), "relation": "eq"}, "hits": list(rows)}}


def test_market_scope_filters_locally_and_collapses_exhibits_and_overlapping_searches():
    source = Mock()
    def get(url):
        return page(url, [document(), document("exhibit.htm"),
                          document("unrelated.htm", ciks=["0000320193"])])
    source.read.side_effect = get
    assert filings.scan(source, DAY, {CIK, "0000000001"}) == (
        filings.Notice(CIK, ACCESSION, date(2025, 10, 22), tuple(sorted(filings.PHRASES))),)
    assert len({call.args[0] for call in source.read.call_args_list}) == source.read.call_count == 5
    assert filings.scan(source, DAY, set()) == ()
    with pytest.raises(PlanningRefused):
        filings.scan(source, DAY, {"0000000000"})
    assert source.read.call_count == 5


@pytest.mark.parametrize("fault", ["amendments", "timeout", "shards", "partial", "later", "duplicate", "cik"])
def test_incomplete_or_wrong_search_cannot_clear_an_opening(fault):
    def get(url):
        response = page(url)
        if fault == "amendments":
            response["query"]["query"]["bool"]["filter"].insert(1, {"terms": {"form": ["8-K/A", "6-K/A"]}})
        elif fault == "timeout":
            response["timed_out"] = True
        elif fault == "shards":
            response["_shards"]["successful"] = 49
        elif fault == "partial":
            response["hits"]["total"]["value"] = 1
        elif fault == "later":
            response = page(url, [document(file_date="2025-10-23")])
        elif fault == "duplicate":
            response = page(url, [document(), document()])
        else:
            response = page(url, [document(ciks=[])])
        return response
    with pytest.raises(PlanningRefused):
        filings.scan(Mock(read=get), DAY, {CIK})


def test_public_client_uses_no_broker_headers_and_refuses_damaged_json(monkeypatch):
    client = filings.PublicData()
    monkeypatch.setattr(filings.time, "sleep", Mock())
    client._http.open = Mock(side_effect=[BytesIO(b'{"ok": true}'), BytesIO(b'{"x":1,"x":2}'), TimeoutError()])
    assert client.read(filings.SEARCH) == {"ok": True}
    req = client._http.open.call_args.args[0]
    assert req.get_method() == "GET" and set(dict(req.header_items())) == {"Accept", "User-agent"}
    for _ in range(2):
        with pytest.raises(PlanningRefused):
            client.read(filings.SEARCH)
