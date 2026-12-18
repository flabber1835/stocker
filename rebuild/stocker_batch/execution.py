"""Keep opening intents durable and execute simulated morning orders."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError

from . import disputes
from .paper_coordination import APPROVALS
from .planning import PlanningRefused, Positive, SecurityID, Session, decimal_text
from .postgres import TABLE as PLANS
from .postgres import ACCOUNT_LOCK, add_notional_size
from .simulator import buy_by_notional, expire_unsubmitted_order, find_outcome, sell_full_position, sell_to_position

INTENTS = "stocker_rebuild.open_intents"
PREFLIGHT = "stocker_rebuild.open_preflight"
PAPER_ACCOUNT = "stocker_rebuild.paper_account"
PAPER_INITIALIZED_SQL = f"to_regclass('{APPROVALS}') IS NOT NULL"
SIMULATOR_SQL = "to_regnamespace('stocker_sim') IS NOT NULL"
ORDER_PENDING = "OUTSTANDING_ORDER_UNKNOWN"


class OpeningPlan(BaseModel):
    target_session: Session
    exits: dict[SecurityID, Positive]
    buys: dict[SecurityID, Positive] = Field(default_factory=dict)


def initialize(connection) -> None:
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {INTENTS} (
            client_order_id text PRIMARY KEY,
            plan_request_id text NOT NULL REFERENCES {PLANS} (request_id),
            security_id text NOT NULL,
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric),
            result jsonb NOT NULL
        )
    """)
    add_notional_size(connection, INTENTS)
    connection.execute(f"""
        ALTER TABLE {INTENTS} ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'opening'
    """)
    connection.execute(f"ALTER TABLE {INTENTS} DROP CONSTRAINT IF EXISTS open_intents_kind_check")
    connection.execute(f"""
        ALTER TABLE {INTENTS} ADD CONSTRAINT open_intents_kind_check
            CHECK (kind IN ('opening', 'paper_exit', 'paper_entry', 'sim_batch'))
    """)
    connection.execute(f"""
        ALTER TABLE {INTENTS} ADD COLUMN IF NOT EXISTS previous_order_id text REFERENCES {INTENTS} (client_order_id)
            CHECK (previous_order_id IS NULL OR kind = 'paper_exit')
    """)
    connection.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS open_intents_plan_symbol_order
            ON {INTENTS} (plan_request_id, kind, security_id, previous_order_id)
            NULLS NOT DISTINCT
    """)
    connection.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS open_intents_opening_plan
            ON {INTENTS} (plan_request_id) WHERE kind = 'opening'
    """)
    connection.execute("DROP INDEX IF EXISTS stocker_rebuild.open_intents_plan_order")
    connection.execute("DROP INDEX IF EXISTS stocker_rebuild.open_intents_plan_kind")
    connection.execute(f"ALTER TABLE {INTENTS} DROP CONSTRAINT IF EXISTS open_intents_plan_request_id_key")
    connection.execute(f"""
        CREATE INDEX IF NOT EXISTS open_unknown_intents ON {INTENTS} ((result->>'target_session'), client_order_id)
            WHERE result->>'status' = 'unknown'
    """)
    connection.execute(f"""
        CREATE INDEX IF NOT EXISTS open_intents_session ON {INTENTS} ((result->>'target_session'))
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {PREFLIGHT} (
            target_session date NOT NULL,
            plan_request_id text REFERENCES {PLANS} (request_id),
            result jsonb NOT NULL,
            UNIQUE NULLS NOT DISTINCT (target_session, plan_request_id)
        )
    """)
    connection.execute(f"""
        CREATE INDEX IF NOT EXISTS open_preflight_plan ON {PREFLIGHT} (plan_request_id)
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {PAPER_ACCOUNT} (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            account_id uuid NOT NULL
        )
    """)


def record_preflight(connection, session: date, plan_id: str | None, result: dict) -> dict:
    connection.execute(
        f"""INSERT INTO {PREFLIGHT} (target_session, plan_request_id, result)
            VALUES (%s, %s, %s) ON CONFLICT (target_session, plan_request_id)
            DO UPDATE SET result = excluded.result""",
        (session, plan_id, Jsonb(result)),
    )
    return result


def require_close_mode(paper_initialized: bool, *, paper: bool) -> None:
    if paper_initialized and not paper:
        raise PlanningRefused("JOURNAL_BOUND_TO_PAPER", "Use the PAPER close command for this journal")
    if paper and not paper_initialized:
        raise PlanningRefused("PAPER_JOURNAL_NOT_INITIALIZED", "Initialize the PAPER journal with init-paper-db")


