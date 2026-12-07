"""PostgreSQL-backed control, leader fencing, and durable cycle state."""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, Mapping

import psycopg

from sentinel.automation import parked_wait
from sentinel.automation.cycle_material import read as _read_cycle_rows
from sentinel.automation.model import (
    AutomationControl,
    AutomationRefused,
    ControlBinding,
    CycleRecord,
    CycleSpec,
    CycleState,
    ImmutableCycleChanged,
    InvalidCycleTransition,
    LeaderPermit,
    MissingAutomationState,
    ProspectiveReplacementRefused,
    StaleLeaderRefused,
)
from sentinel.execution.journal import WriterLockUnavailable, writer_lock


class CycleCreationBusy(WriterLockUnavailable):
    """Only the scheduling writer's initial ownership attempt was busy."""


class SchedulerAlreadyOwned(AutomationRefused):
    """A different worker currently owns scheduling."""


class ParkedSchedulerAlreadyOwned(SchedulerAlreadyOwned):
    """A different scheduler has current lease-free PARKED progress."""


_CONTROL_COLUMNS = (
    "enabled,generation,kill_switch_engaged,deployment_id,broker,"
    "broker_account_id,takeover_epoch,certificate_sha256,rollout_mode,"
    "rollout_version,config_sha256,authority_verdict,authority_detail,"
    "authority_checked_at,enabled_at,disabled_at,updated_at"
)
_CYCLE_COLUMNS = (
    "cycle_id,state,decision_session,effective_session,deployment_id,broker,"
    "broker_account_id,takeover_epoch,control_generation,certificate_sha256,"
    "rollout_mode,rollout_version,config_sha256,decision_close_at,prepare_at,"
    "execution_open_at,execute_at,execution_close_at,historical_state_only,"
    "plan_id,data_version,"
    "publication_fingerprint,state_fingerprint,plan_fingerprint,"
    "last_clean_reconciliation_id,attempt_count,next_wake_at,last_fence_token,"
    "failure_code,failure_detail,diagnostic,created_at,updated_at,completed_at"
)
_CYCLE_COLUMNS_ALIASED = ",".join(
    f"c.{column}" for column in _CYCLE_COLUMNS.split(","))


def _json(value: Mapping[str, Any] | None) -> str:
    return json.dumps(
        dict(value or {}), sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, default=str)


def _require_text(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AutomationRefused(f"{label} must be non-empty")
    return value.strip()


def _control(row) -> AutomationControl:
    return AutomationControl.model_validate(dict(zip(
        (
            "enabled", "generation", "kill_switch_engaged",
            "deployment_id", "broker", "broker_account_id", "takeover_epoch",
            "certificate_sha256", "rollout_mode", "rollout_version",
            "config_sha256", "authority_verdict", "authority_detail",
            "authority_checked_at", "enabled_at", "disabled_at", "updated_at",
        ), row, strict=True)))


def _cycle(row) -> CycleRecord:
    names = _CYCLE_COLUMNS.split(",")
    return CycleRecord.model_validate(dict(zip(names, row, strict=True)))


def _load_control_row(conn, *, for_update: bool = False) -> AutomationControl:
    suffix = " FOR UPDATE" if for_update else ""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {_CONTROL_COLUMNS} FROM sentinel_automation_control "
            f"WHERE id=1{suffix}")
        row = cur.fetchone()
    if row is None:
        raise MissingAutomationState(
            "durable automation control is missing; schema startup does not "
            "repair operational intent")
    return _control(row)


def load_control(conn, *, for_update: bool = False) -> AutomationControl:
    from sentinel.automation.control_integrity import validate_control_lineage
    return validate_control_lineage(conn, _load_control_row(conn, for_update=for_update))


def control_generation_action(conn, *, generation: int) -> str | None:
    """Return the immutable action that created a control generation."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT action FROM sentinel_automation_events"
            " WHERE generation=%s ORDER BY seq DESC LIMIT 1", (generation,))
        row = cur.fetchone()
    return str(row[0]) if row is not None else None


def _insert_control_event(
        cur, *, generation: int, action: str, actor: str, reason: str,
        detail: Mapping[str, Any] | None = None) -> None:
    cur.execute(
        "INSERT INTO sentinel_automation_events"
        " (generation,action,actor,reason,detail)"
        " VALUES (%s,%s,%s,%s,%s::jsonb)",
        (generation, action, actor, reason, _json(detail)))


def _invalidate_lease(cur, *, require_live: bool = False) -> None:
    predicate = " AND expires_at>clock_timestamp()" if require_live else ""
    cur.execute(
        "UPDATE sentinel_automation_lease SET holder_id=NULL,"
        " control_generation=NULL,acquired_at=NULL,heartbeat_at=NULL,"
        " expires_at=NULL,updated_at=clock_timestamp() WHERE id=1" + predicate)
    if cur.rowcount != 1:
        if require_live:
            raise StaleLeaderRefused("automatic kill lost its live automation fence")
        raise MissingAutomationState(
            "durable automation lease singleton is missing")


def _finish_control_change(conn) -> AutomationControl:
    conn.commit()
    parked_wait.notify_committed_change(conn)
    return load_control(conn)


def activate(
        conn, *, binding: ControlBinding, actor: str,
        reason: str) -> AutomationControl:
    """Bind unattended authority; deliberately leave the kill engaged."""
    actor = _require_text(actor, "actor")
    reason = _require_text(reason, "reason")
    try:
        current = load_control(conn, for_update=True)
        if current.enabled:
            raise AutomationRefused(
                "automation is already enabled; deactivate before rebinding")
        generation = current.generation + 1
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_control SET enabled=TRUE,"
                " generation=%s,kill_switch_engaged=TRUE,deployment_id=%s,"
                " broker=%s,broker_account_id=%s,takeover_epoch=%s,"
                " certificate_sha256=%s,rollout_mode=%s,rollout_version=%s,"
                " config_sha256=%s,enabled_at=clock_timestamp(),"
                " disabled_at=NULL,authority_verdict=NULL,"
                " authority_detail=NULL,authority_checked_at=NULL,"
                " updated_at=clock_timestamp() WHERE id=1",
                (generation, binding.deployment_id, binding.broker,
                 binding.broker_account_id, binding.takeover_epoch,
                 binding.certificate_sha256, binding.rollout_mode,
                 binding.rollout_version, binding.config_sha256))
            _invalidate_lease(cur)
            _insert_control_event(
                cur, generation=generation, action="ACTIVATED", actor=actor,
                reason=reason, detail=binding.model_dump(mode="json"))
        return _finish_control_change(conn)
    except BaseException:
        conn.rollback()
        raise


def deactivate(
        conn, *, actor: str, reason: str) -> AutomationControl:
    """Disable automation and fence every old worker without broker contact."""
    actor = _require_text(actor, "actor")
    reason = _require_text(reason, "reason")
    try:
        current = load_control(conn, for_update=True)
        if not current.enabled:
            raise AutomationRefused("automation is already disabled")
        generation = current.generation + 1
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_control SET enabled=FALSE,"
                " generation=%s,kill_switch_engaged=TRUE,"
                " disabled_at=clock_timestamp(),authority_verdict=NULL,"
                " authority_detail=NULL,authority_checked_at=NULL,"
                " updated_at=clock_timestamp()"
                " WHERE id=1", (generation,))
            _invalidate_lease(cur)
            _insert_control_event(
                cur, generation=generation, action="DEACTIVATED", actor=actor,
                reason=reason)
        return _finish_control_change(conn)
    except BaseException:
        conn.rollback()
        raise


def engage_kill(
        conn, *, actor: str, reason: str) -> AutomationControl:
    """Immediately fence workers.  This never cancels or liquidates anything."""
    return _engage_kill(conn, permit=None, actor=actor, reason=reason)


def engage_kill_if_leader(
        conn, permit: LeaderPermit, *, actor: str, reason: str,
        before_mutation: Callable[[Any], None] | None = None) -> AutomationControl:
    """Latch a worker's refusal only under its original, still-live fence."""
    if not isinstance(permit, LeaderPermit):
        raise StaleLeaderRefused("automatic kill requires the original leader permit")
    return _engage_kill(conn, permit=permit, actor=actor, reason=reason,
                        before_mutation=before_mutation)


