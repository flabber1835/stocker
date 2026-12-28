"""Rebuild the reviewed epoch with its original offline strategy and data adapters."""

import argparse
import csv
import gzip
from hashlib import file_digest
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import zipfile


FROZEN = "dd88abd3daf62e0025ad9c7d33f8086e0c27269abcfd7e8dfa947dcecd414069"
REVISION = "0a1c5525d8064d311d4073591555d73a1a1dcf32"
ARCHIVE = "Testudo-v7-reviewed-20261224.zip"


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as src:
        return file_digest(src, "sha256").hexdigest()


def verify(roots, archive):
    """Use relocated roots with the original immutable source manifest."""
    require(digest(archive) == FROZEN, "wrong frozen portfolio archive")
    with zipfile.ZipFile(archive) as snapshot:
        sources = json.loads(snapshot.read("sources.json"))
    for key in sources["must_remain_absent"]:
        tag, path = key.split("/", 1)
        require(not os.path.lexists(roots[tag] / path), f"unapproved override {key}")
    for key, item in sources["files"].items():
        tag, path = key.split("/", 1)
        source = (roots[tag] / path).resolve(strict=True)
        require(source.is_relative_to(roots[tag]) and source.stat().st_size == item["bytes"]
                and digest(source) == item["sha256"], f"source mismatch {key}")
    return len(sources["files"])


def unpack(root, source, folder, names):
    with zipfile.ZipFile(source) as package:
        for name in names:
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(package.read(folder + name))


def adapter(root, roots, repo):
    """Only run the historical adapter from the hash-checked distributions."""
    v6 = root / "released" / "work"
    unpack(v6, roots["research"] / "Testudo-v6-research-overlay.zip", "work/", [
        "base.py", "replay.py", "conditional.py", "supp.py", "depositary.py", "score.py",
        "overlay/additional.csv", "overlay/hdb.csv", "overlay/issuer-overlay.csv", "overlay/later-payables.csv",
        "overlay/more-payments.csv", "overlay/multi-leg.csv", "overlay/playa-alpaca.csv", "overlay/primary-payments.csv",
    ])
    unpack(root, roots["research"] / "Testudo-v7-research-overlay.zip", "work/v7/", [
        "study.py", "pipeline.py", "settlement/ktwo-terms.csv", "eligibility/avta-terms.csv",
        "terms/title-links.csv", "terms/title-ranks.csv", "terms/v7-reviewed.csv",
    ])
    os.environ.update(V5_ROOT=str(roots["v5"]), TESTUDO_REPO=str(repo))
    sys.path.insert(0, str(root))
    import pipeline
    import replay

    require(pipeline.release.REVISION == REVISION and pipeline.W == v6
            and pipeline.I == roots["v5"] / "work/impact", "wrong historical adapter")
    replay.prep()
    return pipeline


def books(snapshot, history, np):
    original = json.loads(gzip.decompress(snapshot.read("books/paths.json.gz")))
    roster = csv.DictReader(io.StringIO(snapshot.read("books/roster.csv").decode("utf-8-sig")))
    candidates = [row["start"] for row in roster if row["family"] == "monthly"]
    active = sorted(day for day in candidates if len(original[day]) >= 60)[-60:]
    warm = sorted(day for day in candidates if len(original[day]) < 60)
    main = history.direct["main"]
    starts = [main, *active, *warm]
    require(len(active) == 60 and len(warm) == 2 and len(set(starts)) == 63, "wrong helper roster")
    model = history.Scenario("mx", ["term7", "avta", "links:title", "v7-reviewed.csv"])
    arms = model.run({d: d for d in starts}, ends=history.limits, compact=True, keep=[], progress=400,
                     peers_only=True, full_paths=starts, raise_errors=True)
    for label, buffer, dtype in (("held", model.positions, "u2"), ("qty", model.quantities, "f8")):
        with np.load(io.BytesIO(snapshot.read("books/" + label + ".npz")), allow_pickle=False) as reference:
            for day in starts:
                actual = np.frombuffer(buffer[day], dtype=dtype).reshape(-1, 20)
                require(np.array_equal(reference[day], actual), f"{label} mismatch for {day}")
    for day, arm in arms.items():
        require(not arm.stop and arm.data[-1]["date"] == history.cal[-1], f"incomplete replay for {day}")
        for actual, expected in zip(arm.data, original[day], strict=True):
            require(all(actual[k] == expected[k] for k in ("date", "op", "nav")), f"valuation mismatch for {day}")
    ids, marks = model.prev
    prices = {str(s): float(v) for s, v in zip(ids, marks, strict=True)}
    lots = {lot.security_id for arm in arms.values()
            for lot in (*arm.portfolio.book.holdings, *arm.portfolio.book.entries)}
    keys = {key for arm in arms.values() for ranking in arm.portfolio.book.history for key in ranking.order}
    owners = {s: dict(ticker=model.name[s], issuer=model.issuer[s], signal=float(model.quote(s)["signal"]),
                      close=float(model.quote(s)["c"])) for s in sorted(keys | lots | prices.keys())
              if model.quote(s) is not None}
    require(prices.keys() | lots <= owners.keys(), "missing closing identity")
    payments = {claim.source: model.defer_dates[claim.source] for arm in arms.values()
                for claim in arm.portfolio.book.claims if claim.source in model.defer_dates}
    data = dict(profile="aegis-daily/1", session=history.cal[-1], release=FROZEN,
                books={s: arm.portfolio.model_dump(mode="json") for s, arm in arms.items()},
                prices=prices, levels=model.index[-41:], stops=list(arms[main].stops)[-19:],
                assets=owners, delayed=payments)
    return model, data, sum(len(arm.data) for arm in arms.values())


