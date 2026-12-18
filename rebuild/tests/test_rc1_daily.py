"""Independent RC1 evidence with a disposable offline journal and recorded-provider doubles."""

from datetime import timedelta
import json
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import figi_cache, rc1_collect, rc1_daily as daily, rc1_schedule as job
from stocker_batch.planning import PlanningRefused
from test_figi import asset
from test_figi_cache import journal, YES, NO, UNKNOWN
from test_rc1_actions import response
from test_rc1_prices import prices
from test_rc1_schedule import ENV, START


DAY = START.date()


@pytest.fixture
def provided(journal, monkeypatch):
    with psycopg.connect(journal, autocommit=True) as db:
        rc1_collect.initialize(db)
    rows = Mock(return_value=[asset("A"), asset("B", 2), asset("C", 3)])
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (YES, NO, UNKNOWN)

    def observe(dsn, day):
        return figi_cache.refresh(journal, day, rows, mapper, today=lambda: day)

    monkeypatch.setattr(job.rc1_universe, "observe", observe)
    source = Mock()
    source.historical_rows.side_effect = prices
    source._get_json.return_value = response()
    monkeypatch.setattr(daily, "MarketData", Mock(return_value=source))
    return source


@pytest.mark.parametrize("empty_store", [False, True])
def test_capture_without_review_or_prior_publication_survives_retry_and_is_read_only(
        provided, journal, monkeypatch, tmp_path, capsys, empty_store):
    now = START
    root = tmp_path / "captures"
    if empty_store:
        (tmp_path / "backups").mkdir(mode=0o700)
    env = ENV | dict(STOCKER_RC1_DIRECTORY=str(root),
                     STOCKER_PLANNING_DSN=f"postgresql://rc1_shadow@/planning?host={tmp_path}/socket")
    fail = Mock(side_effect=AssertionError("no rehearsal"))
    monkeypatch.setattr(job.rc1_rehearsal, "evening", fail)
    connect = psycopg.connect

    def redirect(dsn, *args, **kw):
        return connect(journal if dsn == env["STOCKER_PLANNING_DSN"] else dsn, *args, **kw)

    monkeypatch.setattr(psycopg, "connect", redirect)
    provided._get_json.side_effect = [
        PlanningRefused("ALPACA_DATA_UNAVAILABLE", "private"), response(), response()]

    def wait(seconds):
        nonlocal now
        assert seconds == 300 and not daily.receipt_path(root, DAY).exists()
        now += timedelta(seconds=seconds)

    def scheduled():
        return job.supervise(env, clock=lambda: now, wait=wait, capture_only=True)

    assert scheduled() == 0
    output = capsys.readouterr()
    assert "private" not in output.out and not output.err
    assert [json.loads(line)["status"] for line in output.out.splitlines()] == ["waiting", "captured"]
    path = daily.receipt_path(root, DAY)
    initial = path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(initial)["session"] == str(DAY)
    assert provided.historical_rows.call_count == 3
    assert provided._get_json.call_count == 3
    assert not (root / "reviews").exists()
    for lock in (root / ".capture.lock", root / ".actions.lock"):
        lock.unlink()
    monkeypatch.setattr(daily, "MarketData", fail)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", fail)
    assert scheduled() == 0 and path.read_bytes() == initial
    with psycopg.connect(journal) as db:
        db.read_only = True
        quotes, actions = daily.verify_day(db, root, DAY)
        assert set(quotes.equities) == {"A", "BIL"} and len(quotes.spy) == 2
        assert not any(actions.groups.values())
        assert not db.execute("SELECT 1 FROM stocker_rebuild.rc1_publication").fetchall()
        assert not db.execute("SELECT 1 FROM stocker_rebuild.rc1_rehearsal").fetchall()
        assert not db.execute("SELECT 1 FROM stocker_rebuild.rc1_panel").fetchall()
    assert not list(root.glob(".*.lock"))
    fail.assert_not_called()