def _engage_kill(
        conn, *, permit: LeaderPermit | None, actor: str, reason: str,
        before_mutation: Callable[[Any], None] | None = None) -> AutomationControl:
    actor = _require_text(actor, "actor")
    reason = _require_text(reason, "reason")
    try:
        current = load_control(conn, for_update=True)
        if permit is not None and (not current.enabled or current.kill_switch_engaged
                                   or current.generation != permit.control_generation):
            raise StaleLeaderRefused("automation control changed before the automatic kill")
        if current.kill_switch_engaged:
            raise AutomationRefused(
                "automation kill switch is already engaged")
        generation = current.generation + 1
        with conn.cursor() as cur:
            if permit is not None:
                # Takeover locks control, then lease. Evaluate the database
                # clock after both locks, even if a heartbeat took time to finish.
                cur.execute(
                    "SELECT id FROM sentinel_automation_lease WHERE id=1 AND holder_id=%s"
                    " AND fence_token=%s AND control_generation=%s AND expires_at>clock_timestamp() FOR UPDATE",
                    (permit.holder_id, permit.fence_token, permit.control_generation))
                if cur.fetchone() is None:
                    raise StaleLeaderRefused("automatic kill lost its live automation fence")
                if before_mutation is not None:
                    before_mutation(conn)
            cur.execute(
                "UPDATE sentinel_automation_control SET generation=%s,"
                " kill_switch_engaged=TRUE,authority_verdict=NULL,"
                " authority_detail=NULL,authority_checked_at=NULL,"
                " updated_at=clock_timestamp()"
                " WHERE id=1", (generation,))
            _invalidate_lease(cur, require_live=permit is not None)
            _insert_control_event(
                cur, generation=generation, action="KILL_ENGAGED", actor=actor,
                reason=reason)
        return _finish_control_change(conn)
    except BaseException:
        conn.rollback()
        raise


def engage_config_mismatch_kill(
        conn, *, expected_generation: int,
        expected_config_sha256: str, actual_config_sha256: str
        ) -> AutomationControl:
    """Atomically latch a changed service configuration behind the kill.

    This is a system fencing action, not an operator shortcut around activation.
    Its compare-and-set identity prevents a stale process from overwriting a
    concurrent operator generation change.
    """
    for value, label in (
            (expected_config_sha256, "expected config SHA-256"),
            (actual_config_sha256, "actual config SHA-256")):
        if (not isinstance(value, str) or len(value) != 64
                or any(ch not in "0123456789abcdef" for ch in value)):
            raise AutomationRefused(f"{label} is malformed")
    try:
        current = load_control(conn, for_update=True)
        if (not current.enabled or current.kill_switch_engaged
                or current.generation != expected_generation
                or current.config_sha256 != expected_config_sha256):
            raise StaleLeaderRefused(
                "automation control changed before configuration fencing")
        if expected_config_sha256 == actual_config_sha256:
            raise AutomationRefused(
                "automation configuration still matches durable activation")
        generation = current.generation + 1
        detail = {
            "activated_config_sha256": expected_config_sha256,
            "observed_config_sha256": actual_config_sha256,
            "originating_generation": expected_generation,
        }
        reason = (
            "automatic kill: runtime automation configuration differs from "
            "durable activation")
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_control SET generation=%s,"
                " kill_switch_engaged=TRUE,authority_verdict=NULL,"
                " authority_detail=NULL,authority_checked_at=NULL,"
                " updated_at=clock_timestamp() WHERE id=1 AND generation=%s"
                " AND enabled AND NOT kill_switch_engaged"
                " AND config_sha256=%s",
                (generation, expected_generation, expected_config_sha256))
            if cur.rowcount != 1:
                raise StaleLeaderRefused(
                    "automation control raced configuration fencing")
            _invalidate_lease(cur)
            _insert_control_event(
                cur, generation=generation, action="KILL_ENGAGED",
                actor="sentinel-automation", reason=reason, detail=detail)
        return _finish_control_change(conn)
    except BaseException:
        conn.rollback()
        raise


def release_kill(
        conn, *, expected_binding: ControlBinding, actor: str,
        reason: str) -> AutomationControl:
    """Second explicit activation boundary, with exact identity confirmation."""
    actor = _require_text(actor, "actor")
    reason = _require_text(reason, "reason")
    try:
        current = load_control(conn, for_update=True)
        if not current.enabled:
            raise AutomationRefused(
                "automation is disabled; activate before releasing the kill")
        if not current.kill_switch_engaged:
            raise AutomationRefused(
                "automation kill switch is already released")
        if current.binding != expected_binding:
            raise AutomationRefused(
                "kill release identity does not match durable activation")
        generation = current.generation + 1
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_control SET generation=%s,"
                " kill_switch_engaged=FALSE,authority_verdict=NULL,"
                " authority_detail=NULL,authority_checked_at=NULL,"
                " updated_at=clock_timestamp()"
                " WHERE id=1", (generation,))
            _invalidate_lease(cur)
            _insert_control_event(
                cur, generation=generation, action="KILL_RELEASED", actor=actor,
                reason=reason, detail=expected_binding.model_dump(mode="json"))
        return _finish_control_change(conn)
    except BaseException:
        conn.rollback()
        raise


def acquire_lease(
        conn, *, holder_id: str, lease_seconds: int,
        instance_state: str | None = None,
        next_wake_at: datetime | None = None,
        last_error: str | None = None,
        respect_parked_owner: bool = False) -> LeaderPermit:
    """Acquire or renew leadership using only PostgreSQL's clock.

    The existing execution writer lock serializes takeover with manual command
    handling. Renewal of this owner's live lease uses the ordinary heartbeat
    fence independently of that lock. A financial writer must not starve an
    otherwise live idle scheduler. Expired or foreign leases still take the
    exclusive acquisition path; renewal never resurrects a lost permit.
    """
    holder_id = _require_text(holder_id, "holder_id")
    if lease_seconds < 1:
        raise ValueError("lease_seconds must be positive")
    if instance_state is not None:
        instance_state = _require_text(instance_state, "instance_state")
        if instance_state.endswith("_CALLBACK"):
            raise ValueError("foreground acquisition cannot start a callback")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT l.fence_token,l.control_generation,l.acquired_at,"
                " l.expires_at FROM sentinel_automation_lease AS l"
                " JOIN sentinel_automation_control AS c ON c.id=1"
                " WHERE l.id=1 AND l.holder_id=%s AND c.enabled"
                " AND NOT c.kill_switch_engaged"
                " AND l.control_generation=c.generation"
                " AND l.expires_at > clock_timestamp()", (holder_id,))
            owned = cur.fetchone()
        conn.rollback()
        if owned is not None:
            permit = LeaderPermit(
                holder_id=holder_id, fence_token=owned[0],
                control_generation=owned[1], acquired_at=owned[2],
                expires_at=owned[3])
            try:
                return heartbeat_lease(
                    conn, permit=permit, lease_seconds=lease_seconds,
                    **(dict(instance_state=instance_state, next_wake_at=next_wake_at,
                            last_error=last_error) if instance_state is not None else {}))
            except StaleLeaderRefused:
                # A kill, takeover or expiry raced the read. Only exclusive
                # acquisition may now establish a fresh permit.
                conn.rollback()
    except BaseException:
        conn.rollback()
        raise
    # Leadership is also required to observe/reconcile previously sent orders
    # during backup loss. New work is fenced at its own mutation boundaries.
    with writer_lock(conn, recovery_only=True):
        control = load_control(conn, for_update=True)
        if not control.enabled:
            raise AutomationRefused("automation is disabled")
        if control.kill_switch_engaged:
            raise AutomationRefused("automation kill switch is engaged")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT holder_id,fence_token,control_generation,acquired_at,"
                " expires_at,clock_timestamp()"
                " FROM sentinel_automation_lease WHERE id=1 FOR UPDATE")
            row = cur.fetchone()
            if row is None:
                raise MissingAutomationState(
                    "durable automation lease singleton is missing")
            (current_holder, current_token, current_generation,
             acquired_at, expires_at, database_now) = row
            if instance_state is not None:
                _lock_instance(cur, holder_id)
            # Evaluate ownership after lock waits, never against the SELECT's
            # pre-lock clock. The same fresh pulse is persisted on both rows.
            cur.execute("SELECT clock_timestamp()")
            database_now = cur.fetchone()[0]
            live = (
                current_holder is not None
                and current_generation == control.generation
                and expires_at is not None
                and expires_at > database_now
            )
            if current_holder is not None and current_holder != holder_id:
                if live:
                    raise SchedulerAlreadyOwned(
                        f"automation leader lease is held by {current_holder!r}")
                if respect_parked_owner and expires_at == parked_wait.RELEASED_AT:
                    cur.execute(f"""
                        SELECT COALESCE(({parked_wait.CURRENT_PROGRESS_SQL}),FALSE)
                        FROM sentinel_automation_lease l
                        JOIN sentinel_automation_control c ON c.id=l.id
                        LEFT JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id
                        CROSS JOIN (SELECT %s::timestamptz AS now) n WHERE l.id=1
                        """, (database_now,))
                    if cur.fetchone()[0]:
                        raise ParkedSchedulerAlreadyOwned(
                            f"parked automation scheduler is {current_holder!r}")
            if live:
                token = current_token
                acquired = acquired_at
            else:
                token = current_token + 1
                acquired = database_now
            cur.execute(
                "UPDATE sentinel_automation_lease SET holder_id=%s,"
                " fence_token=%s,control_generation=%s,acquired_at=%s,"
                " heartbeat_at=%s,"
                " expires_at=%s+(%s * INTERVAL '1 second'),"
                " updated_at=%s WHERE id=1"
                " RETURNING acquired_at,expires_at",
                (holder_id, token, control.generation, acquired, database_now,
                 database_now, lease_seconds, database_now))
            acquired, expires = cur.fetchone()
            if instance_state is not None:
                _write_instance(cur, instance_id=holder_id, state=instance_state,
                    next_wake_at=next_wake_at, last_error=last_error, pulse=database_now)
        return LeaderPermit(
            holder_id=holder_id, fence_token=token,
            control_generation=control.generation,
            acquired_at=acquired, expires_at=expires)


