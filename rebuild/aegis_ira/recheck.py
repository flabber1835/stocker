"""Compare complete transaction-local database images around an offline observation."""
from collections import Counter

from .guard_journal import _require


_TABLES = (
    "gate", "history", "openings", "intents", "delivery", "confirmed", "incidents",
    "fence", "conflicts", "clocks", "recoveries", "activities",
)
# Only static identifiers. Keep relation identities even for empty tables. Ignore
# xmax, which may change when our own transaction takes a row lock.
_ROWS = " UNION ALL ".join(
    f"""SELECT '{table}', r.tableoid, r.ctid, r.xmin, pg_catalog.sha256(pg_catalog.record_send(r))
          FROM roth_execution.{table} AS r"""
    for table in _TABLES
)
_LIMIT = 128_000
_SQL = f"""
    WITH images(name, relation, location, born, content) AS (
      SELECT c.relname::text, c.oid, NULL::tid, NULL::xid, NULL::bytea
        FROM pg_catalog.pg_class AS c
        WHERE c.relnamespace='roth_execution'::regnamespace AND c.relkind IN ('r','p','f','v','m')
      UNION ALL {_ROWS}
    )
    SELECT name, relation, location::text, born::text, content FROM images
    ORDER BY (images.location IS NOT NULL), name COLLATE "C", relation, images.location
    LIMIT %s
"""


def snapshot(ledger):
    rows = ledger.execute(_SQL, (_LIMIT + 1,)).fetchall()
    _require(len(rows) <= _LIMIT)
    relations = {name: oid for name, oid, loc, _, _ in rows if loc is None}
    _require(relations.keys() == set(_TABLES))
    _require(all(relations[name] == oid and (loc is None or type(digest) is bytes and len(digest) == 32)
                 for name, oid, loc, _, digest in rows))
    return rows


def after_claim(ledger, before, orders):
    """The first stage of a new day only appends. Even an identical rewrite changes its row version."""
    initial = set(before)
    image = snapshot(ledger)
    current = set(image)
    _require(initial <= current)
    additions = Counter(row[0] for row in current - initial)
    _require(additions == Counter(history=1, openings=1, intents=orders, delivery=orders))
    return image
