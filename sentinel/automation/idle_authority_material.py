"""Current native headers for one already qualified idle authority subject."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json

import psycopg
from psycopg import pq, rows
from psycopg.types.json import JsonbLoader

from sentinel.automation.history_material import MAX_EVENTS as MAX_CONTROL_EVENTS
from sentinel.automation.model import LeaderPermit


_TABLES = [
    'sentinel_automation_control', 'sentinel_automation_events', 'sentinel_automation_lease',
    'sentinel_execution_authority_state', 'sentinel_signed_execution_certificates',
    'sentinel_execution_certificate_lifecycle', 'sentinel_execution_certificate_revocations',
    'sentinel_execution_key_revocations', 'sentinel_rollout_state',
    'sentinel_corpus_publications', 'sentinel_publication_validation_receipts',
    'sentinel_operational_snapshots', 'sentinel_snapshot_jobs',
    'sentinel_operational_ddl_epoch',
]


@dataclass(frozen=True)
class Header:
    observed_at: datetime
    not_before: datetime
    expires_at: datetime
    identity: tuple
    lease_expires_at: datetime | None = None

    def live(self, *, observation_only: bool) -> bool:
        return self.observed_at >= self.not_before and (
            observation_only or self.observed_at < self.expires_at)


@dataclass(frozen=True)
class Material:
    attestation: tuple[datetime, tuple]
    header: Header
    observation_only: bool
    permit: LeaderPermit | None = None
    certificate_sha256: str | None = None

    def matches(self, header: Header) -> bool:
        return (header.identity == self.header.identity
                and header.not_before == self.header.not_before
                and header.expires_at == self.header.expires_at
                and header.observed_at >= self.header.observed_at
                and header.live(observation_only=self.observation_only))


def read(conn, permit: LeaderPermit, *, certificate_sha256: str) -> Header | None:
    """One MVCC read of only the native counterparts of the canonical inputs."""
    if (not isinstance(conn, psycopg.Connection) or conn.autocommit
            or conn.cursor_factory is not psycopg.Cursor or conn.row_factory is not rows.tuple_row
            or conn.info.parameter_status('is_superuser') != 'on'
            or conn.adapters.get_loader(3802, pq.Format.TEXT) is not JsonbLoader
            or getattr(JsonbLoader, '_loads', None) is not json.loads
            or conn.info.transaction_status not in (pq.TransactionStatus.IDLE, pq.TransactionStatus.INTRANS)):
        return None
    try:
        # The rollback or nested savepoint keeps an unsupported catalog from
        # poisoning the ordinary foreground check.
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL statement_timeout='500ms'")
            row = conn.execute("""
                WITH sampled AS MATERIALIZED (SELECT clock_timestamp() AS at),
                relations AS MATERIALIZED (
                    SELECT c.oid,c.xmin,c.ctid,pg_relation_filenode(c.oid) AS storage
                    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relname=ANY(%s::name[])
                      AND c.relkind='r' AND c.relpersistence='p'
                      AND NOT (c.relrowsecurity OR c.relforcerowsecurity
                               OR c.relhasrules OR c.relispartition)
                      AND NOT EXISTS (SELECT FROM pg_catalog.pg_inherits i
                                      WHERE c.oid IN (i.inhparent,i.inhrelid))
                ), latest AS MATERIALIZED (
                    SELECT version,tableoid,xmin,ctid FROM public.sentinel_corpus_publications
                    ORDER BY version DESC LIMIT 1
                ), control_events AS MATERIALIZED (
                    SELECT seq,tableoid,xmin,ctid FROM public.sentinel_automation_events
                    ORDER BY seq LIMIT %s
                )
                SELECT q.at,c.not_before,c.expires_at,h.expires_at,
                    s.system_identifier,d.oid,d.datname,pg_postmaster_start_time(),
                    current_user,session_user,current_setting('TimeZone'),current_setting('DateStyle'),
                    floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
                    ARRAY(SELECT ROW(oid,xmin,ctid,storage)::text FROM relations ORDER BY oid),
                    ROW(e.incarnation,e.epoch,e.tableoid,e.xmin,e.ctid)::text,
                    ROW(t.oid,t.xmin,t.ctid,t.evtfoid,f.xmin,f.ctid)::text,
                    ROW(k.tableoid,k.xmin,k.ctid)::text,
                    ROW(a.tableoid,a.xmin,a.ctid)::text,
                    ROW(c.tableoid,c.xmin,c.ctid)::text,
                    ROW(l.tableoid,l.xmin,l.ctid)::text,
                    ROW(v.tableoid,v.xmin,v.ctid)::text,
                    ROW(p.version,p.tableoid,p.xmin,p.ctid)::text,
                    ROW(r.tableoid,r.xmin,r.ctid)::text,
                    ROW(o.tableoid,o.xmin,o.ctid)::text,
                    ROW(j.tableoid,j.xmin,j.ctid)::text,
                    sha256(convert_to(ARRAY(SELECT ROW(seq,tableoid,xmin,ctid)::text
                        FROM control_events ORDER BY seq)::text,'UTF8'))
                FROM sampled q CROSS JOIN latest p
                CROSS JOIN pg_catalog.pg_control_system() s
                JOIN pg_catalog.pg_database d ON d.datname=current_database()
                JOIN public.sentinel_automation_control k ON k.id=1
                JOIN public.sentinel_automation_lease h ON h.id=k.id
                JOIN public.sentinel_execution_authority_state a ON a.id=1
                JOIN public.sentinel_signed_execution_certificates c
                    ON c.certificate_sha256=a.active_certificate_sha256
                JOIN public.sentinel_execution_certificate_lifecycle l
                    ON l.certificate_sha256=c.certificate_sha256
                JOIN public.sentinel_rollout_state v ON v.id=1
                JOIN public.sentinel_operational_ddl_epoch e ON e.id=1
                JOIN pg_catalog.pg_event_trigger t
                    ON t.evtname='sentinel_operational_evidence_ddl_changed'
                JOIN pg_catalog.pg_proc f ON f.oid=t.evtfoid
                LEFT JOIN public.sentinel_publication_validation_receipts r
                    ON r.publication_version=p.version
                LEFT JOIN public.sentinel_operational_snapshots o ON o.publication_version=p.version
                LEFT JOIN public.sentinel_snapshot_jobs j ON j.job_id=o.job_id
                WHERE current_setting('transaction_isolation')='read committed'
                  AND current_setting('session_replication_role')='origin'
                  AND current_schemas(true)=ARRAY['pg_catalog','public']::name[]
                  AND pg_my_temp_schema()=0 AND current_user=session_user AND NOT pg_is_in_recovery()
                  AND pg_current_xact_id_if_assigned() IS NULL
                  AND t.evtenabled='O' AND t.evtevent='ddl_command_end' AND t.evttags IS NULL
                  AND f.oid=to_regprocedure('public.sentinel_operational_evidence_ddl_changed()')
                  AND (SELECT count(*) FROM relations)=%s
                  AND (SELECT count(*) FROM control_events)<=%s
                  AND k.enabled AND NOT k.kill_switch_engaged AND k.broker='alpaca'
                  AND k.generation=h.control_generation AND k.certificate_sha256=c.certificate_sha256
                  AND h.holder_id=%s AND h.fence_token=%s AND h.control_generation=%s
                  AND h.acquired_at=%s AND h.expires_at>q.at
                  AND c.certificate_sha256=%s AND l.status='ACTIVE'
                  AND NOT EXISTS (SELECT FROM public.sentinel_execution_certificate_revocations x
                                  WHERE x.certificate_sha256=c.certificate_sha256)
                  AND NOT EXISTS (SELECT FROM public.sentinel_execution_key_revocations x
                                  WHERE x.key_id=c.key_id)
                """, (_TABLES, MAX_CONTROL_EVENTS + 1, len(_TABLES), MAX_CONTROL_EVENTS,
                      permit.holder_id, permit.fence_token,
                      permit.control_generation, permit.acquired_at, certificate_sha256)).fetchone()
    except psycopg.Error:
        return None
    if row is None:
        return None
    return Header(row[0], row[1], row[2], row[4:], lease_expires_at=row[3])
