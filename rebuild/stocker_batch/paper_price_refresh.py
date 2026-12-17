"""Publish a dated PAPER price window from the previous window and one SIP session."""

from datetime import date, datetime
from decimal import Decimal
from fcntl import LOCK_EX, flock
import os
from pathlib import Path

from .alpaca_data import MarketData, SIP_DELAY, positive_bar_value
from .paper_orders import valid_paper_symbol
from .planning import PlanningRefused
from .postgres import canonical_json
from .ranking_window import LOOKBACK, Observation, ScheduledWindow, read_scheduled_window


def advance_window(previous: ScheduledWindow, session: date, market: MarketData, calendar) -> ScheduledWindow:
    try:
        axis = calendar.sessions_window(session, -(LOOKBACK + 2)).date.tolist()
    except ValueError:
        raise PlanningRefused("PAPER_RANKING_WINDOW_GAP", "The exchange calendar must cover the retained price window") from None
    if previous.session != axis[-2]:
        raise PlanningRefused("PAPER_RANKING_WINDOW_GAP", "Advance from the immediately preceding exchange session")
    previous_dates = set(axis[:-1])
    first = axis[1]
    listings = {}
    active = {}
    for sid, listing in previous.securities.items():
        dates = [bar.session for bar in listing.bars]
        if dates != sorted(set(dates)) or not previous_dates.issuperset(dates):
            raise PlanningRefused("RANKING_WINDOW_BARS", "The prior window must have unique and ordered prices")
        listings[sid] = listing.model_copy(update={"bars": tuple(bar for bar in listing.bars if bar.session >= first)})
        if (listing.first_session is not None and listing.first_session <= session
                and (listing.last_session is None or listing.last_session >= session)):
            if not valid_paper_symbol(listing.ticker) or listing.ticker in active:
                raise PlanningRefused("PAPER_RANKING_UNIVERSE_INVALID", "The price universe needs unique active equity symbols")
            active[listing.ticker] = sid
    if not active:
        raise PlanningRefused("PAPER_RANKING_UNIVERSE_INVALID", "The price universe must include active securities")

    symbols = set(active)
    close_time = calendar.session_close(session).to_pydatetime()
    market.check_actions(",".join(sorted(symbols)), previous.session, session, price_window=True)
    raw = market.daily_rows(symbols, session, "raw", close_time)
    signal = market.daily_rows(symbols, session, "split", close_time)
    for symbol, sid in active.items():
        volume = raw[symbol].get("v")
        if not isinstance(volume, Decimal) or not volume.is_finite() or volume < 0:
            raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Each raw SIP bar needs nonnegative reported volume")
        bar = Observation(
            session=session.isoformat(),
            raw_close=str(positive_bar_value(raw[symbol], "c", "raw SIP close", symbol)),
            signal_close=float(positive_bar_value(signal[symbol], "c", "split SIP close", symbol)),
            volume=float(volume),
        )
        listing = listings[sid]
        listings[sid] = listing.model_copy(update={"bars": (*listing.bars, bar)})
    return ScheduledWindow(schema="stocker.paper-price-window/1", session=session.isoformat(), securities=listings)


def publish_window(directory: Path, session: date, calendar, now: datetime,
                   *, market: MarketData | None = None) -> tuple[ScheduledWindow, bool]:
    if not calendar.is_session(session):
        raise PlanningRefused("INVALID_SESSION", "Use an XNYS trading session")
    if now < calendar.session_close(session).to_pydatetime() + SIP_DELAY:
        raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session.isoformat()}.json"
    with (directory / ".refresh.lock").open("ab") as lock:
        flock(lock, LOCK_EX)
        if path.exists():
            return read_scheduled_window(path, session), False
        previous_session = calendar.previous_session(session).date()
        previous = read_scheduled_window(directory / f"{previous_session.isoformat()}.json", previous_session)
        window = advance_window(previous, session, market if market is not None else MarketData(), calendar)
        write_new_window(path, window)
    return window, True


def write_new_window(path: Path, window: ScheduledWindow) -> None:
    publish_bytes(path, canonical_json(window.model_dump(mode="json", by_alias=True)) + b"\n")


def publish_bytes(path: Path, content: bytes) -> None:
    """Publish one complete Linux capture without a visible temporary name."""
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # A process exit before linkat drops the unnamed inode. After linkat
        # the immutable destination is its only name, even without cleanup.
        raw = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=fd)
        with os.fdopen(raw, "wb") as draft:
            draft.write(content)
            draft.flush()
            os.fsync(raw)
            os.link(f"/proc/self/fd/{raw}", path.name, dst_dir_fd=fd, follow_symlinks=True)
        os.fsync(fd)
    finally:
        os.close(fd)


def matches_bootstrap_window(path: Path, window: ScheduledWindow) -> bool:
    try:
        existing = read_scheduled_window(path, window.session)
    except PlanningRefused as error:
        if error.reason == "PAPER_RANKING_WINDOW_MISSING":
            return False
        raise
    if existing.seed is None:
        existing = existing.model_copy(update={"seed": window.seed})
    if existing != window:
        raise PlanningRefused("PAPER_BOOTSTRAP_WINDOW_CONFLICT", "The installed price window differs from the bootstrap package")
    return True


def install_bootstrap_window(directory: Path, window: ScheduledWindow) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{window.session.isoformat()}.json"
    with (directory / ".refresh.lock").open("ab") as lock:
        flock(lock, LOCK_EX)
        if not matches_bootstrap_window(path, window):
            write_new_window(path, window)
