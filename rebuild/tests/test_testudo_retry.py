"""The isolated collector retry never calls an opening or changes a shadow journal."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import testudo_retry as retry
from test_testudo_host import DUE, FRIDAY, MONDAY, SEED, installed, put


def prepare(monkeypatch, installed, close):
    ctx = installed
    for key in retry.PAPER_BINDINGS:
        monkeypatch.delenv(key, raising=False)
    last = SimpleNamespace(close=close, due=MONDAY, pin="c"*64, captured=True)
    monkeypatch.setattr(retry.service, "_load", lambda *_: [last])
    monkeypatch.setattr(retry.service, "_known", Mock())
    monkeypatch.setattr(retry.service, "_manifest", lambda *_: SimpleNamespace(files={retry.ops.INDEX}))
    original = retry.host._receipt(ctx.state / "captures", MONDAY)
    index = {f"daily/{MONDAY}.json": original}
    monkeypatch.setattr(retry.ops, "evidence", lambda *_: index)
    monkeypatch.setattr(retry.testudo_roll, "read", ctx.roll.read)
    return index


def test_sealed_current_skips_network_and_journal(installed, monkeypatch):
    index = prepare(monkeypatch, installed, MONDAY)
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(retry.psycopg, "connect", forbidden)
    monkeypatch.setattr(retry.shadow_host, "settings", forbidden)
    assert retry.run(lambda: DUE)["status"] == "complete"
    index[f"daily/{MONDAY}.json"] = "c"*64
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)
    forbidden.assert_not_called()


def test_only_data_bindings_in_memory_on_a_retry(installed, monkeypatch):
    ctx = installed
    index = prepare(monkeypatch, ctx, SEED)
    ctx.closed = FRIDAY
    digest = retry.host._receipt(ctx.state / "captures", FRIDAY)
    ctx.boundary = retry.json.dumps(dict(session=str(FRIDAY), receipt=digest)).encode()
    monkeypatch.setattr(retry.shadow_host, "settings", lambda path: {k: "unused" for k in retry.PAPER_BINDINGS})

    def fake(db, captures, *, close, retained, authorize, clock):
        assert ctx.read_only and db.read_only and db.dsn == ctx.collector
        assert close == FRIDAY and retained == index and captures == ctx.state / "captures"
        authorize()
        assert set(retry.PAPER_BINDINGS).intersection(retry.os.environ) == set(retry.PAPER_BINDINGS[:2])
        raise RuntimeError("test interruption")

    monkeypatch.setattr(retry.testudo_repair, "repair", fake)
    with pytest.raises(RuntimeError, match="test interruption"):
        retry.run(lambda: DUE)
    assert not set(retry.PAPER_BINDINGS).intersection(retry.os.environ)
    assert not ctx.advances
    put(ctx.state / "paper-automation.json", {})
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)
