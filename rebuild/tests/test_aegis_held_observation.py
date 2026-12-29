"""An interrupted Max order may be observed under HOLD without settling it."""

from decimal import Decimal

import pytest

from deploy import aegis_paper_host
from stocker_batch import aegis_paper, execution, rc1_approval
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _args, _following, _start
from test_aegis_paper import case
from test_rc1_approval import journal


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("fault", [None, "wrong_day", "exhausted"])
def test_held_partial_uses_max_evidence_and_preserves_unknown(journal, monkeypatch, side, fault):
    if side == "buy":
        broker, mandate, close = case(monkeypatch)
    else:
        broker, mandate, close = _start(journal, monkeypatch)
        close = _following(broker, close, 0.)
        _advance(broker, monkeypatch)
    args = _args(journal, broker, mandate, close)
    broker.interrupt = len(broker.accepted) + 1
    with pytest.raises(SystemExit):
        aegis_paper.opening(*args)
    oid = next(reversed(broker.accepted))
    raw = broker.accepted[oid]
    assert raw["side"] == side and raw["filled_at"]
    raw.update(status="partially_filled", filled_qty=str(Decimal(raw["filled_qty"]) / 2))
    if fault == "wrong_day":
        raw["filled_at"] = "2000-01-03T14:31:00+00:00"
    if fault == "exhausted":
        if side == "buy":
            raw.update(filled_qty="1", filled_avg_price=raw["notional"])
        else:
            raw.update(filled_qty=raw["qty"])

    query = f"SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s"
    before, = journal.execute(query, (oid,)).fetchone()
    assert before["status"] == "unknown"
    if fault:
        with pytest.raises(PaperReadBlocked, match="AEGIS_PAPER_HELD"):
            aegis_paper.recover(*args, held=True)
    else:
        report = aegis_paper_host._report("recover", aegis_paper.recover(*args, held=True), broker.session)
        assert report["status"] == "unknown" and report["unknown_orders"] == 1
        assert report["broker_status"] == "partially_filled" and report["filled"] == 0
    assert journal.execute(query, (oid,)).fetchone() == (before,)
    assert len(broker.accepted) == broker.interrupt and broker.lookups == [oid]
    assert rc1_approval.pending(journal) == [broker.session]
