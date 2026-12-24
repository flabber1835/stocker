"""Private inputs for a single pinned historical study. No deployment entry point."""

from collections import defaultdict
from datetime import date, timedelta
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import sha256
from pathlib import Path
import time

from stocker_batch import alpaca_paper, postgres, rc1_actions, rc1_evidence, rc1_history
from stocker_batch import rc1_cold_start as cold, rc1_formation as formation
from stocker_batch import rc1_formation_inputs as inputs, rc1_reference, rc1_prices
from stocker_batch import rc1_formation_dividends as dividends, rc1_formation_leaders as leaders
from stocker_batch.planning import closing_calendar
from stocker_batch.ranking import MINIMUM_LEADERS

LAST = date(2026, 12, 17)
LEGACY = "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
REBUILD = "0fc10ff34c878606029ac0ff3247dce6c27fe6d1"


def axis():
    cal = closing_calendar(LAST)
    days = tuple(cal.sessions_in_range("2025-02-06", LAST).date)
    if len(days) != 469 or days[299] != date(2026, 4, 17) or days[425] != date(2026, 10, 16):
        raise inputs.invalid()
    return days, cal.session_close(LAST).to_pydatetime()


def _request(root, online):
    if (root / "request.json").exists() or (root / cold.REPORT).exists():
        raise inputs.invalid()
    request = dict(study="shared-469-v1", legacy=LEGACY, rebuild=REBUILD, capital="50000",
                   session=str(LAST), start=sha256((root / "start.gz").read_bytes()).hexdigest())
    inputs.freeze(root / "paired.json", postgres.canonical_json(request), online)


def directory(root: Path, client, mapper, *, resume=False):
    if client is None or mapper is None:
        raise inputs.invalid()
    universe = inputs.directory(root, LAST, client, resume=resume)
    with cold._locked(root):
        if (root / cold.SEAL).exists():
            raise inputs.invalid()
        _request(root, True)
        for subdir in ("classifications", "actions", "contracts", "reference", "event-links", "quotes"):
            (root / subdir).mkdir(mode=0o700, exist_ok=True)
        return inputs.classify(root, universe, mapper)


def _benchmarks(market, days, close):
    result = {}
    for symbol in ("SPY", "BIL"):
        result[symbol] = {}
        for kind in ("raw", "split", "all"):
            bars = market.historical_rows({symbol}, days, kind, close)[symbol]
            if bars.keys() != set(days):
                raise inputs.invalid()
            for row in bars.values():
                for field in ("o", "c"):
                    inputs.api.positive_bar_value(row, field, "benchmark", symbol)
            result[symbol][kind] = bars
    return result


def _proposed(group, reader, evidence, cutoff):
    dates, conflicts, distributions = evidence
    proposed = {}
    for name in sorted(group.keys() - conflicts):
        first = dates.get(name)
        if not first or first > cutoff:
            prior = next((rows[name] for rows in distributions if name in rows), None)
            if prior and (not first or prior[1] < first):
                code, ex = prior
                record = reader.read(alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + code, None)
                if rc1_evidence.matches(record, group[name], code):
                    first = ex
                elif record is not None:
                    continue
        if first:
            proposed[name] = first
    return proposed


def _groups(root, universe, wait_seconds):
    # A classification file is published atomically. Use only complete groups.
    deadline = time.monotonic() + wait_seconds
    stream = inputs.batches(root, universe)
    for offset in range(0, len(universe), 200):
        last = (min(offset + 200, len(universe)) - 1) // 10
        while not (root / "classifications" / f"{last:04d}.gz").exists():
            if time.monotonic() >= deadline:
                raise inputs.invalid()
            time.sleep(5)
        yield next(stream)


def _confirmed(root, universe, days, close, evidence, source, client, wait_seconds):
    reader = rc1_reference.Reader(root / "reference", LAST, source, client)
    for index, group in _groups(root, universe, wait_seconds):
        proposed = _proposed(group, reader, evidence, days[48])
        accepted = rc1_reference.confirmed(reader, days, group, proposed, close + timedelta(minutes=5))
        record = dict(eligible=len(group), proposed=len(proposed),
                      accepted={k: str(v) for k, v in accepted.items()}, receipt=reader.digest.hexdigest())
        inputs.freeze(root / f"batch-{index:03d}.json", postgres.canonical_json(record), source is not None)
        yield index, group, accepted


