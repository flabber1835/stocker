from unittest.mock import Mock

import psycopg

from stocker_batch import figi_cache, rc1_actions, rc1_collect, rc1_import, rc1_prices
from test_figi import asset
from test_rc1_panel import start
from test_rc1_prices import NOW, prices
from test_v3_history import initialize


def test_compare_and_import_once_without_provider_fallback(disposable_database, tmp_path, monkeypatch):
    dsn = disposable_database
    catalog, panel, verified = start()
    day = catalog.session
    intervals = tmp_path / "intervals.json"
    evidence = rc1_collect.Intervals(session=str(day), reference="dated listings",
                                    listings={k: dict(asset=a, first=str(first))
                                              for k, (a, first, _) in verified.items()})
    intervals.write_text(evidence.model_dump_json())
    forbidden = Mock(side_effect=AssertionError("download during migration"))
    monkeypatch.setattr(rc1_collect, "MarketData", forbidden)
    monkeypatch.setattr(rc1_collect.rc1_universe, "observe", forbidden)

    def run(accept=None):
        return rc1_import.run(dsn, tmp_path, day, intervals, accept, NOW)

    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        rc1_collect.initialize(db)
        figi_cache.initialize(db)
        assert run()["reason"] == "RC1_COLLECTION_INVENTORY_REQUIRED"
        mapper = Mock(batch_size=50)
        mapper.lookup.side_effect = lambda batch: [catalog.entries[k.asset_id].decision for k in batch]
        figi_cache.refresh(dsn, day, lambda: [asset(f"A{i}", i+1) for i in range(28)], mapper, today=lambda: day)
        assert run()["reason"] == "RC1_PRICE_CAPTURE_MISSING"
        source = Mock()
        source.historical_rows.side_effect = prices
        source._get_json.return_value = dict(corporate_actions={}, next_page_token=None)
        rc1_prices.capture(tmp_path, source, day, set(panel.equities), NOW, initial=True)
        assert run()["reason"] == "RC1_ACTION_CAPTURE_MISSING"
        rc1_actions.capture(tmp_path, source, panel.sessions[0], day)
        check = run()
        assert check["status"] == "inspected" and check["sessions"] == 300 and check["symbols"] == 26
        digest = check["panel"]
        assert run("inspect")["status"] == "blocked"
        assert run("0"*64)["reason"] == "RC1_IMPORT_MISMATCH"
        chunk = next(tmp_path.glob("actions-*.gz"))
        saved = chunk.read_bytes()
        chunk.write_bytes(saved[:-1])
        assert run(digest)["reason"] == "RC1_ACTION_CAPTURE_INVALID"
        chunk.write_bytes(saved)
        intervals.write_text(evidence.model_copy(update={"reference": "replaced"}).model_dump_json())
        assert run(digest)["reason"] == "RC1_IMPORT_MISMATCH"
        intervals.write_text(evidence.model_dump_json())
        assert rc1_collect.latest(db) is None
        assert run(digest)["status"] == "collected"
        assert run(digest)["status"] == "reused"
        assert run("0"*64)["status"] == "blocked"
        assert rc1_collect.latest(db)[3].hex() == digest
        forbidden.assert_not_called()
