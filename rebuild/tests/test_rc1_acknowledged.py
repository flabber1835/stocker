"""Only scripted responses and a virtual wait inside an automatic invocation."""

from decimal import Decimal

import pytest

from stocker_batch import execution, paper_orders, paper_sell
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import journal
from test_rc1_auto_open import continuation, MANDATE


@pytest.mark.parametrize("case", ["confirmed", "working", "timeout", "contradiction", "revoked", "elapsed",
                                  "slow", "duplicate", "short", "decreasing"])
def test_automatic_ack_does_not_repeat_a_post(monkeypatch, journal, case):
    client, run = continuation(journal, monkeypatch)
    request = client.request
    waits, posts, lookups = [], [], []
    original = {}

    def delayed(path, *, order=None, allow_missing=False):
        raw = request(path, order=order, allow_missing=allow_missing)
        if order is not None:
            posts.append(order["client_order_id"])
            if len(posts) == 1:
                original.update(raw)
                if case == "timeout":
                    raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE")
                return dict(raw, status="accepted", filled_qty="0", filled_at=None, filled_avg_price=None)
        elif path.startswith("/v2/orders:by_client_order_id?") and raw:
            assert raw == original
            lookups.append(raw["client_order_id"])
            if case == "contradiction":
                return dict(raw, symbol="X")
            if case in ("duplicate", "short"):
                rows = client.positions()
                if case == "short":
                    rows = [p.model_copy(update=dict(side="short")) if p.symbol == raw["symbol"] else p
                            for p in rows]
                else:
                    rows += rows
                monkeypatch.setattr(client, "positions", lambda: rows)
                return raw
            if case == "decreasing" and len(lookups) == 1:
                return dict(raw, status="partially_filled", filled_qty="0.8", filled_avg_price="150", filled_at=None)
            if len(lookups) == 1 or case == "working":
                return dict(raw, status="partially_filled", filled_qty="0.5", filled_at=None)
        return raw

    monkeypatch.setattr(client, "request", delayed)
    monkeypatch.setattr(paper_orders, "sleep", waits.append)
    if case == "elapsed":
        monkeypatch.setattr(paper_orders, "monotonic", lambda: 99999 if waits else 0)
    if case == "slow":
        original_account = client.account
        def account(*args):
            if waits:
                monkeypatch.setattr(paper_orders, "monotonic", lambda: float("inf"))
            return original_account(*args)
        monkeypatch.setattr(client, "account", account)
    result = run(authorize=lambda _: None if waits and case == "revoked" else MANDATE)
    if case == "confirmed":
        assert result["status"] == "verified" and result["filled"] == 2
        assert len(set(posts)) == len(posts) == 2 and waits == [1, 2]
        assert run() == {"status": "existing"}
    else:
        assert result["status"] == "unknown"
        with pytest.raises(PaperReadBlocked, match="UNRESOLVED_INTENT"):
            run()
        assert len(posts) == 1
        assert waits == {"working": [1, 2, 4, 8], "timeout": [], "decreasing": [1, 2]}.get(case, [1])
    count = {"confirmed": 2, "working": 4, "contradiction": 1, "duplicate": 1, "short": 1, "decreasing": 2}.get(case, 0)
    assert lookups == [posts[0]] * count


@pytest.mark.parametrize("side", ["sell", "buy"])
@pytest.mark.parametrize("case,count", [
    ("confirmed", 2), ("persisting", 4), ("valid_partial", 3), ("regression", 2),
    ("gross", 2), ("price", 2), ("wrong_day", 1), ("other_id", 1), ("terms", 1),
    ("full", 1), ("revoked", 1), ("terminal", 1), ("after_partial", 3),
])
def test_quarantined_interim_timestamp(monkeypatch, journal, side, case, count):
    from test_rc1_order_continuity import saved

    client, run = continuation(journal, monkeypatch)
    request, waits, posts, reads = client.request, [], [], []

    def lookup(path, *, order=None, allow_missing=False):
        raw = request(path, order=order, allow_missing=allow_missing)
        if order is not None:
            posts.append(order["client_order_id"])
            if order["side"] == side:
                return dict(raw, status="pending_new", filled_qty="0", filled_at=None, filled_avg_price=None)
        elif path.startswith("/v2/orders:by_client_order_id?") and raw and raw["side"] == side:
            assert raw["client_order_id"] == posts[-1]
            reads.append(saved(journal, posts[-1]))
            half = Decimal(raw["filled_qty"]) / 2
            partial = dict(raw, status="partially_filled", filled_qty=str(half))
            if case == "after_partial":
                if len(reads) == 2:
                    return partial
                return dict(partial, filled_qty=str(half / 2), filled_at=None)
            if len(reads) == 1 or case == "persisting":
                return partial | {
                    "wrong_day": dict(filled_at="2001-01-02T15:00:00Z"),
                    "other_id": dict(id=str(MANDATE.shadow)),
                    "terms": {"qty" if side == "sell" else "notional": "222"},
                    "full": dict(filled_qty=raw["filled_qty"]),
                    "terminal": dict(canceled_at=raw["filled_at"]),
                }.get(case, {})
            if len(reads) == 2:
                if case == "valid_partial":
                    return dict(partial, filled_at=None)
                if case == "regression":
                    return dict(partial, filled_qty=str(half / 2))
                if case == "gross":
                    return dict(raw, filled_avg_price="1")
                if case == "price":
                    return dict(partial, filled_at=None, filled_avg_price="1")
        return raw

    monkeypatch.setattr(client, "request", lookup)
    monkeypatch.setattr(paper_orders, "sleep", waits.append)
    result = run(authorize=lambda _: None if case == "revoked" and reads else MANDATE)
    assert len(reads) == count and waits == [4, 3, 4, 4][:count + (case == "revoked")]
    assert reads[0][0]["broker_status"] == "pending_new" and reads[0][1]
    if case == "after_partial":
        assert reads[1][0]["broker_status"] == "partially_filled" and reads[1] == reads[2]
    else:
        assert all(receipt == reads[0] for receipt in reads[:2])
    assert len(set(posts)) == len(posts)
    if case in {"confirmed", "valid_partial"}:
        if case == "valid_partial":
            assert reads[2][0]["broker_status"] == "partially_filled"
        assert result["status"] == "verified" and result["filled"] == len(posts) == 2
        assert run() == {"status": "existing"}
    else:
        assert result["status"] == "unknown" and saved(journal, posts[-1]) == reads[-1]
        assert len(posts) == (1 if side == "sell" else 2)
        with pytest.raises(PaperReadBlocked, match="UNRESOLVED_INTENT"):
            run()


