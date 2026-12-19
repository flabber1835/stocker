"""Read only the separate PAPER, published strategy and journal display fields."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from pydantic import TypeAdapter

from deploy import rc1_paper_state
from stocker_batch import disputes, execution, paper_coordination as coord, paper_orders
from stocker_batch import rc1_approval, rc1_report, rc1_targets
from stocker_batch.alpaca_paper import FiniteDecimal, PaperClient, PaperPosition
from stocker_batch.planning import closing_calendar, decimal_text


class Stale(ValueError):
    """Display evidence from an earlier session than the one due."""


def _require(ok):
    if not ok:
        raise ValueError("Unavailable display evidence")


def _number(value: Decimal):
    _require(value.is_finite() and value.adjusted() < 30 and value.as_tuple().exponent >= -30)
    return decimal_text(value) if value else "0"


def _symbol(value):
    _require(paper_orders.valid_paper_symbol(value))
    return value


class _Account(paper_orders.TradingAccount):
    equity: FiniteDecimal


class _Position(PaperPosition):
    asset_id: UUID
    market_value: FiniteDecimal


def account(client: PaperClient, paper: UUID):
    _require(paper.int and client.account_id == paper)
    owner = client.account(_Account)
    _require(owner.id == paper and not owner.account_blocked and not owner.trading_blocked)
    rows = TypeAdapter(list[_Position]).validate_python(client.request("/v2/positions"))
    _require(len(rows) == len({r.asset_id for r in rows}) == len({r.symbol for r in rows}))
    positions = []
    for row in sorted(rows, key=lambda r: r.symbol):
        _require(row.asset_id.int and row.side == "long" and row.shares > 0 and row.market_value >= 0)
        positions.append(dict(symbol=_symbol(row.symbol), shares=_number(row.shares), value=_number(row.market_value)))
    return dict(equity=_number(owner.equity), cash=_number(owner.cash), positions=positions)


def _current(day, now: datetime, *, opening):
    _require(now.tzinfo is not None)
    local = now.astimezone(paper_orders.MARKET_ZONE)
    today = local.date()
    calendar = closing_calendar(today)
    expected = calendar.date_to_session(today, direction="previous").date()
    if expected == today:
        deadline = (calendar.session_open(today).to_pydatetime() + paper_orders.OPENING_WINDOW
                    if opening else datetime.combine(today, time(17, 10), local.tzinfo))
        if now < deadline:
            expected = calendar.previous_session(today).date()
    if day < expected:
        raise Stale()
    start = calendar.session_open if opening else calendar.session_close
    _require(calendar.is_session(day) and start(day).to_pydatetime() <= now)


def plan(db, shadow: UUID, now: datetime):
    row = db.execute(f"""
        SELECT p.session, p.account, c.digest FROM stocker_rebuild.rc1_publication p
        LEFT JOIN stocker_rebuild.rc1_panel c ON p.session=c.session AND p.capture=c.digest
        WHERE NOT ({execution.PAPER_INITIALIZED_SQL} OR EXISTS (SELECT FROM {execution.PAPER_ACCOUNT}))
        ORDER BY p.session DESC LIMIT 1
    """).fetchone()
    _require(shadow.int and row and row[1] == shadow and row[2])
    close, _, capture = row
    _current(close, now, opening=False)
    opening = closing_calendar(close).next_session(close).date()
    _require(not disputes.held(db, opening))
    snapshot = rc1_report._decision(db, close, capture)
    target = snapshot["exposure"]
    _require(target in ("0", "0.55", "1") and snapshot["opening"] == str(opening))
    holdings = [_symbol(lot["symbol"]) for lot in snapshot["holdings"]]
    changes = [dict(symbol=lot["symbol"], action="Exit") for lot in snapshot["holdings"] if lot["exit_reason"]]
    changes.extend(dict(symbol=_symbol(lot["symbol"]), action="Enter") for lot in snapshot["entries"])
    return dict(close=str(close), opening=str(opening), target=target, holdings=holdings, changes=changes)


def fills(db, paper: UUID, now: datetime):
    _require(paper.int and rc1_approval._journal(db, paper) == (paper,))
    approvals = db.execute(f"""
        SELECT target_session, approval_id, rc1_verified_at, rc1_review FROM {coord.APPROVALS}
        WHERE account_id=%s ORDER BY target_session DESC LIMIT 5
    """, (paper,)).fetchall()
    _require(approvals)
    _current(approvals[0][0], now, opening=True)
    recent = []
    for day, approval, verified, review in approvals:
        opened = closing_calendar(day).session_open(day).to_pydatetime()
        _require(verified and opened <= verified <= now and not disputes.held(db, day))
        selected = rc1_approval.load(db, paper, day, approval)
        observed = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
        _require(observed.account == paper and observed.session == day)
        rc1_paper_state._opening(db, observed, selected, approval, verified, review)
        for kind, result in db.execute(f"""
            SELECT kind, result FROM {execution.INTENTS}
            WHERE plan_request_id=%s ORDER BY client_order_id
        """, (selected.saved["request_id"],)):
            if result["status"] not in ("reconciled", "partial"):
                continue
            side = {"paper_exit": "sell", "paper_entry": "buy"}[kind]
            identity = sha256(("rc1-mobile-fill-v1/" + result["client_order_id"]).encode()).hexdigest()
            recent.append(dict(id=identity, day=str(day), side=side, symbol=_symbol(result["security_id"]),
                               shares=_number(Decimal(result["filled_shares"]))))
    return recent
