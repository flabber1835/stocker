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


def initialize(connection) -> None:
    connection.execute("CREATE SCHEMA IF NOT EXISTS stocker_sim")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.positions (
            security_id text PRIMARY KEY,
            shares numeric NOT NULL CHECK (shares >= 0 AND shares < 'Infinity'::numeric)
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
                       AND (notional IS NULL OR (notional > 0 AND notional < 'Infinity'::numeric)))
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
    with read_committed_transaction(connection):
        if not claim_order(connection, client_order_id):
            return

        position = connection.execute(
            """UPDATE stocker_sim.positions SET shares = 0
               WHERE security_id = %s AND shares = %s
               RETURNING security_id""",
            (security_id, shares),
        ).fetchone()
        if position is None:
            connection.execute(
                """INSERT INTO stocker_sim.rejections (client_order_id, security_id, shares)
                   VALUES (%s, %s, %s)""",
                (client_order_id, security_id, shares),
            )
            return
        connection.execute(
            """INSERT INTO stocker_sim.fills (client_order_id, security_id, shares)
               VALUES (%s, %s, %s)""",
            (client_order_id, security_id, shares),
        )


def buy_by_notional(connection, client_order_id: str, security_id: str, notional: Decimal) -> None:
    with read_committed_transaction(connection):
        if not claim_order(connection, client_order_id):
            return

        quote = connection.execute(
            "SELECT price FROM stocker_sim.quotes WHERE security_id = %s", (security_id,),
        ).fetchone()
        if quote is None:
            return reject_buy(connection, client_order_id, security_id, notional, "SIMULATED_QUOTE_MISSING")
        price, = quote
        share_units = Fraction(notional) * 10**SHARE_DECIMAL_PLACES / Fraction(price)
        if share_units.denominator != 1:
            return reject_buy(connection, client_order_id, security_id, notional, "UNREPRESENTABLE_BUY_SHARES")

        debit = connection.execute(
            "UPDATE stocker_sim.cash SET balance = balance - %s WHERE account AND balance >= %s",
            (notional, notional),
        )
        if debit.rowcount == 0:
            return reject_buy(connection, client_order_id, security_id, notional, "INSUFFICIENT_CASH")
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


def reject_buy(connection, client_order_id: str, security_id: str, notional: Decimal, reason: str) -> None:
    connection.execute(
        """INSERT INTO stocker_sim.rejections (client_order_id, security_id, notional, reason)
           VALUES (%s, %s, %s, %s)""",
        (client_order_id, security_id, notional, reason),
    )


def find_outcome(connection, client_order_id: str) -> Outcome | None:
    rows = connection.execute(
        """SELECT fill.security_id, fill.shares, fill.notional, fill.price, position.shares, NULL
           FROM stocker_sim.fills AS fill
           JOIN stocker_sim.positions AS position USING (security_id)
           WHERE fill.client_order_id = %(order_id)s
           UNION ALL
           SELECT security_id, shares, notional, NULL, NULL, reason
           FROM stocker_sim.rejections WHERE client_order_id = %(order_id)s""",
        {"order_id": client_order_id},
    ).fetchall()
    return Outcome(*rows[0]) if len(rows) == 1 else None
