"""Read-only broker evidence for manually resolving a past supervised opening."""

from datetime import datetime, timedelta
from hashlib import sha256

from psycopg.types.json import Jsonb

from . import execution, paper_coordination as coord, paper_morning, paper_orders, postgres
from . import rc1_approval, rc1_reconcile, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Session, ShadowCash


class Statement(Contract):
    session: Session
    reference: str
    preview_digest: str
    cash: ShadowCash
    positions: tuple[v3_broker.Position, ...]
    unsent_id: str | None = None


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED")


def _unsent(db, client, selected, key, statement):
    oid = statement.unsent_id
    if oid is None:
        return None
    result = db.execute(f"""
        SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s
          AND plan_request_id=%s AND NOT EXISTS (SELECT FROM {coord.CLAIMS} WHERE client_order_id=%s)
    """, (oid, selected.saved["request_id"], oid)).fetchone()
    _require(oid and result)
    receipt = result[0]
    _require(receipt.get("status") == "blocked" and receipt.get("reason") == "PAPER_MARKET_WINDOW_ELAPSED"
             and receipt.get("plan_approval_id") == key and receipt.get("client_order_id") == oid
             and not {"broker_order_id", "broker_status", "filled_at", "filled_shares", "fill_price"} & receipt.keys()
             and paper_orders.lookup_order(client, oid) is None)
    return receipt


def resolve(db, client, day, digest, fields):
    """The caller holds ACCOUNT_LOCK. Never change, retry or expire any intent."""
    try:
        statement = Statement.model_validate(fields)
        _require(statement.session == day and statement.preview_digest == digest and statement.reference.strip())
        now = paper_morning.utcnow()
        _require(day < now.astimezone(paper_orders.MARKET_ZONE).date())
        approval = coord.find_session_approval(db, client.account_id, day)
        _require(approval and day in rc1_approval.pending(db))
        key = approval.approval_id
        selected = rc1_approval.load(db, client.account_id, day, key)
        _require(selected.saved["preview_digest"] == digest)
        _require(client.account().id == client.account_id and not client.open_orders())
        clock = datetime.fromisoformat(client.request("/v2/clock")["timestamp"])
        _require(clock.tzinfo and abs(now - clock) <= timedelta(minutes=2)
                 and day < clock.astimezone(paper_orders.MARKET_ZONE).date())
        rows = client.request(f"/v2/account/activities?date={day.isoformat()}&page_size=100")
        _require(isinstance(rows, list) and len(rows) < 100)
        observed = v3_broker.Snapshot(client.account_id, day, statement.cash, statement.positions,
                                      v3_broker.capture(day, rows))
        with db.transaction():
            db.execute("SET LOCAL synchronous_commit = on")
            unsent = _unsent(db, client, selected, key, statement)
            count = rc1_reconcile.progress(db, selected, key, observed, unsent=unsent)
            legs = selected.saved["proposal"]["legs"]
            if not legs:
                rc1_reconcile._receipts(db, db, selected, key, observed)
            _require(unsent is not None or count == len(legs))
            review = dict(statement=sha256(postgres.canonical_json(fields)).hexdigest(),
                          activities=sha256(postgres.canonical_json(rows)).hexdigest(), unsent=unsent)
            changed = db.execute(f"""
                UPDATE {coord.APPROVALS} SET rc1_review=%s, rc1_verified_at=clock_timestamp()
                WHERE approval_id=%s AND account_id=%s AND target_session=%s
                  AND rc1_verified_at IS NULL AND rc1_review IS NULL
            """, (Jsonb(review), key, client.account_id, day))
            _require(changed.rowcount == 1)
        return dict(status="resolved" if unsent else "verified", filled=count)
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED") from None
