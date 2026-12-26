"""Index pinned simulations and their assumptions separately from dated sources."""
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
from decimal import Decimal


def _read(db, root, key, sha):
    path = root / key
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Review path outside study root")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError(f"Review hash mismatch for {key}")
    db.execute("INSERT INTO source VALUES (?,?)", (key, sha))
    return raw


def _events(db, source, raw):
    for kind, rows in json.loads(gzip.decompress(raw), parse_float=str).items():
        db.executemany("INSERT INTO event VALUES (?,?,?,?,?,?)", (
            (source, kind, item["id"], item.get("symbol") or item.get("old_symbol"),
             item.get("ex_date") or item.get("effective_date") or item.get("process_date"),
             json.dumps(item, sort_keys=True)) for item in rows
        ))


def _prices(db, root, sources):
    db.execute("""CREATE TABLE bar(
        batch TEXT, ticker TEXT, day TEXT, open TEXT, close TEXT, volume TEXT, source_name TEXT,
        PRIMARY KEY(batch,ticker,day)) WITHOUT ROWID""")
    for key, digest in sources:
        raw = _read(db, root, key, digest)
        batch = Path(key).parent.name
        for filename, sha in json.loads(gzip.decompress(raw) if key.endswith(".gz") else raw).items():
            source = f"{batch}/{filename}"
            payload = _read(db, root, source, sha)
            if filename == "actions.json.gz":
                _events(db, source, payload)
            elif filename.startswith("chunk-"):
                bars = json.loads(gzip.decompress(payload), parse_float=str)["bars"]
                db.executemany("INSERT INTO bar VALUES (?,?,?,?,?,?,?)", (
                    (batch, ticker, day, op, cl, vol, source)
                    for ticker, values in bars.items() for day, op, cl, vol in values
                ))


def _table(raw):
    return csv.DictReader(io.StringIO(raw.decode()))


def _paths(db, days, data, results, baseline, offers):
    names = set(results["summary"])
    if not data or "base" not in names or len(names) < 2 or names != set(offers) or names != set(data[0]) - {"date"}:
        raise ValueError("Incomplete scenario comparison")
    if results["status"] != "RECONSTRUCTION ONLY" or results["authorized"] is not False:
        raise ValueError("Expected simulations only")
    if list(baseline) != days or results["sessions"] != len(days):
        raise ValueError("Simulation dates incomplete")
    if [row["date"] for row in data] != days:
        raise ValueError("Scenario dates diverge")
    db.execute("""CREATE TABLE simulation(
        scenario TEXT, day TEXT, target TEXT, wealth TEXT, PRIMARY KEY(scenario,day))""")
    for scenario, summary in results["summary"].items():
        moves = dict(summary["target_moves"])
        if len(moves) != len(summary["target_moves"]) or moves.keys() - baseline.keys():
            raise ValueError("Invalid target change dates")
        different = 0
        target = None
        for row in data:
            day = row["date"]
            target = moves.get(day, target)
            amount = Decimal(row[scenario])
            if target not in (0, 0.55, 1) or not amount.is_finite() or amount <= 0:
                raise ValueError("Invalid exposure or wealth")
            ref = baseline[day]
            changed = Decimal(str(target)) != Decimal(ref["next_target"])
            if scenario == "base" and (changed or abs(Decimal(ref["simulated_usd"]) - amount) > Decimal("0.000001")):
                raise ValueError("Reconstruction no longer matches baseline")
            different += changed
            db.execute("INSERT INTO simulation VALUES (?,?,?,?)", (scenario, day, str(target), str(amount)))
        if different != summary["counts"]["changed_target"] or abs(float(amount) - summary["end"]) > 0.0001:
            raise ValueError("Scenario summary mismatch")


def load(db: sqlite3.Connection, root: Path, pins: dict, days: list[str]):
    ref = "reconstruction-corrected/"
    study = pins["study"] + "/"
    if not re.fullmatch(r"[\w-]+/", study):
        raise ValueError("Invalid study directory")
    receipt = json.loads(_read(db, root, ref + "receipt.json", pins["simulation"]))
    review = json.loads(_read(db, root, study + "review-receipt.json", pins["review"]))
    if (receipt["eligible_for_checkpoint"] is not False or receipt["eligible_for_orders"] is not False
            or review["valid_for_trading"] is not False or review["strict_history_verified"] is not False
            or review["ref_sha256"] != pins["simulation"] or receipt["inputs"]["archive"] != pins["manifest"]
            or receipt["directory_sha256"] != pins["nasdaq"] or receipt["wayback_sha256"] != pins["wayback"]):
        raise ValueError("Unrelated study or incorrect authority")
    original = {k: _read(db, root, ref + k, v) for k, v in receipt["files"].items()}
    rows = list(_table(original["sessions.csv"]))
    if [row["simulation_date"] for row in rows] != days:
        raise ValueError("Baseline dates missing, repeated or out of order")
    baseline = {row["simulation_date"]: row for row in rows}
    phase = "late-causality"
    cases = {k: _read(db, root, study + phase + "/" + k, v)
             for k, v in review["assessed"][phase].items()}
    scenarios = json.loads(cases["results.json"])
    if scenarios["study_receipt_sha256"] != pins["simulation"]:
        raise ValueError("Unrelated scenarios")
    offers = json.loads(cases["admissions.json"])["offers"]
    _paths(db, days, list(_table(cases["daily.csv"])), scenarios, baseline, offers)
    db.execute("""CREATE TABLE holding(
        day TEXT, slot INTEGER, security_id TEXT, label TEXT, units TEXT, PRIMARY KEY(day,slot))""")
    db.executemany("INSERT INTO holding VALUES (?,?,?,?,?)", (
        (r["simulation_date"], r["slot"], r["archive_id"], r["label"], r["model_units"])
        for r in _table(original["lots.csv"])
    ))
    screen = json.loads(_read(db, root, study + "admission-screen/screen.json", review["admission_sha256"]))
    db.execute("""CREATE TABLE candidate(
        ticker TEXT PRIMARY KEY, security_id TEXT, prior_issuer TEXT, prior_class TEXT,
        last_class_day TEXT, first_screen TEXT, price_bridge INTEGER)""")
    db.executemany("INSERT INTO candidate VALUES (?,?,?,?,?,?,?)", (
        (ticker, values[0], values[1], values[4], values[3], values[7][0], values[2])
        for ticker, values in screen.items()
    ))
    db.execute("CREATE TABLE hypothesis(scenario TEXT,ticker TEXT REFERENCES candidate(ticker),PRIMARY KEY(scenario,ticker))")
    db.executemany("INSERT INTO hypothesis VALUES (?,?)",
                   ((case, ticker) for case, tickers in offers.items() for ticker in tickers))
    db.execute("""CREATE TABLE event(source_name TEXT,kind TEXT,event_id TEXT,ticker TEXT,
                 event_day TEXT,detail TEXT)""")
    declared = "retrospective/declared.json.gz"
    _events(db, declared, _read(db, root, declared, receipt["inputs"]["announced"]))
    _prices(db, root, [
        ("retrospective/market-index.json.gz", receipt["inputs"]["market"]),
        ("classification-overlay/market-index.json.gz", receipt["supplement_index"]),
        ("retrospective-listing-review/checks.json", review["quote_index"]),
    ])