def _prices(market, days, close, group, accepted):
    if not accepted:
        return
    raw = market.historical_rows(set(accepted), days, "raw", close)
    split = market.historical_rows(set(accepted), days, "split", close)
    for name, first in sorted(accepted.items()):
        # Equal date sets can still omit the same session in both price domains.
        try:
            required = days[days.index(first):]
            literal = {d: raw[name][d] for d in required}
            adjusted = {d: split[name][d] for d in required}
        except (KeyError, ValueError):
            raise rc1_prices._invalid() from None
        series = rc1_prices._quotes(name, days, literal, adjusted)
        opens = {
            d: (inputs.api.positive_bar_value(literal[d], "o", "raw open", name),
                inputs.api.positive_bar_value(adjusted[d], "o", "split open", name))
            for d in required
        }
        yield str(group[name].asset_id), formation.Stock(group[name], first, series.bars, opens)


def _event_codes(actions, days):
    result = defaultdict(set)
    for kind in ("cash_dividends", "forward_splits", "reverse_splits"):
        for event in actions.groups.get(kind, ()):
            ex = event.get("ex_date")
            if ex and str(days[300]) <= ex <= str(days[-1]):
                code = event.get("old_cusip" if kind == "reverse_splits" else "cusip")
                if rc1_evidence.valid_cusip(code):
                    result[event["symbol"]].add(code)
    return result


def _panel(root, universe, source=None, client=None, *, wait_seconds=0, progress=None):
    days, close = axis()
    actions = rc1_actions.capture(root / "actions", source, days[0], LAST)
    market = inputs.Bars(root, LAST, source)
    benchmarks = _benchmarks(market, days, close)
    evidence = inputs.identifiers(root, days[:426], universe, actions, source)
    codes = _event_codes(actions, days)
    links = rc1_reference.Reader(root / "event-links", LAST, source, client)
    stocks, verified = {}, {}
    for index, group, accepted in _confirmed(root, universe, days, close, evidence, source, client, wait_seconds):
        if verified.keys() & accepted.keys():
            raise inputs.invalid()
        verified.update(accepted)
        stocks.update(_prices(market, days, close, group, accepted))
        if source is not None:
            for name in sorted(accepted.keys() & codes.keys()):
                for code in sorted(codes[name]):
                    links.read(alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + code, None)
        if progress:
            progress(index + 1, len(stocks))
    if len(stocks) != len(verified) or sum(d <= days[133] for d in verified.values()) < MINIMUM_LEADERS:
        raise inputs.invalid()
    inputs.freeze(root / "price-proof", market.reader.digest.hexdigest().encode(), source is not None)
    events = formation._distributions(root, days, universe, actions.groups, verified, source, client)
    foreign = dividends.capture(root, days, close, stocks, events, source)
    special = dividends.capture(root, days, close, stocks, events, source, domestic_special=True)
    spy = {day: float(row["c"]) for day, row in benchmarks["SPY"]["all"].items()}
    result = formation.Panel(days, spy, stocks, rc1_history.action_index(actions.groups), events, foreign,
                             special, bill=benchmarks["BIL"]["raw"][LAST]["c"])
    result.continuing.update(leaders.capture(root, result, actions.groups, source, client))
    return result, benchmarks


def collect(root: Path, client, source, *, wait_seconds=0, progress=None):
    inputs.private(root)
    with (root / "start.gz").open("rb") as lock:
        flock(lock, LOCK_EX | LOCK_NB)
        return _collect(root, client, source, wait_seconds, progress)


def _collect(root, client, source, wait_seconds, progress):
    if client is None or source is None or (root / cold.SEAL).exists():
        raise inputs.invalid()
    universe = inputs.directory(root, LAST, client, resume=True)
    _request(root, False)
    # The classifier may still hold the directory lock. Only the collector
    # writes the other groups. Wait for the classifier before sealing.
    panel, _ = _panel(root, universe, source, client, wait_seconds=wait_seconds, progress=progress)
    with cold._locked(root):
        counts = inputs.classify(root, universe, None)
        if inputs.active(client) != universe:
            raise ValueError("Directory changed during acquisition")
        return dict(stocks=len(panel.stocks), digest=cold._receipt(root, online=True), classifications=counts)


def offline(root: Path, digest: str):
    with cold._locked(root):
        if cold._receipt(root) != digest:
            raise inputs.invalid()
        _request(root, False)
        universe = inputs.directory(root, LAST, None, resume=True)
        inputs.classify(root, universe, None)
        panel, benchmark = _panel(root, universe)
        if cold._receipt(root) != digest:
            raise inputs.invalid()
        return panel, benchmark
