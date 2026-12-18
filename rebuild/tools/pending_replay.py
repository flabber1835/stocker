"""Opt-in historical review. Never change the sealed panel or create account credits."""

from dataclasses import replace

from stocker_batch import figi, rc1_actions, rc1_dividend_resolution as resolution, v3_pending
from stocker_batch import rc1_formation_dividends as dividends
from stocker_batch.planning import PlanningRefused, closing_calendar
from tools import adr_notices, review_dividends, spin_replay


def _notice(panel, end, rows, key, plan, histories):
    session = panel.days[end]
    records = panel.events.get((session, key), ())
    if not any(kind == "cash_dividends" for kind, _, _ in records):
        return None
    stock = panel.stocks[key]
    asset = stock.asset
    decision = panel.classifications.get(asset.asset_id)
    if (not decision or decision.status != "eligible" or decision.broad != "Depositary Receipt"
            or decision.kind not in {"ADR", "GDR", "NY Reg Shrs"} or figi.TYPES.get(decision.kind) != decision.broad):
        # The original reader still verifies classifications and every other cash group.
        return None
    if any(kind != "cash_dividends" or matched is not True for kind, _, matched in records):
        raise dividends.invalid()
    cash = [row for _, row, _ in records]
    if any(row.get("special") is not False for row in cash) or not any(row.get("foreign") is True for row in cash):
        return None
    before = panel.days[end - 1]
    dated = rows.get(key)
    if (str(asset.asset_id) != key or not dated or dated.ticker != asset.ticker or dated.first > before
            or not stock.opens.get(session) or dated.bars[-2:] != stock.bars[end - 1:end + 1]
            or tuple(bar.session for bar in dated.bars[-2:] if bar) != (before, session)
            or closing_calendar(session).previous_session(session).date() != before
            or (session, key) in panel.continuing or (session == plan.day and key == plan.parent)):
        raise dividends.invalid()

    prices = panel.foreign.get((session, key))
    previous, prior_scale, ex_scale, proof = dividends.scales(panel, session, key, prices, grouped=len(cash) > 1)
    notice = v3_pending.notice(key, asset.asset_id, cash[0].get("cusip"), asset.ticker, session, cash,
                               previous, prior_scale, ex_scale, rc1_actions.fingerprint("sip", proof))
    if key in histories:
        evidence = histories[key]
        if evidence.cusip != notice.cusip or not adr_notices.payments(evidence.history, notice.cusip, session):
            raise dividends.invalid()
        if decision.kind == "ADR" and notice.confirmed_price:
            try:
                review_dividends.require(panel, session, key, histories)
            except PlanningRefused as error:
                if error.reason not in {"ADR_TERMS_NOT_FINAL", "ADR_GROSS_MISMATCH"}:
                    raise
            else:
                # Let the full original reader price this already confirmed dividend.
                return None
    return notice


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


def market(panel, end, rows, book, previous, plan, *, histories=None):
    """Preserve the original spin and ordinary reviews outside explicitly deferred ex-date rows."""
    if not 0 < end < len(panel.days) or book.session != panel.days[end - 1] or previous.session != book.session:
        raise dividends.invalid()
    session = panel.days[end]
    if histories is None:
        histories = {}
    scope = {lot.security_id for lot in (*book.holdings, *book.entries)}
    try:
        notices = tuple(notice for key in sorted(scope)
                        if (notice := _notice(panel, end, rows, key, plan, histories)) is not None)
        releases = tuple(_releases(book, histories, session))
    except PlanningRefused:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        raise dividends.invalid() from None

    if notices:
        events = panel.events.copy()
        histories = histories.copy()
        for notice in notices:
            del events[session, notice.security_id]
            histories.pop(notice.security_id, None)
        panel = replace(panel, events=events)
    result, window = spin_replay.market(panel, end, rows, book, previous, plan, histories=histories)
    if notices or releases:
        result = result.model_copy(update={"events": (*result.events, *notices, *releases)})
    return result, window
