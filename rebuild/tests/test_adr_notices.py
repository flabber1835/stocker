"""Provider-neutral synthetic payments in the supported ADR response format."""

from dataclasses import replace
from datetime import date
from fractions import Fraction
from hashlib import sha256
import json

import pytest

from stocker_batch.planning import PlanningRefused
from tools.adr_notices import History, payments


CODE = "594918104"
RECORD = date(2025, 10, 10)
STAMP = "2026-01-02T12:00:00+00:00"


def notice(work="11", sequence=1, status="Initial", amount=1):
    return dict(workId=work, sequenceNo=sequence, status=status,
                announcementDate="2025-10-02T00:00:00.000Z", recordDate=f"{RECORD}T00:00:00.000Z",
                paymentDate="2025-10-30T00:00:00.000Z", ratio="1:2", ratePerDr=amount,
                withHoldingAmount=0.1, taxReclaimFee=0, dividendFee=0.01,
                finalDivRatePerDr=round(amount - 0.11, 5), notices=dict(pdf=work.zfill(32)),
                underlying=dict(currency="EUR", currencyPerDr=amount, finalExchangeRate=1,
                                exchangeDate="2025-10-01T00:00:00.000Z",
                                recordDate="2025-10-09T00:00:00.000Z", paymentDate="2025-10-29T00:00:00.000Z"))


def archive(*rows, page=None, stamp=STAMP, rewrite=lambda raw: raw):
    items = [dict(row, sortOrder=i) for i, row in enumerate(rows, 1)]
    meta = dict(limit=250, offset=0, currentItemCount=len(rows), totalItems=len(rows), hasMore=False)
    meta.update(page or {})
    raw = rewrite(json.dumps(dict(data=dict(items=items, pagination=meta))).encode())
    scope = dict(policy="depositary-usd-1", received=stamp, sha256=sha256(raw).hexdigest(),
                 url=f"https://adr.api.wsod.com/jpmadr-public/v1/dr/dividends/{CODE}?limit=250&offset=0&announcementFilter=full")
    return History(raw, stamp, sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest())


def test_revisions_replace_estimates_and_preserve_distinct_installments():
    rows = [notice(sequence=7, status="Final", amount=2), notice("12"),
            notice(), notice(sequence=4, status="Amended", amount=1.05)]
    a, b = payments(archive(*rows), CODE, RECORD)
    assert (a.work, a.gross, a.net, a.status, a.sequence) == ("11", 2, Fraction(189, 100), "Final", 7)
    assert b.status == "Initial" and b.work != a.work and a.payable == b.payable
    assert payments(archive(*reversed(rows)), CODE, RECORD) == (a, b)


@pytest.mark.parametrize("change", [
    dict(status="Cancellation"), dict(status="Initial"), dict(status="Amended Final"),
    dict(sequenceNo=1), dict(sequenceNo=True), dict(announcementDate="2025-10-01T00:00:00.000Z"),
    dict(recordDate="2025-10-09T00:00:00.000Z"), dict(paymentDate="2025-10-31T00:00:00.000Z"),
    dict(ratio="1:1"), dict(dividendFee=0), dict(taxReclaimFee=-1), dict(withHoldingAmount=True),
    dict(ratePerDr=0), dict(finalDivRatePerDr=1), dict(currency="EUR"), dict(error=False),
    dict(notices={}), dict(notices={"pdf": "1" * 32}), dict(workId="12"),
    dict(underlying=None), dict(notices=dict(pdf="11".zfill(32), error=True)),
    dict(underlying=dict(notice()["underlying"], errors=[])),
    dict(underlying=dict(notice()["underlying"], exchangeDate="2025-10-03T00:00:00.000Z")),
])
def test_one_uncertain_revision_blocks_the_history(change):
    final = notice(sequence=3, status="Final")
    final.update(change)
    with pytest.raises(PlanningRefused):
        payments(archive(notice(), final), CODE, RECORD)


@pytest.mark.parametrize("page", [{"hasMore": True}, {"totalItems": 2}, {"currentItemCount": True},
                                  {"limit": 1}, {"offset": 1}, {"error": 1}])
def test_require_complete_response(page):
    with pytest.raises(PlanningRefused):
        payments(archive(notice(), page=page), CODE, RECORD)


def test_no_alias_or_reopening_after_final():
    final = notice(sequence=2, status="Final")
    for rows in ([final], [notice(), final, notice(sequence=3, status="Final")],
                 [notice(), dict(notice(), workId="18")],
                 [notice(), dict(notice(), workId="18", recordDate="2025-10-11T00:00:00.000Z")]):
        with pytest.raises(PlanningRefused):
            payments(archive(*rows), CODE, RECORD)


@pytest.mark.parametrize("work,pdf", [(11, "b"*32), ("011", ""), ("12", "A"*32)])
def test_changed_date_cannot_hide_an_alias(work, pdf):
    target = dict(notice(), notices=dict(pdf="a"*32))
    other = dict(notice(), recordDate="2025-10-09T00:00:00.000Z", workId=work, notices=dict(pdf=pdf))
    with pytest.raises(PlanningRefused):
        payments(archive(target, other), CODE, RECORD)


def test_scope_time_and_body_are_bound_independently():
    history = archive(notice())
    for other in (replace(history, body=history.body + b" "), replace(history, approval="0" * 64),
                  replace(history, received="2026-01-03T12:00:00+00:00"),
                  archive(notice(), stamp="2099-12-15T11:00:00+00:00"),
                  archive(notice(), rewrite=lambda b: b.replace(b'"limit":', b'"limit":250,"limit":'))):
        with pytest.raises(PlanningRefused):
            payments(other, CODE, RECORD)
    with pytest.raises(PlanningRefused):
        payments(history, "037833100", RECORD)