def test_pending_new_does_not_start_a_wait_that_reaches_the_deadline(monkeypatch):
    monkeypatch.setattr(paper_orders, "monotonic", lambda: 10)
    monkeypatch.setattr(paper_orders, "sleep", lambda _: pytest.fail("no time for a lookup"))
    guarded = paper_orders.GuardedClient(None, lambda: pytest.fail("no poll"))
    ack = dict(status="unknown", broker_order_id="one", broker_status="pending_new", reason="RECONCILIATION_REQUIRED")
    assert paper_orders.confirm_acknowledged(guarded, 14, ack, None) is ack


@pytest.mark.parametrize("polled", [False, True])
def test_confirmed_sale_saved_before_failed_position_read(monkeypatch, journal, polled):
    client, run = continuation(journal, monkeypatch)
    request, positions = client.request, client.positions
    waits, posts = [], []

    def receipt():
        return journal.execute(f"SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s",
                               (posts[0]["client_order_id"],)).fetchone()[0]

    def unavailable():
        saved = receipt()
        assert saved["status"] == "unknown" and saved["filled_at"] == posts[0]["filled_at"]
        assert saved["broker_order_id"] == str(posts[0]["id"]) and "remaining_shares" not in saved
        raise PaperReadBlocked("PAPER_POSITION_EVIDENCE_MISMATCH")

    def delay(path, *, order=None, allow_missing=False):
        raw = request(path, order=order, allow_missing=allow_missing)
        if order is not None:
            posts.append(raw)
            monkeypatch.setattr(client, "positions", unavailable)
            if polled:
                return dict(raw, status="accepted", filled_qty="0", filled_at=None, filled_avg_price=None)
        return raw

    monkeypatch.setattr(client, "request", delay)
    monkeypatch.setattr(paper_orders, "sleep", waits.append)
    assert run()["status"] == "unknown" and waits == ([1] if polled else [])
    assert len(posts) == 1
    saved = receipt()
    monkeypatch.setattr(client, "positions", positions)
    for field, value in (("filled_avg_price", "110"), ("id", MANDATE.shadow)):
        changed = paper_sell.reconcile(journal, client, saved, dict(posts[0], **{field: value}))
        assert changed["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH" and receipt() == saved
    assert paper_sell.settle(journal, client, saved)["status"] == "reconciled"
    assert len(posts) == 1


@pytest.mark.parametrize("case", ["late_buy", "lag", "too_many", "too_few"])
def test_only_consistent_delays_can_continue(monkeypatch, journal, case):
    client, run = continuation(journal, monkeypatch)
    request, positions = client.request, client.positions
    waits, posts = [], []

    def reading():
        monkeypatch.setattr(client, "positions", positions)
        amount = Decimal({"lag": "9", "too_many": "10", "too_few": "7"}[case])
        return [p.model_copy(update=dict(shares=amount)) if p.symbol == "BIL" else p for p in positions()]

    def delay(path, *, order=None, allow_missing=False):
        raw = request(path, order=order, allow_missing=allow_missing)
        if order is not None:
            posts.append(order["client_order_id"])
            if case == "late_buy" and order["side"] == "buy":
                return dict(raw, status="accepted", filled_qty="0", filled_at=None, filled_avg_price=None)
            if case != "late_buy" and order["side"] == "sell":
                monkeypatch.setattr(client, "positions", reading)
        return raw

    monkeypatch.setattr(client, "request", delay)
    monkeypatch.setattr(paper_orders, "sleep", waits.append)
    if case in ("lag", "late_buy"):
        assert run()["status"] == "verified" and waits == [1]
        assert len(set(posts)) == len(posts) == 2
    else:
        assert run()["status"] == "unknown" and not waits and len(posts) == 1
