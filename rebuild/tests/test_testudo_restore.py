"""Two logical restores and a full offline observation between them."""

from datetime import timedelta
from decimal import Decimal
import io
import json
import os
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest

from deploy import testudo_ops as ops, testudo_restore as recovery, testudo_service as service
from stocker_batch import figi_cache, rc1_collect, rc1_daily, testudo_roll as roll
from stocker_batch.planning import closing_calendar
from test_figi import asset
from test_figi_cache import YES, journal
from test_rc1_actions import response
from test_testudo_archive import inputs, release
from test_testudo_collection import history
from test_testudo_daily import frames
from test_testudo_roll import start
from testudo_socket import disposable_databases

_VERIFY, _INVENTORY = rc1_daily.verified_receipt, rc1_collect.inventory


def observe(dsn, root, panel, monkeypatch):
    day = panel.catalog.session
    mapper = Mock(batch_size=100)
    mapper.lookup.side_effect = lambda batch: (YES,) * len(batch)
    assets = [asset(entry.asset.ticker, key.int) for key, entry in panel.catalog.entries.items()]
    figi_cache.refresh(dsn, day, lambda: assets, mapper, today=lambda: day)

    def prices(symbols, days, mode, close):
        result = {}
        for symbol in symbols:
            if symbol == "SPY":
                result[symbol] = {d: dict(c=Decimal(str(panel.prices.spy[d]))) for d in days}
                continue
            price = Decimal(100)
            if symbol != "BIL":
                quote = panel.prices.equities[symbol]
                price = quote.raw_open if mode == "raw" else quote.signal_open
            result[symbol] = {day: dict(o=price, c=price, v=Decimal(1000000))}
        return result

    provider = Mock()
    provider.historical_rows.side_effect = prices
    provider._get_json.return_value = response()
    monkeypatch.setattr(rc1_daily, "MarketData", lambda: provider)
    now = closing_calendar(day).session_close(day).to_pydatetime() + timedelta(minutes=22)
    with psycopg.connect(dsn, autocommit=True) as db:
        rc1_daily.capture_day(db, root, day, now, clock=lambda: now)


@pytest.mark.skipif(not os.getenv("TESTUDO_PG_BIN"), reason="requires a local PostgreSQL 16 toolchain")
def test_blank_host_continuation(inputs, journal, start, history, disposable_databases, monkeypatch):
    init, prior, expected, *_ = start
    # Reuse only the seed builder. All inventory and receipt reads below must hit the restored stores.
    monkeypatch.setattr(rc1_daily, "verified_receipt", _VERIFY)
    monkeypatch.setattr(rc1_collect, "inventory", _INVENTORY)
    binary = Path(os.environ["TESTUDO_PG_BIN"])
    root = inputs["folder"].parent
    monkeypatch.setattr(recovery, "__file__", str(root / "rebuild/deploy/testudo_restore.py"))
    shadow = disposable_databases()
    with psycopg.connect(shadow) as db:
        keys = init(db)
        saved = roll.read(db, **keys)
    seed, day = prior.signals.session, expected.signals.session
    release(monkeypatch, root, keys | dict(seed=str(seed)))

    def backup(work, captures, data, due, research, collector):
        pin = service.backup(work, due=due, close=due, identity=data.origin, checkpoint=data.checkpoint,
                             history=data.history, links=data.links, boundary=data.boundary, journal_dsn=research,
                             collector_dsn=collector, pg_dump=binary / "pg_dump", captures=captures)
        return ops._generation(work / "vault", due, pin), pin

    (root / "vault").mkdir(mode=0o700)
    first, pin = backup(root, inputs["captures"], saved, seed, shadow, journal)
    (root / "identity.json").unlink()
    dest = root / "new-host"
    fresh = dict(journal_dsn=disposable_databases(), collector_dsn=disposable_databases(),
                 pg_restore=binary / "pg_restore")
    with pytest.raises(ValueError):
        recovery.restore(first, dest, pin="0"*64, **fresh)
    with pytest.raises(ValueError):
        recovery.restore(first, dest, pin=pin, **(fresh | dict(collector_dsn=journal)))
    assert not dest.exists()
    record = recovery.restore(first, dest, pin=pin, **fresh)
    assert record.origin == keys["origin"]
    pins = json.loads((dest / "work/identity.json").read_bytes())
    assert pins.pop("seed") == str(seed) and pins == keys
    captures = dest / "captures"
    research, collector = fresh["journal_dsn"], fresh["collector_dsn"]
    observe(collector, captures, history[3], monkeypatch)
    with psycopg.connect(research, autocommit=True) as db, psycopg.connect(collector, autocommit=True) as source:
        source.read_only = True
        assert roll.advance(db, source, captures, due=day, **pins) == day
        next_saved = roll.read(db, **pins)
        assert next_saved.tip.state == expected
    second, pin = backup(dest / "work", captures, next_saved, day, research, collector)
    restarted, other = disposable_databases(), disposable_databases()
    recovery.restore(second, root / "restart", pin=pin, journal_dsn=restarted, collector_dsn=other,
                     pg_restore=binary / "pg_restore")
    with psycopg.connect(restarted) as db:
        assert roll.read(db, **pins) == next_saved
        assert db.execute("SELECT count(*) FROM testudo_research.closes").fetchone() == (2,)


def test_incomplete_or_changed_stream_is_refused(tmp_path):
    for n, wire in enumerate((b'QQ=="', b'QQ==', b'===!"')):
        with pytest.raises(ValueError):
            recovery._decode(io.BufferedReader(io.BytesIO(wire)), tmp_path / str(n), "0"*64)