@pytest.mark.parametrize("fault", ["missing_price", "changed_action", "receipt", "catalog", "session", "link"])
def test_no_repair_or_reclassification_when_original_evidence_is_bad(
        fault, provided, journal, monkeypatch, tmp_path):
    job.rc1_universe.observe(journal, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START)
        seal = daily.receipt_path(tmp_path, DAY)
        if fault == "missing_price":
            next(tmp_path.glob("[0-9a-f]" * 64 + ".gz")).unlink()
        elif fault == "changed_action":
            action = next(tmp_path.glob("actions*.gz"))
            action.write_bytes(action.read_bytes() + b"x")
        elif fault == "receipt":
            seal.write_bytes(seal.read_bytes().replace(b'"input_sha256":"', b'"input_sha256":"0'))
        elif fault == "catalog":
            # Keep the selected ticker set unchanged. A changed exclusion still matters.
            db.execute("UPDATE stocker_rebuild.figi_answers SET decision='{\"status\":\"unresolved\"}'"
                       " WHERE decision->>'status'='excluded'")
        elif fault == "session":
            seal.write_bytes(seal.read_bytes().replace(b"2026-12-16", b"2026-12-15"))
        else:
            original = seal.rename(tmp_path / "original.json")
            seal.symlink_to(original)
        before = seal.read_bytes()
        deny = Mock(side_effect=AssertionError("no provider"))
        monkeypatch.setattr(daily, "MarketData", deny)
        with pytest.raises(PlanningRefused):
            daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START)
        assert seal.read_bytes() == before
        deny.assert_not_called()


def test_interrupted_publication_reuses_batches_without_reopening_provider(
        provided, journal, monkeypatch, tmp_path):
    job.rc1_universe.observe(journal, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        with monkeypatch.context() as failed:
            failed.setattr(daily, "publish_bytes", Mock(side_effect=OSError("disk full")))
            with pytest.raises(OSError):
                daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START)
        assert not daily.receipt_path(tmp_path, DAY).exists()
        denied = Mock(side_effect=AssertionError("offline"))
        monkeypatch.setattr(daily, "MarketData", denied)
        original = daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START)
        assert daily.verify_day(db, tmp_path, DAY) == original
        denied.assert_not_called()


def test_unreceipted_prepared_opening_cannot_refetch_missing_batches(monkeypatch, tmp_path):
    db = Mock()
    db.execute.return_value.fetchone.side_effect = [(bytes(32),), ("manual", None, None)]
    monkeypatch.setattr(daily, "_inventory", lambda db, day: ({"A"}, "0" * 64))
    denied = Mock(side_effect=AssertionError("offline"))
    monkeypatch.setattr(daily, "MarketData", denied)
    with pytest.raises(PlanningRefused) as error:
        daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START)
    assert error.value.reason == "RC1_PRICE_CAPTURE_MISSING"
    assert not daily.receipt_path(tmp_path, DAY).exists()
    denied.assert_not_called()


@pytest.mark.parametrize("elapsed", [timedelta(minutes=3), timedelta(days=1)])
def test_receipt_clock_runs_after_rereading_the_files(provided, journal, tmp_path, monkeypatch, elapsed):
    job.rc1_universe.observe(journal, DAY)
    now = START
    recover = rc1_collect.recover_inputs

    def verify(*args):
        nonlocal now
        result = recover(*args)
        now += elapsed
        return result

    monkeypatch.setattr(rc1_collect, "recover_inputs", verify)
    path = daily.receipt_path(tmp_path, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        if elapsed.days:
            with pytest.raises(PlanningRefused):
                daily.capture_day(db, tmp_path, DAY, START, clock=lambda: now)
            assert not path.exists()
        else:
            daily.capture_day(db, tmp_path, DAY, START, clock=lambda: now)
            assert daily.Receipt.model_validate_json(path.read_bytes()).captured_at == START + elapsed


def test_out_of_date_completion_cannot_create_receipt(provided, journal, tmp_path):
    job.rc1_universe.observe(journal, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        for shift in (timedelta(seconds=-1), timedelta(days=1)):
            with pytest.raises(PlanningRefused):
                daily.capture_day(db, tmp_path, DAY, START, clock=lambda: START + shift)
            assert not daily.receipt_path(tmp_path, DAY).exists()


@pytest.mark.parametrize("capture", [True, False])
def test_two_scheduled_workers_retry_busy_inventory(capture, monkeypatch, capsys):
    current = START

    def wait(seconds):
        nonlocal current
        current += timedelta(seconds=seconds)

    inventory = Mock(side_effect=[dict(status="blocked", reason="RC1_FIGI_BUSY"),
                                  dict(status="classified", session=str(DAY))])
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", inventory)
    monkeypatch.setattr(job, "_restore_capture", Mock(return_value=False))
    collect = Mock(return_value=dict(status="captured", session=str(DAY)))
    project = Mock(return_value=dict(status="projected", session=str(DAY)))
    monkeypatch.setattr(daily, "run", collect)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", project)
    assert job.supervise(ENV, clock=lambda: current, wait=wait, capture_only=capture) == 0
    assert current == START + timedelta(minutes=5) and inventory.call_count == 2
    assert collect.called == capture and project.called != capture
    assert "RC1_FIGI_BUSY" in capsys.readouterr().out
