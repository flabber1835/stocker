"""Publish a read-only, credential-free Aegis Max model projection."""

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import zipfile

if __package__:
    from . import paper_view
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import paper_view


FROZEN = "dd88abd3daf62e0025ad9c7d33f8086e0c27269abcfd7e8dfa947dcecd414069"
SEED = "1c5817910d41e8b297c8769bc11479df14d8ab7b5d9c531c3699fd9c6ab20656"
ACTIONS = "26d45c5469079796d014e07c1a1830ec22a6988f740f0122be71c7612dfa9a3b"
VERSION = "aegis-max-daily/1"
CACHE = "aegis-max-display/2"
MAIN = "2016-07-11"
BOUNDARY = "2026-12-24"
FIRST = "2026-12-28"


def require(ok):
    if not ok:
        raise ValueError("Inconsistent display evidence")


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def publish(path, raw, fence):
    handle, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if not os.path.lexists(fence):
            os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def rows(archive, name):
    with archive.open(name) as f:
        stream = gzip.GzipFile(fileobj=f) if name.endswith(".gz") else f
        with io.TextIOWrapper(stream, encoding="utf-8-sig") as text:
            yield from csv.DictReader(text)


def paths(archive):
    # The hash-pinned archive uses one flat array per book. Decode one at a time.
    with archive.open("books/paths.json.gz") as f, gzip.GzipFile(fileobj=f) as gz:
        require(gz.read(1) == b"{")
        tail = b""
        while block := gz.read(1 << 20):
            *parts, tail = (tail + block).split(b"],")
            for part in parts:
                yield next(iter(json.loads(b"{" + part + b"]}").items()))
        yield next(iter(json.loads(b"{" + tail).items()))


def score(gaps):
    value = sum(gaps)
    scaled = round(value * 100000)
    # The warning and amber boundaries are strict, even within rounding error.
    if value < -.02:
        return min(-2001, scaled)
    if value < -.015:
        return min(-1501, max(-2000, scaled))
    return max(-1500, scaled)


def frame(day, voters, affected):
    ordered = sorted(voters)
    require(len(ordered) == 60 and [n for n, _ in ordered] == list(range(ordered[0][0], ordered[0][0] + 60)))
    scores = [v for _, v in ordered]
    require(sum(v < -2000 for v in scores) == affected)
    return dict(date=day, first=ordered[0][0], affected=affected, scores=scores)


def risk(peer, rates, warned, gates):
    # The peer latch can outlive the visible eight rings, including days with no votes.
    require(len(gates) == 20 and all(type(x) is bool for x in (*gates, rates))
            and peer is any(gates) and warned is (peer or rates))
    return dict(peer=peer, rates=rates, warned=warned)


def boundary(archive, sessions):
    starts = sorted(r["start"] for r in rows(archive, "books/roster.csv") if r["family"] == "monthly")
    flags = {r["date"]: r for r in rows(archive, "results/flags.csv")
             if r["case"] == "reviewed" and r["roster"] == "K60"}
    frames = {s: [] for s in sessions[-16:]}
    helpers = {}
    for start, values in paths(archive):
        if start not in starts:
            continue
        index = starts.index(start)
        require(values[-1]["date"] == BOUNDARY)
        gaps = []
        for k in range(max(0, len(values) - 20), len(values)):
            row = values[k]
            gap = row["op"] / (values[k - 1]["nav"] if k else 50000) - 1
            gaps = [*gaps[-4:], gap]
            if k >= 60 and row["date"] in frames:
                frames[row["date"]].append((index, score(gaps)))
        helpers[start] = dict(index=index, count=len(values), nav=values[-1]["nav"], gaps=gaps)
    require(set(helpers) == set(starts) and all(flags[d]["voters"] == "60" for d in frames))
    days = [frame(d, sorted(v)[-60:], int(flags[d]["affected"])) for d, v in frames.items()]
    last = flags[BOUNDARY]
    gates = [bool(int(flags[d]["gated"])) for d in sessions[-20:]]
    signal = risk(*(bool(int(last[k])) for k in ("peer_active", "rates", "combined")), gates)
    return days, keep(helpers), gates, signal


def keep(helpers):
    ready = sorted(k for k, h in helpers.items() if h["count"] >= 60)
    return {k: h for k, h in helpers.items() if h["count"] < 60 or k in ready[-60:]}


