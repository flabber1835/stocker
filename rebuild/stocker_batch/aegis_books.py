"""Advance v7 Testudo holdings from verified native closes. No broker feedback."""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from math import isfinite

from . import aegis_max as am, aegis_notices, rc1_breadth, ranking, ranking_window
from . import testudo, v3_actions, v3_warmup, wealth_v3 as wc
from .planning import adjacent_sessions, closing_calendar

MAIN = str(am.START)
ZERO = Decimal(0)


def require(ok):
    if not ok:
        raise ValueError("Inconsistent Aegis Max portfolio evidence")


def ranked(assets, session):
    """Use the original rank math after dated eligibility and the raw price gate."""
    out = {}
    for x in assets.values():
        closes, dollars, price = x["closes"], x["dollars"], x["raw"]
        require(len(closes) == 254 and len(dollars) == 20)
        if (not price or price < 1 or dollars[-1] < 5e6 or sum(dollars) < 4e8
                or None in closes[-127:]):
            continue
        signals = ranking_window._signals_from_prices(closes[-127:], dollars)
        if signals:
            require(x["sid"] not in out and not x["issuer"].startswith("UNRESOLVED:"))
            out[x["sid"]] = row(x, signals)
    require(len(out) >= ranking.MINIMUM_LEADERS)
    return out


def row(asset, signals=None):
    return ranking.RankedSecurity(ticker=asset["ticker"], issuer_id=asset["issuer"],
                                  raw_close=Decimal(str(asset["raw"])), signals=signals)


def lots(book):
    return (*book.holdings, *book.entries)


def value(book, assets):
    with localcontext() as ctx:
        ctx.prec = 64
        nav = book.cash + sum(v.amount for v in book.claims)
        for lot in book.holdings:
            nav += lot.shares * Decimal(str(assets[lot.security_id]["raw"]))
        return nav


def validate(snapshot, controller):
    """Cross-check every surviving book against its independently replayed close."""
    day = controller.native.session
    assets = snapshot["assets"]
    by_id = {v["sid"]: v for v in assets.values()}
    require(len(by_id) == len(assets) and str(day) == snapshot["session"])
    keep = am.roster(controller.helpers, day, day)
    expected = {MAIN: controller.navs[-1], **{str(h.start): h.nav for h in keep}}
    require(snapshot["books"].keys() == expected.keys())
    orders = None
    for key, portfolio in snapshot["books"].items():
        book = portfolio.book
        require(book.session == day and not book.pending and len(book.holdings) <= 20)
        require(all(x.issuer_id == by_id[x.security_id]["issuer"] for x in lots(book)))
        require(float(value(book, by_id)) == expected[key])
        require(all(c.kind == "deal" or c.source in snapshot["delayed"] for c in book.claims))
        orders = book.history if orders is None else orders
        require(orders == book.history)
    require(all(by_id[k]["closes"][-1] == p for k, p in snapshot["prices"].items()))
    return by_id


def delayed_settlement(book, market, payments):
    # Accrued dividends remain in NAV, including during sizing, until payable.
    keep = tuple(c for c in book.claims if c.kind == "dividend" and payments[c.source] > str(market.session))
    released = tuple(c for c in book.claims if c not in keep)
    settled = v3_actions.settle(book.holdings, released, market.events, market.quotes)
    return replace(settled, claims=(*keep, *settled.claims))


def one(prior, market, histories, start, payments):
    """Use the same settlement, decision and group logic at a book-specific age."""
    book = prior.book
    calendar = closing_calendar(market.session)
    adjacent_sessions(calendar, market.session, book.session)
    axis = calendar.sessions_window(book.session, -4)
    require(tuple(str(d) for d in axis.date) == tuple(d.session for d in book.history))
    require(not book.pending and not market.miss and not market.unavailable)
    settled = delayed_settlement(book, market, payments)
    with localcontext() as ctx:
        ctx.prec = 64
        day = wc._from_settlement(book, market, settled, (), prior.band)
        age = len(calendar.sessions_in_range(start, market.session)) - 1
        result = testudo._finish(prior, market, histories, day, age)

        def traded(items):
            return sum((x.shares * market.quotes[x.security_id].raw_open for x in items), ZERO)

        fees = (traded(day.bought) + traded(day.sold)) * Decimal(".001")
        if prior.band and not day.bought and not day.sold:
            before = {h.slot: h.shares for h in settled.holdings}
            fees += sum(abs(h.shares - before[h.slot]) * market.quotes[h.security_id].raw_open
                        for h in day.book.holdings) * Decimal(".001")
        op = day.book.cash + sum(c.amount for c in day.book.claims) + traded(day.book.holdings) + fees
    return result, am.Marks(op=float(op), nav=float(day.nav))


@dataclass(frozen=True)
class CrossSection:
    assets: dict
    quotes: dict
    events: dict
    payments: dict
    identities: dict = field(default_factory=dict)
    announcements: dict = field(default_factory=dict)
    unsupported: dict = field(default_factory=dict)


TERMINAL = (v3_actions.CashDeal, v3_actions.Conversion)


