"""Issuer confirmation, vendor lookup and formation evidence have distinct owners."""

from hashlib import sha256
from types import SimpleNamespace

import pytest

from stocker_batch import figi, postgres, rc1_late_distribution as late
from stocker_batch.planning import PlanningRefused
from test_rc1_late_distribution import DELIVERED, ROW, SOURCE, reviewed


@pytest.mark.parametrize("fault", ["", "different_record", "digest", "lookup_error", "wrong_class", "unbound",
                                   "directory_only", "unknown"])
def test_issuer_and_directory_binding(fault):
    def record(party):
        return {"cusip": party.cusip, "symbol": party.ticker, "exchange": "NYSE", "status": "active",
                "id": str(party.asset), "class": "us_equity"}

    entries = {p.asset: SimpleNamespace(asset=figi.Identity(asset_id=p.asset, ticker=p.ticker, exchange="NYSE"))
               for p in (SOURCE, DELIVERED)}
    data = dict(parent=record(SOURCE), distributed=record(DELIVERED),
                issuer_filing="https://www.sec.gov/Archives/edgar/data/123/report.htm",
                terms=reviewed().model_dump(mode="json", exclude={"evidence"}))
    if fault == "different_record":
        data["distributed"]["cusip"] = SOURCE.cusip
    if fault == "lookup_error":
        data["parent"]["errors"] = []
    if fault == "wrong_class":
        data["distributed"]["class"] = "crypto"
    if fault == "unbound":
        data["terms"]["ratio"] = "0.1"
    if fault == "directory_only":
        data["issuer_filing"] = "https://www.sec.gov/Archives/edgar/data/"
    if fault == "unknown":
        data["notes"] = "unreviewed"
    raw = postgres.canonical_json(data)
    digest = sha256(raw).hexdigest()
    approval = reviewed().model_copy(update={"evidence": digest})
    if not fault:
        late._attest(approval, raw, SimpleNamespace(entries=entries))
    else:
        with pytest.raises(PlanningRefused):
            late._attest(approval, raw + (b" " if fault == "digest" else b""), SimpleNamespace(entries=entries))


def test_earlier_id_or_corporate_event_on_either_party_blocks():
    candidate = reviewed()
    for record in [dict(id=ROW["id"]), dict(symbol=DELIVERED.ticker, ex_date=ROW["ex_date"]),
                   dict(symbol="X", cusip=SOURCE.cusip, ex_date=ROW["ex_date"])]:
        with pytest.raises(PlanningRefused):
            late._absent(candidate, late.parse_nonzero_uuid(ROW["id"]), {"cash_dividends": [record]})
    late._absent(candidate, late.parse_nonzero_uuid(ROW["id"]), {"cash_dividends": []})
