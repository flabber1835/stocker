"""Synthetic, local-only tests of independent close records and comparisons."""

from datetime import date
import json
import sqlite3

import exchange_calendars
import pytest

from research.paired_cold_start.results import compare, record


DIGEST = "a" * 64
DAYS = tuple(exchange_calendars.get_calendar("XNYS").sessions_in_range("2026-04-17", "2026-12-17").date)


def close(day, **updates):
    row = dict(session=str(day), holdings={"A": "1"}, exposure="1", cash="10", nav="20",
               entries=[], exits=[], details={"inputs": DIGEST, "rank": ["A", "B"], "bought": [], "sold": []})
    row.update(updates)
    return row


def test_compare_all_170_closes_and_separate_phases(tmp_path):
    left, right = tmp_path / "legacy.sqlite", tmp_path / "rebuild.sqlite"

    def changes():
        for i, day in enumerate(DAYS):
            if i == 0:
                yield close(day, entries=["B"], details=dict(inputs=DIGEST, rank=["B", "A"], bought=[], sold=[]))
            elif i == 125:
                yield close(day, holdings={"A": "1.000000001"}, cash="9.99999999", nav="20.001")
            elif i == 126:
                yield close(day, holdings={"B": "1"}, exits=["B"], exposure="0.55",
                            details=dict(inputs=DIGEST, rank=["A", "B"], bought=["B"], sold=["A"]))
            else:
                yield close(day, holdings={"A": "1.0000"}, cash="1E1", nav="20.00")

    record(left, DAYS, DIGEST, (close(d) for d in DAYS), engine="legacy")
    record(right, DAYS, DIGEST, changes(), engine="rebuild")
    original = left.read_bytes(), right.read_bytes()
    report = compare(left, right, DAYS, DIGEST)
    assert report["status"] == "different" and report["sessions"] == report["ranks_compared"] == 170
    assert report["first_difference"] == dict(
        rank="2026-04-17", entries="2026-04-17", quantities="2026-10-15", cash="2026-10-15",
        nav="2026-10-15", holdings="2026-10-16", exits="2026-10-16",
        bought="2026-10-16", sold="2026-10-16", exposure="2026-10-16")
    assert set(report["counts"].values()) == {1}
    warmup, operating = report["phases"]["warmup"], report["phases"]["operating"]
    assert warmup["sessions"] == 126 and operating["sessions"] == 44
    assert not warmup["counts"]["exposure"] and operating["counts"]["exposure"] == 1
    assert "rank" not in operating["first_difference"]
    last, first = report["daily"][125:127]
    assert last["different_quantities"] == ["A"] and last["nav_delta"] == "0.001"
    assert first["only_legacy"] == ["A"] and first["only_rebuild"] == ["B"]
    assert first["common_positions"] == 0
    assert report["quantities_compared"] == report["common_positions"] == 169
    assert first["different_quantities"] == [] and first["rebuild"]["exposure"] == "0.55"
    assert not report["daily"][-1]["differences"] and len(report["daily"]) == 170
    json.dumps(report, allow_nan=False)
    assert original == (left.read_bytes(), right.read_bytes())
    with pytest.raises(ValueError, match="engine"):
        compare(right, left, DAYS, DIGEST)


@pytest.mark.parametrize("missing", ["inputs", "rank", "bought", "sold"])
def test_missing_evidence_cannot_match(tmp_path, missing):
    row = close(DAYS[0])
    del row["details"][missing]
    with pytest.raises(ValueError):
        record(tmp_path / "a.sqlite", DAYS[:1], DIGEST, [row], engine="legacy")


@pytest.mark.parametrize("tamper", ["decision", "run"])
def test_refuse_same_run_overwrite_tampering_and_wrong_inputs(tmp_path, tamper):
    a, b = tmp_path / "a.sqlite", tmp_path / "b.sqlite"
    record(a, DAYS[:1], DIGEST, [close(DAYS[0])], engine="legacy")
    with pytest.raises(FileExistsError):
        record(a, DAYS[:1], DIGEST, [close(DAYS[0])], engine="legacy")
    b.write_bytes(a.read_bytes())
    with pytest.raises(ValueError, match="independent"):
        compare(a, b, DAYS[:1], DIGEST)
    with pytest.raises(ValueError, match="digest"):
        compare(a, b, DAYS[:1], "b" * 64)
    with pytest.raises(ValueError, match="session"):
        compare(a, b, DAYS[1:2], DIGEST)
    with sqlite3.connect(b) as db:
        if tamper == "decision":
            db.execute("UPDATE decisions SET payload = ?", (json.dumps(close(DAYS[0], cash="11")),))
        else:
            db.execute("UPDATE seal SET run = 'different'")
    db.close()
    with pytest.raises(ValueError, match="changed"):
        compare(a, b, DAYS[:1], DIGEST)


@pytest.mark.parametrize("rows", [
    [], [close(DAYS[0])], [close(DAYS[1]), close(DAYS[0])], [close(d) for d in DAYS[:3]],
])
def test_interrupted_extra_or_out_of_order_trace_cannot_compare(tmp_path, rows):
    path = tmp_path / "incomplete.sqlite"
    with pytest.raises(ValueError):
        record(path, DAYS[:2], DIGEST, iter(rows), engine="legacy")
    with pytest.raises((ValueError, sqlite3.Error)):
        compare(path, path, DAYS[:2], DIGEST)


@pytest.mark.parametrize("updates", [
    {"cash": "-1"}, {"cash": "NaN"}, {"exposure": "1.01"}, {"holdings": {"A": "-3"}},
    {"nav": "Infinity"}, {"nav": "0"}, {"details": {"inputs": "b" * 64}},
    {"details": dict(inputs=DIGEST, rank=["A", "A"], bought=[], sold=[])}, {"details": dict(inputs=DIGEST, rank="", bought=[], sold=[])}, {"entries": ["B", "A"]},
])
def test_bad_economic_evidence_rejected(tmp_path, updates):
    with pytest.raises(ValueError):
        record(tmp_path / "invalid.sqlite", DAYS[:1], DIGEST, [close(DAYS[0], **updates)], engine="legacy")