def positive(value, np):
    return float(value) if value > 0 and np.isfinite(value) else None


def forward_scale(row, last, np):
    """The historical signal already includes all effective split adjustments."""
    price, signal = positive(row["c"], np), positive(row["signal"], np)
    require(price and signal and positive(last, np) and np.isclose(signal, last, atol=0, rtol=1e-12),
            "missing or inconsistent boundary price")
    scale = positive(signal / price, np)
    require(scale is not None, "invalid forward price units")
    return scale


def panel(model, history, np):
    """Retain 254 closes and raw liquidity across documented listing transitions."""
    path = history.I.parent / "long/enrich/pass4/audit/snapshot-records.csv.gz"
    with gzip.open(path, "rt") as src:
        live = {v["ticker"]: v for v in csv.DictReader(src)
                if v["session"] == history.cal[-1] and v["status"] == "eligible"}
    with (history.I / "metadata.csv").open() as src:
        meta = {v["sid"]: v for v in csv.DictReader(src)}
    raw = np.load(history.I / "input.npy", mmap_mode="r", allow_pickle=False)
    previous = {t: s for day in model.links.values() for s, t in day.items()}
    k = len(history.cal) - 1
    order = np.arange(k - 253, k + 1) % 254
    registry = {}
    for row in model.q:
        sid = str(row["sid"])
        ticker = model.name[sid]
        if ticker not in live:
            continue
        identity = live[ticker]
        closes = model.history_prices[int(sid), order]
        cur, liquidity, seen = sid, [], set()
        while len(liquidity) < 20:
            require(cur not in seen, "listing cycle")
            seen.add(cur)
            entry = meta[cur]
            end = int(entry["stop"])
            bars = raw[max(int(entry["start"]), end - 20):end]
            liquidity = [float(z["c"]) * int(z["volume"]) if np.isfinite(z["c"]) else 0 for z in bars] + liquidity
            if cur not in previous:
                break
            cur = previous[cur]
        asset = identity["asset_id"]
        require(asset not in registry, "duplicate current listing")
        registry[asset] = dict(sid=sid, ticker=ticker, issuer=model.issuer[sid],
                               closes=[positive(v, np) for v in closes], dollars=([0.] * 20 + liquidity)[-20:],
                               scale=forward_scale(row, closes[-1], np),
                               raw=positive(row["c"], np), figi=[identity["composite"], identity["share_class"]])
    ranks = {str(z["sid"]): [float(z[s]) for s in ("mom", "recent", "score")] for z in model.day_rank(k)}
    require(len(registry) == 5888 and len(ranks) == 1972, "unexpected panel shape")
    return registry, ranks


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()


def main():
    require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode, "run with python -IB without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("v5", "research", "repo", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    import numpy as np

    roots = {k: getattr(args, k).resolve(strict=True) for k in ("v5", "research")}
    archive = roots["research"] / ARCHIVE
    out = args.output.absolute()
    require(not os.path.lexists(out) and out.parent.is_dir(), "provide a new output directory")
    count = verify(roots, archive)
    print("Verified", count, "frozen sources", flush=True)
    with TemporaryDirectory(dir=out.parent, prefix=".replay-") as temp:
        folder = Path(temp).resolve()
        history = adapter(folder, roots, args.repo.resolve(strict=True))
        require(history.cal[0] == "2016-01-04" and history.cal[-1] == "2026-12-24", "unexpected epoch")
        with zipfile.ZipFile(archive) as snapshot:
            model, boundary, days = books(snapshot, history, np)
        registry, ranks = panel(model, history, np)
        result = folder / "epoch"
        result.mkdir()
        (result / "boundary.json").write_bytes(encode(boundary))
        (result / "assets.json.gz").write_bytes(gzip.compress(encode(registry), compresslevel=4, mtime=0))
        (result / "ranks.json").write_bytes(encode(ranks))
        report = dict(archive=FROZEN, revision=REVISION, sources=count, sessions=len(history.cal),
                      book_days=days, books=len(boundary["books"]), listings=len(registry), ranks=len(ranks),
                      digests={p.name: digest(p) for p in sorted(result.iterdir())})
        (result / "epoch.json").write_bytes(encode(report))
        require(not os.path.lexists(out), "output directory changed")
        result.rename(out)
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