def has_opening_intents(connection, session: date, plan_id: str, *, paper: bool, accepted_ids: tuple[str, ...] = ()) -> bool:
    found, = connection.execute(f"""
        SELECT EXISTS (
            SELECT 1 FROM {INTENTS}
            WHERE (%s OR kind IN ('opening', 'sim_batch')) AND client_order_id <> ALL(%s::text[]) AND (
                plan_request_id = %s OR
                (result->>'status' = 'unknown' AND result->>'target_session' <= %s)
            )
        )
    """, (paper, list(accepted_ids), plan_id, session.isoformat())).fetchone()
    return found


def outstanding_order_id(connection, current_id: str) -> str | None:
    row = connection.execute(f"""
        SELECT client_order_id FROM {INTENTS}
        WHERE result->>'status' = 'unknown' AND client_order_id <> %s
        ORDER BY result->>'target_session', client_order_id LIMIT 1
    """, (current_id,)).fetchone()
    return row[0] if row is not None else None


def full_exit_matches(result: object, session: date, plan_id: str, order_id: str, symbol: str, shares: Decimal) -> bool:
    size = decimal_text(shares)
    expected = {"status": "reconciled", "target_session": session.isoformat(), "plan_request_id": plan_id,
                "client_order_id": order_id, "security_id": symbol, "shares": size,
                "filled_shares": size, "remaining_shares": "0"}
    return isinstance(result, dict) and all(result.get(key) == value for key, value in expected.items())


def require_reconciled_exit(connection, session: date, plan_id: str, symbol: str, shares: Decimal) -> None:
    order_id = f"sim-{plan_id}"
    if has_opening_intents(connection, session, plan_id, paper=False, accepted_ids=(order_id,)):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Resolve the other opening orders before resuming the close")
    row = connection.execute(f"""
        SELECT intent.result FROM {INTENTS} AS intent
        JOIN stocker_sim.fills AS fill USING (client_order_id)
        WHERE intent.client_order_id = %s AND intent.plan_request_id = %s AND intent.kind = 'opening'
          AND intent.security_id = %s AND intent.shares = %s AND intent.notional IS NULL
          AND (fill.security_id, fill.shares) = (intent.security_id, intent.shares) AND fill.notional IS NULL
          AND NOT EXISTS (SELECT 1 FROM stocker_sim.rejections WHERE client_order_id = intent.client_order_id)
    """, (order_id, plan_id, symbol, shares)).fetchone()
    if row is None or not full_exit_matches(row[0], session, plan_id, order_id, symbol, shares):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The original simulated sell must be fully reconciled with a zero position")


def require_reconciled_buy(connection, session: date, plan_id: str, symbol: str, notional: Decimal) -> None:
    """A new simulated position must match the single original admission exactly."""
    order_id = f"sim-{plan_id}"
    blocked = PlanningRefused("OPENING_BUY_UNCONFIRMED", "Reconcile the exact simulated purchase before closing")
    if (disputes.held(connection, session)
            or has_opening_intents(connection, session, plan_id, paper=False, accepted_ids=(order_id,))):
        raise blocked
    row = connection.execute(f"""
        SELECT intent.result, fill.shares, fill.price FROM {INTENTS} AS intent
        JOIN stocker_sim.order_ids USING (client_order_id)
        JOIN stocker_sim.fills AS fill USING (client_order_id)
        JOIN stocker_sim.positions AS position ON position.security_id = fill.security_id
        WHERE intent.client_order_id = %s AND intent.plan_request_id = %s AND intent.kind = 'opening'
          AND intent.security_id = %s AND intent.notional = %s AND intent.shares IS NULL
          AND (fill.security_id, fill.notional) = (intent.security_id, intent.notional)
          AND fill.shares = position.shares AND fill.price * fill.shares = fill.notional
          AND NOT EXISTS (SELECT 1 FROM stocker_sim.rejections WHERE client_order_id = intent.client_order_id)
    """, (order_id, plan_id, symbol, notional)).fetchone()
    if row is None:
        raise blocked
    actual, shares, price = row
    dollars = decimal_text(notional)
    quantity = decimal_text(shares)
    expected = {"status": "reconciled", "target_session": session.isoformat(), "plan_request_id": plan_id,
                "client_order_id": order_id, "security_id": symbol, "notional": dollars,
                "filled_notional": dollars, "filled_shares": quantity, "fill_price": decimal_text(price),
                "position_shares": quantity}
    if actual != expected:
        raise blocked


def finish(connection, result: dict) -> dict:
    row = connection.execute(
        f"""UPDATE {INTENTS} SET result = %s WHERE client_order_id = %s
            AND result->>'status' = 'unknown' RETURNING result""",
        (Jsonb(result), result["client_order_id"]),
    ).fetchone()
    if row is None:
        raise RuntimeError("Order is missing its unresolved intent")
    return row[0]


