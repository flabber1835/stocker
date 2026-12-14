"""A durable broker simulator for immediate fills and rejections."""

from decimal import Decimal
from fractions import Fraction
from typing import NamedTuple

from .postgres import add_notional_size, read_committed_transaction

SHARE_DECIMAL_PLACES = 9


class Outcome(NamedTuple):
    security_id: str
    shares: Decimal | None
    notional: Decimal | None
    price: Decimal | None
    position_shares: Decimal | None
    rejection: str | None
    proceeds: Decimal | None


def initialize(connection) -> None:
    connection.execute("CREATE SCHEMA IF NOT EXISTS stocker_sim")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.positions (
            security_id text PRIMARY KEY,
            shares numeric NOT NULL CHECK (shares >= 0 AND shares < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.closing_equity (
            plan_request_id text PRIMARY KEY,
            session date NOT NULL,
            equity numeric NOT NULL CHECK (equity > 0 AND equity < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.opening_actions (
            plan_request_id text PRIMARY KEY,
            session date NOT NULL,
            events jsonb NOT NULL CHECK (jsonb_typeof(events) = 'array')
        )
    """)
    connection.execute("""
        ALTER TABLE stocker_sim.opening_actions ADD COLUMN IF NOT EXISTS evidence jsonb
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.action_ids (
            action_id uuid PRIMARY KEY,
            plan_request_id text NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.claims (
            action_id uuid PRIMARY KEY,
            security_id text NOT NULL,
            amount numeric NOT NULL CHECK (amount > 0 AND amount < 'Infinity'::numeric),
            payable date NOT NULL,
            activity_id text UNIQUE
        )
    """)
    connection.execute("""
        ALTER TABLE stocker_sim.claims ADD COLUMN IF NOT EXISTS ordinary_dividend boolean NOT NULL DEFAULT false
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.opening_lots (
            plan_request_id text NOT NULL,
            security_id text NOT NULL,
            slot integer NOT NULL CHECK (slot >= 0),
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric),
            PRIMARY KEY (plan_request_id, security_id, slot)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.cash (
            account boolean PRIMARY KEY DEFAULT true CHECK (account),
            balance numeric NOT NULL CHECK (balance >= 0 AND balance < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.quotes (
            security_id text PRIMARY KEY,
            price numeric(20, 9) NOT NULL CHECK (price > 0 AND price < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.fills (
            client_order_id text PRIMARY KEY,
            security_id text NOT NULL REFERENCES stocker_sim.positions (security_id),
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.rejections (
            client_order_id text PRIMARY KEY,
            security_id text NOT NULL,
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        ALTER TABLE stocker_sim.fills
            ADD COLUMN IF NOT EXISTS price numeric CHECK (price > 0 AND price < 'Infinity'::numeric),
            ADD COLUMN IF NOT EXISTS notional numeric
                CHECK ((price IS NULL) = (notional IS NULL)
                       AND (notional IS NULL OR (notional > 0 AND notional < 'Infinity'::numeric))),
            ADD COLUMN IF NOT EXISTS proceeds numeric
                CHECK (proceeds IS NULL OR (notional IS NULL AND proceeds > 0 AND proceeds < 'Infinity'::numeric))
    """)
    add_notional_size(connection, "stocker_sim.rejections")
    connection.execute("""
        ALTER TABLE stocker_sim.rejections
            ADD COLUMN IF NOT EXISTS reason text NOT NULL DEFAULT 'POSITION_MISMATCH'
    """)
    connection.execute("""
        DO $$
        BEGIN
            IF to_regclass('stocker_sim.order_ids') IS NULL THEN
                CREATE TABLE stocker_sim.order_ids (client_order_id text PRIMARY KEY);
                INSERT INTO stocker_sim.order_ids (client_order_id)
                    SELECT client_order_id FROM stocker_sim.fills
                    UNION SELECT client_order_id FROM stocker_sim.rejections;
            END IF;
        END
        $$
    """)


def claim_order(connection, client_order_id: str) -> bool:
    claim = connection.execute(
        """INSERT INTO stocker_sim.order_ids (client_order_id) VALUES (%s)
           ON CONFLICT DO NOTHING""",
        (client_order_id,),
    )
    return claim.rowcount == 1


def sell_full_position(
    connection, client_order_id: str, security_id: str, shares: Decimal,
) -> None:
    sell_to_position(connection, client_order_id, security_id, shares, Decimal(0))


def sell_to_position(connection, client_order_id: str, security_id: str,
                     shares: Decimal, retain: Decimal, price: Decimal | None = None) -> None:
    if shares <= 0 or retain < 0:
        raise ValueError("Invalid sale or retained quantity")
    with read_committed_transaction(connection):
        if not claim_order(connection, client_order_id):
            return

        settlement = connection.execute(
            """UPDATE stocker_sim.positions AS position SET shares = %s
               FROM stocker_sim.quotes AS quote
               WHERE position.security_id = %s AND position.shares = %s::numeric + %s
                 AND quote.security_id = position.security_id AND quote.price = COALESCE(%s, quote.price)
               RETURNING quote.price * %s""",
            (retain, security_id, shares, retain, price, shares),
        ).fetchone()
        if settlement is None:
            priced = connection.execute(
                "SELECT price FROM stocker_sim.quotes WHERE security_id = %s", (security_id,),
            ).fetchone()
            reason = "POSITION_MISMATCH" if priced is not None else "SIMULATED_QUOTE_MISSING"
            if price is not None and priced and priced[0] != price:
                reason = "SIMULATED_QUOTE_CHANGED"
            return record_rejection(connection, client_order_id, security_id, reason, shares=shares)
        proceeds, = settlement
        connection.execute(
            """INSERT INTO stocker_sim.cash (balance) VALUES (%s)
               ON CONFLICT (account) DO UPDATE SET balance = cash.balance + excluded.balance""",
            (proceeds,),
        )
        connection.execute(
            """INSERT INTO stocker_sim.fills (client_order_id, security_id, shares, proceeds)
               VALUES (%s, %s, %s, %s)""",
            (client_order_id, security_id, shares, proceeds),
        )


def buy_units(notional: Decimal, price: Decimal) -> Fraction:
    return Fraction(notional) * 10**SHARE_DECIMAL_PLACES / Fraction(price)


def buy_by_notional(connection, client_order_id: str, security_id: str, notional: Decimal,
                    expected: tuple[Decimal, Decimal] | None = None) -> None:
    with read_committed_transaction(connection):
        if not claim_order(connection, client_order_id):
            return

        quote = connection.execute(
            """SELECT q.price, COALESCE(p.shares, 0)
               FROM stocker_sim.quotes q LEFT JOIN stocker_sim.positions p USING (security_id)
               WHERE q.security_id = %s""", (security_id,),
        ).fetchone()
        if quote is None:
            return record_rejection(connection, client_order_id, security_id, "SIMULATED_QUOTE_MISSING",
                                    notional=notional)
        price = quote[0]
        if expected is not None and quote != expected:
            reason = "SIMULATED_QUOTE_CHANGED" if price != expected[0] else "POSITION_MISMATCH"
            return record_rejection(connection, client_order_id, security_id, reason, notional=notional)
        share_units = buy_units(notional, price)
        if share_units.denominator != 1:
            return record_rejection(connection, client_order_id, security_id, "UNREPRESENTABLE_BUY_SHARES",
                                    notional=notional)

        debit = connection.execute(
            "UPDATE stocker_sim.cash SET balance = balance - %s WHERE account AND balance >= %s",
            (notional, notional),
        )
        if debit.rowcount == 0:
            return record_rejection(connection, client_order_id, security_id, "INSUFFICIENT_CASH", notional=notional)
        shares = Decimal(f"{share_units.numerator}e-{SHARE_DECIMAL_PLACES}")
        connection.execute(
            """INSERT INTO stocker_sim.positions (security_id, shares) VALUES (%s, %s)
               ON CONFLICT (security_id) DO UPDATE SET shares = positions.shares + excluded.shares""",
            (security_id, shares),
        )
        connection.execute(
            """INSERT INTO stocker_sim.fills (client_order_id, security_id, shares, notional, price)
               VALUES (%s, %s, %s, %s, %s)""",
            (client_order_id, security_id, shares, notional, price),
        )


def record_rejection(
    connection, client_order_id: str, security_id: str, reason: str,
    *, shares: Decimal | None = None, notional: Decimal | None = None,
) -> None:
    connection.execute(
        """INSERT INTO stocker_sim.rejections (client_order_id, security_id, shares, notional, reason)
           VALUES (%s, %s, %s, %s, %s)""",
        (client_order_id, security_id, shares, notional, reason),
    )


def expire_unsubmitted_order(
    connection, client_order_id: str, security_id: str, *, shares: Decimal | None, notional: Decimal | None,
) -> Outcome | None:
    with read_committed_transaction(connection):
        # The unique ID also fences any delivery racing this expiry.
        claim = connection.execute(
            """INSERT INTO stocker_sim.order_ids (client_order_id)
               SELECT %(order_id)s WHERE NOT EXISTS (
                   SELECT 1 FROM stocker_sim.fills WHERE client_order_id = %(order_id)s
                   UNION ALL
                   SELECT 1 FROM stocker_sim.rejections WHERE client_order_id = %(order_id)s
               ) ON CONFLICT DO NOTHING""",
            {"order_id": client_order_id},
        )
        if claim.rowcount == 0:
            return None
        reason = "SIMULATED_ORDER_EXPIRED"
        record_rejection(connection, client_order_id, security_id, reason, shares=shares, notional=notional)
        return Outcome(security_id, shares, notional, None, None, reason, None)


def find_outcome(connection, client_order_id: str) -> Outcome | None:
    rows = connection.execute(
        """SELECT fill.security_id, fill.shares, fill.notional, fill.price, position.shares, NULL, fill.proceeds
           FROM stocker_sim.fills AS fill
           JOIN stocker_sim.positions AS position USING (security_id)
           WHERE fill.client_order_id = %(order_id)s
           UNION ALL
           SELECT security_id, shares, notional, NULL, NULL, reason, NULL
           FROM stocker_sim.rejections WHERE client_order_id = %(order_id)s""",
        {"order_id": client_order_id},
    ).fetchall()
    return Outcome(*rows[0]) if len(rows) == 1 else None
