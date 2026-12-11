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
) -> Decimal:
    with connection.transaction():
        position = connection.execute(
            """UPDATE stocker_sim.positions SET shares = 0
               WHERE security_id = %s AND shares = %s
               RETURNING security_id""",
            (security_id, shares),
        ).fetchone()
        if position is None:
            raise PositionMismatch(security_id)
        row = connection.execute(
            """INSERT INTO stocker_sim.fills (client_order_id, security_id, shares)
               VALUES (%s, %s, %s) RETURNING shares""",
            (client_order_id, security_id, shares),
        ).fetchone()
    return row[0]


def position_shares(connection, security_id: str) -> Decimal | None:
    row = connection.execute(
        "SELECT shares FROM stocker_sim.positions WHERE security_id = %s",
        (security_id,),
    ).fetchone()
    return row[0] if row else None