def save_intent(connection, order: dict, *, shares: Decimal | None, notional: Decimal | None,
                kind: str = "opening", previous_order_id: str | None = None) -> dict:
    pending = {**order, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}
    connection.execute(
        f"""INSERT INTO {INTENTS}
                (client_order_id, plan_request_id, security_id, shares, notional, kind, previous_order_id, result)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (order["client_order_id"], order["plan_request_id"], order["security_id"], shares, notional, kind,
         previous_order_id, Jsonb(pending)),
    )
    return pending


def reconcile(connection, pending: dict, *, expire_if_absent: bool = False) -> dict:
    if pending["status"] != "unknown":
        return pending

    order_id = pending["client_order_id"]
    security_id = pending["security_id"]
    notional = Decimal(pending["notional"]) if "notional" in pending else None
    expected_shares = Decimal(pending["shares"]) if notional is None else None
    evidence = find_outcome(connection, order_id)
    if evidence is None and expire_if_absent:
        evidence = expire_unsubmitted_order(connection, order_id, security_id, shares=expected_shares,
                                            notional=notional)
    if evidence is None or evidence.security_id != security_id:
        return pending
    if evidence.notional != notional:
        return pending
    if notional is None and evidence.shares != expected_shares:
        return pending
    if evidence.rejection is not None:
        return finish(connection, {**pending, "status": "blocked", "reason": evidence.rejection})

    shares, position = evidence.shares, evidence.position_shares
    if notional is None:
        if position != Decimal(pending.get("retain", "0")):
            return pending
        if "opening_price" in pending and (
            not evidence.proceeds or Fraction(evidence.proceeds) != Fraction(shares) * Fraction(pending["opening_price"])
        ):
            return pending
        settlement = {"remaining_shares": decimal_text(position)}
        if evidence.proceeds is not None:
            settlement["filled_proceeds"] = decimal_text(evidence.proceeds)
    else:
        price = evidence.price
        if (shares is None or price is None or position is None or position < shares
                or Fraction(shares) * Fraction(price) != Fraction(notional)):
            return pending
        if "opening_price" in pending and (
            price != Decimal(pending["opening_price"])
            or Fraction(position) != Fraction(pending["starting_shares"]) + Fraction(shares)
        ):
            return pending
        settlement = {"filled_notional": decimal_text(notional), "fill_price": decimal_text(price),
                      "position_shares": decimal_text(position)}

    result = {**pending, **settlement, "status": "reconciled", "filled_shares": decimal_text(shares)}
    del result["reason"]
    return finish(connection, result)


def reconcile_outstanding(connection, session: date) -> dict | None:
    intents = connection.execute(
        f"""SELECT result FROM {INTENTS} WHERE result->>'status' = 'unknown' AND kind IN ('opening', 'sim_batch')
            ORDER BY result->>'target_session', client_order_id""",
    )
    unresolved = None
    for (intent,) in intents:
        earlier = date.fromisoformat(intent["target_session"]) < session
        result = reconcile(connection, intent, expire_if_absent=earlier)
        if result["status"] == "unknown" and unresolved is None:
            unresolved = result
    return unresolved


def run_simulated_open(dsn: str, session: date, *, v3_digest: str | None = None) -> dict:
    with psycopg.connect(dsn, autocommit=True) as connection:
        # A session lock spans both commits and is released when the worker disconnects.
        connection.execute("SELECT pg_advisory_lock(%s, %s)", ACCOUNT_LOCK)
        paper_bound, plan_id, plan_status, plan, previous, intent_id = connection.execute(
            f"""SELECT ({PAPER_INITIALIZED_SQL} OR EXISTS (SELECT 1 FROM {PAPER_ACCOUNT})),
                       planned.request_id, planned.result->>'status',
                       CASE WHEN planned.result->>'status' = 'planned' THEN planned.result->'plan' END,
                       COALESCE(intent.result, preflight.result), intent.client_order_id
                FROM (VALUES (%s::date)) AS requested(target_session)
                LEFT JOIN {PLANS} AS planned USING (target_session)
                LEFT JOIN {INTENTS} AS intent ON intent.plan_request_id = planned.request_id AND intent.kind = 'opening'
                LEFT JOIN {PREFLIGHT} AS preflight
                  ON preflight.target_session = requested.target_session
                 AND preflight.plan_request_id IS NOT DISTINCT FROM planned.request_id""",
            (session,),
        ).fetchone()
        if paper_bound:
            return {"target_session": session.isoformat(), "status": "blocked", "reason": "JOURNAL_BOUND_TO_PAPER"}
        day = {"target_session": session.isoformat()}
        if v3_digest is not None or plan_status == "projected":
            if v3_digest is None or plan_status != "projected":
                return {**day, "status": "blocked", "reason": "INVALID_SAVED_PLAN"}
            from . import v3_cycle, v3_open
            try:
                projection = v3_cycle.approved(connection, session, plan_id, v3_digest)
                if "action_account" in projection:
                    from . import v3_posting
                    projection["prepared"] = v3_posting.require_prepared(connection, plan_id, projection)
                book, plan = v3_open.instructions(connection, plan_id, projection)
                if previous is None and plan is not None and not Decimal(projection["target_core_exposure"]):
                    v3_open.require_defensive(connection)
                if plan is None:
                    from . import v3_batch
                    return v3_batch.run(connection, session, plan_id, v3_digest, book, projection, previous)
            except PlanningRefused as error:
                return {**day, "status": "blocked", "reason": error.reason}
            if intent_id is not None:
                sizes = plan["buys"] or plan["exits"]
                field = "notional" if plan["buys"] else "shares"
                if (not isinstance(previous, dict) or intent_id != f"sim-{plan_id}"
                        or previous.get("client_order_id") != intent_id or previous.get("plan_request_id") != plan_id
                        or previous.get("target_session") != day["target_session"]
                        or (previous.get("security_id"), previous.get(field)) not in sizes.items()):
                    return {**day, "status": "blocked", "reason": "V3_INTENT_MISMATCH"}
            elif previous is not None and previous.get("status") == "no_trade":
                if plan["buys"] or plan["exits"] or previous != {**day, "status": "no_trade", "plan_request_id": plan_id}:
                    return {**day, "status": "blocked", "reason": "V3_INTENT_MISMATCH"}
                return previous
            plan_status = "planned"
        if previous is not None and "client_order_id" in previous:
            return reconcile(connection, previous)
        outstanding = reconcile_outstanding(connection, session)
        if previous is not None and (
            previous.get("reason") != ORDER_PENDING
            or (outstanding is not None and previous["outstanding_client_order_id"] == outstanding["client_order_id"])
        ):
            return previous

        if plan_id is None:
            return record_preflight(connection, session, None,
                                    {**day, "status": "blocked", "reason": "NO_SAVED_PLAN"})
        try:
            saved = OpeningPlan.model_validate(plan if plan_status == "planned" else None)
        except ValidationError:
            return record_preflight(connection, session, plan_id,
                                    {**day, "status": "blocked", "reason": "INVALID_SAVED_PLAN"})
        if saved.target_session != session:
            return record_preflight(connection, session, plan_id,
                                    {**day, "status": "blocked", "reason": "PLAN_SESSION_MISMATCH"})

        if disputes.held(connection, session):
            return {**day, "plan_request_id": plan_id, "status": "blocked", "reason": "PLAN_DISPUTED"}
        exits, buys = saved.exits, saved.buys
        if outstanding is not None:
            blocked = {**day, "status": "blocked", "reason": ORDER_PENDING,
                       "outstanding_client_order_id": outstanding["client_order_id"]}
            return record_preflight(connection, session, plan_id, blocked)

        if not exits and not buys:
            receipt = {**day, "status": "no_trade"}
            if v3_digest is not None:
                receipt["plan_request_id"] = plan_id
            return record_preflight(connection, session, plan_id, receipt)
        if len(exits) + len(buys) != 1:
            reason = "EXPECTED_SINGLE_ORDER" if buys else "EXPECTED_SINGLE_EXIT"
            return record_preflight(connection, session, plan_id, {**day, "status": "blocked", "reason": reason})

        security_id, quantity = next(iter((buys or exits).items()))
        shares, notional = (None, quantity) if buys else (quantity, None)
        size = {"notional" if buys else "shares": decimal_text(quantity)}

        client_order_id = f"sim-{plan_id}"
        order = {
            **day, "plan_request_id": plan_id, "client_order_id": client_order_id,
            "security_id": security_id, **size,
        }
        if v3_digest is not None and buys and connection.execute(
            "SELECT 1 FROM stocker_sim.positions WHERE security_id = %s AND shares > 0", (security_id,),
        ).fetchone():
            return {**day, "status": "blocked", "reason": "V3_POSITION_EXISTS"}
        return submit_simulated(connection, order, shares=shares, notional=notional)


def submit_simulated(connection, order: dict, *, shares: Decimal | None, notional: Decimal | None,
                     kind: str = "opening") -> dict:
    client_order_id, security_id = order["client_order_id"], order["security_id"]
    # Autocommit makes the intent durable before any simulator call.
    pending = save_intent(connection, order, shares=shares, notional=notional, kind=kind)
    if "retain" in order:
        sell_to_position(connection, client_order_id, security_id, shares, Decimal(order["retain"]),
                         Decimal(order["opening_price"]))
    elif "starting_shares" in order:
        buy_by_notional(connection, client_order_id, security_id, notional,
                        (Decimal(order["opening_price"]), Decimal(order["starting_shares"])))
    elif notional is None:
        sell_full_position(connection, client_order_id, security_id, shares)
    else:
        buy_by_notional(connection, client_order_id, security_id, notional)
    return reconcile(connection, pending)
