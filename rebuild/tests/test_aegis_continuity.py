"""Interruption, receipt conflicts and lock contention using synthetic observations only."""

from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from deploy import aegis_daily as daily, aegis_paper_source as source
from stocker_batch import aegis_journal as ledger
import test_aegis_daily as sample
from test_aegis_daily import launch
from test_aegis_paper_source import accepted, OPENING, BILL

_write = ledger.write


@pytest.fixture
def installed(accepted, tmp_path, monkeypatch):
    tip, record = accepted

    def execute(sql):
        if sql == "SHOW transaction_read_only":
            return NS(fetchone=lambda: ("on",))
        assert sql == "SELECT session, digest FROM testudo_evidence.days"
        return [(sample.DAY, sample.OBS)]

    fake = NS(read_only=True, autocommit=True, execute=execute)
    monkeypatch.setattr(daily, "_reader", lambda: nullcontext(fake))
    monkeypatch.setattr(ledger, "write", _write)
    monkeypatch.setattr(daily, "RECOVERY", tmp_path / "retained")
    monkeypatch.setattr(daily, "BASE", tmp_path)
    monkeypatch.setattr(daily.testudo_host, "_due", lambda now: sample.DAY)
    (tmp_path / "reviews").mkdir(mode=0o700)
    daily._archive(tmp_path, tip)
    return record


def test_busy_does_not_revoke_held_approval(installed, tmp_path, capsys):
    with source.locked(OPENING, BILL) as close:
        for action in ("check", "close"):
            assert daily.main(action) == 1
            assert "AEGIS_DAILY_BUSY" in capsys.readouterr().out
            assert not (tmp_path / "ATTENTION").exists() and not list((tmp_path / "reviews").iterdir())
            source.current(close)
    with source.locked(OPENING, BILL) as close:
        source.current(close)


def test_failure_recorded_before_lock_release(installed, monkeypatch):
    original = daily._review

    def review(now, error):
        with pytest.raises(BlockingIOError), daily.testudo_host._locked(daily.WORK):
            pytest.fail("writer no longer exclusive")
        original(now, error)

    monkeypatch.setattr(daily, "_review", review)
    with monkeypatch.context() as patch:
        patch.setattr(daily, "_installed", lambda: (_ for _ in ()).throw(ValueError()))
        assert daily.main("close") == 1
    assert (daily.WORK / "ATTENTION").exists()
    marker = daily.BASE / "max-incident.json"
    original_receipt = marker.read_bytes()
    assert daily.main("close") == daily.main("check") == 0
    assert not (daily.WORK / "ATTENTION").exists()
    assert marker.read_bytes() == original_receipt


def _tree(root):
    return {p.relative_to(root): (p.stat().st_ctime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("fault", ["lock", "attention", "status", "history", "context", "extra", "cache"])
def test_inspection_refuses_without_writing(installed, tmp_path, fault):
    assert daily.main("check") == 0
    if fault == "lock":
        (tmp_path / ".writer.lock").unlink()
    elif fault == "attention":
        _write(tmp_path / "ATTENTION", b"review")
    elif fault == "status":
        _write(tmp_path / "status.json", b"wrong", cache=True)
    elif fault == "extra":
        _write(tmp_path / "context" / f"{OPENING}.json", b"uncommitted")
    elif fault == "cache":
        (tmp_path / "latest.gz").unlink()
    else:
        _write(daily.RECOVERY / fault / f"{sample.DAY}.json", b"changed", cache=True)
    before = _tree(tmp_path)
    assert daily.main("check") == 1 and _tree(tmp_path) == before


@pytest.mark.parametrize("fault", ["none", "missing", "invalid"])
def test_reuse_retained_context_only(installed, tmp_path, fault):
    name = f"{sample.DAY}.json"
    active = tmp_path / "context" / name
    retained = daily.RECOVERY / "context" / name
    active.unlink()
    if fault == "none":
        assert daily._supplement(tmp_path, installed, pytest.fail) == b"market"
        assert ledger.read(active) == ledger.read(retained)
        assert daily.run("check", datetime.now(timezone.utc))["session"] == str(sample.DAY)
    else:
        if fault == "missing":
            retained.unlink()
        else:
            _write(retained, b"invalid", cache=True)
        with pytest.raises(ValueError):
            daily._supplement(tmp_path, installed, lambda *args: pytest.fail("unexpected vendor call"))
        assert not active.exists()
