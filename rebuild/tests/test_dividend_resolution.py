from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_dividend_resolution as resolution, v3_pending
from stocker_batch.planning import PlanningRefused
from test_adr_notices import CODE, RECORD, archive, notice


def right(*rates, priced=True):
    sources = [v3_pending.Source(provider_id=UUID(int=i), fingerprint=f"{i:064x}",
                                 rate=rate, payable="2025-10-30") for i, rate in enumerate(rates, 1)]
    event = v3_pending.Notice(security_id="holding", asset_id=UUID(int=2), ex=RECORD,
                              cusip=CODE, sources=sources, prices="a"*64, confirmed_price=priced)
    return v3_pending.Right(notice=event, shares="4")


def complete(*rates, announced="2025-10-14"):
    rows = []
    for i, rate in enumerate(rates, 1):
        rows.append(notice(work=str(i)))
        final = notice(work=str(i), status="Final", sequence=2, amount=rate)
        final["announcementDate"] = announced + "T00:00:00.000Z"
        rows.append(final)
    return archive(*rows, stamp=STAMP)


LATER = RECORD + timedelta(days=5)
STAMP = "2025-10-15T22:00:00+00:00"
SECONDS = int(datetime.fromisoformat(STAMP).timestamp())


def witness(history):
    return resolution.Witness(received=history.received, approval=history.approval, body=history.body.decode())


def test_all_components_and_both_dates_must_be_known():
    event = right("1.00", "2.00").notice
    data = complete(2, 1)
    for when in [RECORD, LATER - timedelta(days=1)]:
        assert resolution.resolve(event, data, when) is None
    assert resolution.resolve(event, complete(2, 1, announced="2025-10-09"), RECORD) is None
    release = resolution.resolve(event, data, LATER)
    assert release.origin == event.digest() and release.proof == data.approval
    assert release.per_share == Decimal("3.00") and release.known == LATER - timedelta(days=1)


@pytest.mark.parametrize("claim,history", [
    (right("1.00"), archive(notice())), (right("1.00"), complete(2)),
    (right("1.00"), complete(1, 1)), (right("1.00"), complete(1, 2)),
    (right("1.00", "2.00"), complete(1)), (right("1.00", priced=False), complete(1)),
    (right("0.89", "1.00"), complete(1, 0.89)), (right("0.89"), complete(1))
])
def test_refuse_partial_duplicate_net_or_unconfirmed_prices(claim, history):
    assert resolution.resolve(claim.notice, history, LATER) is None


def test_daily_review_needs_independent_approval_at_review_time():
    data = complete(1)
    claims, docs = [right("1.00")], {CODE: witness(data)}
    assert resolution.confirmed(claims, {}, LATER, SECONDS) == ((), {})
    assert resolution.confirmed([right("2.00")], docs, LATER, SECONDS) == ((), {})
    events, used = resolution.confirmed(claims, docs, LATER, SECONDS)
    assert events == (resolution.resolve(claims[0].notice, data, LATER),) and used == docs
    for inputs, seconds in [(docs, SECONDS-1), (docs, SECONDS+86400), ({"other": docs[CODE]}, SECONDS),
                            ({CODE: docs[CODE].model_copy(update={"body": docs[CODE].body+" "})}, SECONDS),
                            ({CODE: docs[CODE].model_copy(update={"approval": "b"*64})}, SECONDS)]:
        with pytest.raises(PlanningRefused):
            resolution.confirmed(claims, inputs, LATER, seconds)
