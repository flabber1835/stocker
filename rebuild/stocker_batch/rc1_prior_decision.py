"""Prove that screening one unused prior quote preserves a published decision."""

from dataclasses import replace
from decimal import Decimal

from . import rc1_collect, rc1_project, rc1_signals, sentinel_checkpoints as journal, sentinel_replay
from . import v3_cycle, v3_posting, wealth_v3
from .planning import PlanningRefused, adjacent_sessions, closing_calendar


def _require(valid):
    if not valid:
        raise ValueError("prior decision mismatch")


def _unused(plan, key, code, symbol, evidence):
    sid = str(key)
    book = wealth_v3.Book.model_validate(plan["shadow_book"])
    _require(sid not in plan["action_tickers"] and sid not in plan["measurement_state"]["prices"]
             and all(lot.security_id != sid for lot in (*book.holdings, *book.entries, *book.claims))
             and all(right.notice.asset_id != key and right.notice.security_id != sid
                     and right.notice.cusip != code for right in book.pending)
             and (not book.preference or book.preference.security_id != sid))
    for listings in (evidence["listings"], evidence.get("successors", {})):
        _require(sid not in listings and all(item["ticker"] != symbol and item["cusip"] != code
                                             and item["asset_id"] != sid for item in listings.values()))
    return book


def _checkpoint(db, session, plan):
    key = plan["sentinel_checkpoint_id"]
    parent, payload = db.execute(f"""
        SELECT previous_id, payload FROM {journal.TABLE} WHERE session=%s AND checkpoint_id=%s
    """, (session, key)).fetchone()
    return parent, journal._restore(session, key, parent, payload)


def _candidate(db, row, account):
    close, _ = rc1_project._inputs(db, row[0], account, None, row)
    # Use the same typed JSON boundary as the original V3 continuation.
    return v3_cycle.Continuation.model_validate_json(close.model_dump_json())


def _rescreen(db, row, key, screened):
    _, panel = rc1_collect.restore(db, row)
    original = panel.series[key]
    _require(original.asset.asset_id == key and not original.permanent_id and original.valid_through == row[0]
             and screened == replace(original, valid_from=row[0], bars=(None,) * len(original.bars), applied_splits=()))
    alternate = panel.model_copy(update={"series": panel.series | {key: screened}})
    return (*row[:3], *rc1_collect.encode(*row[:3], alternate))


def _compare(db, row, account, plan, key, screened, code):
    session = row[0]
    previous, opening = adjacent_sessions(closing_calendar(session), session)
    _require(not row[1] and key.int and account.int)
    request, digest, snapshot = db.execute("""
        SELECT p.request_id, p.plan_digest, c.frozen_input->>'snapshot'
        FROM stocker_rebuild.rc1_publication p JOIN stocker_rebuild.close_runs c USING (request_id)
        WHERE p.session=%s AND p.account=%s AND p.capture=%s AND p.seed IS NULL
    """, (session, account, row[3])).fetchone()
    _require(plan == v3_cycle.approved(db, opening, request, digest))
    original = _candidate(db, row, account)
    _require(original == v3_cycle.Continuation.model_validate_json(snapshot)
             and original.action_account == account and original.prior_request_id == plan["action_parent"]
             and isinstance(original.signals, rc1_signals.Window))
    parent = v3_cycle.approved(db, session, original.prior_request_id, original.prior_digest)
    symbol = screened.asset.ticker
    prior = _unused(parent, key, code, symbol, v3_posting._saved(db, original.prior_request_id)[2])
    _unused(plan, key, code, symbol, v3_posting._saved(db, request)[2])
    sid = str(key)
    _require(sid not in original.market.securities and sid not in original.market.quotes
             and sid not in original.market.signals and sid not in original.signals.owned
             and sid not in original.market.unavailable
             and all(sid not in (event.security_id, getattr(event, "child", None), getattr(event, "delivered", None))
                     for event in original.market.events))
    prices = original.signals.prices.copy()
    prices.pop(sid)
    changed = _candidate(db, _rescreen(db, row, key, screened), account)
    _require(changed == original.model_copy(update={
        "signals": original.signals.model_copy(update={"prices": prices})}))

    _, preceding = _checkpoint(db, previous, parent)
    link, saved = _checkpoint(db, session, plan)
    _require(link == parent["sentinel_checkpoint_id"] and prior.session == previous)
    peak = Decimal(parent["shadow_peak_nav"])
    journal._check_prior(preceding, journal.ShadowContext(previous, opening, float(peak)), session)
    state = rc1_signals.State.model_validate(parent["measurement_state"])

    def reproduce(close):
        day = wealth_v3.advance(prior, close.market)
        high = max(peak, day.nav)
        signals, measured = rc1_signals.measure(day, close.market, close.signals, state)
        observation = sentinel_replay.Observation.from_marks(signals, float(day.nav), float(high))
        decision = sentinel_replay.advance_verified(preceding.decision.checkpoint, observation, opening)
        _require(observation == saved.observation and decision == saved.decision)
        projection = v3_cycle.projection(day.book, day.nav, high, measured, plan["sentinel_checkpoint_id"], decision)
        _require(all(plan[field] == value for field, value in projection.items()))
        return day, high, signals, measured, observation, decision

    _require(reproduce(original) == reproduce(changed))


def require_unchanged(db, row, account, plan, key, screened, code):
    """Read both projections under the caller's offline lock, without writing a checkpoint."""
    try:
        _compare(db, row, account, plan, key, screened, code)
    except (ArithmeticError, AttributeError, KeyError, IndexError, TypeError, ValueError) as error:
        raise PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Verify the original and screened decisions") from error
