"""Offline integration checks, run only with the pinned legacy source on the path."""

from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from research.paired_cold_start.test_rebuilt import DAYS, DIGEST, _panel


pytest.importorskip("sentinel")
from sentinel.core.window_material import compile_rows
from research.paired_cold_start import __main__ as cli, control, legacy, rebuilt, results


def _benchmarks(panel):
    bill = {day: {"o": Decimal("91"), "c": Decimal("91.01")} for day in DAYS}
    return {
        "SPY": {"all": {day: {"c": Decimal(str(c))} for day, c in panel.spy.items()}},
        "BIL": {"split": bill, "raw": bill, "all": bill},
    }


def test_legacy_formation_and_continuation_keep_the_same_book(tmp_path, capsys):
    panel = _panel(drop=427)
    rows = list(legacy.run(panel, _benchmarks(panel), DIGEST))
    assert [row["session"] for row in rows] == list(map(str, DAYS[299:]))
    assert rows[126]["session"] == "2026-10-16"
    assert json.dumps(rows, allow_nan=False)
    assert all(row["details"]["inputs"] == DIGEST for row in rows)
    assert all(Decimal(0) <= Decimal(row["exposure"]) <= Decimal(1) for row in rows)
    assert Decimal(rows[0]["cash"]) == Decimal(rows[0]["nav"]) == 50000
    assert not rows[0]["holdings"] and not rows[0]["details"]["bought"]
    assert len(rows[0]["entries"]) == 20
    assert rows[0]["entries"] == sorted(rows[0]["details"]["rank"][:20])
    assert rows[0]["entries"] == sorted(rows[1]["holdings"]) == rows[1]["details"]["bought"]
    assert all(Decimal(qty) > 0 and Decimal(qty) % 1 == 0 for qty in rows[1]["holdings"].values())
    assert rows[125]["holdings"] == rows[126]["holdings"] and rows[126]["holdings"]
    assert not rows[127]["exits"]
    assert rows[128]["exits"] == sorted(rows[128]["holdings"]) == rows[129]["details"]["sold"]
    assert len(rows[128]["exits"]) == 20
    left, right = tmp_path / "left.sqlite", tmp_path / "right.sqlite"
    out = tmp_path / "comparison.json"
    results.record(left, DAYS[299:], DIGEST, rows, engine="legacy")
    results.record(right, DAYS[299:], DIGEST, rebuilt.run(panel, _benchmarks(panel), DIGEST), engine="rebuild")
    assert cli.main(["compare", str(left), str(right), DIGEST, str(out)]) == 0
    public = json.loads(capsys.readouterr().out)
    assert public["native_status"] == "different" and public["controller"]["status"] == "matched"
    assert public["counts"]["quantities"] > 0 and public["counts"]["rank"] == 0
    pairs = json.loads(out.read_text())["daily"]
    rows = [pair["legacy"] for pair in pairs]
    assert control.compare_controller(pairs) == dict(sessions=170, changes=[])
    rows[0]["exposure"] = "0.123456"
    rows[1]["details"]["controller"]["owned"] = not rows[1]["details"]["controller"]["owned"]
    assert [d["differences"] for d in control.compare_controller(pairs)["changes"]] == [
        ["exposure"], ["owned"]]
    rows[6]["details"]["observation"]["damaged_breadth_delta5"] = 999
    with pytest.raises(ValueError, match="five-session"):
        control.compare_controller(pairs)


def test_legacy_does_not_substitute_different_benchmark_prices():
    panel = _panel()
    benchmark = _benchmarks(panel)
    benchmark["SPY"]["all"][DAYS[0]]["c"] += 1
    with pytest.raises(ValueError, match="Mismatched SPY"):
        next(legacy.run(panel, benchmark, DIGEST))


def test_first_snapshot_matches_the_legacy_full_window_compiler():
    panel = _panel()
    axis = list(map(str, DAYS))
    prior = SimpleNamespace(wealth_core={"episodes": {}}, pending=[], last_processed_session=None,
                            median5={"selected": [], "selected_closes": {}}, state_hash="b" * 64)
    meta = legacy._metadata(panel)
    universe = {item.ticker: sid for sid, item in meta.items()}
    prices = legacy._Prices(panel)
    published, _, _ = legacy._publish(
        prices, legacy._benchmarks(panel, _benchmarks(panel)), axis, meta, DIGEST, 299, prior)
    manifest = SimpleNamespace(window=SimpleNamespace(sessions=DAYS[:300]), snapshot_id=DIGEST)
    expected = compile_rows(
        prior=prior, manifest=manifest, metadata=meta, publication_version=1,
        resolve_identity=lambda ticker, day: universe[ticker], session=axis[299],
        rows=(prices.bar(sid, b) for sid, row in panel.histories(299).items() for b in row.bars if b))
    assert published.window_features == expected.model_dump(mode="json", by_alias=True)


def test_legacy_refuses_to_fill_without_opening_evidence():
    panel = _panel()
    for stock in panel.stocks.values():
        del stock.opens[DAYS[300]]
    rows = legacy.run(panel, _benchmarks(panel), DIGEST)
    assert next(rows)["session"] == "2026-04-17"
    with pytest.raises(ValueError, match="Missing required market evidence"):
        next(rows)
