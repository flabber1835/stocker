"""Only scripted responses and a virtual wait inside an automatic invocation."""

import pytest

from stocker_batch import paper_orders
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
