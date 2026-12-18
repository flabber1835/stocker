"""Shared approvals and durable submission ownership for planned PAPER orders."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from typing import NamedTuple
from uuid import UUID, uuid4

import psycopg

APPROVALS = "stocker_rebuild.paper_plan_approvals"
CLAIMS = "stocker_rebuild.paper_submission_claims"


_RESERVATION = "stocker.rc1-supervised/1"


def dedicated(connection) -> bool:
    """Check the actual database, including pre-reservation RC1 installations."""
    return connection.execute(f"""
        SELECT EXISTS (
            SELECT FROM pg_class WHERE oid=to_regclass(%s)
                AND (pg_get_userbyid(relowner)='rc1_paper' OR obj_description(oid,'pg_class')=%s)
        ) OR EXISTS (
            SELECT FROM stocker_rebuild.close_runs WHERE result->>'status'='rc1_supervised'
        ) OR EXISTS (
            SELECT FROM {APPROVALS} a WHERE to_jsonb(a)->>'rc1_verified_at' IS NOT NULL
                                       OR to_jsonb(a)->>'rc1_review' IS NOT NULL
                                       OR to_jsonb(a)->>'rc1_cash_digest' IS NOT NULL
        )
    """, (APPROVALS, _RESERVATION)).fetchone()[0]


def reserve_rc1(connection) -> bool:
    """Caller owns the account and review locks. Never reassign a used database."""
    if dedicated(connection):
        return True
    connection.execute(f"LOCK TABLE {APPROVALS} IN SHARE UPDATE EXCLUSIVE MODE")
    if connection.execute(f"""
        SELECT obj_description(%s::regclass,'pg_class') IS NOT NULL
            OR EXISTS (SELECT FROM {APPROVALS}) OR EXISTS (SELECT FROM {CLAIMS})
            OR EXISTS (SELECT FROM stocker_rebuild.close_runs)
            OR EXISTS (SELECT FROM stocker_rebuild.open_intents)
            OR EXISTS (SELECT FROM stocker_rebuild.open_preflight)
            OR EXISTS (SELECT FROM stocker_rebuild.paper_account)
            OR EXISTS (SELECT FROM stocker_rebuild.plan_disputes)
    """, (APPROVALS,)).fetchone()[0]:
        return False
    connection.execute(f"COMMENT ON TABLE {APPROVALS} IS '{_RESERVATION}'")
    return True


class CoordinationUnavailable(Exception):
    pass


class Approval(NamedTuple):
    approval_id: str
    plan_request_id: str
    account_id: UUID
    target_session: date
    nonce: UUID


def initialize(connection) -> None:
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {APPROVALS} (
            approval_id text PRIMARY KEY,
            plan_request_id text NOT NULL,
            account_id uuid NOT NULL,
            target_session date NOT NULL,
            nonce uuid NOT NULL,
            UNIQUE (account_id, target_session)
        )
    """)
    connection.execute(f"""
        ALTER TABLE {APPROVALS} ADD COLUMN IF NOT EXISTS rc1_verified_at timestamptz,
            ADD COLUMN IF NOT EXISTS rc1_review jsonb,
            ADD COLUMN IF NOT EXISTS rc1_cash_digest text
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {CLAIMS} (
            client_order_id text PRIMARY KEY,
            approval_id text NOT NULL REFERENCES {APPROVALS} (approval_id),
            owner uuid NOT NULL
        )
    """)
    connection.execute(f"""
        CREATE INDEX IF NOT EXISTS paper_submission_claims_approval ON {CLAIMS} (approval_id)
    """)


def connect(dsn: str):
    try:
        return psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        raise CoordinationUnavailable from None


def pinned_approval(saved: dict, account_id: UUID, session: date, nonce: UUID) -> str:
    material = ["stocker.paper-plan/1", str(account_id), session.isoformat(), nonce.hex, saved]
    content = json.dumps(material, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return f"{saved['request_id']}.{sha256(content.encode()).hexdigest()}"


def approval_matches(approval: Approval, saved: dict, account_id: UUID, session: date) -> bool:
    return (approval.account_id == account_id and approval.target_session == session
            and approval.plan_request_id == saved["request_id"]
            and approval.approval_id == pinned_approval(saved, account_id, session, approval.nonce))


def approve(connection, saved: dict, account_id: UUID, session: date) -> str | None:
    nonce = uuid4()
    candidate = pinned_approval(saved, account_id, session, nonce)
    try:
        with connection.transaction():
            connection.execute("SET LOCAL synchronous_commit = on")
            created = connection.execute(f"""
                INSERT INTO {APPROVALS} (approval_id, plan_request_id, account_id, target_session, nonce)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (account_id, target_session) DO NOTHING
                RETURNING approval_id
            """, (candidate, saved["request_id"], account_id, session, nonce)).fetchone()
        if created is not None:
            return created[0]
        prior_id, prior_nonce = connection.execute(f"""
            SELECT approval_id, nonce FROM {APPROVALS} WHERE account_id = %s AND target_session = %s
        """, (account_id, session)).fetchone()
    except psycopg.Error:
        raise CoordinationUnavailable from None
    return prior_id if prior_id == pinned_approval(saved, account_id, session, prior_nonce) else None


def find_approval(connection, approval_id: str) -> Approval | None:
    try:
        row = connection.execute(f"""
            SELECT approval_id, plan_request_id, account_id, target_session, nonce
            FROM {APPROVALS} WHERE approval_id = %s
        """, (approval_id,)).fetchone()
    except psycopg.Error:
        raise CoordinationUnavailable from None
    return Approval(*row) if row is not None else None


def find_session_approval(connection, account_id: UUID, session: date) -> Approval | None:
    try:
        row = connection.execute(f"""
            SELECT approval_id, plan_request_id, account_id, target_session, nonce
            FROM {APPROVALS} WHERE account_id = %s AND target_session = %s
        """, (account_id, session)).fetchone()
    except psycopg.Error:
        raise CoordinationUnavailable from None
    return Approval(*row) if row is not None else None


def has_claims(connection, order_ids: tuple[str, ...], approval_id: str) -> bool:
    try:
        count, = connection.execute(f"""
            SELECT count(*) FROM {CLAIMS} WHERE client_order_id = ANY(%s::text[]) AND approval_id = %s
        """, (list(order_ids), approval_id)).fetchone()
        return count == len(order_ids)
    except psycopg.Error:
        raise CoordinationUnavailable from None


@dataclass(frozen=True)
class SubmissionClaims:
    connection: psycopg.Connection
    approval_id: str

    def claim(self, order_id: str) -> UUID | None:
        owner = uuid4()
        try:
            with self.connection.transaction():
                self.connection.execute("SET LOCAL synchronous_commit = on")
                row = self.connection.execute(f"""
                    INSERT INTO {CLAIMS} (client_order_id, approval_id, owner) VALUES (%s, %s, %s)
                    ON CONFLICT (client_order_id) DO NOTHING RETURNING owner
                """, (order_id, self.approval_id, owner)).fetchone()
        except psycopg.Error:
            raise CoordinationUnavailable from None
        return row[0] if row is not None else None

    def release_unsent(self, order_id: str, owner: UUID) -> None:
        try:
            with self.connection.transaction():
                self.connection.execute("SET LOCAL synchronous_commit = on")
                deleted = self.connection.execute(f"""
                    DELETE FROM {CLAIMS} WHERE client_order_id = %s AND approval_id = %s AND owner = %s
                """, (order_id, self.approval_id, owner))
                if deleted.rowcount != 1:
                    raise CoordinationUnavailable
        except psycopg.Error:
            raise CoordinationUnavailable from None
