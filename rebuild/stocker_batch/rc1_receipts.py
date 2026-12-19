"""Bounded, ordered reads for a full simulator replay under the caller's lock."""

from collections import defaultdict
from contextlib import contextmanager

from . import execution
from .planning import PlanningRefused

GROUP_SIZE = 32


def _invalid():
    return PlanningRefused("RC1_RESTART_CONFLICT", "Check the original simulator receipts and balances")


def _outcomes(db, keys):
    intents, fills, rejected = defaultdict(list), {}, {}
    rows = db.execute(f"""
        SELECT i.plan_request_id, i.client_order_id, i.kind, i.security_id, i.shares, i.notional, i.result,
               o.client_order_id IS NOT NULL, f.security_id, f.shares, f.price, f.notional, f.proceeds,
               r.security_id, r.shares, r.notional, r.reason
        FROM {execution.INTENTS} i
        LEFT JOIN stocker_sim.order_ids o USING (client_order_id)
        LEFT JOIN stocker_sim.fills f USING (client_order_id)
        LEFT JOIN stocker_sim.rejections r USING (client_order_id)
        WHERE i.plan_request_id = ANY(%s)
    """, (keys,))
    for row in rows:
        key, oid = row[:2]
        intents[key].append(row[1:7])
        registered, fill, refusal = row[7], row[8:13], row[13:]
        if int(registered) != int(fill[0] is not None) + int(refusal[0] is not None):
            raise _invalid()
        if fill[0] is not None:
            fills[oid] = fill
        if refusal[0] is not None:
            rejected[oid] = list(refusal)
    return intents, fills, rejected


def _groups(db, cursor):
    orders = filled = refused = 0
    while group := cursor.fetchmany(GROUP_SIZE):
        intents, fills, rejected = _outcomes(db, [row[1] for row in group])
        filled += len(fills)
        refused += len(rejected)
        for row in group:
            rows = intents.pop(row[1], ())
            orders += len(rows)
            yield row, rows, fills, rejected
        if intents or fills or rejected:
            raise _invalid()
    # Opening keys and order IDs are unique. Catch rows outside the joined groups.
    totals = db.execute(f"""
        SELECT (SELECT count(*) FROM {execution.INTENTS}), (SELECT count(*) FROM stocker_sim.fills),
               (SELECT count(*) FROM stocker_sim.rejections), (SELECT count(*) FROM stocker_sim.order_ids)
    """).fetchone()
    if totals != (orders, filled, refused, filled + refused):
        raise _invalid()


@contextmanager
def read(db):
    with db.transaction(), db.cursor(name="rc1_openings") as cursor:
        cursor.execute(f"""
            SELECT a.session, a.plan_request_id, p.plan_digest, a.evidence, f.result, a.events,
                   r.plan_digest, p.account, r.review, r.input_digest, r.leader_marks, r.leader_confirmation
            FROM stocker_sim.opening_actions a
            FULL JOIN stocker_rebuild.rc1_rehearsal r ON (a.plan_request_id,a.session)=(r.request_id,r.session)
            LEFT JOIN stocker_rebuild.rc1_publication p ON p.request_id=a.plan_request_id
            LEFT JOIN {execution.PREFLIGHT} f ON (f.plan_request_id,f.target_session)=(a.plan_request_id,a.session)
            ORDER BY a.session
        """)
        yield _groups(db, cursor)
