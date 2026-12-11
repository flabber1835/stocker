"""A durable broker simulator for immediate full-exit fills."""

from decimal import Decimal


class PositionMismatch(ValueError):
    """The simulated holding differs from the planned full exit."""


def initialize(connection) -> None:
    connection.execute("CREATE SCHEMA IF NOT EXISTS stocker_sim")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.positions (
            security_id text PRIMARY KEY,
            shares numeric NOT NULL CHECK (shares >= 0 AND shares < 'Infinity'::numeric)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_sim.fills (
            client_order_id text PRIMARY KEY,
            security_id text NOT NULL REFERENCES stocker_sim.positions (security_id),
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric)
        )
    """)


def sell_full_position(
    connection, client_order_id: str, security_id: str, shares: Decimal,
) -> None:
    with connection.transaction():
        position = connection.execute(
            """UPDATE stocker_sim.positions SET shares = 0
               WHERE security_id = %s AND shares = %s
               RETURNING security_id""",
            (security_id, shares),
        ).fetchone()
        if position is None:
            raise PositionMismatch(security_id)
        connection.execute(
            """INSERT INTO stocker_sim.fills (client_order_id, security_id, shares)
               VALUES (%s, %s, %s)""",
            (client_order_id, security_id, shares),
        )


def find_fill(connection, client_order_id: str) -> tuple[str, Decimal, Decimal] | None:
    return connection.execute(
        """SELECT fill.security_id, fill.shares, position.shares
           FROM stocker_sim.fills AS fill
           JOIN stocker_sim.positions AS position USING (security_id)
           WHERE fill.client_order_id = %s""",
        (client_order_id,),
    ).fetchone()