def heartbeat_lease(
        conn, *, permit: LeaderPermit,
        lease_seconds: int, callback: bool = False,
        instance_state: str | None = None,
        next_wake_at: datetime | None = None,
        last_error: str | None = None) -> LeaderPermit:
    """Renew only an unexpired, still-authorized lease; never resurrect one."""
    if lease_seconds < 1:
        raise ValueError("lease_seconds must be positive")
    if callback and instance_state is not None:
        raise ValueError("callback renewal cannot publish foreground state")
    if instance_state is not None:
        instance_state = _require_text(instance_state, "instance_state")
        if instance_state.endswith("_CALLBACK"):
            raise ValueError("foreground renewal cannot start a callback")
    try:
        load_control(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM sentinel_automation_lease WHERE id=1 FOR UPDATE")
            if callback or instance_state is not None:
                _lock_instance(cur, permit.holder_id)
            cur.execute(
                "WITH pulse AS MATERIALIZED (SELECT clock_timestamp() AS at) "
                "UPDATE sentinel_automation_lease AS l SET"
                " heartbeat_at=pulse.at,"
                " expires_at=pulse.at+(%s * INTERVAL '1 second'),"
                " updated_at=pulse.at"
                " FROM sentinel_automation_control AS c,pulse"
                " WHERE l.id=1 AND c.id=1 AND c.enabled"
                " AND NOT c.kill_switch_engaged"
                " AND c.generation=%s AND l.control_generation=c.generation"
                " AND l.holder_id=%s AND l.fence_token=%s"
                " AND l.expires_at > clock_timestamp()"
                " RETURNING l.acquired_at,l.expires_at,l.heartbeat_at",
                (lease_seconds, permit.control_generation, permit.holder_id,
                 permit.fence_token))
            row = cur.fetchone()
        if row is None:
            raise StaleLeaderRefused(
                "automation lease expired, was fenced, or authority changed")
        if callback:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sentinel_automation_service_instances SET"
                    " heartbeat_at=%s,updated_at=%s"
                    " WHERE instance_id=%s AND right(state,9)='_CALLBACK'"
                    " AND callback_started_at <= clock_timestamp()"
                    " AND callback_deadline_at > clock_timestamp()",
                    (row[2], row[2], permit.holder_id,))
                if cur.rowcount != 1:
                    raise StaleLeaderRefused(
                        "callback instance is missing, changed or expired")
        if instance_state is not None:
            with conn.cursor() as cur:
                _write_instance(cur, instance_id=permit.holder_id, state=instance_state,
                    next_wake_at=next_wake_at, last_error=last_error, pulse=row[2])
        conn.commit()
        return permit.model_copy(update={"expires_at": row[1]})
    except BaseException:
        conn.rollback()
        raise


def require_leader(conn, permit: LeaderPermit) -> LeaderPermit:
    """Prove current leadership without retaining a transaction."""
    return require_leader_with_control(conn, permit)[0]


def require_leader_with_control(
        conn, permit: LeaderPermit, *,
        validate_control: Callable[[AutomationControl], None] | None = None
        ) -> tuple[LeaderPermit, AutomationControl]:
    """Fresh database-time fence and validated control with no surviving read transaction.

    Callers use the returned permit only as a proof. Mutating store operations
    perform their own conditional SQL fence after this boundary, so this
    function deliberately owns and closes its read transaction instead of
    holding AccessShare locks across scheduler sleeps or broker work.
    """
    try:
        control = load_control(conn)
        if validate_control is not None:
            validate_control(control)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT l.acquired_at,l.expires_at"
                " FROM sentinel_automation_control AS c"
                " JOIN sentinel_automation_lease AS l ON l.id=1"
                " WHERE c.id=1 AND c.enabled AND NOT c.kill_switch_engaged"
                " AND c.generation=%s AND l.control_generation=c.generation"
                " AND l.holder_id=%s AND l.fence_token=%s"
                " AND l.expires_at > clock_timestamp()",
                (permit.control_generation, permit.holder_id, permit.fence_token))
            row = cur.fetchone()
            if row is None or control.generation != permit.control_generation:
                cur.execute(
                    "SELECT EXISTS(SELECT 1 FROM sentinel_automation_control"
                    " WHERE id=1),EXISTS(SELECT 1 FROM sentinel_automation_lease"
                    " WHERE id=1)")
                control_exists, lease_exists = cur.fetchone()
                if not control_exists or not lease_exists:
                    raise MissingAutomationState(
                        "automation control or lease singleton is missing")
                raise StaleLeaderRefused(
                    "caller does not hold the live automation fencing token")
        result = permit.model_copy(
            update={"acquired_at": row[0], "expires_at": row[1]})
        conn.rollback()
        return result, control
    except BaseException:
        conn.rollback()
        raise


def release_lease(conn, *, permit: LeaderPermit) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_lease SET holder_id=NULL,"
                " control_generation=NULL,acquired_at=NULL,heartbeat_at=NULL,"
                " expires_at=NULL,updated_at=clock_timestamp()"
                " WHERE id=1 AND holder_id=%s AND fence_token=%s"
                " AND control_generation=%s",
                (permit.holder_id, permit.fence_token,
                 permit.control_generation))
            if cur.rowcount != 1:
                raise StaleLeaderRefused(
                    "cannot release a lease owned by another fencing token")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def park_lease(conn, *, permit: LeaderPermit, due: datetime,
               authority_checked_at: datetime, authority_renewal_age: timedelta):
    """Commit scheduler progress and invalidate the active permit together."""
    try:
        with conn.cursor() as cur:
            # Match the authority before taking lease/instance locks, in the
            # same control-first order used by the exclusive acquisition path.
            cur.execute("SELECT id FROM sentinel_automation_control WHERE id=1"
                        " AND authority_verdict='PASS' AND authority_checked_at=%s"
                        " FOR SHARE SKIP LOCKED", (authority_checked_at,))
            if cur.fetchone() is None:
                conn.rollback()
                return None
            cur.execute("SELECT id FROM sentinel_automation_lease WHERE id=1 FOR UPDATE")
            _lock_instance(cur, permit.holder_id)
            cur.execute("""
                WITH pulse AS MATERIALIZED (SELECT clock_timestamp() AS at)
                UPDATE sentinel_automation_lease l
                SET expires_at=%s,fence_token=l.fence_token+1,updated_at=pulse.at
                FROM sentinel_automation_control c,sentinel_automation_service_instances i,pulse
                WHERE l.id=1 AND c.id=1 AND i.instance_id=l.holder_id
                  AND c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
                  AND c.authority_verdict='PASS' AND c.generation=l.control_generation
                  AND c.authority_checked_at<=pulse.at
                  AND %s <= c.authority_checked_at + %s
                  AND l.holder_id=%s AND l.control_generation=%s AND l.fence_token=%s
                  AND l.acquired_at=%s AND l.expires_at>pulse.at
                  AND i.state='WAITING' AND i.callback_deadline_at IS NULL AND %s>pulse.at
                RETURNING l.fence_token,pulse.at
                """, (parked_wait.RELEASED_AT, due, authority_renewal_age,
                      permit.holder_id, permit.control_generation, permit.fence_token,
                      permit.acquired_at, due))
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return None
            token, at = row
            _write_instance(cur, instance_id=permit.holder_id, state='PARKED',
                            next_wake_at=due, pulse=at)
        conn.commit()
        return parked_wait.ReleasedWait(permit.holder_id, token, permit.control_generation,
                                        permit.acquired_at, due)
    except BaseException:
        conn.rollback()
        raise


