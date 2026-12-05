"""Finite pending evidence cannot become cash, cursor progress or a new window."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from decimal import Decimal

import pytest

from sentinel.execution import alpaca, broker_cash
from sentinel.execution.evidence import BrokerEvidencePending, REASONS
from sentinel.paper import cash
from sentinel.paper.model import NativeActivityPending, PaperRetryableRefused
from sentinel import paper_fee_wait_protocol as protocol
from tests.sentinel.test_paper_current_cash_acceptance import conn, pg  # noqa: F401
from tests.sentinel.test_alpaca_boundary_overlay import (
    Response, account_payload, activity_event, adapter, sse)

AFTER = datetime(2026, 8, 19, tzinfo=timezone.utc)
THROUGH = datetime(2026, 8, 20, tzinfo=timezone.utc)
PATH = "/v2beta1/events/activities"


def qualified(events):
    broker, http = adapter(routes={
        PATH: Response(text=events),
        "/v2/account": dict(account_payload(), created_at="2026-06-01T00:00:00Z"),
    })
    broker.financial_activity_sse = True
    return broker, http


@pytest.mark.parametrize("notice", [": internal server error", ": you are reading too slowly, dropped 12 messages"])
def test_interrupted_stream_discards_positive_prefix_and_replays_original_boundary(notice):
    event = activity_event(activity_type="FEE", net_amount="-0.01")
    broker, http = qualified(sse(event) + notice + "\n\n")
    with pytest.raises(BrokerEvidencePending) as pending:
        asyncio.run(broker.account_cash_activities(after=AFTER, through=THROUGH))
    assert pending.value.reason == "ACTIVITY_STREAM_INTERRUPTED"
    first = next(params for _, path, params in http.calls if path == PATH)
    http.routes[PATH] = Response(text=sse(event))
    complete = asyncio.run(broker.account_cash_activities(after=AFTER, through=THROUGH))
    assert len(complete.activities) == 1
    assert complete.last_event_id == event["event_id"]
    assert all(params == first for _, path, params in http.calls if path == PATH)


@pytest.mark.parametrize("kind", ["FEE", "WH", "CGD", "CSD"])
def test_absent_qualified_cash_amount_waits_without_assuming_zero(kind):
    event = activity_event(activity_type=kind, net_amount=None)
    broker, http = qualified(sse(event))
    with pytest.raises(BrokerEvidencePending) as pending:
        asyncio.run(broker.account_cash_activities(after=AFTER, through=THROUGH))
    assert pending.value.reason == "CASH_AMOUNT_PENDING"
    assert pending.value.reference == event["ref_id"]
    http.routes[PATH] = Response(text=sse(dict(event, net_amount="0")))
    complete = asyncio.run(broker.account_cash_activities(after=AFTER, through=THROUGH))
    assert len(complete.activities) == 1 and complete.activities[0].net_amount == 0


@pytest.mark.parametrize("amount", ["invalid", "NaN", "Infinity", {}, []])
def test_present_corrupt_amount_is_structural_not_pending(amount):
    broker, _ = qualified(sse(activity_event(activity_type="FEE", net_amount=amount)))
    with pytest.raises(alpaca.MalformedBrokerPayload):
        asyncio.run(broker.account_cash_activities(after=AFTER, through=THROUGH))


@pytest.mark.parametrize("reason", sorted(protocol.EVIDENCE_REASONS))
def test_cash_owner_preserves_typed_pending_without_reading_or_writing_state(monkeypatch, reason):
    async def unavailable(*args, **kwargs):
        raise BrokerEvidencePending(reason)
    monkeypatch.setattr(broker_cash, "ingest_account_cash", unavailable)
    with pytest.raises(NativeActivityPending) as pending:
        asyncio.run(cash._broker_cash_state_or_refuse(object(),
            broker=SimpleNamespace(supports_account_cash_activities=True),
            binding=SimpleNamespace(broker="alpaca", broker_account_id="fixture"), through=THROUGH))
    assert isinstance(pending.value, PaperRetryableRefused) and pending.value.reason == reason


@pytest.mark.parametrize("reason", sorted(protocol.EVIDENCE_REASONS))
def test_host_and_runtime_use_one_exact_wait_record(reason):
    record = protocol.preparation_wait_record("2026-08-19", reason)
    assert protocol.parse_wait_record(record + "\n", "", decision_session="2026-08-19") == reason
    for stdout, stderr, session in [(record + "\nextra", "", "2026-08-19"),
            (record, "REFUSED: corrupt evidence", "2026-08-19"), (record, "", "2026-08-20")]:
        with pytest.raises(ValueError):
            protocol.parse_wait_record(stdout, stderr, decision_session=session)
    assert protocol.parse_wait_record(protocol.native_fee_wait_record("2026-08-19"), "",
        decision_session="2026-08-19") == protocol.FEE_POSTING_REASON


def test_unknown_wait_cannot_grant_a_recovery_loop():
    assert REASONS == protocol.EVIDENCE_REASONS
    with pytest.raises(ValueError):
        protocol.preparation_wait_record("2026-08-19", "UNKNOWN")
    with pytest.raises(ValueError):
        NativeActivityPending("UNKNOWN")


def test_shared_sse_frame_bound_resets_per_event_and_omission_falsifier(monkeypatch):
    from sentinel.execution import activity_stream
    async def lines(text):
        for line in text.splitlines(): yield line
    async def consume(text):
        return [event async for event in activity_stream.events(lines(text), malformed=alpaca.MalformedBrokerPayload)]
    monkeypatch.setattr(activity_stream, "MAX_FRAME_CHARS", 64)
    two = sse({"small":"a" * 35}, {"small":"b" * 35})
    assert len(asyncio.run(consume(two))) == 2
    large = sse({"large":"x" * 100})
    def refused():
        try: asyncio.run(consume(large))
        except alpaca.MalformedBrokerPayload: return True
        return False
    assert refused()
    monkeypatch.setattr(activity_stream, "MAX_FRAME_CHARS", 1000)
    assert not refused()  # Removing the bound makes the actual overflow assertion fail.


@pytest.mark.parametrize("pending", ["missing_amount", "dropped_messages"])
def test_pending_native_batch_leaves_committed_cash_and_cursor_unchanged(conn, pending):
    from datetime import timedelta
    from sentinel import binding
    from tests.sentinel.test_native_fee_plan_continuation import event, ingest
    from tests.sentinel.test_paper_current_cash_acceptance import NOW, PATH, selected, ACCOUNT_NUMBER

    old, later = event(1, "DIV", "10"), event(2, "FEE", "-0.04")
    initial = ingest(conn, [old])
    conn.commit()
    retained = conn.execute("SELECT flow_id,session,amount,detail FROM sentinel_cash_flows ORDER BY flow_id").fetchall()
    incomplete = (sse(old, dict(later, net_amount=None)) if pending == "missing_amount"
                  else sse(old, later) + ": dropped messages\n\n")
    broker, http = selected(routes={PATH: Response(text=incomplete)})
    with pytest.raises(NativeActivityPending):
        asyncio.run(cash._broker_cash_state_or_refuse(conn, broker=broker,
            binding=binding.require(conn), through=NOW + timedelta(hours=1)))
    conn.rollback()
    assert broker_cash.load_activity_state(conn, broker="alpaca", account_id=ACCOUNT_NUMBER) == initial
    assert conn.execute("SELECT flow_id,session,amount,detail FROM sentinel_cash_flows ORDER BY flow_id").fetchall() == retained
    http.routes[PATH] = Response(text=sse(old, later))
    complete = asyncio.run(broker_cash.ingest_account_cash(conn, broker="alpaca", account_id=ACCOUNT_NUMBER,
        broker_adapter=broker, through=NOW + timedelta(hours=1)))
    conn.commit()
    assert complete.last_event_id == later["event_id"] and complete.balance_total == initial.balance_total - Decimal("0.04")
    assert conn.execute("SELECT count(*) FROM sentinel_cash_flows").fetchone() == (2,)

