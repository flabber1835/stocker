"""Prove a missed quiet continuation under the PAPER account lock. GET only."""

from datetime import timedelta

from . import execution, paper_morning, paper_open, paper_orders, rc1_approval, rc1_auto_open
from . import rc1_opening_cash, rc1_paper_check as check, rc1_paper_inputs, rc1_preview
from . import rc1_reconcile, rc1_supervised, rc1_targets, v3_broker, v3_cycle
from .alpaca_paper import PaperReadBlocked
from .planning import adjacent_sessions, closing_calendar
from .rc1_budget import limited


def window(mandate):
    now = paper_morning.utcnow()
    day = now.astimezone(paper_orders.MARKET_ZONE).date()
    calendar = closing_calendar(day)
    if not mandate.first <= day <= mandate.last or not calendar.is_session(day):
        raise PaperReadBlocked("RC1_AUTOMATION_DATE_INVALID")
    _, cutoff = paper_orders.session_window(day)
    end = calendar.session_close(day).to_pydatetime()
    if not cutoff <= now < end:
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    return day, calendar.previous_session(day).date(), cutoff, end


def _clock(client, cutoff, end):
    started = paper_orders.monotonic()
    clock = paper_orders.MarketClock.model_validate(client.request("/v2/clock"))
    now = paper_morning.utcnow()
    if (not clock.is_open or clock.next_close != end or abs(now - clock.timestamp) > timedelta(minutes=2)
            or not cutoff <= min(now, clock.timestamp) <= max(now, clock.timestamp) < end):
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
    return started + (end - max(now, clock.timestamp)).total_seconds()


def build(planning, close, client, *, shadow_account, fractional_history=None, cash_review=None):
    """An unpriced continuation must be quiet before and after account sizing."""
    previous, day = adjacent_sessions(closing_calendar(close), close)
    source = planning, previous, close, day, client.account_id, shadow_account
    with check.publication(*source) as (db, original, _):
        plan = v3_cycle.approved(db, day, *original[:2])
    if ("formation" in plan or rc1_targets.needs_prices(plan, fractional_history)
            or any(lot.get("exit_reason") for lot in plan["shadow_book"]["holdings"])):
        raise PaperReadBlocked("RC1_QUIET_REQUIRED")
    equity = v3_broker.opening_account(client)
    actual = v3_broker.observe(client, client.account_id, day, expected=equity)
    assets = rc1_paper_inputs._assets(client, plan["action_tickers"])
    if actual.cash != equity.cash or any(assets.get(p.symbol) != p.asset_id for p in actual.positions):
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    account = rc1_targets.Account(
        account=client.account_id, session=str(day), prior_equity=str(equity.last_equity),
        assets=assets, balances={p.symbol: str(p.shares) for p in actual.positions},
        cash=str(actual.cash), cash_review=cash_review, quotes={},
    )
    if cash_review is not None:
        rc1_opening_cash.confirm(account, actual.activity, client=client)
    elif actual.activity:
        raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY")
    with check.publication(*source, account=account) as (_, current, saved):
        if original != current:
            raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
    if saved["proposal"]["legs"]:
        raise PaperReadBlocked("RC1_QUIET_REQUIRED")
    return account, saved["request_id"]


def _proof(db, client, planning, mandate, day, close):
    preview = rc1_auto_open.continuation(db, client, planning, mandate, day, close, build)
    if preview is None:
        raise PaperReadBlocked("RC1_OPENING_ALREADY_APPROVED")
    account, digest = preview
    parent = rc1_approval.verified_parent(db, account, close)
    if parent is None:
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    reviewed = check.review(planning, close, account, client, digest, parent)
    selected = rc1_preview.supervised(reviewed, close)
    proposal = reviewed["proposal"]
    if (selected.plan.exits or selected.plan.buys or proposal["legs"]
            or proposal["exposure"] != parent.saved["proposal"]["exposure"]
            or account.fractional_history is not None or account.price_session is not None):
        raise PaperReadBlocked("RC1_QUIET_REQUIRED")
    key = selected.saved["request_id"]
    if rc1_reconcile._session_intents(db, key, day) or db.execute(f"""
        SELECT FROM {execution.PREFLIGHT} WHERE target_session=%s OR plan_request_id=%s
    """, (day, key)).fetchone() is not None:
        raise PaperReadBlocked("RC1_OPENING_HELD")
    if account.cash_review is not None:
        rc1_opening_cash.basis(db, account)
    rc1_approval.admission(db, account, close, proposal, client=client)
    return account, digest, selected, parent


def run(db, client, planning, mandate, authorize, action):
    """Called by paper_host only, never by the timer or the submission path."""
    if action not in ("quiet-check", "quiet"):
        raise PaperReadBlocked("RC1_SUPERVISION_REQUIRED")
    day, close, cutoff, end = window(mandate)

    def guard():
        if (client.account_id != mandate.paper or len({mandate.paper, mandate.shadow, mandate.bill}) != 3
                or not all(key.int for key in (mandate.paper, mandate.shadow, mandate.bill))
                or authorize(db) != mandate or window(mandate) != (day, close, cutoff, end)):
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    with limited(client):
        guard()
        reads = paper_orders.GuardedClient(client, guard, poll=False)
        deadline = _clock(reads, cutoff, end)
        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            account, digest, selected, parent = _proof(db, reads, planning, mandate, day, close)
        guard()
        _clock(reads, cutoff, end)
        if paper_orders.past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        if action == "quiet-check":
            return dict(status="quiet", filled=0)

        def finish(key):
            # Approval still holds both dispute locks. The receipt uses this same connection.
            if (rc1_approval.load(db, mandate.paper, day, key) != selected
                    or check._read(planning, close, account, parent)["request_id"] != digest):
                raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
            receipt = dict(target_session=str(day), plan_request_id=selected.saved["request_id"],
                           plan_approval_id=key)
            result = paper_open.record_no_trade(db, db, reads, day, receipt, bind_account=False,
                                                submission_deadline=deadline)
            if result["status"] != "no_trade":
                raise PaperReadBlocked(result["reason"])
            verified = rc1_supervised._verify(db, reads, account, selected, key, day)
            _clock(reads, cutoff, end)
            guard()
            if paper_orders.past_deadline(deadline):
                raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
            return verified

        return rc1_approval.approve(db, reads, planning, close, account, digest,
                                    before_save=guard, finish_quiet=finish)
