"""Acquire the five PAPER bootstrap windows from one historical SIP range."""

from datetime import date, datetime
from decimal import Decimal
from fcntl import LOCK_EX, flock
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field

from .alpaca_data import MarketData, SIP_DELAY, positive_bar_value
from .paper_orders import valid_paper_symbol
from .paper_price_refresh import write_new_window
from .planning import PlanningRefused, Session, closing_calendar
from .postgres import canonical_json, unique_keys
from .ranking import FrozenInput, Name
from .ranking_window import LOOKBACK, Listing, Observation, ScheduledWindow


class SeedListing(FrozenInput):
    ticker: Name
    issuer_id: Name
    category: Name | None
    first_session: Session
    last_session: Session | None = None

    def active(self, session: date) -> bool:
        return self.first_session <= session and (self.last_session is None or self.last_session >= session)


class SeedUniverse(FrozenInput):
    schema_id: Literal["stocker.paper-seed-universe/1"] = Field(alias="schema")
    securities: dict[Name, SeedListing]


def seed_windows(universe: SeedUniverse, dates: list[date], market: MarketData,
                 close_time: datetime) -> list[ScheduledWindow]:
    active_listings = {sid: listing for sid, listing in universe.securities.items()
                       if listing.first_session <= dates[-1] and (listing.last_session is None or listing.last_session >= dates[0])}
    symbols = {listing.ticker for listing in active_listings.values()}
    raw = market.historical_rows(symbols, dates, "raw", close_time)
    split = market.historical_rows(symbols, dates, "split", close_time)
    observations = {}
    for sid, listing in active_listings.items():
        symbol = listing.ticker
        marks = {day: bar for day, bar in raw[symbol].items() if listing.active(day)}
        signals = {day: bar for day, bar in split[symbol].items() if listing.active(day)}
        if marks.keys() != signals.keys() or any(listing.active(day) and day not in marks for day in dates[-5:]):
            raise PlanningRefused("ALPACA_BARS_INCOMPLETE", f"Incomplete historical SIP bars for {symbol}")
        history = {}
        for day, mark in marks.items():
            raw_close = positive_bar_value(mark, "c", "raw SIP close", symbol)
            signal_close = positive_bar_value(signals[day], "c", "split SIP close", symbol)
            volume = mark.get("v")
            if not isinstance(volume, Decimal) or not volume.is_finite() or volume < 0:
                raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", f"Invalid historical volume for {symbol}")
            history[day] = (raw_close, signal_close, volume)
        observations[sid] = history

    windows = []
    for offset, day in enumerate(dates[-5:]):
        axis = dates[offset:offset + LOOKBACK + 1]
        securities = {}
        for sid, listing in active_listings.items():
            if listing.first_session > day:
                continue
            history = observations[sid]
            in_window = [(session, *history[session]) for session in axis if session in history]
            bars = ()
            if in_window:
                _, last_raw, last_split, _ = in_window[-1]
                bars = tuple(Observation(session=session.isoformat(), raw_close=str(raw_close),
                                         signal_close=float(split_close * last_raw / last_split), volume=float(volume))
                             for session, raw_close, split_close, volume in in_window)
            securities[sid] = Listing(**listing.model_dump(mode="json"), bars=bars)
        windows.append(ScheduledWindow(schema="stocker.paper-price-window/1", session=day.isoformat(), securities=securities))
    return windows


def publish_seed(session: date, universe_path: Path, directory: Path, now: datetime,
                 *, market: MarketData | None = None) -> bool:
    universe = SeedUniverse.model_validate(json.loads(universe_path.read_bytes(), object_pairs_hook=unique_keys))
    symbols = {listing.ticker for listing in universe.securities.values()}
    if (not any(listing.active(session) for listing in universe.securities.values())
            or len(symbols) != len(universe.securities)
            or any(not valid_paper_symbol(symbol) for symbol in symbols)
            or any(listing.last_session is not None and listing.last_session < listing.first_session
                   for listing in universe.securities.values())):
        raise PlanningRefused("PAPER_SEED_UNIVERSE_INVALID", "Supply active listings with unique tickers and valid listing dates")
    calendar = closing_calendar(session)
    try:
        dates = calendar.sessions_window(session, -(LOOKBACK + 5)).date.tolist()
        close_time = calendar.session_close(session).to_pydatetime()
    except ValueError:
        raise PlanningRefused("INVALID_SESSION", "Supply a closing session with 130 preceding exchange sessions") from None
    if now < close_time + SIP_DELAY:
        raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")

    identity = canonical_json({"source": "alpaca-sip-seed/1", "session": session.isoformat(),
                               "universe": universe.model_dump(by_alias=True, mode="json")})
    directory.parent.mkdir(parents=True, exist_ok=True)
    with (directory.parent / f".{directory.name}.seed.lock").open("ab") as lock:
        flock(lock, LOCK_EX)
        if directory.exists():
            manifest = directory / ".seed.json"
            if (manifest.is_file() and manifest.read_bytes() == identity
                    and all((directory / f"{day}.json").is_file() for day in dates[-5:])):
                return False
            raise PlanningRefused("PAPER_SEED_DIRECTORY_CONFLICT", "Choose a new directory for a different seed")
        windows = seed_windows(universe, dates, market if market is not None else MarketData(), close_time)
        with TemporaryDirectory(prefix=f".{directory.name}.", dir=directory.parent) as temporary:
            staging = Path(temporary) / "seed"
            staging.mkdir(mode=0o700)
            with (staging / ".seed.json").open("wb") as manifest:
                manifest.write(identity)
                manifest.flush()
                os.fsync(manifest.fileno())
            for window in windows:
                write_new_window(staging / f"{window.session}.json", window)
            staging.rename(directory)
            parent = os.open(directory.parent, os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    return True
