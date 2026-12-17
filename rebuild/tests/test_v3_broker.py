from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import v3_broker as broker
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from test_v3_feed import listing

ACCOUNT = UUID(int=44)
NOW = datetime(2026, 12, 14, 16, 30, tzinfo=timezone.utc)
DAY = NOW.astimezone(broker.MARKET_ZONE).date()
POSITION = dict(asset_id=str(UUID(int=1)), symbol="XY", qty="2.75", side="long")
DIVIDEND = dict(id="receipt", activity_type="DIV", date=str(DAY), net_amount="1.25")


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(broker, "datetime", Clock)


def client(rows=(), positions=(POSITION,), **changes):
    paper = PaperClient("test", "test", ACCOUNT)
    responses = {
        "/v2/account": dict(id=str(ACCOUNT), cash="50", currency="USD", status="ACTIVE", trading_blocked=False),
        "/v2/clock": dict(timestamp=NOW.isoformat()),
        "/v2/orders?status=open&limit=500": [],
        "/v2/positions": list(positions),
        f"/v2/account/activities?date={DAY}&page_size=100": list(rows),
    }
    responses.update(changes)
    paper.request = Mock(side_effect=responses.__getitem__)
    return paper


def check(paper, reviewed=(), cash="50"):
    activity = {a.identifier: a.fingerprint for a in broker.capture(DAY, reviewed)}
    snap = broker.observe(paper, ACCOUNT, DAY)
    broker.compare(snap, ACCOUNT, DAY, D(cash), {"stable": D("2.75")}, {"stable": listing(DAY)}, activity)


def test_direct_statement_comparison_requires_long_shares():
    position = broker.Position.model_validate(dict(POSITION, side="short"))
    snapshot = broker.Snapshot(ACCOUNT, DAY, D("50"), (position,), ())
    with pytest.raises(PaperReadBlocked):
        broker.compare(snapshot, ACCOUNT, DAY, D("50"), {"stable": D("2.75")}, {"stable": listing(DAY)}, {})


def test_quiet_feed_cannot_explain_missing_shares_credit_or_changed_activity():
    paper = client()
    check(paper)
    assert paper.request.call_count == 5
    assert all(not call.kwargs for call in paper.request.call_args_list)
    for rows in ([], [dict(POSITION, qty="5.50")], [dict(POSITION, asset_id=str(UUID(int=5)))],
                 [dict(POSITION, symbol="REUSED")]):
        with pytest.raises(PaperReadBlocked, match="POSITION_DISCREPANCY"):
            check(client(positions=rows))
    with pytest.raises(PaperReadBlocked, match="CASH_DISCREPANCY"):
        check(client(), cash="48.75")
    check(client([DIVIDEND]), [DIVIDEND])
    for rows, expected in (([DIVIDEND], []), ([], [DIVIDEND]), ([DIVIDEND], [dict(DIVIDEND, net_amount="1")])):
        with pytest.raises(PaperReadBlocked, match="ACTIVITY_DISCREPANCY"):
            check(client(rows), expected)


def test_refuse_wrong_binding_stale_clock_duplicate_or_incomplete_activity():
    paper = client()
    with pytest.raises(PaperReadBlocked):
        broker.observe(paper, UUID(int=22), DAY)
    paper.request.assert_not_called()
    for paper in (client([DIVIDEND] * 2), client([dict(DIVIDEND, id=str(n)) for n in range(100)]),
                  client([dict(DIVIDEND, date=str(DAY - timedelta(days=1)))]), client(positions=[POSITION]*2),
                  client(**{"/v2/clock": {"timestamp": (NOW - timedelta(hours=1)).isoformat()}})):
        with pytest.raises(PaperReadBlocked):
            check(paper)
