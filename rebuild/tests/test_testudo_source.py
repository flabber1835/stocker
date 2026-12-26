from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from stocker_batch import testudo_roll as roll, testudo_source as source
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_testudo_collection import history
from test_testudo_daily import frames
from test_testudo_roll import start


def test_only_latest_collected_close_can_supply_execution(start, history, disposable_database, monkeypatch):
    init, prior, expected, path, current, fresh, _ = start
    panel = history[3]
    day = expected.signals.session
    with psycopg.connect(disposable_database, autocommit=True) as db, \
            psycopg.connect(disposable_database, autocommit=True) as collector:
        pins = init(db)
        seed = source.Source(disposable_database, **pins, tip=pins["origin"], account=UUID(int=91), bill=UUID(int=92))
        with pytest.raises(PaperReadBlocked):
            with source.locked(seed, prior.decision.next_open):
                pytest.fail("no trading on the imported seed")
        collector.read_only = True
        path.write_bytes(current)
        roll.advance(db, collector, path.parents[1], due=day, **pins)
        tip = roll.read(db, **pins).tip
    selected = replace(seed, tip=tip.key)
    prices = panel.prices.equities.copy()
    prices["BIL"] = next(iter(prices.values()))
    record = SimpleNamespace(catalog=panel.catalog, eligible=fresh, prices=replace(panel.prices, equities=prices),
                             receipt_sha256=sha256(current).hexdigest(), receipt=SimpleNamespace(session=day),
                             predecessor=None)

    def retained(db, session):
        assert db.read_only and session == day
        return record

    monkeypatch.setattr(source.testudo_evidence, "read", retained)
    opening = expected.decision.next_open
    with source.locked(selected, opening) as close:
        assert close.parent == seed.origin and close.state == expected
        assert close.marks["BIL"].asset_id == seed.bill
        assert close.instruments and float(close.nav) == expected.signals.navs[-1]
        name = next(iter(close.instruments))
    duplicate = replace(selected, bill=close.instruments[name][0].asset_id)
    for bad, when in ((seed, opening), (selected, day), (duplicate, opening)):
        with pytest.raises(PaperReadBlocked):
            with source.locked(bad, when):
                pytest.fail("stale source")
    for field, value in (("receipt_sha256", "0"*64), ("predecessor", "f"*64), ("eligible", {})):
        with monkeypatch.context() as patch:
            patch.setattr(record, field, value)
            with pytest.raises(PaperReadBlocked):
                with source.locked(selected, opening):
                    pytest.fail(field)
    key = duplicate.bill
    with monkeypatch.context() as patch:
        changed = replace(fresh[key], asset=fresh[key].asset.model_copy(update={"asset_id": UUID(int=93)}))
        patch.setitem(fresh, key, changed)
        with pytest.raises(PaperReadBlocked):
            with source.locked(selected, opening):
                pytest.fail("changed asset identity")
    bar, = prices[name].bars
    prices[name] = prices[name].model_copy(update={"bars": (bar.model_copy(update={"raw_close": bar.raw_close+1}),)})
    with pytest.raises(PaperReadBlocked):
        with source.locked(selected, opening):
            pytest.fail("wrong raw price")
