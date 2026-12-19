from io import BytesIO
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import figi
from stocker_batch.planning import PlanningRefused


def asset(symbol="BRK.B", key=1, **kwargs):
    return {"id": str(UUID(int=key)), "symbol": symbol, "class": "us_equity", "exchange": "NYSE",
            "status": "active", "tradable": False, "fractionable": False} | kwargs


BRK, = figi.inventory([asset()])
ROW = dict(ticker="BRK/B", marketSector="Equity", exchCode="US", compositeFIGI="BBG000000001",
           shareClassFIGI="BBG000000002", securityType="Common Stock", securityType2="Common Stock")


def test_inventory_rejects_collisions_without_filtering_by_broker_permission():
    assert figi.inventory([asset(), asset("OT", 2, exchange="OTC"), asset("OLD", 3, status="inactive"),
                           asset("OTHER", 4, **{"class": "crypto"})]) == (BRK,)
    for bad in [asset("NEW"), asset(key=2), asset("AA", 0), asset("BB", 2, exchange="")]:
        with pytest.raises(PlanningRefused):
            figi.inventory([asset(), bad])


@pytest.mark.parametrize(("kind", "broad"), [
    ("Common Stock", "Common Stock"), ("ADR", "Depositary Receipt"), ("GDR", "Depositary Receipt"),
    ("MLP", "Partnership Shares"), ("Ltd Part", "Partnership Shares"), ("REIT", "REIT"),
    ("Royalty Trst", "Common Stock"), ("NY Reg Shrs", "Depositary Receipt"), ("Closed-End Fund", "Mutual Fund"),
])
def test_keep_typed_eligibility_pairs(kind, broad):
    row = dict(ROW, securityType=kind, securityType2=broad)
    assert figi.decide(BRK, {"data": [row, row]}).status == "eligible"


def test_distinguish_excluded_unresolved_and_failed():
    for kind in ("ETP", "Preferred", "Warrant", "ADR"):
        assert figi.decide(BRK, {"data": [dict(ROW, securityType=kind)]}).status == "excluded"
    for wrong in [dict(ticker="OTHER"), dict(exchCode="LN"), dict(shareClassFIGI=None),
                  dict(marketSector="Index"), dict(compositeFIGI="BBG000000003")]:
        assert figi.decide(BRK, {"data": [ROW, ROW | wrong]}).status == "unresolved"
    assert figi.decide(BRK, {"warning": "No identifier found."}).status == "unresolved"
    for bad in (None, {}, {"error": "failed"}, {"data": []}, {"warning": "what", "data": [ROW]}):
        with pytest.raises(PlanningRefused):
            figi.decide(BRK, bad)


def test_only_public_tickers_sent_and_response_must_be_complete(monkeypatch):
    monkeypatch.delenv("OPENFIGI_API_KEY", raising=False)
    monkeypatch.setattr(figi.time, "monotonic", lambda: 1.)
    pause = Mock()
    monkeypatch.setattr(figi.time, "sleep", pause)
    mapper = figi.Mapper()
    mapper._http.open = Mock(side_effect=[BytesIO(json.dumps([{"data": [ROW]}]).encode()),
                                          BytesIO(b"[]"), BytesIO(b'[{"data":[], "data":[]}]'), TimeoutError()])
    assert mapper.lookup((BRK,))[0].status == "eligible"
    request = mapper._http.open.call_args.args[0]
    assert request.full_url == "https://api.openfigi.com/v3/mapping"
    assert json.loads(request.data) == [dict(idType="TICKER", idValue="BRK/B", exchCode="US", marketSecDes="Equity",
                                             includeUnlistedEquities=False)]
    assert request.header_items() == [("Content-type", "application/json")]
    for _ in range(3):
        with pytest.raises(PlanningRefused, match="batch"):
            mapper.lookup((BRK,))
    assert pause.call_count == 3
    with pytest.raises(ValueError):
        mapper.lookup((BRK,) * 11)


@pytest.mark.parametrize("valid_prefix", [True, False])
def test_declared_short_body_retries_but_complete_bad_json_stops(monkeypatch, valid_prefix):
    from stocker_batch import rc1_formation_inputs

    monkeypatch.delenv("OPENFIGI_API_KEY", raising=False)
    monkeypatch.setattr(figi.time, "sleep", Mock())
    good = json.dumps([{"data": [ROW]}]).encode()
    short = BytesIO(good if valid_prefix else good[:-9])
    short.length = 9
    mapper = figi.Mapper()
    mapper._http.open = Mock(side_effect=[short, BytesIO(good), BytesIO(good[:-9])])
    assert rc1_formation_inputs._lookup(mapper, (BRK,))[0].status == "eligible"
    assert mapper._http.open.call_count == 2
    with pytest.raises(PlanningRefused) as blocked:
        rc1_formation_inputs._lookup(mapper, (BRK,))
    assert blocked.value.reason == "RC1_FIGI_RESPONSE_INVALID" and mapper._http.open.call_count == 3


def test_explicit_warrant_without_a_share_class_is_only_an_exclusion():
    warrant = dict(ROW, securityType="Equity WRT", securityType2="Warrant", shareClassFIGI=None)
    excluded = figi.decide(BRK, {"data": [warrant, warrant]})
    assert excluded == figi.Decision(status="excluded", composite=ROW["compositeFIGI"],
                                      kind="Equity WRT", broad="Warrant")
    for change in (dict(ticker="DIFFERENT"), dict(exchCode="LN"), dict(compositeFIGI="invalid"),
                   dict(shareClassFIGI=""), dict(securityType="Common Stock"),
                   dict(securityType2="Common Stock"), dict(securityType2=["Warrant"])):
        assert figi.decide(BRK, {"data": [warrant | change]}).status == "unresolved"
    for other in (ROW, dict(warrant, compositeFIGI="BBG000000003")):
        assert figi.decide(BRK, {"data": [warrant, other]}).status == "unresolved"
