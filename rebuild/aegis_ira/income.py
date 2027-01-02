"""Offline comparison of synthetic income only. No source of spending authority."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN, localcontext
import json
from uuid import UUID

from stocker_batch import aegis_payments as pay, aegis_withholding, rc1_opening_cash as cash
from stocker_batch import v3_broker, v3_statement
from stocker_batch.planning import adjacent_sessions, closing_calendar, decimal_text

from . import guard, inventory


class _Right(pay.Right):
    """Round the aggregate Roth dividend once, down for a fractional holding."""

    @property
    def gross(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 80
            rounding = ROUND_HALF_EVEN if self.shares == self.shares.to_integral_value() else ROUND_FLOOR
            return (self.shares * self.rate).quantize(Decimal("0.01"), rounding=rounding)


@dataclass(frozen=True, repr=False)
class Holding:
    asset: UUID
    symbol: str
    quantity: Decimal


@dataclass(frozen=True, repr=False)
class Day:
    """Previously confirmed pre-sale holdings, independent terms and income-only balances."""
    session: date
    held: tuple[Holding, ...]
    terms: tuple[pay.Dividend, ...]
    before: Decimal
    after: Decimal


@dataclass(frozen=True, repr=False)
class Page:
    day: date
    rows: list[dict]


@dataclass(frozen=True, repr=False)
class Observation:
    account: UUID
    observed: datetime
    pages: tuple[Page, ...]


@dataclass(frozen=True, repr=False)
class Proof:
    account: UUID
    through: date
    rights: tuple[pay.Right, ...]
    receipts: tuple[tuple[date, cash.Link], ...]


_FIELDS = {"id", "account_id", "activity_type", "date", "symbol", "asset_id",
           "corporate_action_id", "net_amount", "status", "currency"}


def _require(ok):
    if not ok:
        raise ValueError


def _number(value, places):
    _require(type(value) is Decimal and value.is_finite() and -21 <= value.as_tuple().exponent <= 16
             and len(value.as_tuple().digits) <= 45)
    return guard.fixed(value, places)


def _key(value):
    inventory._activity_key(value)
    _require(len(value) <= 80)  # PAPER statement identifiers use ranking.Name.


def _posting(row, account, observed, day):
    _require(type(row) is dict and len(row) <= len(_FIELDS) + 2
             and _FIELDS <= row.keys() <= _FIELDS | {"qty", "created_at"}
             and all(type(k) is str and type(v) is str and len(v) <= 160 for k, v in row.items()))
    _key(row["id"])
    _require(inventory._id(row["account_id"]) == account and row["activity_type"] in ("DIV", "DIVFT", "DIVNRA")
             and row["status"] == "executed" and row["currency"] == "USD" and row["date"] == str(day))
    inventory._id(row["asset_id"])
    inventory._id(row["corporate_action_id"])
    amount = _number(inventory._amount(row["net_amount"]), 2)
    _require(amount > 0 if row["activity_type"] == "DIV" else amount < 0)
    if "qty" in row:
        _number(inventory._amount(row["qty"]), 9)
    if "created_at" in row:
        stamp, offset = guard.fill_time(row["created_at"])
        floor = stamp - timedelta(microseconds=bool(offset))
        _require(stamp <= observed and floor.astimezone(v3_broker.MARKET_ZONE).date() == day)


def _history(read, account, dates, sessions, used):
    """Explicit calendar coverage. Non-session postings need a different proof."""
    _require(type(read.account) is UUID and read.account == account and type(read.pages) is tuple
             and len(read.pages) == len(dates))
    result = {}
    count = 0
    for day, page in zip(dates, read.pages, strict=True):
        _require(type(page) is Page and type(page.day) is date and page.day == day
                 and type(page.rows) is list and (day in sessions or not page.rows))
        count += len(page.rows)
        _require(count <= 500)
        for obj in (page.rows, *page.rows):
            _require(id(obj) not in used)
            used.add(id(obj))
        for row in page.rows:
            _posting(row, account, read.observed, day)
        result[day] = v3_broker.capture(day, sorted(page.rows, key=lambda r: r["id"]))
    return result


def _earn(day, names, assets, actions, fingerprints):
    def bind(item):
        _require(type(item.asset) is UUID and item.asset.int and type(item.symbol) is str
                 and guard.valid_paper_symbol(item.symbol)
                 and names.setdefault(item.asset, item.symbol) == item.symbol
                 and assets.setdefault(item.symbol, item.asset) == item.asset)

    _require(type(day.held) is tuple and len(day.held) <= 41 and type(day.terms) is tuple and len(day.terms) <= 100)
    quantities = {}
    for lot in day.held:
        _require(type(lot) is Holding and lot.asset not in quantities and _number(lot.quantity, 9) > 0)
        bind(lot)
        quantities[lot.asset] = lot.quantity
    earned, events = [], set()
    for term in day.terms:
        _require(type(term) is pay.Dividend and term.session == day.session
                 and term.fingerprint not in fingerprints and len(fingerprints) < 500)
        bind(term)
        if term.rate is not None:
            _require(_number(term.rate, 21) > 0)
        if term.action is not None:
            _require(type(term.action) is UUID and term.action.int and term.action not in actions)
            actions.add(term.action)
        raw = term.model_dump(mode="json", warnings="error")
        _require(pay.Dividend.model_validate(raw) == term)
        fingerprints.add(term.fingerprint)
        if term.asset in quantities:
            event = term.asset, term.payable  # One ex-date per Day. No evidence for multiple distributions.
            _require(term.payable and term.payable > day.session and event not in events)
            events.add(event)
            earned.append(_Right(**raw, shares=decimal_text(quantities[term.asset])))
    return tuple(earned)


def _link(day, item, rights, earlier):
    """Only explicit action and asset IDs. Retain the complete raw receipt digest."""
    row = json.loads(item.content)
    amount = Decimal(row["net_amount"])
    if row["activity_type"] != "DIV":
        prior = aegis_withholding.match(earlier, day, day, item, row, amount)
        if prior:
            return prior
    right = rights[UUID(row["corporate_action_id"])]
    _require(right.gross > 0 and right.payable <= day and row["asset_id"] == str(right.asset)
             and row["symbol"] == right.symbol and Decimal(row.get("qty", "0")) in (0, right.shares))
    return cash.Link(identifier=item.identifier, reference=item.fingerprint, max_asset=right.asset,
                     code=row["activity_type"], amount=row["net_amount"],
                     claim=dict(kind="dividend", symbol=right.symbol, action=right.action,
                                payable=str(right.payable), gross=decimal_text(right.gross)))


def _chronology(before, rows, links):
    """Mixed signs require ordering. At a tie test debits before any ambiguous new credit."""
    if not any(v.amount > 0 for v in links) or not any(v.amount < 0 for v in links):
        return
    ordered = [(guard.fill_time(json.loads(row.content)["created_at"]), link)
               for row, link in zip(rows, links, strict=True)]
    credited = {}
    for stamp, link in sorted(ordered, key=lambda pair: (pair[0], pair[1].amount)):
        if link.amount > 0:
            credited[link.claim.action] = stamp
        elif not link.max_gross:
            _require(credited[link.claim.action] < stamp)
        before += link.amount
        _require(before >= 0)


def _replay(account, inception, through, days, first, second, now, reserved):
    _require(type(account) is UUID and account.int and type(inception) is type(through) is date
             and 0 <= (through - inception).days < 366 and type(days) is tuple
             and type(reserved) is tuple and len(reserved) <= 4096)
    for key in reserved:
        _key(key)
    _require(len(set(reserved)) == len(reserved))
    calendar = closing_calendar(inception)
    previous = adjacent_sessions(calendar, inception)[0]
    sessions = tuple(t.date() for t in calendar.sessions_in_range(inception, through))
    _require(sessions[-1] == through and len(days) == len(sessions)
             and type(first) is type(second) is Observation
             and calendar.session_close(through) <= inventory._utc(first.observed)
             < inventory._utc(second.observed) <= inventory._utc(now))
    dates = tuple(inception + timedelta(days=i) for i in range((through - inception).days + 1))
    used = set()
    history = _history(first, account, dates, sessions, used)
    _require(history == _history(second, account, dates, sessions, used))
    return _reconcile(account, previous, through, sessions, days, history, reserved)


def _reconcile(account, previous, through, sessions, days, history, reserved):
    """Replay checked captures. Acquisition and cold recovery verify their own coverage."""
    statement = None
    rights, earlier = (), []
    names, assets, actions, fingerprints = {}, {}, set(), set()
    for session, day in zip(sessions, days, strict=True):
        _require(type(day) is Day and type(day.session) is date and day.session == session
                 and _number(day.before, 2) >= 0 and _number(day.after, 2) >= 0)
        if statement is None:
            statement = v3_statement.Statement(account=account, session=str(previous), cash=decimal_text(day.before),
                                               seen=frozenset(reserved))
        _require(statement.cash == day.before)
        rights += _earn(day, names, assets, actions, fingerprints)
        by_id = {r.action: r for r in rights}
        rows = history[session]
        links = tuple(_link(session, item, by_id, earlier) for item in rows)
        bound = ()
        if links:
            _chronology(day.before, rows, links)
            review = cash.Review(previous_cash=decimal_text(day.before), links=links)
            for link in review.links:
                if link.max_gross:
                    aegis_withholding.verify(link, earlier, statement.outstanding, review.links, session)
            bound = review.bound(account)
        snapshot = v3_broker.Snapshot(account, session, day.after, (), rows)
        statement = v3_statement.reconcile(statement, snapshot, bound, {}, {})
        rights = pay._remaining(rights, links, session)
        earlier.extend((session, link) for link in links)
    return Proof(account, through, rights, tuple(earlier))


def compare(*, account: UUID, inception: date, through: date, days: tuple[Day, ...],
            first: Observation, second: Observation, now: datetime, reserved: tuple[str, ...] = ()) -> Proof:
    """Check synthetic inputs only. The two reads cannot prove live page completeness."""
    try:
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
            return _replay(account, inception, through, days, first, second, now, reserved)
    except Exception:
        pass
    raise ValueError("Unverified Roth income")


def summary(**inputs) -> dict | None:
    try:
        rights = compare(**inputs).rights
    except (TypeError, ValueError):
        return None
    return dict(outstanding=len(rights), earliest_payable=min((str(r.payable) for r in rights), default=None))
