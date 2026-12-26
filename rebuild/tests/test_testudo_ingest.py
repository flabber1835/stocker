"""Store all complete native days before strategy close, independently of backlog."""

from datetime import timedelta
from hashlib import sha256
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import testudo_ingest as ingest
from stocker_batch.planning import PlanningRefused
from test_figi_cache import UNKNOWN, asset, journal, refresh
from test_rc1_daily import DAY, START, daily, prices, provided
from test_testudo_evidence import archive


def receipt(root, day):
    return sha256(daily.receipt_path(root, day).read_bytes()).hexdigest()


def test_complete_market_days_survive_gaps_and_bad_files_before_any_close(archive, journal, tmp_path):
    db, source, _ = archive
    middle, later = START + timedelta(days=1), START + timedelta(days=2)
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (UNKNOWN,)
    assets = Mock(return_value=[asset("A"), asset("B", 2), asset("C", 3)])
    for stamp in (START, middle, later):
        if stamp != START:
            refresh(journal, stamp.date(), assets, mapper)
        daily.capture_day(source, tmp_path, stamp.date(), stamp, clock=lambda: stamp)
    bad = daily.receipt_path(tmp_path, middle.date())
    raw = bad.read_bytes()
    bad.write_bytes(daily.Receipt.model_validate_json(raw).model_copy(update={"catalog_sha256": "0"*64}).encode())
    pins = {t.date(): receipt(tmp_path, t.date()) for t in (START, later)}
    read = Mock(side_effect=receipt)
    with pytest.raises(PlanningRefused, match="incomplete"):
        ingest.sync(db, lambda: source, tmp_path, due=later.date(), receipt=read)
    assert [call.args[1] for call in read.call_args_list] == [later.date(), middle.date(), DAY]
    assert ingest.sessions(db) == pins
    assert ingest.lookup(db, middle.date()) is None
    bad.write_bytes(raw)
    pins[middle.date()] = receipt(tmp_path, middle.date())
    assert ingest.sync(db, lambda: source, tmp_path, due=later.date(), receipt=receipt) == pins
    source.close()
    bad.unlink()
    unused = Mock(side_effect=AssertionError("already retained"))
    assert ingest.sync(db, unused, tmp_path, due=later.date(), receipt=unused) == pins
    assert ingest.lookup(db, middle.date()).receipt_bytes == raw
    with db.transaction():
        db.execute("ALTER TABLE testudo_evidence.days DISABLE TRIGGER immutable")
        db.execute("UPDATE testudo_evidence.days SET digest='invalid' WHERE session=%s", (DAY,))
        with pytest.raises(PlanningRefused):
            ingest.lookup(db, DAY)


def test_timer_does_not_import_retroactive_repairs_or_future_dates(archive, tmp_path, provided):
    db, source, _ = archive
    stamp = START + timedelta(days=1)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    daily.recover_day(source, tmp_path, DAY, stamp, clock=lambda: stamp)
    blocked = Mock(side_effect=AssertionError("no retrospective import"))
    assert ingest.sync(db, blocked, tmp_path, due=DAY - timedelta(days=1), receipt=blocked) == {}
    assert ingest.sync(db, blocked, tmp_path, due=DAY, receipt=receipt) == {}
    assert ingest.lookup(db, DAY) is None


def test_legacy_reader_does_not_create_tables(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        db.read_only = True
        assert ingest.sessions(db) == {} and ingest.lookup(db, DAY) is None
        assert not ingest._installed(db)
