"""Retained pre-consolidation PG edge oracle, base 94c621d1."""
def _account_edge(conn, anchor, latest, *, completed_now, added_opening):
    # The old anchor must still be exactly the signed physical row. The second
    # predicate is the installed trigger's skip predicate, evaluated by PostgreSQL.
    proof = conn.execute("SELECT old.xmin::text,old.ctid::text,new.xmin::text,new.ctid::text,"
        "NOT (new.observed_at>=old.observed_at "
        "AND new.observed_at-old.observed_at<=interval '10 minutes' "
        "AND (new.observed_at AT TIME ZONE 'America/New_York')::date="
        "(old.observed_at AT TIME ZONE 'America/New_York')::date "
        "AND (to_jsonb(new)-'seq'-'observed_at') IS NOT DISTINCT FROM "
        "(to_jsonb(old)-'seq'-'observed_at')),"
        "(CASE WHEN %s THEN (to_jsonb(new)-'seq'-'observed_at'-'equity') "
        "#- '{flags,operator_opening_observation}' ELSE to_jsonb(new)-'seq'-'observed_at'-'equity' END) "
        "IS NOT DISTINCT FROM "
        "(to_jsonb(old)-'seq'-'observed_at'-'equity'),"
        "new.observed_at>=old.observed_at,new.observed_at,"
        "new.observed_at-old.observed_at<=interval '10 minutes' "
        "AND (new.observed_at AT TIME ZONE 'America/New_York')::date="
        "(old.observed_at AT TIME ZONE 'America/New_York')::date,"
        "CASE WHEN old.equity NOT IN ('NaN'::numeric,'Infinity'::numeric) "
        "AND new.equity NOT IN ('NaN'::numeric,'Infinity'::numeric) "
        "THEN old.equity>0 AND new.equity>0 ELSE false END "
        "FROM sentinel_broker_account_evidence old,sentinel_broker_account_evidence new "
        "WHERE old.seq=%s AND new.seq=%s", (added_opening, int(anchor[0]), int(latest[0]))).fetchone()
    if completed_now is not None and (proof is None or proof[8:] != (True, True)
                                      or proof[7] > completed_now):
        return False
    return (proof is not None and tuple(proof[:2]) == tuple(anchor[1:])
            and tuple(proof[2:4]) == tuple(latest[1:])
            and proof[4:7] == (True, True, True))