def _leader_marks(snapshot, cross, assets):
    """Provide one final contractual return only for yesterday's terminated leaders."""
    pending = snapshot["prices"].keys() - assets.keys()
    if not pending:
        return {}
    previous = {x["sid"]: x for x in snapshot["assets"].values()}
    marks = {}
    for sid in pending:
        terms = cross.events.get(sid, ())
        require(len(terms) == 1 and isinstance(terms[0], TERMINAL) and terms[0].security_id == sid
                and sid not in cross.quotes and previous[sid]["closes"][-1] == snapshot["prices"][sid])
        event = terms[0]
        amount = event.cash_per_share or ZERO
        if isinstance(event, v3_actions.Conversion):
            amount += event.ratio * Decimal(str(assets[event.delivered]["raw"]))
        marks[sid] = float(amount) * previous[sid]["scale"]
        require(isfinite(marks[sid]) and marks[sid] > 0)
    return marks


def _scope(book, assets, cross):
    """Deliver into prior ownership. A pending purchase can be cancelled but earns no distribution."""
    ids = {lot.security_id for lot in lots(book)}
    held = {lot.security_id for lot in book.holdings}
    events = []
    for sid in sorted(ids):
        for event in cross.events.get(sid, ()):
            require(event.security_id == sid)
            if isinstance(event, TERMINAL):
                require(sid not in assets and sid not in cross.quotes and cross.events[sid] == (event,))
                ids.remove(sid)
                if isinstance(event, v3_actions.Conversion) and sid in held:
                    ids.add(event.delivered)
            elif sid not in held:
                continue
            elif isinstance(event, v3_actions.Spin):
                ids.add(event.child)
            events.append(event)
    return ids, tuple(events)


def advance(snapshot, controller, cross, context):
    day = context.state.session
    expected = controller.expected(day)
    current = snapshot["books"]
    prior = current[MAIN].book
    ranked_today = ranked(cross.assets, day)
    assets = {a["sid"]: a for a in cross.assets.values()}
    require(len(assets) == len(cross.assets))
    prices = {k: v["closes"][-1] for k, v in assets.items() if v["closes"][-1]}
    leaders = v3_warmup.follow(v3_warmup.Leaders(snapshot["prices"], tuple(snapshot["levels"])),
                               ranked_today, prices | _leader_marks(snapshot, cross, assets))
    starts = [am.START, *(h.start for h in expected)]
    books, marks = {}, {}
    estimates = set()
    pending = {**snapshot["delayed"], **cross.payments}
    for start in starts:
        key = str(start)
        if start == day:
            book = wc.Book(session=prior.session, cash=Decimal(50000), initialized=False,
                           formation_started=False, history=prior.history)
            portfolio = testudo.Portfolio(profile="testudo/1", book=book, groups=(), band=None)
        else:
            portfolio = current[key]
        ids, events = _scope(portfolio.book, assets, cross)
        for event in events:
            if isinstance(event, (v3_actions.Conversion, v3_actions.Spin)):
                shares = sum(Fraction(h.shares) for h in portfolio.book.holdings if h.security_id == event.security_id)
                if (shares * Fraction(event.ratio)).denominator != 1:
                    estimates.add(event.security_id)
        securities = dict(ranked_today)
        for sid in ids - securities.keys():
            securities[sid] = row(assets[sid])
        market = wc.Market(session=day, securities=securities, events=events,
                           signals={k: Decimal(str(prices[k])) for k in ids},
                           quotes={k: cross.quotes[k] for k in ids})
        tracks = {k: tuple(assets[k]["closes"][-64:]) for k in ids}
        result, mark = one(portfolio, market, tracks, start, pending)
        books[key] = result.portfolio
        if key == MAIN:
            core, main = result, mark
        else:
            marks[start] = mark
    members = []
    for lot in core.day.book.holdings:
        sid = lot.security_id
        item = assets[sid]
        members.append(rc1_breadth.Member(lot.slot, (item["ticker"], item["issuer"], sid),
                                          float(lot.peak), lot.age, tuple(item["closes"])))
    spy = snapshot["spy"]
    require(len(spy) == 253 and all(isfinite(v) and v > 0 for v in spy))
    health = rc1_breadth.measure(tuple(members), tuple(y / x - 1 for x, y in zip(spy, spy[1:])))
    stops = [*snapshot["stops"], sum(x.exit_reason == "stop" for x in core.day.sold)]
    levels = leaders.levels
    close = am.Close(session=day, op=main.op, nav=main.nav, gap=context.gap, safe=context.safe,
                     dam=health.damaged, green=health.green, stops=sum(stops), spy=context.spy,
                     vol=context.vol, l20=levels[-1] / levels[-21] - 1, l40=levels[-1] / levels[-41] - 1,
                     spy_index=context.spy_index, rates=context.rates, helpers=marks)
    retained = am.roster(tuple(replace(h, prior=h.prior + 1) for h in expected), day, day)
    books = {k: books[k] for k in (MAIN, *(str(h.start) for h in retained))}
    next_state = dict(books=books, session=str(day), levels=levels, prices=leaders.prices, stops=stops[-19:],
                      assets=cross.assets, spy=[*spy[1:], context.spy_index], context=context.state.model_dump(mode="json"),
                      delayed={c.source: pending[c.source] for p in books.values() for c in p.book.claims
                               if c.kind == "dividend"})
    next_state.update(identities=cross.identities, announcements=cross.announcements,
                      input_warnings=aegis_notices.warnings(next_state, cross.unsupported))
    if estimates:
        next_state["input_warnings"]["AEGIS_FRACTION_ESTIMATE"] = sorted(
            a["ticker"] for a in snapshot["assets"].values() if a["sid"] in estimates)
    return next_state, close
