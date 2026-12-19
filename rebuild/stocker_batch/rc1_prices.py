"""Acquire the literal SIP inputs for one RC1 rehearsal without broker access."""

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fcntl import LOCK_EX, flock
import gzip
from hashlib import sha256
from pathlib import Path

from .alpaca_data import MarketData, SIP_DELAY, positive_bar_value, symbol_batches
from .paper_orders import valid_paper_symbol
from .paper_price_refresh import publish_bytes
from .planning import Contract, PlanningRefused, Positive, closing_calendar
from .ranking_window import Observation
from .v3_allocation import BILL


class Quotes(Contract):
    bars: tuple[Observation | None, ...]
    raw_open: Positive | None
    signal_open: Positive | None


class Chunk(Contract):
    equities: dict[str, Quotes]
    benchmark: tuple[Positive, ...] = ()


@dataclass(frozen=True)
class Prices:
    sessions: tuple[date, ...]
    equities: dict[str, Quotes]
    spy: dict[date, float]


def _invalid():
    return PlanningRefused("RC1_PRICE_CAPTURE_INVALID", "Check dated SIP coverage and price domains")


def check_opening(raw, signal, bar):
    if bar is None and raw is None and signal is None:
        return
    if not bar or not raw or not signal or not bar.signal_close:
        raise _invalid()
    expected = raw * Decimal(str(bar.signal_close))
    if abs(signal * bar.raw_close - expected) > Decimal("0.001") * expected:
        raise PlanningRefused("RC1_PRICE_BASIS_CONFLICT", "Check the opening and closing adjustment factors")


def volume_of(bar):
    volume = bar.get("v")
    if not isinstance(volume, Decimal) or not volume.is_finite() or volume < 0:
        raise _invalid()
    return float(volume)


def _quotes(symbol, days, raw, split):
    if raw.keys() != split.keys() or (symbol == BILL and len(raw) != len(days)):
        raise _invalid()
    rows = {}
    for day, bar in raw.items():
        close = positive_bar_value(bar, "c", "raw close", symbol)
        signal = positive_bar_value(split[day], "c", "split close", symbol)
        rows[day] = Observation(session=str(day), raw_close=format(close, "f"), signal_close=float(signal),
                                volume=volume_of(bar))
    last = days[-1]

    def opening(source):
        if last in source:
            return format(positive_bar_value(source[last], "o", "opening price", symbol), "f")
        return None

    quotes = Quotes(bars=tuple(rows.get(day) for day in days), raw_open=opening(raw), signal_open=opening(split))
    check_opening(quotes.raw_open, quotes.signal_open, quotes.bars[-1])
    return quotes


def _download(source, batch, days, close):
    if not batch:
        spy = source.historical_rows({"SPY"}, days, "all", close)["SPY"]
        if len(spy) != len(days):
            raise _invalid()
        return Chunk(equities={}, benchmark=tuple(
            format(positive_bar_value(spy[d], "c", "total return close", "SPY"), "f") for d in days))
    raw = source.historical_rows(set(batch), days, "raw", close)
    split = source.historical_rows(set(batch), days, "split", close)
    quotes = {s: _quotes(s, days, raw[s], split[s]) for s in batch}
    if not any(q.bars[-1] for q in quotes.values()):
        raise _invalid()
    return Chunk(equities=quotes)


def _chunk(root, source, batch, days, close):
    scope = f"rc1-sip-1|{days}|{','.join(batch)}".encode()
    path = root / (sha256(scope).hexdigest() + ".gz")
    if path.is_symlink():
        raise _invalid()
    if path.exists():
        frozen = path.read_bytes()
        if sha256(scope + frozen[32:]).digest() != frozen[:32]:
            raise _invalid()
        saved = Chunk.model_validate_json(gzip.decompress(frozen[32:]))
        if set(saved.equities) != set(batch) or len(saved.benchmark) != (0 if batch else len(days)):
            raise _invalid()
        for quotes in saved.equities.values():
            if (len(quotes.bars) != len(days) or any(
                    bar and bar.session != day for bar, day in zip(quotes.bars, days))):
                raise _invalid()
            check_opening(quotes.raw_open, quotes.signal_open, quotes.bars[-1])
        return saved
    if source is None:
        raise PlanningRefused("RC1_PRICE_CAPTURE_MISSING", "Restore the prepared SIP file")
    result = _download(source, batch, days, close)
    data = gzip.compress(result.model_dump_json().encode(), compresslevel=1, mtime=0)
    publish_bytes(path, sha256(scope + data).digest() + data)
    return result


def capture(root: Path, source: MarketData | None, session: date, symbols: set[str], now: datetime, *,
            initial: bool) -> Prices:
    calendar = closing_calendar(session)
    if (not calendar.is_session(session) or not now.tzinfo or not symbols
            or any(not valid_paper_symbol(s) for s in symbols)):
        raise _invalid()
    close = calendar.session_close(session).to_pydatetime()
    if now < close + SIP_DELAY:
        raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait for delayed SIP prices")
    days = list(calendar.sessions_window(session, -300).date) if initial else [session]
    if source is not None:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    equities = {}
    # Read-only recovery consumes immutable batches even on a read-only filesystem.
    with ((root / ".capture.lock").open("a") if source is not None else nullcontext()) as lock:
        if lock is not None:
            flock(lock, LOCK_EX)
        spy_days = days if initial else list(calendar.sessions_window(session, -2).date)
        benchmark = _chunk(root, source, [], spy_days, close).benchmark
        for batch in symbol_batches(symbols | {BILL}):
            equities.update(_chunk(root, source, batch, days, close).equities)
    return Prices(tuple(days), equities, dict(zip(spy_days, map(float, benchmark), strict=True)))
