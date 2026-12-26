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


def market_doubles(monkeypatch):
    capture = Mock()
    monkeypatch.setattr(retry.testudo_repair, "_guard", Mock())
    monkeypatch.setattr(retry.rc1_daily, "require_repairable", Mock())
    monkeypatch.setattr(retry.rc1_daily, "_inventory", Mock())
    monkeypatch.setattr(retry.rc1_daily, "capture_day", capture)
    monkeypatch.setattr(retry.shadow_host, "settings", lambda path: {k: "unused" for k in retry.PAPER_BINDINGS})
    return capture


def test_database_only_commit_allows_next_collection_but_never_replaces_recorded_days(installed, monkeypatch):
    ctx = installed
    index = prepare(monkeypatch, ctx, SEED)
    index.clear()
    captures = ctx.state / "captures"
    ctx.closed = FRIDAY
    digest = retry.host._receipt(captures, FRIDAY)
    ctx.retained[FRIDAY] = digest
    ctx.boundary = retry.json.dumps(dict(session=str(FRIDAY), receipt=digest)).encode()
    for day in (FRIDAY, MONDAY):
        (captures / "daily" / f"{day}.json").unlink()
    capture = market_doubles(monkeypatch)
    assert retry.run(lambda: DUE)["recovered"] == [str(MONDAY)]
    assert ctx.operations == ["compact"]
    assert capture.call_args.args[2] == MONDAY and capture.call_count == 1
    assert index == {}
    ctx.retained[MONDAY] = "e"*64
    assert retry.run(lambda: DUE)["reason"] == "TESTUDO_RESTORE_REQUIRED"
    assert capture.call_count == 1 and not ctx.advances
    index[f"daily/{FRIDAY}.json"] = digest
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)


def test_no_request_with_disagreeing_or_disappeared_pins(installed, monkeypatch):
    ctx = installed
    index = prepare(monkeypatch, ctx, SEED)
    capture = market_doubles(monkeypatch)
    ctx.retained[MONDAY] = "f"*64
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)
    ctx.retained[MONDAY] = ""
    index.clear()
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)
    ctx.retained.clear()
    manifest = SimpleNamespace(files={retry.ops.INDEX, "recovery.json"})
    monkeypatch.setattr(retry.service, "_manifest", lambda *_: manifest)
    monkeypatch.setattr(retry.archive, "_recovery", Mock())
    monkeypatch.setattr(retry.archive, "_previous", Mock(return_value={str(FRIDAY): "a"*64}))
    with pytest.raises(ValueError):
        retry.run(lambda: DUE)
    assert ctx.collector not in ctx.connections
    capture.assert_not_called()


def test_later_session_is_collected_despite_an_older_retained_file_gap(installed, monkeypatch):
    ctx = installed
    index = prepare(monkeypatch, ctx, SEED)
    index.clear()
    index[f"daily/{FRIDAY}.json"] = ctx.retained[FRIDAY] = "a"*64
    for day in (FRIDAY, MONDAY):
        (ctx.state / "captures/daily" / f"{day}.json").unlink()
    capture = market_doubles(monkeypatch)
    result = retry.run(lambda: DUE)
    assert result["reason"] == "TESTUDO_RESTORE_REQUIRED" and result["session"] == str(FRIDAY)
    assert result["recovered"] == [str(MONDAY)] and capture.call_count == 1
    assert capture.call_args.args[2] == MONDAY