def record_parked_progress(conn, *, wait, stopping: bool = False) -> bool:
    """Extend or withdraw progress for the exact surrendered lease."""
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout='750ms'")
        conn.execute("SET LOCAL lock_timeout='500ms'")
        cur = conn.execute("""
            WITH marker AS MATERIALIZED (
                SELECT l.holder_id FROM sentinel_automation_lease l
                JOIN sentinel_automation_control c ON c.id=l.id
                WHERE l.id=1 AND l.holder_id=%s AND l.fence_token=%s
                  AND l.control_generation=%s AND l.acquired_at=%s AND l.expires_at=%s
                  AND c.generation=l.control_generation AND c.enabled
                  AND NOT c.kill_switch_engaged FOR SHARE OF l
            ), pulse AS MATERIALIZED (SELECT clock_timestamp() AS at FROM marker)
            UPDATE sentinel_automation_service_instances i
            SET heartbeat_at=pulse.at,updated_at=pulse.at,
                state=CASE WHEN %s THEN 'STOPPED' ELSE i.state END
            FROM marker,pulse WHERE i.instance_id=marker.holder_id AND i.state='PARKED'
              AND i.next_wake_at=%s AND i.callback_deadline_at IS NULL
              AND i.heartbeat_at<=pulse.at AND pulse.at < LEAST(i.next_wake_at,
                         i.heartbeat_at+(%s * INTERVAL '1 second'))
            """, (wait.holder_id, wait.fence_token, wait.control_generation, wait.acquired_at,
                  parked_wait.RELEASED_AT, stopping, wait.due, parked_wait.MAX_PROGRESS_AGE_SECONDS))
        return cur.rowcount == 1


def load_cycle(conn, cycle_id: str, *, for_update: bool = False) -> CycleRecord:
    suffix = " FOR UPDATE" if for_update else ""
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
        f" WHERE cycle_id=%s{suffix}", (cycle_id,), one=True)
    row = rows[0] if rows else None
    if row is None:
        raise AutomationRefused(f"automation cycle {cycle_id!r} is missing")
    return _cycle(row)


def load_cycle_batch(conn, cycle_ids: list[str]) -> list[CycleRecord]:
    """Decode an exact bounded inventory in the caller's original order."""
    rows = {str(row[0]): row for row in _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
        " WHERE cycle_id=ANY(%s)", (cycle_ids,))}
    cycles = []
    for cycle_id in cycle_ids:
        if cycle_id not in rows:
            raise AutomationRefused(f"automation cycle {cycle_id!r} is missing")
        cycles.append(_cycle(rows[cycle_id]))
    return cycles


