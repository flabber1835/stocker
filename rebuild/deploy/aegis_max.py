"""Run the isolated Aegis Max research controller. No production or broker imports."""

import argparse
import csv
from dataclasses import asdict
from datetime import date
import gzip
from hashlib import sha256
import io
import json
from math import isclose
from pathlib import Path
import sys
from zipfile import ZipFile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stocker_batch import aegis_max as am
from stocker_batch.json_fields import unique_keys

FROZEN = "dd88abd3daf62e0025ad9c7d33f8086e0c27269abcfd7e8dfa947dcecd414069"
BOUNDARY = date(2026, 12, 24)
FIELDS = ("op", "nav", "gap", "safe", "dam", "green", "stops", "spy", "vol", "l20", "l40")


def rows(z, key):
    data = z.read(key)
    if key.endswith(".gz"):
        data = gzip.decompress(data)
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def checked(snapshot):
    data = snapshot.read_bytes()
    if sha256(data).hexdigest() != FROZEN:
        raise ValueError("Unrecognized Aegis Max research baseline")
    with ZipFile(io.BytesIO(data)) as z:
        books = json.loads(gzip.decompress(z.read("books/paths.json.gz")), object_pairs_hook=unique_keys)
        policy = rows(z, "books/policy-calendar.csv")
        monthly = {date.fromisoformat(v["start"]) for v in rows(z, "books/roster.csv")
                   if v["family"] == "monthly"}
        expected = [v for v in rows(z, "results/daily.csv.gz")
                    if v["book"] == "main" and v["model"] == "Aegis Plus K60"]
        flags = [v for v in rows(z, "results/flags.csv") if v["roster"] == "K60"]
    main = books[am.START.isoformat()]
    offset = next(i for i, p in enumerate(policy) if p["date"] == am.START.isoformat())
    state = am.Controller(float(p["spy"]) for p in policy[offset - 251:offset])
    started = set()
    if len(main) != 2631 or len(monthly) != 125:
        raise ValueError("Incomplete Aegis Max input")
    for r, p, daily, warning in zip(main, policy[offset:], expected, flags, strict=True):
        session = date.fromisoformat(r["date"])
        helpers = {}
        for h in state.expected(session):
            if h.start not in monthly:
                raise ValueError("Unexpected monthly launch")
            started.add(h.start)
            mark = books[h.start.isoformat()][h.prior]
            if mark["date"] != r["date"]:
                raise ValueError("Helper calendar mismatch")
            helpers[h.start] = am.Marks(op=mark["op"], nav=mark["nav"])
        close = am.Close(session=session, spy_index=float(p["spy"]), rates=p["rate"] == "1",
                         helpers=helpers, **{k: r[k] for k in FIELDS})
        reading = state.advance(close)
        # References are checked after the decision. They never drive the computation.
        verify(reading, p, daily, warning)
    if started != monthly or reading.session != BOUNDARY:
        raise ValueError("Reference cutoff or helper coverage mismatch")
    return state, reading


def verify(result, policy, daily, flags):
    day = result.session.isoformat()
    observed = (result.voters, result.affected, result.gated, result.peer_active, result.warned)
    expected = tuple(int(flags[k]) for k in ("voters", "affected", "gated", "peer_active", "combined"))
    if (not day == policy["date"] == daily["date"] == flags["date"] or observed != expected
            or not isclose(result.target, float(daily["target"]), rel_tol=0, abs_tol=1e-12)
            or not isclose(result.exposure, float(daily["exposure"]), rel_tol=0, abs_tol=1e-12)
            or not isclose(result.level * 100000, float(daily["wealth"]), rel_tol=0, abs_tol=1e-6)):
        raise ValueError(f"Aegis Max parity failure at {day}")


def extend(state, payload, pin):
    if sha256(payload).hexdigest() != pin or not payload:
        raise ValueError("Expected independently pinned close inputs")
    for line in payload.splitlines():
        # Check duplicate keys before parsing strict JSON dates.
        raw = json.loads(line, object_pairs_hook=unique_keys)
        close = am.Close.model_validate_json(line)
        if sorted(raw["helpers"]) != sorted(d.isoformat() for d in close.helpers):
            raise ValueError("Noncanonical launch date")
        last = state.advance(close)
    return last


def run(snapshot, extra=None, pin=None):
    if (extra is None) != (pin is None):
        raise ValueError("Provide both the continuation and its digest")
    state, reading = checked(snapshot)
    if extra is not None:
        reading = extend(state, extra.read_bytes(), pin)
    return dict(strategy="Aegis Max", profile="aegis-max/1", research_only=True,
                trading_enabled=False, snapshot_sha256=FROZEN, continuation_sha256=pin,
                verified_closes=2631, total_closes=state.native.closes, **asdict(reading))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("continuation", type=Path, nargs="?")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    print(json.dumps(run(args.snapshot, args.continuation, args.sha256), default=str, allow_nan=False))
