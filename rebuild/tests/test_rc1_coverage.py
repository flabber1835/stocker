from datetime import date
import json
import sys
from unittest.mock import Mock
from uuid import UUID

import psycopg

from stocker_batch import __main__, figi_cache, rc1_collect, rc1_coverage, rc1_universe
from test_figi import asset
from test_figi_cache import DAY, YES, NO, UNKNOWN, journal, refresh


def test_history_diagnostics_share_the_cutoff_and_never_acquire(journal, tmp_path, monkeypatch, capsys):
    rows = [asset(f"A{n}", n) for n in range(1, 29)]
    mapper = Mock(batch_size=100)
    mapper.lookup.return_value = (YES,) * 26 + (NO, UNKNOWN)
    inventory = refresh(journal, DAY, lambda: rows, mapper)
    monkeypatch.setattr(rc1_universe, "observe", Mock(side_effect=AssertionError))
    monkeypatch.setattr(rc1_collect, "MarketData", Mock(side_effect=AssertionError))
    monkeypatch.setenv("STOCKER_PLANNING_DSN", journal)
    monkeypatch.setenv("STOCKER_PAPER_DSN", "must never open")
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "rc1-history-coverage", str(DAY), "--details"])
    assert __main__.main() == 1
    first = json.loads(capsys.readouterr().out)
    assert first["reason"] == "RC1_LISTING_HISTORY_REQUIRED" and first["covered"] == 0
    assert first["short"] == len(first["short_listings"]) == first["eligible"] == 26
    assert first["unresolved"] == 1
    assert first["identity_start"] == "2026-04-17" and first["price_start"] < first["identity_start"]
    assert not any(r["reviewed"] for r in first["short_listings"])
    reviewed = tmp_path / "intervals.json"
    values = {str(k): dict(asset=v.asset.model_dump(mode="json"), first=first["identity_start"])
              for k, v in inventory.entries.items() if v.decision == YES}
    values[str(UUID(int=26))]["first"] = "2026-04-20"
    def save():
        reviewed.write_text(json.dumps(dict(session=str(DAY), reference="fixture", listings=values)))
    save()
    report = rc1_coverage.inspect(journal, DAY, reviewed, details=True)
    assert report["status"] == "inspected" and report["covered"] == 25 and report["short"] == 1
    assert report["short_listings"] == [dict(asset_id=str(UUID(int=26)), ticker="A26", exchange="NYSE",
                                              supported_from="2026-04-20", reviewed=True)]
    again = rc1_coverage.inspect(journal, DAY, reviewed)
    assert "short_listings" not in again and again["covered"] == 25
    values[str(UUID(int=25))]["first"] = "2026-04-20"
    save()
    assert rc1_coverage.inspect(journal, DAY, reviewed)["reason"] == "RC1_LISTING_HISTORY_REQUIRED"
    values[str(UUID(int=25))]["asset"]["exchange"] = "OTHER"
    save()
    assert rc1_coverage.inspect(journal, DAY, reviewed)["reason"] == "RC1_COLLECTION_CONFLICT"
    with psycopg.connect(journal) as db:
        assert db.execute("SELECT count(*) FROM stocker_rebuild.figi_inventory").fetchone() == (1,)


def test_missing_or_partial_catalog_cannot_issue_a_report(journal):
    assert rc1_coverage.inspect(journal, date(2026, 12, 13), None)["reason"] == "INVALID_SESSION"
    for init in (False, True):
        if init:
            with psycopg.connect(journal) as db:
                figi_cache._start(db, DAY, rc1_universe.figi.inventory([asset()]), None)
        report = rc1_coverage.inspect(journal, DAY, None)
        assert report == dict(status="blocked", reason="RC1_COLLECTION_INVENTORY_REQUIRED")
