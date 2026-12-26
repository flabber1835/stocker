"""A Testudo seed needs no RC1 publication to recover missed market captures."""

from datetime import timedelta
from hashlib import sha256
import json
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import rc1_daily as daily, testudo_repair as retry
from test_figi_cache import UNKNOWN, journal
from test_rc1_daily import DAY, START, asset, figi_cache, job, prices, provided


def run(dsn, root, now, authorize, *, retained=None, close=DAY - timedelta(days=1)):
    with psycopg.connect(dsn, autocommit=True) as db:
        db.read_only = True
        return retry.repair(db, root, close=close, retained=retained or {}, authorize=authorize, clock=lambda: now)


def test_retry_after_cutoff_resumes_without_publication(journal, provided, tmp_path):
    late = START + timedelta(hours=1)
    authorize = Mock()
    assert run(journal, tmp_path, late, authorize)["reason"] == "RC1_COLLECTION_INVENTORY_REQUIRED"
    authorize.assert_not_called()
    job.rc1_universe.observe(journal, DAY)
    assert run(journal, tmp_path, late, authorize)["recovered"] == [str(DAY)]
    path = daily.receipt_path(tmp_path, DAY)
    raw = path.read_bytes()
    receipt = daily.Receipt.model_validate_json(raw)
    assert receipt.version == "rc1-daily-1" and receipt.captured_at == late
    pin = {f"daily/{DAY}.json": sha256(raw).hexdigest()}
    assert run(journal, tmp_path, late, authorize, retained=pin)["status"] == "complete"
    assert run(journal, tmp_path, late, authorize, close=DAY)["recovered"] == []
    path.write_bytes(b"changed")
    assert run(journal, tmp_path, late, authorize, retained=pin)["reason"] == "TESTUDO_RESTORE_REQUIRED"
    assert path.read_bytes() == b"changed"
    path.unlink()
    assert run(journal, tmp_path, late, authorize, retained=pin)["reason"] == "TESTUDO_RESTORE_REQUIRED"
    authorize.assert_called_once()


def test_historical_recovery_requires_owner_but_today_can_still_collect(journal, provided, tmp_path, monkeypatch):
    now = START + timedelta(days=2)
    job.rc1_universe.observe(journal, DAY)
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (UNKNOWN,)
    figi_cache.refresh(journal, now.date(), lambda: [asset("A"), asset("B", 2), asset("C", 3)],
                       mapper, today=lambda: now.date())
    monkeypatch.setattr(job.rc1_universe, "observe", Mock(side_effect=AssertionError("no inventory refresh")))
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    authorize = Mock()
    result = run(journal, tmp_path, now, authorize)
    assert result["reason"] == "TESTUDO_OWNER_REVIEW_REQUIRED"
    assert result["session"] == str(DAY)
    assert result["recovered"] == [str(now.date())]
    authorize.assert_called_once()
    assert not daily.receipt_path(tmp_path, DAY).exists()
    assert not daily.receipt_path(tmp_path, DAY + timedelta(days=1)).exists()
    provided.historical_rows.side_effect = AssertionError("no historical request")
    with psycopg.connect(journal, autocommit=True) as db:
        db.read_only = True
        body = retry.prepare_review(db, tmp_path, close=DAY-timedelta(days=1), predecessor="a"*64,
                                    retained={}, now=now)
        assert json.loads(body) == dict(schema="testudo-recovery-review/1", predecessor="a"*64,
                                        session=str(DAY), catalog=daily._inventory(db, DAY)[1], receipt=None)
        with pytest.raises(ValueError):
            retry.prepare_review(db, tmp_path, close=DAY, predecessor="a"*64, retained={}, now=now)


def test_early_close_holiday_and_read_only(journal, provided, tmp_path):
    authorize = Mock()
    early = START.replace(day=24, hour=18, minute=15)
    prior = early.date() - timedelta(days=1)
    result = run(journal, tmp_path, early - timedelta(seconds=1), authorize, close=prior)
    assert result["through"] == str(prior) and result["status"] == "complete"
    assert run(journal, tmp_path, early, authorize, close=prior)["session"] == str(early.date())
    assert run(journal, tmp_path, early + timedelta(days=1), authorize, close=prior)["through"] == str(early.date())
    authorize.assert_not_called()
    job.rc1_universe.observe(journal, DAY)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    assert run(journal, tmp_path, early, authorize)["reason"] == "TESTUDO_OWNER_REVIEW_REQUIRED"
    authorize.assert_not_called()
    with psycopg.connect(journal, autocommit=True) as db, pytest.raises(ValueError):
        retry.repair(db, tmp_path, close=DAY, retained={}, authorize=authorize, clock=lambda: early)


def test_missing_and_recovered_receipts_need_distinct_review(journal, provided, tmp_path, monkeypatch):
    now = START + timedelta(days=1)
    job.rc1_universe.observe(journal, DAY)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    current = Mock()
    current.now.return_value = now
    monkeypatch.setattr(daily, "datetime", current)
    monkeypatch.setattr(retry, "datetime", current)
    authorize = Mock()
    with psycopg.connect(journal, autocommit=True) as db:
        db.read_only = True
        origin = dict(close=DAY - timedelta(days=1), predecessor="a"*64)
        pending = retry.prepare_review(db, tmp_path, **origin, retained={}, now=now)
        first = sha256(pending).hexdigest()
        with pytest.raises(ValueError):
            retry.manual_capture(db, tmp_path, **origin, retained={}, approval_sha256="b"*64,
                                 clock=lambda: now, authorize=authorize)
        authorize.assert_not_called()
        complete = retry.manual_capture(db, tmp_path, **origin, retained={}, approval_sha256=first,
                                        clock=lambda: now, authorize=authorize)
        authorize.assert_called_once()
        observed = daily.receipt_path(tmp_path, DAY).read_bytes()
        assert json.loads(observed)["version"] == "rc1-daily-recovered-1"
        proof = sha256(observed).digest()
        for rejected in (None, first, "c"*64):
            with pytest.raises(ValueError):
                retry.require_approval(db, tmp_path, **origin, day=DAY, receipt=proof, approval_sha256=rejected)
        second = sha256(complete).hexdigest()
        retry.require_approval(db, tmp_path, **origin, day=DAY, receipt=proof, approval_sha256=second)
        with pytest.raises(ValueError):
            retry.require_approval(db, tmp_path, **(origin | dict(predecessor="b"*64)), day=DAY,
                                   receipt=proof, approval_sha256=second)
    assert run(journal, tmp_path, now, authorize)["reason"] == "TESTUDO_OWNER_REVIEW_REQUIRED"
