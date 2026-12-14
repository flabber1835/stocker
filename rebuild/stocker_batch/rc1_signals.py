"""Form Sentinel observations after Wealth Core has marked the shadow day."""

from datetime import date
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from . import rc1_breadth
from .planning import Contract, Session, closing_calendar
from .ranking import MINIMUM_LEADERS, Name
from .sentinel_planning import DatedSignals
from .wealth_v3 import Day, Market

if TYPE_CHECKING:
    from .v3_warmup import History

Price = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]
Levels = Annotated[tuple[Price, ...], Field(min_length=41, max_length=41)]
Count = Annotated[int, Field(ge=0, strict=True)]


class Start(Contract):
    session: Session
    prices: dict[Name, Price]
    levels: Levels
    spy: Annotated[tuple[Price, ...], Field(min_length=21, max_length=21)]


class Track(Contract):
    ticker: Name
    issuer: Name
    first: Session
    closes: Annotated[tuple[Price | None, ...], Field(min_length=254, max_length=254)]


class Window(Contract):
    session: Session
    dates: Annotated[tuple[Session, ...], Field(min_length=254, max_length=254)]
    spy: Annotated[tuple[Price, ...], Field(min_length=254, max_length=254)]
    prices: dict[Name, Price]
    owned: dict[Name, Track]


class State(Contract):
    session: Session
    prices: dict[Name, Price]
    levels: Levels
    navs: Annotated[tuple[Price, ...], Field(min_length=1, max_length=40)]
    stops: Annotated[tuple[Count, ...], Field(min_length=1, max_length=19)]
    peers: dict[Name, rc1_breadth.PeerKey]


def measure(day: Day, market: Market, inputs: Start | Window, previous: State | None):
    from .v3_warmup import Leaders, follow, regime

    session = day.book.session
    if session != market.session or session != inputs.session:
        raise ValueError("measure the same shadow close")
    ranked = {k: r for k, r in market.securities.items() if r.signals is not None}
    if len(ranked) < MINIMUM_LEADERS:
        raise ValueError("insufficient ranked securities")
    if isinstance(inputs, Window) and not ranked.keys() <= inputs.prices.keys():
        raise ValueError("missing a ranked closing price")
    nav = float(day.nav)
    if isinstance(inputs, Start):
        if previous is not None or day.book.holdings or day.sold:
            raise ValueError("require an unused shadow origin")
        try:
            initial = follow(None, ranked, inputs.prices)
        except KeyError:
            raise ValueError("missing an opening leader price") from None
        if initial.prices.keys() != inputs.prices.keys():
            raise ValueError("expected the opening leader set")
        leaders = Leaders(inputs.prices, inputs.levels)
        health = rc1_breadth.Breadth(0., 0.)
        navs, stops, peers = (), (), {}
    else:
        axis = tuple(closing_calendar(session).sessions_window(session, -254).date)
        if previous is None or axis != inputs.dates or previous.session != axis[-2] or axis[-1] != session:
            raise ValueError("require consecutive measurement history")
        navs, stops, peers = previous.navs, previous.stops, previous.peers.copy()
        leaders = follow(Leaders(previous.prices, previous.levels), ranked, inputs.prices)
        members = []
        for lot in day.book.holdings:
            sid = lot.security_id
            track = inputs.owned.get(sid)
            security = market.securities.get(sid)
            mark = market.signals.get(sid)
            if (not track or not security or track.issuer != lot.issuer_id or security.issuer_id != lot.issuer_id
                    or track.ticker != security.ticker or not mark or track.closes[-1] != float(mark)
                    or inputs.prices.get(sid) != float(mark) or not lot.peak or track.first > session):
                raise ValueError("require the current held security and mark")
            key = peers.setdefault(sid, (track.ticker, str(track.first), sid))
            closes = tuple(c if d >= track.first else None for d, c in zip(axis, track.closes))
            members.append(rc1_breadth.Member(lot.slot, key, float(lot.peak), lot.age, closes))
        lagged = tuple(b / a - 1 for a, b in zip(inputs.spy[:-2], inputs.spy[1:-1]))
        health = rc1_breadth.measure(tuple(members), lagged)

    stops = (*stops, sum(lot.exit_reason == "stop" for lot in day.sold))
    spy_return, ratio = regime(inputs.spy)
    levels = leaders.levels
    signals = DatedSignals(
        session=str(session), damaged_breadth=health.damaged, green_breadth=health.green, stops20=sum(stops),
        spy_r20=spy_return, spy_vol_ratio=ratio, recent_r20=levels[-1] / levels[-21] - 1,
        recent_r40=levels[-1] / levels[-41] - 1,
        **{f"shadow_r{n}": nav / navs[-n] - 1 if len(navs) >= n else None for n in (5, 10, 20, 40)})
    state = State(session=str(session), prices=leaders.prices, levels=levels, navs=(*navs[-39:], nav),
                  stops=stops[-19:], peers=peers)
    return signals, state


def capture(market: Market, spy: dict[date, float], histories: dict[str, "History"],
            prices: dict[str, float]) -> Window:
    """Freeze the owned slices and the prices already obtained during ranking."""
    session = market.session
    axis = tuple(closing_calendar(session).sessions_window(session, -254).date)
    tracks = {}
    for sid, mark in market.signals.items():
        if mark is None:
            continue
        history = histories.get(sid)
        if history is None or len(history.bars) < len(axis):
            raise ValueError("missing the holding's price window")
        bars = history.bars[-len(axis):]
        if any(b and b.session != d for d, b in zip(axis, bars)):
            raise ValueError("misaligned holding history")
        tracks[sid] = Track(ticker=history.ticker, issuer=history.issuer, first=str(history.first),
                            closes=tuple(b.signal_close if b else None for b in bars))
    if not spy.keys() >= set(axis):
        raise ValueError("incomplete SPY history")
    return Window(session=str(session), dates=tuple(map(str, axis)), spy=tuple(spy[d] for d in axis),
                  owned=tracks, prices=prices)
