"""One historical session for formation and backtesting, using verified inputs only."""

from dataclasses import dataclass

from . import rc1_actions, rc1_depositary, rc1_dividend_resolution as resolution
from . import rc1_event_parser as parser, rc1_event_spin, rc1_formation_dividends as dividends
from .planning import PlanningRefused, closing_calendar, session_input
from .rc1_event_terms import Listing


@dataclass(frozen=True)
class Evidence:
    cusip: str
    history: rc1_depositary.History


def _invalid():
    return PlanningRefused("DIVIDEND_CLASS_UNPROVEN", "Verify frozen listing classifications")


def _terms(panel, session, key, records, evidence):
    stock = panel.stocks[key]
    observed = []
    for record in records:
        dividends._component(record, stock.asset.ticker, session, key, grouped=True)
        row = record[1]
        if row["foreign"] is not True or row.get("record_date") != str(session):
            raise dividends.invalid()
        observed.append((session_input(row["payable_date"]), row["rate"]))
    code, = {row["cusip"] for _, row, _ in records}
    if code != evidence.cusip:
        raise dividends.invalid()
    payments = rc1_depositary.payments(evidence.history, code, session)
    if any(p.status != "Final" or p.announced >= session for p in payments):
        raise PlanningRefused("ADR_TERMS_NOT_FINAL", "Require a final announcement before the opening date")
    if not resolution.gross_match(payments, observed):
        raise PlanningRefused("ADR_GROSS_MISMATCH", "Verify one dated gross payment per source")


def require(panel, session, key, histories):
    """Additional conditions only. The caller must still run the original formation checks."""
    records = panel.events.get((session, key), ())
    history = histories.get(key) if histories is not None else None
    if not any(kind == "cash_dividends" for kind, _, _ in records):
        if history is not None:
            try:
                rows, cutoff = rc1_depositary._read(history.history, history.cusip)
                missing = any(rc1_depositary._date(row["recordDate"]) == session for row in rows)
            except (AttributeError, TypeError, KeyError, ArithmeticError, ValueError, RecursionError):
                raise dividends.invalid() from None
            if missing or session > cutoff:
                raise PlanningRefused("ADR_COVERAGE_UNPROVEN", "Reconcile missing payment groups")
        return
    asset = panel.stocks[key].asset
    decision = panel.classifications.get(asset.asset_id)
    if str(asset.asset_id) != key:
        raise _invalid()
    if not parser.depositary(decision):
        if history is not None:
            raise _invalid()
        return
    if decision.kind != "ADR" or history is None:
        raise PlanningRefused("ADR_HISTORY_REQUIRED", "Obtain independent depositary payment evidence")
    try:
        _terms(panel, session, key, records, history)
    except PlanningRefused:
        raise
    except (TypeError, KeyError, ValueError, AttributeError):
        raise dividends.invalid() from None


def _notice(panel, end, rows, key, plan, group, decision, histories):
    session = panel.days[end]
    stock = panel.stocks[key]
    before = panel.days[end - 1]
    dated = rows.get(key)
    if (not dated or dated.ticker != stock.asset.ticker or dated.first > before
            or not stock.opens.get(session) or dated.bars[-2:] != stock.bars[end - 1:end + 1]
            or tuple(bar.session for bar in dated.bars[-2:] if bar) != (before, session)
            or closing_calendar(session).previous_session(session).date() != before
            or (session, key) in panel.continuing or (plan and session == plan.day and key == plan.parent)):
        raise dividends.invalid()
    prices = panel.foreign.get((session, key))
    close, prior, current, proof = dividends.scales(panel, session, key, prices, grouped=len(group.rows) > 1)
    notice = group.notice(close, prior, current, rc1_actions.fingerprint("sip", proof))
    if key in histories:
        evidence = histories[key]
        if decision.kind == "ADR" and notice.confirmed_price:
            try:
                require(panel, session, key, histories)
            except PlanningRefused as exc:
                if exc.reason not in {"ADR_TERMS_NOT_FINAL", "ADR_GROSS_MISMATCH"}:
                    raise
            else:
                # The normal ex-date treatment still requires all original pricing tests.
                return None
        elif evidence.cusip != notice.cusip or not rc1_depositary.payments(evidence.history, notice.cusip, session):
            raise dividends.invalid()
    return notice


def _events(panel, end, rows, key, plan, histories, notices):
    session = panel.days[end]
    records = panel.events.get((session, key), ())
    if not records:
        require(panel, session, key, histories)
        return []
    asset = panel.stocks[key].asset
    if str(asset.asset_id) != key or not all(matched is True for _, _, matched in records):
        raise PlanningRefused("RC1_FORMATION_ACTION_UNRESOLVED", "Review dated action identity and terms")
    kind, first, _ = records[0]
    code = first["old_cusip" if kind == "reverse_splits" else "cusip"]
    listing = Listing(session=str(session), asset_id=asset.asset_id, ticker=asset.ticker,
                      issuer_id=f"SID:{key}", cusip=code)
    group = parser.parse(key, session, listing, records)
    if group.kind != "cash_dividends":
        require(panel, session, key, histories)
        return [e.event for e in group.evidence()]
    decision = panel.classifications.get(asset.asset_id)
    if any(row["special"] for row in group.rows) and parser.depositary(decision):
        # A special requires the full pre-ex evidence and may never be deferred.
        require(panel, session, key, histories)
    elif group.pending(decision):
        right = _notice(panel, end, rows, key, plan, group, decision, histories)
        if right is not None:
            notices.append(right)
            return []
    elif key in histories:
        raise _invalid()
    group.distinct()
    if len(group.rows) > 1:
        return dividends.review_group(panel, session, key)
    if first["foreign"] or first["special"]:
        return [dividends.review(panel, session, key)]
    return [e.event for e in group.evidence()]


def _releases(book, histories, session):
    for right in book.pending:
        notice = right.notice
        if notice.security_id not in histories:
            continue
        evidence = histories[notice.security_id]
        if evidence.cusip != notice.cusip:
            raise dividends.invalid()
        release = resolution.resolve(notice, evidence.history, session)
        if release is not None:
            yield release


def check_interval(panel, end, required):
    """A fresh close alone cannot prove continuity across a non-session boundary."""
    before, session = panel.days[end - 1:end + 1]
    for key in required:
        stock = panel.stocks.get(key)
        if stock and any(before < event.session < session
                         for event in panel.boundaries.get(stock.asset.ticker, ())):
            raise PlanningRefused("RC1_ACTION_DATE_INVALID", "Review the non-session action before continuing")


def market(panel, end, rows, book, previous, plan=None, *, histories=None):
    """Apply the shared parser before admitting any dated cash or split event."""
    if not 0 < end < len(panel.days) or book.session != panel.days[end - 1] or previous.session != book.session:
        raise dividends.invalid()
    session = panel.days[end]
    required = previous.prices.keys() | {lot.security_id for lot in (*book.holdings, *book.entries)}
    check_interval(panel, end, required)
    if histories is None:
        histories = {}
    notices = []

    def actions(active, day, key):
        if active is not panel or day != session:
            raise dividends.invalid()
        return _events(panel, end, rows, key, plan, histories, notices)

    try:
        result, window = rc1_event_spin.market(panel, end, rows, book, previous, plan, actions=actions)
        releases = tuple(_releases(book, histories, session))
    except PlanningRefused:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        raise dividends.invalid() from None
    if notices or releases:
        result = result.model_copy(update={"events": (*result.events, *notices, *releases)})
    return result, window
