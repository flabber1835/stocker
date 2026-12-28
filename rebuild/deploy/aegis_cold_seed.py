"""Assemble the first daily input from a newly simulated, frozen v7 boundary."""

import gzip
import json
from math import isclose, isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from deploy import aegis_daily as daily, aegis_max
from stocker_batch import aegis_books as books, aegis_journal as log, aegis_market, ranking
from stocker_batch import testudo, testudo_roll
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys

SEED = "1c5817910d41e8b297c8769bc11479df14d8ab7b5d9c531c3699fd9c6ab20656"
RAW = "889d3fa7567cde5bb90dca69524eba467a2a404a29264ae713147b4fa129b37e"
ACTIONS = "26d45c5469079796d014e07c1a1830ec22a6988f740f0122be71c7612dfa9a3b"
IDENTIFIERS = "dbd80a7ab7f935a0b3e91a842d1b056ce49a4e9a61f625a930bed2f144e8652f"


def _load(path, limit):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= limit)
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as f:
            raw = f.read(limit + 1)
    else:
        raw = path.read_bytes()
    require(len(raw) <= limit)
    return json.loads(raw, object_pairs_hook=unique_keys)


def _cutoff(db):
    """Only identifiers and action terms cross from the independent Testudo source."""
    require(db.autocommit and db.read_only is True
            and db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    identity = json.loads(log.read(daily.RESEARCH / "shadow-2016/identity.json"), object_pairs_hook=unique_keys)
    saved = testudo_roll.read(db, origin=identity["origin"], candidate=identity["candidate"], compact=True)
    require(saved.tip.state.portfolio.book.session == daily.FIRST and log.digest(saved.boundary) == ACTIONS)
    links = testudo_roll._LINKS.validate_json(saved.links)
    codes = {str(k): (v.asset.ticker, v.cusip) for k, v in links.items() if v.cusip}
    return log.encode(dict(sorted(codes.items()))), saved.boundary


def capture(root, db):
    """Export the market evidence before the separate Testudo journal rolls forward."""
    require(root.is_absolute() and root.parent.resolve(strict=True) == root.parent
            and root.parent.stat().st_uid == os.getuid() and root.parent.stat().st_mode == 0o40700
            and not os.path.lexists(root))
    codes, actions = _cutoff(db)
    require(log.digest(codes) == IDENTIFIERS)
    with TemporaryDirectory(dir=root.parent) as temp:
        stage = Path(temp) / "source"
        stage.mkdir(mode=0o700)
        log.write(stage / "identifiers.json", codes)
        log.write(stage / "initial-actions.json", actions)
        require(not os.path.lexists(root))
        stage.rename(root)
    return dict(identifiers=log.digest(codes), actions=log.digest(actions))


def _pack(state):
    payload = {k: v for k, v in state.items() if k != "books"}
    payload["books"] = {k: v.model_dump(mode="json") for k, v in state["books"].items()}
    # The pinned serializer included empty pending-rights arrays. Newer
    # serializers omit them. Never discard an outstanding right to match bytes.
    for key, portfolio in state["books"].items():
        require(not portfolio.book.pending)
        payload["books"][key]["book"]["pending"] = []
    raw = log.encode(payload)
    require(log.digest(raw) == RAW)
    # Preserve the 2016 epoch release's Windows gzip OS byte on Linux as well.
    data = gzip.compress(raw, compresslevel=4, mtime=0)
    data = data[:9] + b"\x0a" + data[10:]
    require(log.digest(data) == SEED and gzip.decompress(data) == raw)
    return data


def build(epoch: Path, snapshot: Path, evidence: Path):
    """The published digests are comparisons only. Never read the running seed."""
    require(epoch.resolve(strict=True) == epoch and epoch.is_dir())
    state = _load(epoch / "boundary.json", 4 << 20)
    require(state["profile"] == "aegis-daily/1" and state["session"] == str(daily.FIRST)
            and state["release"] == aegis_max.FROZEN and len(state["books"]) == 63)
    state["assets"] = _load(epoch / "assets.json.gz", 64 << 20)
    expected = _load(epoch / "ranks.json", 2 << 20)
    require(len(state["assets"]) == 5888 and len(expected) == 1972)
    state["books"] = {k: testudo.Portfolio.model_validate_json(log.encode(v)) for k, v in state["books"].items()}
    controller, reading = aegis_max.checked(snapshot)
    with ZipFile(snapshot) as z:
        raw = aegis_max.rows(z, "inputs/benchmark-raw.csv")
    state["spy"] = [float(t["spy_level"]) for t in raw[-253:]]
    state["context"] = aegis_market.seed(raw).model_dump(mode="json")
    require(evidence.resolve(strict=True) == evidence and evidence.stat().st_mode == 0o40700
            and evidence.stat().st_uid == os.getuid())
    raw_codes = log.read(evidence / "identifiers.json")
    actions = log.read(evidence / "initial-actions.json")
    require(log.digest(actions) == ACTIONS and log.digest(raw_codes) == IDENTIFIERS)
    codes = json.loads(raw_codes, object_pairs_hook=unique_keys)
    for key, row in state["assets"].items():
        # Independent of the historical adapter and the candidate seed hash.
        price, scale, last = row["raw"], row["scale"], row["closes"][-1]
        require(all(type(v) in (int, float) and isfinite(v) and v > 0 for v in (price, scale, last))
                and isclose(price * scale, last, rel_tol=1e-12))
        require("cusip" not in row)
        if key in codes:
            ticker, code = codes[key]
            require(row["ticker"] == ticker)
            row["cusip"] = code
    require(sum("cusip" in v for v in state["assets"].values()) == 862)
    books.validate(state, controller)
    rows = books.ranked(state["assets"], reading.session)
    require(rows.keys() == expected.keys()
            and all(abs(value.signals.score - expected[k][2]) < 1e-9 for k, value in rows.items())
            and ranking.durable_leadership(rows) == state["books"][books.MAIN].book.history[-1].order)
    return _pack(state), actions
