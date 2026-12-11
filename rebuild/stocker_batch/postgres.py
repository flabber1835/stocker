"""Persist the outcome and its frozen input as one PostgreSQL transaction."""

import hashlib
import json

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from .planning import CloseInput, PlanningRefused, VERSION, plan_close

TABLE = "stocker_rebuild.close_runs"


def initialize(connection) -> None:
    connection.execute("CREATE SCHEMA IF NOT EXISTS stocker_rebuild")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.close_runs (
            request_id text PRIMARY KEY,
            target_session date UNIQUE,
            frozen_input jsonb,
            result jsonb NOT NULL,
            CHECK ((target_session IS NULL) = (frozen_input IS NULL))
        )
    """)


def unique_keys(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def request_id(content: bytes, *, namespace: bytes = b"") -> str:
    return hashlib.sha256(namespace + VERSION.encode() + b"\0" + content).hexdigest()


def load_result(connection, key: str) -> dict | None:
    row = connection.execute(
        f"SELECT result FROM {TABLE} WHERE request_id = %s", (key,),
    ).fetchone()
    return row[0] if row else None


def save_result(connection, key: str, result: dict, *, target=None, payload=None) -> dict | None:
    row = connection.execute(
        f"""INSERT INTO {TABLE} (request_id, target_session, frozen_input, result)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING result""",
        (key, target, Jsonb(payload) if payload is not None else None, Jsonb(result)),
    ).fetchone()
    return row[0] if row else load_result(connection, key)


def block(connection, key: str, reason: str, detail: str) -> dict:
    result = {"status": "blocked", "request_id": key, "reason": reason, "detail": detail}
    saved = save_result(connection, key, result)
    if saved is None:
        raise RuntimeError("Blocked outcome could not be recorded")
    return saved


def record_missing_snapshot(connection, path_key: bytes) -> dict:
    key = request_id(path_key, namespace=b"missing-snapshot\0")
    return load_result(connection, key) or block(
        connection, key, "SNAPSHOT_MISSING", "Closing snapshot file is missing",
    )


def run_close(connection, raw: bytes) -> dict:
    with connection.transaction():
        try:
            payload = json.loads(raw, object_pairs_hook=unique_keys)
            content = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except ValueError:
            return block(connection, request_id(raw), "INVALID_JSON", "Expected unambiguous JSON")

        key = request_id(content.encode())
        stored = load_result(connection, key)
        if stored is not None:
            return stored

        try:
            plan = plan_close(CloseInput.model_validate(payload))
        except ValidationError as error:
            detail = repr([item["loc"] for item in error.errors(include_input=False)])
            return block(connection, key, "INVALID_INPUT", f"Check fields: {detail}")
        except PlanningRefused as error:
            return block(connection, key, error.reason, str(error))

        result = {"status": "planned", "request_id": key, "planner_version": VERSION, "plan": plan}
        saved = save_result(connection, key, result, target=plan["target_session"], payload=payload)
        if saved is not None:
            return saved
        return block(connection, key, "SESSION_ALREADY_PLANNED",
                     f"A different plan already exists for {plan['target_session']}")
