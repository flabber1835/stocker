"""Exact idle-cycle SQL counterpart retained from base 2cb54c540d230a908a8b015bf0154db7e56f04f2."""
from __future__ import annotations
import psycopg


def idle_cycle_witness(conn, spec: CycleSpec):
    """Prove all ordinary idle lineage dependencies within a bounded read budget."""
    from sentinel import operational_ddl_epoch
    from sentinel.operational_catalog import OperationalCatalogRefused

    try:
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL statement_timeout='750ms'")
            row = conn.execute('''
                WITH waiting AS MATERIALIZED (
                    SELECT c.cycle_id,c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,
                           c.decision_session,c.control_generation FROM sentinel_automation_cycles c
                    WHERE c.cycle_id=ANY(%s) AND c.control_generation=%s
                      AND NOT c.historical_state_only
                      AND ((c.state='WAITING_OPEN' AND clock_timestamp()<c.execute_at) OR
                           (c.state IN ('SUCCEEDED','MISSED_STATE_ONLY','SUPERSEDED')
                            AND clock_timestamp()<c.execution_close_at))
                      AND NOT EXISTS (SELECT 1 FROM sentinel_automation_cycles other
                           WHERE other.cycle_id<>c.cycle_id AND
                           (other.state NOT IN ('SUCCEEDED','MISSED_STATE_ONLY','SUPERSEDED','BLOCKED')
                            OR (NOT other.historical_state_only AND
                                (other.decision_session,other.created_at)>=(c.decision_session,c.created_at))))
                ), lineage AS MATERIALIZED (
                    SELECT h.cycle_id, h.failure_code,
                           concat_ws(':',h.tableoid,h.xmin,h.ctid) AS version
                    FROM sentinel_automation_cycles h JOIN waiting c ON
                         h.cycle_id=c.cycle_id OR
                         ((h.deployment_id,h.broker,h.broker_account_id,h.takeover_epoch,h.decision_session)
                         =(c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,c.decision_session)
                         AND h.control_generation<c.control_generation)
                    LIMIT 33
                )
                SELECT c.cycle_id, system_identifier::text, current_database(), pg_postmaster_start_time(),
                       floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296)::bigint,
                       pg_relation_filenode('sentinel_automation_cycles'::regclass),
                       pg_relation_filenode('sentinel_automation_cycle_events'::regclass),
                       ARRAY(SELECT concat_ws(':',h.cycle_id,h.version) FROM lineage h ORDER BY h.cycle_id),
                       ARRAY(SELECT concat_ws(':',e.cycle_id,e.seq,e.tableoid,e.xmin,e.ctid)
                             FROM sentinel_automation_cycle_events e JOIN lineage h USING (cycle_id)
                             ORDER BY e.cycle_id,e.seq LIMIT 257)
                FROM waiting c CROSS JOIN pg_control_system()
                WHERE current_setting('session_replication_role')='origin'
                  AND pg_current_xact_id_if_assigned() IS NULL
                  AND to_regclass('public.sentinel_operational_ddl_epoch') IS NOT NULL
                  AND NOT EXISTS (SELECT FROM lineage WHERE failure_code='STALE_PREFLIGHT_RECOVERED')
                  AND NOT EXISTS (SELECT FROM sentinel_automation_cycle_events e JOIN lineage h USING(cycle_id)
                      WHERE e.from_state IS NULL AND e.detail ?| ARRAY[
                        'owner_paper_continuation','paper_debug_configuration','recovery_authorization_generation'])
                ''', ([spec.cycle_id, spec.generation_cycle_id], spec.control_generation)).fetchone()
            if row is None or not 0 < len(row[7]) <= 32 or not 0 < len(row[8]) <= 256:
                return None
            return row[0], row[1:], operational_ddl_epoch.current(conn)
    except (psycopg.Error, OperationalCatalogRefused):
        return None