def advance(helpers, previous, row):
    day = row["session"]
    marks = row["close"]["helpers"]
    if previous[:7] != day[:7]:
        index = max(h["index"] for h in helpers.values()) + 1
        helpers[day] = dict(index=index, count=0, nav=50000, gaps=[])
        require(marks[day]["op"] == marks[day]["nav"] == 50000)
    require(marks.keys() == helpers.keys())
    votes = {}
    for key, h in helpers.items():
        mark = marks[key]
        require(all(math.isfinite(mark[k]) and mark[k] > 0 for k in ("op", "nav")))
        gaps = [*h["gaps"][-4:], mark["op"] / h["nav"] - 1]
        if h["count"] >= 60:
            votes[key] = (h["index"], score(gaps))
        h.update(gaps=gaps, nav=mark["nav"], count=h["count"] + 1)
    require(row["ballot"].keys() == votes.keys())
    require(all(row["ballot"][k] is (v < -2000) for k, (_, v) in votes.items()))
    return frame(day, votes.values(), row["decision"]["affected"]), keep(helpers)


def symbol(value):
    require(re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", value))
    return value


def changes(day, previous, current, symbols, omit=()):
    result = []
    for sid in sorted(set(previous) | set(current)):
        delta = Decimal(current.get(sid, "0")) - Decimal(previous.get(sid, "0"))
        if not delta or sid in omit or sid not in symbols:
            continue
        require(delta.is_finite())
        result.append(dict(day=day, symbol=symbol(symbols[sid]), side="BUY" if delta > 0 else "SELL",
                           shares=format(abs(delta).normalize(), "f")))
    return result


def update_activity(day, previous, current, symbols, omit, recent, gap):
    rows = changes(day, previous, current, symbols, omit)
    changed = sum(Decimal(previous.get(sid, "0")) != Decimal(current.get(sid, "0"))
                  for sid in previous.keys() | current.keys())
    if len(rows) < changed:
        gap = day
    recent = (rows + recent)[:60]
    if gap and len(recent) == 60 and recent[-1]["day"] > gap:
        gap = None
    return recent, gap


def activity(archive, sessions):
    import numpy as np

    # Use only the final 30 closes, skipping any non-cash corporate-action day.
    symbols = {r["sid"]: r["ticker"] for r in rows(archive, "inputs/symbols.csv")}
    skip = {r["session"] for r in rows(archive, "books/events.csv.gz")
            if r["start"] == MAIN and r["kind"] != "deferred_dividend"}
    held, qty = [np.load(io.BytesIO(archive.read(f"books/{name}.npz")))[MAIN][-31:]
                 for name in ("held", "qty")]
    recent = []
    gap = None
    previous = None
    for d, ids, shares in zip(sessions[-31:], held, qty, strict=True):
        current = {str(s): str(float(q)) for s, q in zip(ids, shares) if s}
        if previous is not None:
            omit = previous.keys() | current.keys() if d in skip else ()
            recent, gap = update_activity(d, previous, current, symbols, omit, recent, gap)
        previous = current
    return recent, previous, gap


def frozen(root):
    path = root / "aegis-max" / "Testudo-v7-reviewed-20261224.zip"
    with path.open("rb") as raw:
        require(hashlib.file_digest(raw, "sha256").hexdigest() == FROZEN)
        with zipfile.ZipFile(raw) as archive:
            sessions = archive.read("books/sessions.txt").decode().splitlines()
            require(sessions[-1] == BOUNDARY)
            days, helpers, gates, signal = boundary(archive, sessions)
            recent, positions, gap = activity(archive, sessions)
            reading, = [r for r in rows(archive, "results/daily.csv.gz") if r["date"] == BOUNDARY
                        and r["case"] == "reviewed" and r["book"] == "main" and r["model"] == "Aegis Plus K60"]
    return dict(days=days, helpers=helpers, activity=recent, positions=positions, activityGap=gap,
                gates=gates, risk=signal,
                target=float(reading["target"]), exposure=float(reading["exposure"]))


def slots(book, assets, target, exposure, band=None):
    result = [dict(symbol=None, action="-", cooldown=0) for _ in range(20)]

    def set_slot(item, action, cooldown=0):
        i = item["slot"]
        require(type(i) is int and 0 <= i < 20 and result[i]["action"] == "-")
        ticker = None if cooldown else symbol(assets[item["security_id"]]["ticker"])
        result[i] = dict(symbol=ticker, action=action, cooldown=cooldown)

    intent = "ADD" if target > exposure else "TRIM" if target < exposure else "HOLD"
    rebalance = {}
    if band and target:
        # Match the shadow band's closing comparison. Only the subsequent
        # opening can establish the proceeds available to fund the additions.
        weights = band["weights"]
        require(band["order"] == [item["security_id"] for item in book["holdings"]]
                and len(weights) == len(band["order"]) >= 2 and all(0 < w <= 1 for w in weights))
        mean = sum(weights) / len(weights)
        for item, weight in zip(book["holdings"], weights, strict=True):
            if target != exposure:
                rebalance[item["slot"]] = "-"
            else:
                rebalance[item["slot"]] = "TRIM" if weight > mean else "ADD" if weight < mean else "HOLD"
    for item in book["holdings"]:
        action = rebalance.get(item["slot"], intent)
        set_slot(item, "CLOSE" if item["exit_reason"] is not None else action)
    for item in book["entries"]:
        set_slot(item, "OPEN")
    for item in book["cooling"]:
        require(type(item["age"]) is int and 0 <= item["age"] < 21)
        set_slot(item, "COOL", 21 - item["age"])
    return result


def checkpoint(root, revision, tip, lineage):
    if tip is None:
        packed = (root / ("max-" + revision) / "seed.json.gz").read_bytes()
        require(digest(packed) == SEED)
        return json.loads(gzip.decompress(packed))
    data = (root / "max-state/latest.gz").read_bytes()
    require(data[:64] == lineage.encode())
    raw = gzip.decompress(data[64:])
    require(digest(raw) == tip["checkpoint"])
    return json.loads(raw)


def positions(triples):
    """Separate episodes can receive the same security in a conversion."""
    result, seen, shared = {}, set(), set()
    for slot, sid, qty in triples:
        require(type(slot) is int and 0 <= slot < 20 and slot not in seen)
        require(isinstance(sid, str) and sid and isinstance(qty, str)
                and Decimal(qty).is_finite() and Decimal(qty) > 0)
        seen.add(slot)
        if sid in result:
            shared.add(sid)
            with localcontext() as ctx:
                ctx.prec = 64
                qty = str(Decimal(result[sid]) + Decimal(qty))
        result[sid] = qty
    return result, shared


def projection(root, baseline, prior):
    work = root / "max-state"
    pins = json.loads((work / "identity.json").read_bytes())
    require(pins["seed"] == SEED and pins["actions"] == ACTIONS and re.fullmatch("[a-f0-9]{40}", pins["revision"]))
    status = json.loads((work / "status.json").read_bytes())
    lineage = digest(encode([VERSION, FROZEN, SEED, ACTIONS]))
    session, opening = BOUNDARY, FIRST
    target, exposure = baseline["target"], baseline["exposure"]
    days, helpers = baseline["days"], baseline["helpers"]
    gates, signal = baseline["gates"], baseline["risk"]
    history = sorted((work / "history").glob("*.json"))
    require(len(history) == status["days"] and status["profile"] == VERSION and status["voters"] == 60
            and status["trading_enabled"] is False)
    # Read and verify every link. Only keep post-cache changes until mapping to tickers.
    tip = None
    pending = []
    previous = prior["positions"] if prior else baseline["positions"]
    shared = set()
    recent = prior["activity"] if prior else baseline["activity"]
    gap = (prior or baseline)["activityGap"]
    since = prior["session"] if prior else BOUNDARY
    if since == session and prior:
        require(prior["lineage"] == lineage)
    for path in history:
        raw = path.read_bytes()
        tip = json.loads(raw)
        decision = tip["decision"]
        require(tip["version"] == VERSION and tip["previous"] == lineage and path.name == opening + ".json"
                and tip["session"] == tip["close"]["session"] == decision["session"] == opening
                and decision["voters"] == 60 and decision["exposure"] == target)
        frame_day, helpers = advance(helpers, session, tip)
        gates = [*gates[-19:], decision["gated"]]
        rates = tip["close"]["rates"]
        require((not decision["gated"] or frame_day["affected"] >= 40)
                and type(tip["rise_bp"]) is int and rates is (tip["rise_bp"] >= 75))
        signal = risk(decision["peer_active"], rates, decision["warned"], gates)
        days = [*days[-15:], frame_day]
        session, opening = opening, decision["next_open"]
        require(date.fromisoformat(opening).isoformat() == opening and opening > session)
        target, exposure = decision["target"], decision["exposure"]
        require(0 <= target <= 1)
        lineage = digest(raw)
        if session == since:
            require(prior["lineage"] == lineage)
            saved, shared = positions(tip["positions"][MAIN])
            require(saved == previous)
        if session > since:
            pending.append((session, *positions(tip["positions"][MAIN])))
    require(status["session"] == session and status["next_open"] == opening and status["lineage"] == lineage
            and status["target"] == target and (since == BOUNDARY or since in [p.stem for p in history]))
    state = checkpoint(root, pins["revision"], tip, lineage)
    book = state["books"][MAIN]["book"]
    require(state["session"] == book["session"] == session)
    assets = {v["sid"]: v for v in state["assets"].values()}
    require(len(assets) == len(state["assets"]))
    triples = [[h["slot"], h["security_id"], h["shares"]] for h in book["holdings"]]
    if tip:
        require(tip["positions"][MAIN] == triples)
    else:
        require({k: float(q) for k, q in positions(triples)[0].items()} ==
                {k: float(q) for k, q in baseline["positions"].items()})
    # Only confirmed continuous security IDs with unchanged split scale can
    # produce a resize. Omit ambiguous exits and resizes during a cold catch-up.
    previous_assets = prior["assets"] if prior else {}
    symbols = {sid: x["ticker"] for sid, x in assets.items()}
    for day, current, repeated in pending:
        omit = {sid for sid in previous if sid not in previous_assets or sid not in assets
                or previous_assets[sid] != [assets[sid]["ticker"], assets[sid]["scale"]]}
        omit.update(shared | repeated)
        if previous.keys() - assets.keys():
            # A vanished source may deliver stock. Never infer a purchase from that increase.
            omit.update(sid for sid, qty in current.items() if Decimal(qty) > Decimal(previous.get(sid, "0")))
        recent, gap = update_activity(day, previous, current, symbols, omit, recent, gap)
        previous, shared = current, repeated
    require(json.loads((work / "status.json").read_bytes()) == status)
    observed = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    band = state["books"][MAIN].get("band")
    rebalance = "none"
    if band and target:
        rebalance = "resizeConflict" if target != exposure else "band"
    warnings = state.get("input_warnings", {})
    names = {"AEGIS_ACTION_REVIEW": "actions", "AEGIS_ISSUER_UNRESOLVED": "issuers",
             "AEGIS_CUSIP_MISSING": "cusips"}
    reviews = dict(actions=0, issuers=0, cusips=0, other=0)
    for kind, values in warnings.items():
        require(type(values) is list)
        reviews[names.get(kind, "other")] += len(values)
    review = os.path.lexists(work / "ATTENTION") or rebalance == "resizeConflict"
    display = dict(session=session, nextOpen=opening, target=target, attention=review,
                   risk=signal, activityGap=gap, rebalance=rebalance, reviews=reviews,
                   observed=observed, days=days, slots=slots(book, assets, target, exposure, band), activity=recent)
    cursor = dict(session=session, lineage=lineage, positions=positions(triples)[0], activity=recent, activityGap=gap,
                  assets={sid: [assets[sid]["ticker"], assets[sid]["scale"]] for _, sid, _ in triples})
    return display, cursor


def main(root, cache, output):
    fence = root.parent / "max-switch.pending"
    if os.name != "posix":
        return _refresh(root, cache, output, fence)
    import fcntl
    fd = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        _refresh(root, cache, output, fence)
    finally:
        os.close(fd)


def _refresh(root, cache, output, fence):
    if os.path.lexists(fence):
        return
    require(cache.resolve() != output.resolve() and not cache.is_symlink() and not output.is_symlink())
    for p in (cache, output):
        require(not any(p.resolve().is_relative_to((root / d).resolve())
                        for d in ("max-state", "aegis-max")) and
                not any(p.resolve().is_relative_to(d.resolve()) for d in root.glob("max-*")))
    baseline = prior = None
    if cache.exists():
        raw = cache.read_bytes()
        require(raw[:64] == digest(raw[64:]).encode())
        saved = json.loads(raw[64:])
        require(saved["frozen"] == FROZEN)
        if (saved.get("schema"), saved.get("seed"), saved.get("actions")) == (CACHE, SEED, ACTIONS):
            baseline, prior = saved["baseline"], saved["cursor"]
    if baseline is None:
        baseline, prior = frozen(root), None
    # The rolling projection advances helper state. Preserve the frozen boundary.
    display, cursor = projection(root, json.loads(encode(baseline)), prior)
    if os.path.lexists(fence):
        return
    if cursor != prior:
        raw = encode(dict(schema=CACHE, seed=SEED, actions=ACTIONS, frozen=FROZEN,
                          baseline=baseline, cursor=cursor))
        publish(cache, digest(raw).encode() + raw, fence)
    # Model changes belong to replay only. They are never evidence that the account traded.
    del display["activity"], display["activityGap"]
    display["paper"] = paper_view.merge(root.parent, display, cursor["lineage"], datetime.now(timezone.utc))
    publish(output, encode(display), fence)


if __name__ == "__main__":
    os.umask(0o077)
    main(*(Path(arg) for arg in sys.argv[1:]))
