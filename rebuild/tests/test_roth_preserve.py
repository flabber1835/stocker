"""The original market validator must stop. Only the separate review copy survives."""

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from aegis_capture import difference, preserve, rate_rule
from aegis_roth import guest
from stocker_batch.planning import PlanningRefused
import test_roth_collect as c
from test_roth_collect import setup


def _december_inputs(monkeypatch, request, tmp_path):
    monkeypatch.setattr(c, "DAY", preserve._DUE)
    monkeypatch.setattr(c, "PRIOR", preserve._PRIOR)
    monkeypatch.setattr(c, "START", datetime(2026, 12, 31, 22, 45, tzinfo=timezone.utc))
    previous, state, _, feed = request.getfixturevalue("setup")
    asset_id, = previous.eligible
    sid = str(asset_id)
    state["assets"][sid] = c.job.log.aegis_panel._new(sid, previous.eligible[asset_id])
    book = SimpleNamespace(holdings=(SimpleNamespace(security_id=sid),), entries=(), claims=())
    state["books"]["main"] = SimpleNamespace(book=book)
    (tmp_path / "day").mkdir(mode=0o700)
    return previous, state, feed


@pytest.fixture
def december(monkeypatch, request, tmp_path):
    # The 5.33 diagnostic still loads the original 5.5 collector. It calls
    # the strict screen directly and authenticates that exact traceback.
    # Keep this binding local to the collector, leaving replay untouched.
    inputs = _december_inputs(monkeypatch, request, tmp_path)
    original = SimpleNamespace(**vars(c.job.log))
    original.screen = original.aegis_amendments.screen
    monkeypatch.setattr(c.job, "log", original)
    return inputs


def _exercise(root, december, *, detail=difference.action_detail):
    previous, state, feed = december
    calls, retained, output = [], io.BytesIO(), io.BytesIO()

    def delegate(folder, action, pipe, discard):
        calls.append(action)
        day = folder / "day"
        result = c.job.collect(previous, state, c.DAY, day, provider=feed, unheld=c._unheld)
        guest.send(discard, {"digest": result}, day, guest.DAY, labels=b"private label")

    preserve._observe(delegate, detail, guest.send, retained, root, "collect", None, output)
    assert calls == ["collect"] and not output.getvalue() and b"private label" not in retained.getvalue()
    stream = io.BytesIO(retained.getvalue())
    header = json.loads(stream.read(int.from_bytes(stream.read(4))))
    # This direct call skips guest.main, which sets a private mask before
    # receiving any files. Never depend on another test having run first.
    previous_mask = os.umask(0o077)
    try:
        target = guest.receive(stream, root / "recheck", guest.DAY.__contains__, [guest.LIMIT])
    finally:
        os.umask(previous_mask)
    assert not stream.read()
    assert set(header) == {"report", "captured", "digest"} and header["captured"] == "2026-12-31"
    assert c.envelope.frame_digest(target) == header["digest"] == c.envelope.frame_digest(root / "day")
    c.archive_days._read(target, c.DAY)
    return header["report"]


def _change(feed):
    market = feed.market

    def amended(path):
        data = json.loads(market(path))
        if "corporate_actions" in data:
            for row in data["corporate_actions"]["cash_dividends"]:
                row["symbol"] = "ABC"
        return c.canonical_json(data)

    feed.market = amended


def test_current_collector_refuses_symbol_change_without_preserving_it(monkeypatch, request, tmp_path):
    # Same conflict as the historical capture below. A symbol substitution
    # is not a supported rate revision, even through the automatic screen.
    inputs = _december_inputs(monkeypatch, request, tmp_path)
    _change(inputs[2])
    with pytest.raises(rate_rule.Refused) as refusal:
        _exercise(tmp_path, inputs)
    assert refusal.value.step is rate_rule.Refusal.CANDIDATE
    assert not list((tmp_path / "day").iterdir())


@pytest.mark.parametrize("fault", ["clear", "conflict", "detail", "pair"])
def test_same_day_preserved_without_admitting_changed_terms(tmp_path, december, monkeypatch, fault):
    previous, state, feed = december
    if fault == "clear":
        assert _exercise(tmp_path, december) == "Q533.CLEAR.OK"
        return
    _change(feed)
    with pytest.raises(PlanningRefused) as refusal:
        c.job.collect(previous, state, c.DAY, tmp_path / "day", provider=feed, unheld=c._unheld)
    assert refusal.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT" and not list((tmp_path / "day").iterdir())
    compare, calls = c.job._check_pairs, []

    def pairs(*args):
        calls.append(True)
        if fault == "pair":
            raise ValueError("private source")
        compare(*args)

    def detail(error):
        if fault == "detail":
            raise ValueError("private input")
        return difference.action_detail(error)

    monkeypatch.setattr(c.job, "_check_pairs", pairs)
    result = _exercise(tmp_path, december, detail=detail)
    expected = "|UNKNOWN" if fault == "detail" else "|ABC:cash_dividends:2026-12-30:added:none"
    assert result == "Q533.CONFLICT." + ("FAILED" if fault == "pair" else "OK") + expected
    assert calls == [True]


@pytest.mark.parametrize("failure", ["wrong-site", "override", "late", "other"])
def test_no_partial_frame_or_unsupported_recovery(tmp_path, december, monkeypatch, failure):
    _, _, feed = december
    _change(feed)
    if failure == "late":
        monkeypatch.setattr(c.job, "_check_pairs", lambda *a: monkeypatch.setattr(
            c.context, "_clock", lambda: datetime(2027, 1, 1, 5, tzinfo=timezone.utc)))
    elif failure == "override":
        monkeypatch.setattr(preserve, "_PRIOR", preserve._DUE)
    else:
        def stop():
            raise PlanningRefused("TESTUDO_PRIOR_ACTION_CONFLICT" if failure == "wrong-site" else "OTHER", "private")
        feed.listings = stop
    with pytest.raises(ValueError):
        _exercise(tmp_path, december)
    assert not list((tmp_path / "day").iterdir())


def test_original_transport_failure_survives_without_a_review_frame(tmp_path):
    retained = io.BytesIO()

    def unavailable(*args):
        raise TimeoutError("source unavailable")

    with pytest.raises(TimeoutError):
        preserve._observe(unavailable, None, guest.send, retained, tmp_path, "collect", None, io.BytesIO())
    assert not retained.getvalue()


def test_appended_command_emits_only_the_held_frame_and_discards_it_on_cleanup_failure():
    base = Path(__file__).resolve().parents[1]
    wrapper = "\n".join((base / "aegis_capture" / leaf).read_text(encoding="utf-8")
                        for leaf in ("diagnose.py", "difference.py", "preserve.py"))
    prefix = "__name__='aegis_quarantine'\n"
    original = (base / "aegis_roth/guest.py").read_text(encoding="utf-8")
    script = prefix + original + "\n" + wrapper
    compile(script, "<string>", "exec")
    assert len(script) + script.count('"') < 30000
    for fault, expected in [(False, b"D" * 200), (True, b"C533.05")]:
        guest_stub = """
def run(): pass
def send(): pass
def main():
    sys.stdout.buffer.write(b"private")
    os.write(2,b"private")
    _retained.write(b"D"*200)
    if FAULT: raise OSError("private")
"""
        result = subprocess.run([sys.executable, "-IB", "-c", prefix + guest_stub.replace("FAULT", str(fault))
                                 + "\n" + wrapper, "collect"], input=b"", timeout=10, capture_output=True)
        assert not result.returncode and result.stdout == expected and not result.stderr