def latest_cycle(conn, *, include_historical: bool = False) -> CycleRecord | None:
    predicate = "" if include_historical else " WHERE NOT historical_state_only"
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles" + predicate
        + " ORDER BY decision_session DESC,created_at DESC LIMIT 1", one=True)
    row = rows[0] if rows else None
    return _cycle(row) if row is not None else None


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
                ), event_versions AS MATERIALIZED (
                    SELECT h.cycle_id,e.seq,e.version,e.special_genesis
                    FROM lineage h CROSS JOIN LATERAL (
                        SELECT e.seq,concat_ws(':',e.tableoid,e.xmin,e.ctid) AS version,
                               e.from_state IS NULL AND e.detail ?| ARRAY[
                                   'owner_paper_continuation','paper_debug_configuration',
                                   'recovery_authorization_generation'] AS special_genesis
                        FROM sentinel_automation_cycle_events e
                        WHERE e.cycle_id=h.cycle_id ORDER BY e.seq LIMIT 257
                    ) e
                    ORDER BY h.cycle_id,e.seq LIMIT 257
                )
                SELECT c.cycle_id, system_identifier::text, current_database(), pg_postmaster_start_time(),
                       floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296)::bigint,
                       pg_relation_filenode('sentinel_automation_cycles'::regclass),
                       pg_relation_filenode('sentinel_automation_cycle_events'::regclass),
                       ARRAY(SELECT concat_ws(':',h.cycle_id,h.version) FROM lineage h ORDER BY h.cycle_id),
                       ARRAY(SELECT concat_ws(':',e.cycle_id,e.seq,e.version)
                             FROM event_versions e
                             ORDER BY e.cycle_id,e.seq LIMIT 257)
                FROM waiting c CROSS JOIN pg_control_system()
                WHERE current_setting('session_replication_role')='origin'
                  AND pg_current_xact_id_if_assigned() IS NULL
                  AND to_regclass('public.sentinel_operational_ddl_epoch') IS NOT NULL
                  AND NOT EXISTS (SELECT FROM lineage WHERE failure_code='STALE_PREFLIGHT_RECOVERED')
                  AND NOT EXISTS (SELECT FROM event_versions WHERE special_genesis)
                ''', ([spec.cycle_id, spec.generation_cycle_id], spec.control_generation)).fetchone()
            if row is None or not 0 < len(row[7]) <= 32 or not 0 < len(row[8]) <= 256:
                return None
            return row[0], row[1:], operational_ddl_epoch.current(conn)
    except (psycopg.Error, OperationalCatalogRefused):
        return None


def oldest_nonterminal_cycle(conn) -> CycleRecord | None:
    """Next live obligation, including a historical audit not yet finalized."""
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
        " WHERE state NOT IN ('SUCCEEDED','MISSED_STATE_ONLY',"
        " 'SUPERSEDED','BLOCKED')"
        " ORDER BY decision_session,created_at LIMIT 1", one=True)
    row = rows[0] if rows else None
    return _cycle(row) if row is not None else None


def oldest_unresolved_transport_cycle(
        conn, *, before_session) -> CycleRecord | None:
    """Oldest cycle whose durable command outcome can require re-observation."""
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
        " WHERE NOT historical_state_only"
        " AND state IN ('EXECUTING','RECONCILING','RETRY_WAIT')"
        " AND decision_session < %s"
        " ORDER BY decision_session LIMIT 1", (before_session,), one=True)
    row = rows[0] if rows else None
    return _cycle(row) if row is not None else None


def oldest_nonterminal_other_generation_cycle(
        conn, *, control_generation: int) -> CycleRecord | None:
    """Return the next durable obligation fenced by an older generation."""
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
        " WHERE control_generation<>%s"
        " AND state NOT IN ('SUCCEEDED','MISSED_STATE_ONLY',"
        " 'SUPERSEDED','BLOCKED')"
        " ORDER BY decision_session,created_at LIMIT 1",
        (control_generation,), one=True)
    row = rows[0] if rows else None
    return _cycle(row) if row is not None else None


def blocked_cycle_for_generation(
        conn, *, control_generation: int) -> CycleRecord | None:
    """Find a block latched by this generation, including adopted cycles."""
    rows = _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS_ALIASED}"
        " FROM sentinel_automation_cycles c"
        " WHERE c.state='BLOCKED' AND EXISTS ("
        " SELECT 1 FROM sentinel_automation_cycle_events e"
        " WHERE e.cycle_id=c.cycle_id AND e.to_state='BLOCKED'"
        " AND e.control_generation=%s)"
        " ORDER BY c.decision_session DESC,c.created_at DESC LIMIT 1",
        (control_generation,), one=True)
    row = rows[0] if rows else None
    return _cycle(row) if row is not None else None


def cycle_transport_capable(cycle: CycleRecord) -> bool:
    """Whether a cycle may have crossed a durable broker-send boundary."""
    if cycle_preflight_recovery_pending(cycle):
        return False
    if cycle.state in {CycleState.EXECUTING, CycleState.RECONCILING}:
        return True
    return (cycle.state is CycleState.RETRY_WAIT
            and str(cycle.diagnostic.get("retry_phase", "")) in {
                "EXECUTE", "RECOVER",
            })


def cycle_preflight_recovery_pending(cycle: CycleRecord) -> bool:
    """Whether a pre-transport cycle still owes a shared-journal proof.

    This phase may need the same read-only broker recovery callback as an
    ambiguous sender, but it has not prepared or executed a plan.  Keeping it
    distinct from :func:`cycle_transport_capable` prevents a clean journal from
    being misinterpreted as successful strategy execution.
    """
    return (cycle.state in {CycleState.RETRY_WAIT, CycleState.RECONCILING}
            and str(cycle.diagnostic.get("retry_phase", ""))
            == "PREFLIGHT_RECOVER")


def cycle_recovery_capable(cycle: CycleRecord) -> bool:
    """Whether current authority may adopt the cycle for read-only recovery."""
    return (cycle_transport_capable(cycle)
            or cycle_preflight_recovery_pending(cycle))


def adoption_identity_matches(
        cycle: CycleRecord, control: AutomationControl) -> bool:
    """Recovery may use current authority only for the same paper account."""
    binding = control.binding
    if binding is None:
        return False
    return (
        cycle.deployment_id,
        cycle.broker,
        cycle.broker_account_id,
        cycle.takeover_epoch,
    ) == (
        binding.deployment_id,
        binding.broker,
        binding.broker_account_id,
        binding.takeover_epoch,
    )


_MISSED_WINDOW_ALERT_CODES = frozenset({
    'CONTROL_GENERATION_SUPERSEDED', 'MISSED_EXECUTION_WINDOW',
    'MAX_EXECUTION_LATENESS_EXCEEDED',
})
_PRETRANSPORT_ALERT_STATES = frozenset({
    CycleState.DISCOVERED, CycleState.REFRESHING_DATA, CycleState.PREPARING,
    CycleState.PLAN_READY, CycleState.WAITING_OPEN,
})


def _missed_window_alert_witness(conn, cycle: CycleRecord,
                                 control: AutomationControl, *,
                                 failure_code: str | None) -> dict[str, Any] | None:
    """Prove a new historical miss had no canonical transport or command."""
    if (failure_code not in _MISSED_WINDOW_ALERT_CODES
            or cycle.state not in _PRETRANSPORT_ALERT_STATES
            or cycle.attempt_count != 0 or cycle.historical_state_only
            or not adoption_identity_matches(cycle, control)):
        return None
    from sentinel.automation.unsent_recovery import require_unsent

    try:
        # The alert-only read must not abort the enclosing fenced transition.
        # Psycopg nests this block as a savepoint inside the active transaction.
        with conn.transaction():
            require_unsent(conn, (cycle,), binding=control.binding,
                           effective_session=cycle.effective_session)
    except Exception:
        # The savepoint has been rolled back even for a PostgreSQL statement
        # error. No witness means the existing CRITICAL classification wins.
        return None
    return {
        'schema': 'sentinel.missed-window-no-send/1',
        'cycle_id': cycle.cycle_id,
        'from_state': cycle.state.value,
        'attempt_count': 0,
        'journal': 'NO_TRANSPORT_EVENT_OR_COMMAND',
    }


def _missed_buy_alert_witness(conn, cycle: CycleRecord, *,
                              diagnostic: Mapping[str, Any],
                              clean_id: str | None) -> dict[str, Any] | None:
    """Optional notifier proof cannot abort the mandatory terminal transition."""
    from sentinel.automation import missed_buy_alert

    try:
        with conn.transaction():
            timeout = conn.execute("SHOW statement_timeout").fetchone()[0]
            setting, unit = conn.execute(
                "SELECT setting::bigint,unit FROM pg_settings "
                "WHERE name='statement_timeout'").fetchone()
            if unit != 'ms' or setting < 0:
                return None
            if setting == 0 or setting > 1500:
                conn.execute("SELECT set_config('statement_timeout','1500ms',true)")
            try:
                control = load_control(conn)
                result = missed_buy_alert.prove(
                    conn, cycle, control, diagnostic=diagnostic,
                    clean_id=clean_id)
            finally:
                # A failed read rolls the savepoint back, including this local
                # setting. A successful read must restore the caller's budget.
                conn.execute(
                    "SELECT set_config('statement_timeout',%s,true)",
                    (timeout,))
            return result
    except Exception:
        return None


def _immutable_cycle(record: CycleRecord) -> dict[str, Any]:
    return {
        key: getattr(record, key)
        for key in (
            "decision_session", "effective_session", "deployment_id", "broker",
            "broker_account_id", "takeover_epoch", "control_generation",
            "certificate_sha256", "rollout_mode", "rollout_version",
            "config_sha256", "decision_close_at", "prepare_at",
            "execution_open_at", "execute_at", "execution_close_at",
            "historical_state_only",
        )
    }


def _cycles_in_scope(conn, spec: CycleSpec, *, current_generation=False, predecessors_only=False) -> list[CycleRecord]:
    generation = ''
    if current_generation:
        generation = ' AND control_generation=%s'
    elif predecessors_only:
        generation = ' AND control_generation<%s'
    key = (spec.deployment_id, spec.broker, spec.broker_account_id,
           spec.takeover_epoch, spec.decision_session)
    if generation:
        key += (spec.control_generation,)
    return [_cycle(row) for row in _read_cycle_rows(conn,
        f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles WHERE "
        "deployment_id=%s AND broker=%s AND broker_account_id=%s "
        "AND takeover_epoch=%s AND decision_session=%s" + generation
        + " ORDER BY control_generation,cycle_id", key)]


def _prospective_deadline(spec, config):
    window = config.debug_window_for(spec) if config is not None else None
    return window.not_after if window is not None else spec.execution_open_at


def _unsent_retirement(cycle, spec, *, debug=False, recovered_preflight=False):
    if cycle.state is not CycleState.SUPERSEDED or cycle.historical_state_only:
        return False
    if cycle.failure_code == "CONTROL_GENERATION_SUPERSEDED":
        return True
    return (((recovered_preflight and cycle.failure_code == "STALE_PREFLIGHT_RECOVERED")
             or (debug and cycle.failure_code == "DISCOVERED_AFTER_SESSION_OPEN"))
            and cycle.effective_session == spec.effective_session
            and cycle.plan_id is None
            and cycle.diagnostic.get("preflight_recovery_complete") is True
            and cycle.diagnostic.get("stale_preflight_superseded") is True)


def prospective_predecessors(conn, *, spec: CycleSpec, now: datetime | None,
                             config=None):
    """Read-only eligibility; creation repeats it under the canonical owner."""
    from sentinel.automation import integrity
    deadline = _prospective_deadline(spec, config)
    try:
        if (now is None or now.tzinfo is None or now.utcoffset() is None
                or now >= deadline or spec.historical_state_only):
            return None
        control = load_control(conn)
        if control.binding is None or control.generation != spec.control_generation:
            return None
        binding = control.binding.model_dump()
        if any(getattr(spec, key) != item for key,item in binding.items()):
            return None
        with conn.cursor() as cur:
            cur.execute("SELECT clock_timestamp(),enabled_at FROM sentinel_automation_control WHERE id=1")
            clock, cutover = cur.fetchone()
        if clock >= deadline or cutover is None or cutover >= deadline:
            return None
        prior = _cycles_in_scope(conn, spec)
        if not prior:
            return None
        from sentinel.automation import local_paper_continuation
        if local_paper_continuation.eligible(conn, spec=spec, cycles=prior, config=config):
            return sorted(cycle.cycle_id for cycle in prior)
        if any(cycle.state is CycleState.BLOCKED for cycle in prior):
            from sentinel.automation import unsent_recovery as recovery
            try:
                recovery.require_predecessors(conn, prior, generation=spec.control_generation)
                recovery.validate_authorization(conn, spec=spec, cycles=prior,
                    generation=recovery.authorization_generation(conn, spec))
                recovery.require_unsent(conn, prior, binding=control.binding,
                                        effective_session=spec.effective_session)
            except AutomationRefused:
                return None
            return sorted(cycle.cycle_id for cycle in prior)
        validated, histories = {}, {}
        for cycle in prior:
            integrity.validate_cycle_lineage(conn, cycle, _validated=validated, _events=histories, _scope=prior)
            if (cycle.control_generation >= spec.control_generation
                    or not _unsent_retirement(cycle, spec,
                        debug=config is not None and config.debug_window_for(spec) is not None,
                        recovered_preflight=True)):
                return None
        ids = sorted(cycle.cycle_id for cycle in prior)
        plans = [cycle.plan_id for cycle in prior if cycle.plan_id is not None]
        if integrity.predecessors_reached_transport(conn, prior, _events=histories):
            return None
        with conn.cursor() as cur:
            cur.execute("SELECT EXISTS(SELECT 1 FROM sentinel_commands c "
                        "LEFT JOIN sentinel_execution_plans p USING(plan_id) "
                        "WHERE c.plan_id=ANY(%s::text[]) OR (c.deployment_id=%s "
                        "AND c.broker=%s AND c.broker_account_id=%s AND c.takeover_epoch=%s "
                        "AND (p.plan_id IS NULL OR p.effective_session=%s)))",
                        (plans,spec.deployment_id,spec.broker,spec.broker_account_id,
                         spec.takeover_epoch,spec.effective_session))
            if cur.fetchone()[0]:
                return None
        return ids
    finally:
        conn.rollback()


def _existing_current_cycle(conn, *, permit, spec):
    """Observe a known cycle without contending with financial writers."""
    try:
        if spec.control_generation != permit.control_generation:
            raise StaleLeaderRefused('cycle identity does not match the leader generation')
        _, control = require_leader_with_control(conn, permit)
        if control.binding is None or any(
                getattr(spec, key) != value
                for key, value in control.binding.model_dump().items()):
            raise AutomationRefused('cycle binding differs from current activation')
        current = next(iter(_cycles_in_scope(conn, spec, current_generation=True)), None)
        if current is not None:
            if _immutable_cycle(current) != spec.model_dump():
                raise ImmutableCycleChanged(
                    'deterministic automation cycle identity was reused with different immutable fields')
            require_leader(conn, permit)
        return current
    finally:
        conn.rollback()


def create_cycle(
        conn, *, permit: LeaderPermit, spec: CycleSpec,
        now: datetime | None = None, config=None) -> CycleRecord:
    # This scheduling-only write cannot submit orders or bypass the independent
    # backup authority on the ordinary plan/execution writer boundary.
    current = _existing_current_cycle(conn, permit=permit, spec=spec)
    if current is not None:
        return current
    owned = False
    try:
        with writer_lock(conn, recovery_only=True):
            owned = True
            return _create_cycle(conn, permit=permit, spec=spec, now=now, config=config)
    except WriterLockUnavailable as exc:
        if owned:
            raise
        raise CycleCreationBusy('canonical writer is busy before cycle creation') from exc


def _create_cycle(conn, *, permit, spec, now, config=None):
    """Idempotently create one full-hash cycle under a live leader fence."""
    if spec.control_generation != permit.control_generation:
        raise StaleLeaderRefused(
            "cycle identity does not match the leader's control generation")
    expected = spec.model_dump()
    try:
        require_leader(conn, permit)
        prior = _cycles_in_scope(conn, spec)
        current = next((cycle for cycle in prior if cycle.control_generation == spec.control_generation), None)
        if current is not None:
            if _immutable_cycle(current) != expected:
                raise ImmutableCycleChanged('deterministic automation cycle identity was reused with different immutable fields')
            conn.rollback()
            return current
        control = load_control(conn)
        if control.binding is None or any(getattr(spec, key) != item
                                         for key,item in control.binding.model_dump().items()):
            raise AutomationRefused('cycle binding differs from current activation')
        cycle_id, genesis = spec.cycle_id, {}
        if prior:
            predecessors = prospective_predecessors(conn, spec=spec, now=now, config=config)
            if predecessors is None:
                raise ProspectiveReplacementRefused('generation replacement is not a fresh unsent prospective obligation')
            cycle_id = spec.generation_cycle_id
            genesis = {'prospective_predecessors': predecessors}
            from sentinel.automation import local_paper_continuation
            if local_paper_continuation.eligible(conn, spec=spec, cycles=prior, config=config):
                from sentinel import local_paper
                genesis['owner_paper_continuation'] = local_paper.MODE
            if config is not None and config.debug_window_for(spec) is not None:
                genesis['paper_debug_configuration'] = config.model_dump(mode="json", exclude_none=True)
            if any(cycle.state is CycleState.BLOCKED for cycle in prior):
                from sentinel.automation.unsent_recovery import authorization_generation
                genesis['recovery_authorization_generation'] = authorization_generation(conn, spec)
        deadline = _prospective_deadline(spec, config)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sentinel_automation_cycles"
                " (cycle_id,state,decision_session,effective_session,"
                " deployment_id,broker,broker_account_id,takeover_epoch,"
                " control_generation,certificate_sha256,rollout_mode,"
                " rollout_version,config_sha256,decision_close_at,prepare_at,"
                " execution_open_at,execute_at,execution_close_at,"
                " historical_state_only,next_wake_at,last_fence_token)"
                " SELECT %s,'DISCOVERED',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                " %s,%s,%s,%s,%s,%s,%s,%s"
                " WHERE EXISTS (SELECT 1 FROM sentinel_automation_control c"
                " JOIN sentinel_automation_lease l ON l.id=1"
                " WHERE c.id=1 AND c.enabled AND NOT c.kill_switch_engaged"
                " AND c.generation=%s AND l.control_generation=c.generation"
                " AND l.holder_id=%s AND l.fence_token=%s"
                " AND l.expires_at > clock_timestamp()"
                " AND (NOT %s OR (clock_timestamp()<%s AND c.enabled_at<%s)))"
                " ON CONFLICT (cycle_id) DO NOTHING RETURNING cycle_id",
                (cycle_id, spec.decision_session, spec.effective_session,
                 spec.deployment_id, spec.broker, spec.broker_account_id,
                 spec.takeover_epoch, spec.control_generation,
                 spec.certificate_sha256, spec.rollout_mode,
                 spec.rollout_version, spec.config_sha256,
                 spec.decision_close_at, spec.prepare_at,
                 spec.execution_open_at, spec.execute_at,
                 spec.execution_close_at, spec.historical_state_only,
                 spec.prepare_at, permit.fence_token,
                 permit.control_generation, permit.holder_id,
                 permit.fence_token, bool(prior), deadline,
                 deadline))
            inserted = cur.fetchone() is not None
            if inserted:
                cur.execute(
                    "INSERT INTO sentinel_automation_cycle_events"
                    " (cycle_id,from_state,to_state,control_generation,"
                    " fence_token,detail) VALUES (%s,NULL,'DISCOVERED',%s,%s,"
                    " %s::jsonb)",
                    (cycle_id, permit.control_generation,
                     permit.fence_token, _json(genesis)))
        if not inserted:
            require_leader(conn, permit)
            if prior:
                raise ProspectiveReplacementRefused('prospective boundary changed before cycle creation')
        conn.commit()
        stored = load_cycle(conn, cycle_id)
        actual = _immutable_cycle(stored)
        if actual != expected:
            raise ImmutableCycleChanged(
                "deterministic automation cycle identity was reused with "
                "different immutable fields")
        return stored
    except BaseException:
        conn.rollback()
        raise


_ALLOWED_TRANSITIONS = {
    CycleState.DISCOVERED: {
        CycleState.REFRESHING_DATA, CycleState.PREPARING,
        CycleState.RETRY_WAIT, CycleState.MISSED_STATE_ONLY,
        CycleState.SUPERSEDED, CycleState.BLOCKED,
    },
    CycleState.REFRESHING_DATA: {
        CycleState.PREPARING, CycleState.RETRY_WAIT,
        CycleState.MISSED_STATE_ONLY, CycleState.SUPERSEDED,
        CycleState.BLOCKED,
    },
    CycleState.PREPARING: {
        CycleState.PLAN_READY, CycleState.RETRY_WAIT,
        CycleState.MISSED_STATE_ONLY, CycleState.SUPERSEDED,
        CycleState.BLOCKED,
    },
    CycleState.PLAN_READY: {
        CycleState.WAITING_OPEN, CycleState.EXECUTING,
        CycleState.RECONCILING, CycleState.SUPERSEDED, CycleState.BLOCKED,
    },
    CycleState.WAITING_OPEN: {
        CycleState.EXECUTING, CycleState.RECONCILING,
        CycleState.SUPERSEDED, CycleState.BLOCKED,
    },
    CycleState.EXECUTING: {
        CycleState.RECONCILING, CycleState.SUCCEEDED,
        CycleState.RETRY_WAIT, CycleState.BLOCKED,
    },
    CycleState.RECONCILING: {
        CycleState.EXECUTING, CycleState.SUCCEEDED,
        CycleState.RETRY_WAIT, CycleState.SUPERSEDED, CycleState.BLOCKED,
    },
    CycleState.RETRY_WAIT: {
        CycleState.REFRESHING_DATA, CycleState.PREPARING,
        CycleState.EXECUTING, CycleState.RECONCILING,
        CycleState.MISSED_STATE_ONLY, CycleState.SUPERSEDED,
        CycleState.BLOCKED,
    },
}

_UNSET = object()


def transition_cycle(
        conn, *, permit: LeaderPermit, cycle_id: str, to_state: CycleState,
        plan_id: str | None | object = _UNSET,
        data_version: str | None | object = _UNSET,
        publication_fingerprint: str | None | object = _UNSET,
        state_fingerprint: str | None | object = _UNSET,
        plan_fingerprint: str | None | object = _UNSET,
        last_clean_reconciliation_id: str | None | object = _UNSET,
        next_wake_at: datetime | None | object = _UNSET,
        failure_code: str | None | object = _UNSET,
        failure_detail: str | None | object = _UNSET,
        diagnostic: Mapping[str, Any] | object = _UNSET,
        opening_cutoffs: Mapping[str, str] | None = None,
        increment_attempt: bool = False,
        before_mutation: Callable[[Any], None] | None = None) -> CycleRecord:
    """Transition and event append in one fenced transaction."""
    if not isinstance(to_state, CycleState):
        to_state = CycleState(to_state)
    try:
        require_leader(conn, permit)
        current = load_cycle(conn, cycle_id, for_update=True)
        if plan_id is not _UNSET and plan_id is not None:
            from sentinel.automation.unsent_recovery import require_fresh_plan
            require_fresh_plan(conn, current, plan_id)
        if (current.historical_state_only
                and to_state not in {
                    CycleState.MISSED_STATE_ONLY, CycleState.BLOCKED}):
            raise InvalidCycleTransition(
                "a historical state-only audit cycle can never become "
                "preparable or executable")
        if to_state is CycleState.SUCCEEDED and current.plan_id is None:
            raise InvalidCycleTransition(
                "a planless automation cycle cannot become SUCCEEDED")
        allowed = _ALLOWED_TRANSITIONS.get(current.state, set())
        if to_state not in allowed:
            raise InvalidCycleTransition(
                f"automation cycle cannot move {current.state.value} -> "
                f"{to_state.value}")

        assignments = [
            "state=%s", "last_fence_token=%s",
            "updated_at=clock_timestamp()",
        ]
        params: list[Any] = [to_state.value, permit.fence_token]
        fields = {
            "plan_id": plan_id,
            "data_version": data_version,
            "publication_fingerprint": publication_fingerprint,
            "state_fingerprint": state_fingerprint,
            "plan_fingerprint": plan_fingerprint,
            "last_clean_reconciliation_id": last_clean_reconciliation_id,
            "next_wake_at": next_wake_at,
            "failure_code": failure_code,
            "failure_detail": failure_detail,
        }
        detail: dict[str, Any] = {}
        if (to_state is CycleState.SUPERSEDED
                and failure_code in _MISSED_WINDOW_ALERT_CODES
                and current.state in _PRETRANSPORT_ALERT_STATES
                and current.attempt_count == 0):
            control = load_control(conn)
            missed = _missed_window_alert_witness(
                conn, current, control, failure_code=failure_code)
            if missed is not None:
                detail['missed_window_no_send'] = missed
        if (to_state is CycleState.SUPERSEDED
                and failure_code == 'MAX_EXECUTION_LATENESS_EXCEEDED'
                and (current.attempt_count > 0 or current.state is CycleState.RECONCILING)
                and diagnostic is not _UNSET
                and last_clean_reconciliation_id is not _UNSET):
            detail['missed_window_buy_only'] = _missed_buy_alert_witness(
                conn, current, diagnostic=diagnostic,
                clean_id=last_clean_reconciliation_id)
        if opening_cutoffs is not None:
            if current.state is not CycleState.PLAN_READY or to_state is not CycleState.WAITING_OPEN:
                raise InvalidCycleTransition("opening cutoffs belong to the scheduled plan")
            detail["opening_cutoffs"] = dict(opening_cutoffs)
        for column, value in fields.items():
            if value is not _UNSET:
                assignments.append(f"{column}=%s")
                params.append(value)
                detail[column] = value
        if diagnostic is not _UNSET:
            assignments.append("diagnostic=%s::jsonb")
            params.append(_json(diagnostic))
            detail["diagnostic"] = diagnostic
        if increment_attempt:
            assignments.append("attempt_count=attempt_count+1")
            detail["increment_attempt"] = True
        if to_state.terminal:
            assignments.append("completed_at=clock_timestamp()")

        params.extend([
            cycle_id, current.state.value, permit.control_generation,
            permit.control_generation,
            permit.holder_id, permit.fence_token,
        ])
        if before_mutation is not None:
            before_mutation(conn)
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_cycles SET "
                + ",".join(assignments)
                + " WHERE cycle_id=%s AND state=%s AND EXISTS ("
                  "SELECT 1 FROM sentinel_automation_control c"
                  " JOIN sentinel_automation_lease l ON l.id=1"
                  " WHERE c.id=1 AND sentinel_automation_cycles.control_generation=%s"
                  " AND c.enabled AND NOT c.kill_switch_engaged"
                  " AND c.generation=%s AND l.control_generation=c.generation"
                  " AND l.holder_id=%s AND l.fence_token=%s"
                  " AND l.expires_at > clock_timestamp())",
                tuple(params))
            if cur.rowcount != 1:
                raise StaleLeaderRefused(
                    "cycle transition lost its generation or fencing token")
            cur.execute(
                "INSERT INTO sentinel_automation_cycle_events"
                " (cycle_id,from_state,to_state,control_generation,"
                " fence_token,detail) VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
                (cycle_id, current.state.value, to_state.value,
                 permit.control_generation, permit.fence_token, _json(detail)))
        conn.commit()
        return load_cycle(conn, cycle_id)
    except BaseException:
        conn.rollback()
        raise


def adopt_cycle(
        conn, *, permit: LeaderPermit, cycle_id: str,
        to_state: CycleState | None = None,
        last_clean_reconciliation_id: str | None = None,
        next_wake_at: datetime | None = None,
        failure_code: str | None = None,
        failure_detail: str | None = None,
        diagnostic: Mapping[str, Any] | None = None,
        increment_attempt: bool = False,
        before_mutation: Callable[[Any], None] | None = None) -> CycleRecord:
    """Adopt a fenced cycle without rewriting its originating identity.

    This is the sole cross-generation transition.  A current live leader may
    stamp its fence before read-only recovery, or terminalize an old
    obligation.  It can never move an old cycle into an executable state.
    """
    if to_state is not None and not isinstance(to_state, CycleState):
        to_state = CycleState(to_state)
    try:
        require_leader(conn, permit)
        control = load_control(conn)
        current = load_cycle(conn, cycle_id, for_update=True)
        if current.state.terminal:
            raise InvalidCycleTransition(
                "a terminal automation cycle cannot be adopted")
        if to_state is CycleState.SUCCEEDED and current.plan_id is None:
            raise InvalidCycleTransition(
                "a planless automation cycle cannot become SUCCEEDED")
        if current.control_generation == permit.control_generation:
            if current.last_fence_token == permit.fence_token:
                raise InvalidCycleTransition(
                    "the live fence already owns this cycle; adoption is not "
                    "a same-worker transition")
        elif current.control_generation > permit.control_generation:
            raise StaleLeaderRefused(
                "a leader cannot adopt a future-generation cycle")

        transport_capable = cycle_transport_capable(current)
        preflight_pending = cycle_preflight_recovery_pending(current)
        recovery_capable = transport_capable or preflight_pending
        identity_matches = adoption_identity_matches(current, control)
        if to_state is None:
            if not recovery_capable:
                raise InvalidCycleTransition(
                    "only a transport-capable or preflight-recovery cycle needs "
                    "recovery adoption")
            if not identity_matches:
                raise AutomationRefused(
                    "ambiguous cycle paper-account identity differs from "
                    "current authority")
            target = current.state
        else:
            target = to_state
            allowed = (
                {CycleState.SUCCEEDED, CycleState.RETRY_WAIT,
                 CycleState.SUPERSEDED, CycleState.BLOCKED}
                if transport_capable else
                {CycleState.RETRY_WAIT, CycleState.SUPERSEDED,
                 CycleState.BLOCKED}
                if preflight_pending else
                {CycleState.SUPERSEDED, CycleState.BLOCKED})
            if target not in allowed:
                raise InvalidCycleTransition(
                    f"adoption cannot move {current.state.value} -> "
                    f"{target.value}")
            if (recovery_capable and target is not CycleState.BLOCKED
                    and not identity_matches):
                raise AutomationRefused(
                    "ambiguous cycle paper-account identity differs from "
                    "current authority")

        assignments = [
            "state=%s", "last_fence_token=%s",
            "updated_at=clock_timestamp()",
        ]
        params: list[Any] = [target.value, permit.fence_token]
        if to_state is not None or next_wake_at is not None:
            assignments.append("next_wake_at=%s")
            params.append(next_wake_at)
        for column, value in (
                ("last_clean_reconciliation_id",
                 last_clean_reconciliation_id),
                ("failure_code", failure_code),
                ("failure_detail", failure_detail)):
            assignments.append(f"{column}=%s")
            params.append(value)
        event_detail: dict[str, Any] = {
            "adoption": True,
            "originating_control_generation": current.control_generation,
            "previous_fence_token": current.last_fence_token,
            "identity_matches_current_authority": identity_matches,
        }
        if failure_code is not None:
            event_detail['failure_code'] = failure_code
        if failure_detail is not None:
            event_detail['failure_detail'] = failure_detail
        if target is CycleState.SUPERSEDED:
            missed = _missed_window_alert_witness(
                conn, current, control, failure_code=failure_code)
            if missed is not None:
                event_detail['missed_window_no_send'] = missed
        if diagnostic is not None:
            assignments.append("diagnostic=%s::jsonb")
            params.append(_json(diagnostic))
            event_detail["diagnostic"] = dict(diagnostic)
        if increment_attempt:
            assignments.append("attempt_count=attempt_count+1")
            event_detail["increment_attempt"] = True
        if target.terminal:
            assignments.append("completed_at=clock_timestamp()")
        params.extend([
            cycle_id, current.state.value, permit.control_generation,
            permit.holder_id, permit.fence_token,
        ])
        if before_mutation is not None:
            before_mutation(conn)
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_cycles SET "
                + ",".join(assignments)
                + " WHERE cycle_id=%s AND state=%s AND EXISTS ("
                  "SELECT 1 FROM sentinel_automation_control c"
                  " JOIN sentinel_automation_lease l ON l.id=1"
                  " WHERE c.id=1 AND c.enabled AND NOT c.kill_switch_engaged"
                  " AND c.generation=%s AND l.control_generation=c.generation"
                  " AND l.holder_id=%s AND l.fence_token=%s"
                  " AND l.expires_at > clock_timestamp())",
                tuple(params))
            if cur.rowcount != 1:
                raise StaleLeaderRefused(
                    "cycle adoption lost its current fencing token")
            cur.execute(
                "INSERT INTO sentinel_automation_cycle_events"
                " (cycle_id,from_state,to_state,control_generation,"
                " fence_token,detail) VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
                (cycle_id, current.state.value, target.value,
                 permit.control_generation, permit.fence_token,
                 _json(event_detail)))
        conn.commit()
        return load_cycle(conn, cycle_id)
    except BaseException:
        conn.rollback()
        raise


def ensure_historical_cycles(
        conn, *, permit: LeaderPermit,
        specs) -> tuple[CycleRecord, ...]:
    """Create non-executable audit obligations before canonical catch-up.

    They remain DISCOVERED until the injected canonical preparation path has
    durably advanced state. A crash before that boundary therefore cannot
    falsely record a historical session as processed.
    """
    records = []
    for spec in sorted(specs, key=lambda value: value.decision_session):
        if not spec.historical_state_only:
            raise ValueError("historical cycle specs must be state-only")
        require_leader(conn, permit)
        rows = _read_cycle_rows(conn,
            f"SELECT {_CYCLE_COLUMNS} FROM sentinel_automation_cycles"
            " WHERE cycle_id=%s", (spec.cycle_id,), one=True)
        row = rows[0] if rows else None
        conn.rollback()
        if row is None:
            records.append(create_cycle(conn, permit=permit, spec=spec))
            continue

        existing = _cycle(row)
        if existing.historical_state_only:
            # Reuse create_cycle's full immutable comparison for an already
            # precreated historical obligation.
            records.append(create_cycle(conn, permit=permit, spec=spec))
            continue
        if existing.state not in {
                CycleState.SUPERSEDED, CycleState.BLOCKED}:
            raise ImmutableCycleChanged(
                "canonical catch-up found a non-historical daily cycle that "
                "is not safely terminal")
        if (existing.decision_session != spec.decision_session
                or existing.effective_session != spec.effective_session
                or existing.deployment_id != spec.deployment_id
                or existing.broker != spec.broker
                or existing.broker_account_id != spec.broker_account_id
                or existing.takeover_epoch != spec.takeover_epoch):
            raise ImmutableCycleChanged(
                "terminal daily cycle identity differs from the canonical "
                "catch-up obligation")
        # There is deliberately one row per account/session.  Its terminal
        # lifecycle plus the canonical processed-session cursor is the audit
        # evidence; manufacturing a second row would discard the original
        # authority and recovery history.
        require_leader(conn, permit)
        records.append(existing)
    return tuple(records)


def mark_historical_missed(
        conn, *, permit: LeaderPermit,
        before_session) -> tuple[CycleRecord, ...]:
    """Audit canonical catch-up only after its preparation callback succeeds."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT cycle_id,state FROM sentinel_automation_cycles"
            " WHERE historical_state_only AND decision_session < %s"
            " AND state NOT IN ('MISSED_STATE_ONLY','SUPERSEDED','SUCCEEDED',"
            " 'BLOCKED') ORDER BY decision_session", (before_session,))
        pending = cur.fetchall()
    conn.rollback()  # end the read transaction before per-cycle fenced commits
    completed = []
    for cycle_id, state in pending:
        if CycleState(state) is not CycleState.DISCOVERED:
            raise InvalidCycleTransition(
                f"historical cycle {cycle_id} unexpectedly reached {state}")
        completed.append(transition_cycle(
            conn, permit=permit, cycle_id=cycle_id,
            to_state=CycleState.MISSED_STATE_ONLY,
            failure_code="HISTORICAL_STATE_ONLY",
            failure_detail=(
                "canonical catch-up advanced this missed session; no plan from "
                "it may be executed")))
    return tuple(completed)


def _lock_instance(cur, instance_id: str) -> None:
    """Wait before sampling a pulse; callback expiry must survive lock waits."""
    cur.execute("SELECT instance_id FROM sentinel_automation_service_instances "
                "WHERE instance_id=%s FOR UPDATE", (instance_id,))
    cur.fetchone()


def _write_instance(
        cur, *, instance_id: str, state: str,
        next_wake_at: datetime | None = None,
        last_error: str | None = None,
        callback_deadline_seconds: int | None = None,
        pulse: datetime | None = None) -> None:
    callback = state.endswith("_CALLBACK")
    cur.execute(
        "WITH pulse AS MATERIALIZED (SELECT COALESCE(%s::timestamptz,clock_timestamp()) AS at) "
        "INSERT INTO sentinel_automation_service_instances"
        " (instance_id,state,next_wake_at,last_error,callback_started_at,"
        " callback_deadline_at,heartbeat_at,updated_at) SELECT %s,%s,%s,%s,"
        " CASE WHEN %s THEN at END,"
        " CASE WHEN %s THEN at+(%s * INTERVAL '1 second') END,at,at FROM pulse"
        " ON CONFLICT (instance_id) DO UPDATE SET"
        " heartbeat_at=EXCLUDED.heartbeat_at,state=EXCLUDED.state,"
        " next_wake_at=EXCLUDED.next_wake_at,last_error=EXCLUDED.last_error,"
        " callback_started_at=EXCLUDED.callback_started_at,"
        " callback_deadline_at=EXCLUDED.callback_deadline_at,updated_at=EXCLUDED.updated_at",
        (pulse, instance_id, state, next_wake_at, last_error, callback, callback,
         callback_deadline_seconds))


def register_instance(
        conn, *, instance_id: str, state: str,
        next_wake_at: datetime | None = None,
        last_error: str | None = None,
        callback_deadline_seconds: int | None = None) -> None:
    instance_id = _require_text(instance_id, "instance_id")
    state = _require_text(state, "state")
    callback = state.endswith("_CALLBACK")
    if callback and (type(callback_deadline_seconds) is not int
                     or callback_deadline_seconds < 1):
        raise ValueError("callback instance requires a positive bounded deadline")
    if not callback and callback_deadline_seconds is not None:
        raise ValueError("non-callback instance cannot carry a callback deadline")
    with conn.cursor() as cur:
        _write_instance(cur, instance_id=instance_id, state=state,
            next_wake_at=next_wake_at, last_error=last_error,
            callback_deadline_seconds=callback_deadline_seconds)
    conn.commit()


def record_authority_verdict(
        conn, *, verdict: str, detail: str,
        holder_id: str, fence_token: int, control_generation: int,
        instance_id: str | None = None) -> None:
    """Persist the service's actual signed-authority verdict for the panel."""
    verdict = str(verdict).strip().upper()
    detail = str(detail).strip()
    if verdict not in {"PASS", "FAIL"}:
        raise ValueError("authority verdict must be PASS or FAIL")
    if not detail:
        raise ValueError("authority verdict detail must be non-empty")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_automation_control SET authority_verdict=%s,"
                " authority_detail=%s,authority_checked_at=clock_timestamp(),"
                " updated_at=clock_timestamp() WHERE id=1"
                " AND enabled AND NOT kill_switch_engaged AND generation=%s"
                " AND EXISTS (SELECT 1 FROM sentinel_automation_lease l"
                " WHERE l.id=1 AND l.control_generation=%s"
                " AND l.holder_id=%s AND l.fence_token=%s"
                " AND l.expires_at > clock_timestamp())",
                (verdict, detail[:4000], control_generation,
                 control_generation, holder_id, fence_token))
            if cur.rowcount != 1:
                raise StaleLeaderRefused(
                    "authority verdict lost its live automation fence")
            if instance_id is not None:
                cur.execute(
                    "UPDATE sentinel_automation_service_instances"
                    " SET authority_verdict=%s,authority_detail=%s,"
                    " authority_checked_at=clock_timestamp(),"
                    " updated_at=clock_timestamp() WHERE instance_id=%s",
                    (verdict, detail[:4000], instance_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


__all__ = [
    "acquire_lease", "activate", "adopt_cycle",
    "adoption_identity_matches", "blocked_cycle_for_generation",
    "control_generation_action", "create_cycle",
    "cycle_preflight_recovery_pending", "cycle_recovery_capable",
    "cycle_transport_capable", "engage_config_mismatch_kill",
    "deactivate", "engage_kill", "engage_kill_if_leader",
    "ensure_historical_cycles", "heartbeat_lease", "latest_cycle",
    "load_control", "load_cycle", "mark_historical_missed",
    "oldest_nonterminal_other_generation_cycle",
    "oldest_nonterminal_cycle",
    "oldest_unresolved_transport_cycle", "record_authority_verdict",
    "register_instance", "release_kill",
    "release_lease", "require_leader", "transition_cycle",
]
