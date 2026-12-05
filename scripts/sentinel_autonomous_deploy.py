#!/usr/bin/env python3
"""Convergent, fail-closed fenced installation for Sentinel.

The launcher fast-forwards Git before entering here. Software installation
independently verifies and reuses the signed exact runtime. This program fences old
automation, verifies backup/restore, migrates schema explicitly, and installs
the exact runtime disabled and killed. Financial GO validation and any selected
observation-mode activation are separate transactions.

It NEVER resets/reseeds the behavioral database, never deletes volumes, never
runs migrate-account, never guesses an account binding, and never turns an
inherited unbound book into an empty-account enrollment.  Any failure after the
transition boundary attempts the minimal emergency fence and stops the
unattended container before returning non-zero.

Host requirement: Python 3.8.15+.  Certificate signing itself happens in the
network-disabled selected image with the private key mounted read-only, so the
host does not need the cryptography package.
"""
from __future__ import annotations

import argparse
import codecs
import contextlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import sys
import time
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
import urllib.error
import urllib.request
import zipfile

# Resolve identically as a direct host script and in the isolated test lens.
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
import sentinel_env
import sentinel_deploy_progress as deploy_progress
import sentinel_go_feed_progress as feed_progress


MIN_PYTHON = (3, 8, 15)
if sys.version_info < MIN_PYTHON:  # pragma: no cover - launcher checks first
    sys.stderr.write("REFUSED: autonomous deploy requires Python 3.8.15+\n")
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
PAPER_URL = "https://paper-api.alpaca.markets"
DEPLOY_SCHEMA = "sentinel.autonomous-paper-deployment/1"
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
VALIDATION_SCHEMA = "sentinel.nas-go-validation/2"
VALIDATION_TEST_SCHEMA = "sentinel.nas-go-test-summary/1"
NON_FORWARD_HISTORICAL_EXCLUSIONS = (
    "tests/wealth_core/test_golden_fixture.py::"
    "test_the_result_matches_the_pinned_fixture",
    "tests/wealth_core/test_golden_fixture.py::"
    "TestTheHashesAreInterpreterIndependent::"
    "test_the_run_hash_is_stable_in_a_FRESH_INTERPRETER",
    "tests/wealth_core/test_performance_integration.py::"
    "test_measuring_does_not_move_the_pinned_result_hash",
)
VALIDATION_MANIFEST_SCHEMA = "sentinel.nas-go-validation-manifest/1"
VALIDATION_SCAN_SCHEMA = "sentinel.nas-go-secret-scan/1"
VALIDATION_PREPARATION_SCHEMA = "sentinel.nas-go-preparation/2"
VALIDATION_DATABASE_HEALTH_SCHEMA = "sentinel.nas-financial-db-health/2"
SHADOW_CONFIG_SCHEMA = "sentinel.shadow-reviewed-config/1"
DATA_PUBLICATION_SCHEMA = "sentinel.data-publication-binding/1"
SHADOW_EXECUTION_MODEL = "PROSPECTIVE_CONCORDANCE_SCALAR_CORE_BIL_V3"
SHADOW_CUTOFF_POLICY = "STRICT_BEFORE_OFFICIAL_NEXT_XNYS_OPEN_V1"
SHADOW_PUBLICATION_TIMING_POLICY = (
    "ALPACA_OPENFIGI_VALIDATED_CLOSED_SESSION_V2")
_OBSERVATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$")
VALIDATION_MEMBERS = frozenset({
    "validation.json",
    "test-summary.json",
    "manifest.json",
    "README.txt",
    "SHA256SUMS",
    "secret-scan.json",
})
VALIDATION_GATES = (
    "git_identity",
    "certified_suite_no_skips",
    "database_financial_health",
    "wealth_core_nas_parity",
    "market_data_readiness",
    "preopen_share_unit_authority",
    "alpaca_paper_account",
    "official_close_nav",
    "account_fill_interval",
    "close_cash_finality",
    "paper_dividend_attribution",
    "zero_mutation_boundary",
)
SHADOW_VALIDATION_GATES = (
    "git_identity",
    "certified_suite_no_skips",
    "database_financial_health",
    "wealth_core_nas_parity",
    "market_data_readiness",
    "zero_mutation_boundary",
)
DUAL_RUN_VALIDATION_GATES = SHADOW_VALIDATION_GATES + (
    "alpaca_paper_account",
)
VALIDATION_README = (
    "Sentinel NAS financial validation evidence.\n"
    "Upload this ZIP only when secret-scan.json says upload_permitted=true.\n"
    "Database health publishes sanitized checks, timings, bounds, and deadline margin.\n"
    "Verdicts are independent: DUAL_RUN_GO keeps PAPER accounting non-authoritative.\n"
    "The archive contains derived facts and digests only; raw evidence stays on the NAS.\n"
).encode("ascii")

_DATA_PUBLICATION_CODE = r'''
import hashlib, json, os
from sentinel.core.decision import publication_fingerprint
from sentinel.feed import readers, store
c = store.connect(os.environ['SENTINEL_DATABASE_URL'])
try:
    with c.cursor() as cur:
        cur.execute('BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        cur.execute('SHOW transaction_read_only')
        assert str(cur.fetchone()[0]).lower() == 'on'
    with readers.pinned(c, commit=False) as held:
        value = {
            'publication_fingerprint': publication_fingerprint(held),
            'visible_frontier': readers.frontier(c, held),
        }
    print('SENTINEL_DEPLOY_DATA_BINDING=' + json.dumps({
        'transaction_read_only': True,
        'binding': value,
    }, sort_keys=True))
finally:
    c.rollback(); c.close()
'''.strip()


class DeployRefused(RuntimeError):
    def __init__(self, *args, public_reason=None):
        super().__init__(*args)
        self.public_reason = public_reason


class ActivationPending(DeployRefused):
    """Financial availability/window pending; installation remains completed."""


class ReviewedValidation:
    """A locally re-derived, explicitly reviewed deployment authorization."""

    __slots__ = (
        "mode", "path", "bundle_sha256", "git_commit",
        "runtime_image_digest", "test_image_digest",
        "source_identity_sha256", "auxiliary_image_digests",
        "shadow_configuration_sha256", "data_publication_sha256",
        "validation", "test_summary",
    )

    def __init__(self, *, mode: str, path: Path, bundle_sha256: str,
                 git_commit: str, runtime_image_digest: str,
                 test_image_digest: str, source_identity_sha256: str,
                 auxiliary_image_digests: Tuple[str, ...],
                 shadow_configuration_sha256: Optional[str],
                 data_publication_sha256: Optional[str],
                 validation: Mapping, test_summary: Mapping) -> None:
        self.mode = mode
        self.path = path
        self.bundle_sha256 = bundle_sha256
        self.git_commit = git_commit
        self.runtime_image_digest = runtime_image_digest
        self.test_image_digest = test_image_digest
        self.source_identity_sha256 = source_identity_sha256
        self.auxiliary_image_digests = auxiliary_image_digests
        self.shadow_configuration_sha256 = shadow_configuration_sha256
        self.data_publication_sha256 = data_publication_sha256
        self.validation = validation
        self.test_summary = test_summary


def _canonical_json(value) -> bytes:
    try:
        return (json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False) + "\n").encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise DeployRefused("validation bundle contains non-canonical JSON") from exc


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _json_value(raw: bytes, *, label: str):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise DeployRefused(
                    "%s contains duplicate JSON key %r" % (label, key))
            value[key] = item
        return value

    try:
        def nonfinite(_value):
            raise DeployRefused('%s contains a non-finite JSON number' % label)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=nonfinite)
        # Exponent overflow (1e999) is not a parse_constant token.
        _canonical_json(value)
        return value
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeployRefused("%s is not valid UTF-8 JSON" % label) from exc


def _json_object(raw: bytes, *, label: str) -> Mapping:
    value = _json_value(raw, label=label)
    if not isinstance(value, dict):
        raise DeployRefused("%s is not a JSON object" % label)
    if raw != _canonical_json(value):
        raise DeployRefused("%s is not canonical JSON" % label)
    return value


def _parse_validation_time(value, *, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise DeployRefused("validation %s is not canonical UTC" % field)
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise DeployRefused("validation %s is malformed" % field) from exc
    return parsed.replace(tzinfo=timezone.utc)


def _backup_opening_time(value: str) -> datetime:
    if not isinstance(value, str):
        raise DeployRefused("activation backup proof wait opening time is malformed")
    try:
        # Python 3.8 fromisoformat requires an offset in place of a trailing Z.
        instant = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        if instant.utcoffset() != timedelta(0):
            raise ValueError("non-UTC opening time")
    except ValueError as exc:
        raise DeployRefused("activation backup proof wait opening time is malformed") from exc
    return instant


def _manifest_expected(payloads: Mapping[str, bytes]) -> bytes:
    files = [
        {"name": name, "sha256": _sha256(payload), "bytes": len(payload)}
        for name, payload in sorted(payloads.items())
    ]
    return _canonical_json({
        "schema": VALIDATION_MANIFEST_SCHEMA,
        "files": files,
    })


def _sha_sums_expected(payloads: Mapping[str, bytes]) -> bytes:
    return "".join(
        "%s  %s\n" % (_sha256(payload), name)
        for name, payload in sorted(payloads.items())).encode("ascii")


def _read_validation_members(path: Path) -> Dict[str, bytes]:
    try:
        with zipfile.ZipFile(str(path), "r") as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if (len(names) != len(VALIDATION_MEMBERS)
                    or set(names) != set(VALIDATION_MEMBERS)
                    or any(name.endswith("/") for name in names)):
                raise DeployRefused(
                    "validation ZIP does not have the exact member allowlist")
            for info in infos:
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000 or info.file_size < 1:
                    raise DeployRefused(
                        "validation ZIP contains a link or empty member")
                if info.file_size > 4 * 1024 * 1024:
                    raise DeployRefused("validation ZIP member is unexpectedly large")
            return {name: archive.read(name) for name in names}
    except (OSError, zipfile.BadZipFile) as exc:
        raise DeployRefused("validation ZIP is unreadable") from exc


def _validation_subject_digest(kind: str, raw: str) -> str:
    return hashlib.sha256(
        b"sentinel-nas-subject/v1\0" + kind.encode("ascii") + b"\0"
        + raw.encode("utf-8")).hexdigest()


def shadow_configuration_document(
        env: Mapping[str, str], *, source_identity_sha256: str) -> Mapping:
    source = str(source_identity_sha256 or "")
    if _HEX64.fullmatch(source) is None:
        raise DeployRefused("validated source identity is malformed")
    observation_id = str(env.get(
        "SENTINEL_SHADOW_OBSERVATION_ID", "primary")).strip()
    if _OBSERVATION_ID.fullmatch(observation_id) is None:
        raise DeployRefused(
            "shadow observation id must be 1-64 ASCII letters, digits, dots or hyphens")
    try:
        amount = Decimal(str(env.get(
            "SENTINEL_SHADOW_STARTING_CASH", "50000")).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DeployRefused(
            "shadow starting cash must be a positive decimal") from exc
    if not amount.is_finite() or amount <= 0:
        raise DeployRefused("shadow starting cash must be a positive decimal")
    publication_policy = str(env.get(
        "SENTINEL_SHADOW_PUBLICATION_TIMING_POLICY",
        SHADOW_PUBLICATION_TIMING_POLICY)).strip()
    if publication_policy != SHADOW_PUBLICATION_TIMING_POLICY:
        raise DeployRefused(
            "shadow publication timing policy differs from the certified policy")
    return {
        "schema": SHADOW_CONFIG_SCHEMA,
        "observation_id": observation_id,
        "starting_cash": format(amount.normalize(), "f"),
        "execution_model": SHADOW_EXECUTION_MODEL,
        "cutoff_policy": SHADOW_CUTOFF_POLICY,
        "publication_timing_policy": publication_policy,
        "validated_source_identity_sha256": source,
    }


def shadow_configuration_sha256(
        env: Mapping[str, str], *, source_identity_sha256: str) -> str:
    encoded = json.dumps(
        shadow_configuration_document(
            env, source_identity_sha256=source_identity_sha256),
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def data_publication_subject_value(value: Mapping) -> str:
    if (not isinstance(value, Mapping)
            or set(value) != {"publication_fingerprint", "visible_frontier"}
            or _HEX64.fullmatch(
                str(value.get("publication_fingerprint") or "")) is None
            or re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                str(value.get("visible_frontier") or "")) is None):
        raise DeployRefused("current data publication binding is malformed")
    return json.dumps({
        "schema": DATA_PUBLICATION_SCHEMA,
        "publication_fingerprint": str(value["publication_fingerprint"]),
        "visible_frontier": str(value["visible_frontier"]),
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False)


def _require_exact_keys(value: Mapping, expected, *, label: str) -> None:
    if set(value) != set(expected):
        raise DeployRefused("%s has an unexpected field set" % label)


def _verified_bundle_members(path: Path, confirmation: str):
    if _HEX64.fullmatch(str(confirmation or "")) is None:
        raise DeployRefused(
            "--confirm-reviewed-go must be the exact lowercase bundle SHA-256")
    path = Path(path).expanduser().resolve()
    try:
        raw_zip = path.read_bytes()
    except OSError as exc:
        raise DeployRefused("validation bundle is unreadable") from exc
    bundle_digest = _sha256(raw_zip)
    if bundle_digest != confirmation:
        raise DeployRefused(
            "reviewed-GO confirmation does not match the validation bundle")

    members = _read_validation_members(path)
    if members["README.txt"] != VALIDATION_README:
        raise DeployRefused("validation README differs from the fixed contract")
    manifest_inputs = {
        name: payload for name, payload in members.items()
        if name not in {"manifest.json", "SHA256SUMS"}
    }
    if members["manifest.json"] != _manifest_expected(manifest_inputs):
        raise DeployRefused("validation manifest does not match member bytes")
    sha_inputs = {
        name: payload for name, payload in members.items()
        if name != "SHA256SUMS"
    }
    if members["SHA256SUMS"] != _sha_sums_expected(sha_inputs):
        raise DeployRefused("validation SHA256SUMS does not match member bytes")

    return bundle_digest, members


def read_archive_validation(path: Path, *, confirmation: str) -> Mapping:
    """Read the verified original v1 report for archive inspection or private restore."""
    import sentinel_env
    _, members = _verified_bundle_members(path, confirmation)
    report = _json_object(members["validation.json"], label="archived validation.json")
    wire = sentinel_env.ARCHIVE_V1
    prep = report.get("preparation")
    health = report.get("database_financial_health")
    gates = report.get("gates")
    if (report.get("schema") != wire["validation_schema"]
            or not isinstance(prep, dict) or prep.get("schema") != wire["preparation_schema"]
            or not isinstance(health, dict) or health.get("schema") != wire["health_schema"]
            or not isinstance(gates, list) or not all(isinstance(g, dict) for g in gates)
            or wire["readiness_gate"] not in [g.get("id") for g in gates]):
        raise DeployRefused("unsupported archived validation format")
    return report


def parse_reviewed_validation_bundle(
        path: Path, *, mode: str, confirmation: str,
        now: Optional[datetime] = None) -> ReviewedValidation:
    """Validate every public bundle byte before consulting deployment state."""
    if mode not in {"shadow", "dual", "paper"}:
        raise DeployRefused("deployment mode must be shadow, dual or paper")
    path = Path(path).expanduser().resolve()
    bundle_digest, members = _verified_bundle_members(path, confirmation)

    manifest = _json_object(members["manifest.json"], label="manifest.json")
    scan = _json_object(members["secret-scan.json"], label="secret-scan.json")
    validation = _json_object(
        members["validation.json"], label="validation.json")
    tests = _json_object(
        members["test-summary.json"], label="test-summary.json")
    if manifest.get("schema") != VALIDATION_MANIFEST_SCHEMA:
        raise DeployRefused("validation manifest schema is unsupported")
    _require_exact_keys(scan, {
        "schema", "members_scanned", "candidate_values_checked",
        "candidate_matches", "prohibited_pattern_matches", "findings",
        "upload_permitted",
    }, label="secret scan")
    if (scan.get("schema") != VALIDATION_SCAN_SCHEMA
            or scan.get("upload_permitted") is not True
            or scan.get("findings") != 0
            or scan.get("candidate_matches") != 0
            or scan.get("prohibited_pattern_matches") != 0
            or scan.get("members_scanned") != len(VALIDATION_MEMBERS)):
        raise DeployRefused("validation secret/redaction scan did not pass")

    _require_exact_keys(validation, {
        "schema", "created_at", "valid_until", "input_mode", "git",
        "runtime", "preparation", "database_financial_health", "subjects",
        "boundary", "shadow_state", "gates",
        "shadow_verdict", "dual_run_verdict", "paper_execution_verdict",
        "machine_failures",
        "review",
    }, label="validation")
    if (validation.get("schema") != VALIDATION_SCHEMA
            or validation.get("input_mode") != "PRODUCTION"):
        raise DeployRefused("validation is not production-authoritative")
    created = _parse_validation_time(
        validation.get("created_at"), field="created_at")
    valid_until = _parse_validation_time(
        validation.get("valid_until"), field="valid_until")
    instant = now or _utcnow()
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise DeployRefused("deployment validation clock must be timezone-aware")
    instant = instant.astimezone(timezone.utc).replace(microsecond=0)
    if valid_until <= created or valid_until - created > timedelta(hours=72):
        raise DeployRefused("validation validity interval is malformed")
    if instant < created or instant >= valid_until:
        raise DeployRefused("validation bundle is not currently fresh")

    git = validation.get("git")
    if not isinstance(git, dict):
        raise DeployRefused("validation Git identity is malformed")
    _require_exact_keys(git, {
        "commit", "branch", "clean", "origin_main", "matches_origin_main",
    }, label="validation Git identity")
    commit = str(git.get("commit") or "")
    if (_HEX40.fullmatch(commit) is None
            or git.get("branch") != "main"
            or git.get("clean") is not True
            or git.get("origin_main") != commit
            or git.get("matches_origin_main") is not True):
        raise DeployRefused("validation does not bind a clean exact main commit")

    runtime = validation.get("runtime")
    if not isinstance(runtime, dict):
        raise DeployRefused("validation runtime identity is malformed")
    _require_exact_keys(runtime, {
        "candidate_image_digest", "runtime_image_digest",
        "source_identity_sha256",
    }, label="validation runtime identity")
    candidate_digest = str(runtime.get("candidate_image_digest") or "")
    runtime_digest = str(runtime.get("runtime_image_digest") or "")
    source_identity = str(runtime.get("source_identity_sha256") or "")
    if (_DIGEST.fullmatch(candidate_digest) is None
            or _DIGEST.fullmatch(runtime_digest) is None
            or _HEX64.fullmatch(source_identity) is None):
        raise DeployRefused("validation image/runtime identities are malformed")

    preparation = validation.get("preparation")
    if not isinstance(preparation, dict):
        raise DeployRefused("validation preparation record is malformed")
    preparation_keys = {
        "schema", "status", "runtime_image_digest",
        "schema_migration_attempted", "bounded_market_data_daily_attempted",
        "database_mutation_scope", "broker_mutation_attempts",
        "completed_before_validation_boundary", "evidence_sha256",
    }
    if "progress_events" in preparation:
        events = preparation["progress_events"]
        if (not isinstance(events, list) or len(events) > 512
                or any(feed_progress.parse(
                    feed_progress.PREFIX + json.dumps(event)) is None
                    for event in events)):
            raise DeployRefused("validation preparation progress events are malformed")
        preparation_keys.add("progress_events")
    _require_exact_keys(preparation, preparation_keys, label="validation preparation")
    if (preparation.get("schema") != VALIDATION_PREPARATION_SCHEMA
            or preparation.get("status") != "PASS"
            or preparation.get("runtime_image_digest") != runtime_digest
            or preparation.get("schema_migration_attempted") is not True
            or preparation.get("bounded_market_data_daily_attempted") is not True
            or preparation.get("database_mutation_scope") != [
                "SCHEMA_MIGRATION", "BOUNDED_MARKET_DATA_DAILY_INGEST"]
            or preparation.get("broker_mutation_attempts") != 0
            or preparation.get("completed_before_validation_boundary") is not True
            or _HEX64.fullmatch(
                str(preparation.get("evidence_sha256") or "")) is None):
        raise DeployRefused(
            "prevalidation schema/market data preparation is not complete")

    database_health = validation.get("database_financial_health")
    if not isinstance(database_health, dict):
        raise DeployRefused("validation database financial health is malformed")
    _require_exact_keys(database_health, {
        "schema", "status", "runtime_image_digest", "checks", "counts",
        "measured_milliseconds", "threshold_milliseconds",
        "deadline_milliseconds", "production_db_writes", "evidence_sha256",
    }, label="validation database financial health")
    checks = database_health.get("checks")
    required_checks = {
        "behavioral_schema_exact", "feed_schema_exact",
        "publication_complete", "publication_chain_unique_and_gap_free",
        "recent_xnys_axis_exact", "frontier_security_keys_unique",
        "repeatable_read_only", "publication_pin_excludes_writers",
        "publication_stable_under_pin", "required_indexes_exact",
        "predecessor_query_plan_indexed", "frontier_query_plan_indexed",
        "warmup_revision_input_complete", "prospective_trading_window",
    }
    counts = database_health.get("counts")
    measured = database_health.get("measured_milliseconds")
    thresholds = database_health.get("threshold_milliseconds")
    deadline = database_health.get("deadline_milliseconds")
    expected_counts = {
        "publication_versions", "publication_chain_gaps",
        "duplicate_publication_run_ids", "recent_xnys_sessions",
        "frontier_security_rows", "frontier_duplicate_security_keys",
        "warmup_revision_sessions",
    }
    expected_timings = {
        "bounded_market_data_ingest", "full_forward_decision_replay",
        "warmup_revision_scan", "combined_pretrade_work",
    }
    expected_deadline = {
        "minimum_source_final_to_following_open",
        "observed_source_final_to_following_open",
        "minimum_remaining_margin", "measured_remaining_margin",
    }
    numeric = (
        (counts, expected_counts), (measured, expected_timings),
        (thresholds, expected_timings), (deadline, expected_deadline),
    )
    numeric_valid = all(
        isinstance(values, dict) and set(values) == keys
        and all(type(value) is int and value >= 0
                for value in values.values())
        for values, keys in numeric)
    fixed_thresholds = {
        "bounded_market_data_ingest": 7_200_000,
        "full_forward_decision_replay": 14_400_000,
        "warmup_revision_scan": 1_800_000,
        "combined_pretrade_work": 17_550_000,
    }
    if (database_health.get("schema") != VALIDATION_DATABASE_HEALTH_SCHEMA
            or database_health.get("status") != "PASS"
            or database_health.get("runtime_image_digest") != runtime_digest
            or not isinstance(checks, dict)
            or set(checks) != required_checks
            or any(value is not True for value in checks.values())
            or not numeric_valid
            or counts["publication_versions"] <= 0
            or counts["publication_chain_gaps"] != 0
            or counts["duplicate_publication_run_ids"] != 0
            or counts["recent_xnys_sessions"] not in (252, 299)
            or counts["frontier_security_rows"] <= 0
            or counts["frontier_duplicate_security_keys"] != 0
            or counts["warmup_revision_sessions"] != counts["recent_xnys_sessions"]
            or thresholds != fixed_thresholds
            or any(measured[name] > thresholds[name]
                   for name in expected_timings)
            or measured["combined_pretrade_work"] != sum(
                measured[name] for name in (
                    "bounded_market_data_ingest",
                    "full_forward_decision_replay",
                    "warmup_revision_scan"))
            or deadline["minimum_source_final_to_following_open"] != 35_100_000
            or deadline["observed_source_final_to_following_open"] < 35_100_000
            or deadline["minimum_remaining_margin"] != 17_550_000
            or deadline["measured_remaining_margin"]
                != 35_100_000 - measured["combined_pretrade_work"]
            or deadline["measured_remaining_margin"] < 17_550_000
            or database_health.get("production_db_writes") != 0
            or _HEX64.fullmatch(
                str(database_health.get("evidence_sha256") or "")) is None):
        raise DeployRefused(
            "validation database financial health did not pass exact bounds")

    boundary = validation.get("boundary")
    if not isinstance(boundary, dict):
        raise DeployRefused("validation mutation boundary is malformed")
    _require_exact_keys(boundary, {
        "scope", "broker_environment", "allowed_financial_http_methods",
        "broker_mutation_attempts", "production_db_writes",
    }, label="validation mutation boundary")
    if (boundary.get("scope") != "POST_PREPARATION_VALIDATION"
            or boundary.get("broker_environment") != "ALPACA_PAPER"
            or boundary.get("allowed_financial_http_methods") != ["GET"]
            or boundary.get("broker_mutation_attempts") != 0
            or boundary.get("production_db_writes") != 0):
        raise DeployRefused("validation did not preserve the zero-mutation boundary")

    gates = validation.get("gates")
    if not isinstance(gates, list) or len(gates) != len(VALIDATION_GATES):
        raise DeployRefused("validation gate set is malformed")
    statuses = {}
    for expected, gate in zip(VALIDATION_GATES, gates):
        if not isinstance(gate, dict):
            raise DeployRefused("validation gate record is malformed")
        _require_exact_keys(
            gate, {"id", "status", "evidence_sha256", "observed_at"},
            label="validation gate")
        if (gate.get("id") != expected
                or gate.get("status") not in {"PASS", "FAIL", "NOT_PROVEN"}
                or _HEX64.fullmatch(
                    str(gate.get("evidence_sha256") or "")) is None):
            raise DeployRefused("validation gate binding is malformed")
        _parse_validation_time(gate.get("observed_at"), field="gate observed_at")
        statuses[expected] = gate["status"]
    required = (
        SHADOW_VALIDATION_GATES if mode == "shadow"
        else DUAL_RUN_VALIDATION_GATES if mode == "dual"
        else VALIDATION_GATES)
    if any(statuses[gate] != "PASS" for gate in required):
        raise DeployRefused("reviewed bundle does not pass every %s gate" % mode)
    expected_verdict = (
        "SHADOW_GO" if mode == "shadow"
        else "DUAL_RUN_GO" if mode == "dual"
        else "PAPER_EXECUTION_GO")
    actual_verdict = validation.get(
        "shadow_verdict" if mode == "shadow"
        else "dual_run_verdict" if mode == "dual"
        else "paper_execution_verdict")
    if actual_verdict != expected_verdict:
        raise DeployRefused(
            "reviewed bundle verdict is not %s" % expected_verdict)
    failures = validation.get("machine_failures")
    failure_key = (
        "shadow" if mode == "shadow"
        else "dual_run" if mode == "dual"
        else "paper_execution")
    if (not isinstance(failures, dict)
            or failures.get(failure_key) != []):
        raise DeployRefused("validation machine failures block %s mode" % mode)
    shadow_state = validation.get("shadow_state")
    if (mode in {"shadow", "dual"}
            and (not isinstance(shadow_state, dict)
                 or shadow_state.get("fresh") is not True
                 or shadow_state.get("internally_coherent") is not True)):
        raise DeployRefused("validation shadow state is not fresh and coherent")
    if validation.get("review") != {
            "status": "UNREVIEWED", "reviewed_bundle_digest": None}:
        raise DeployRefused(
            "validation review field differs from the external-review contract")

    subjects = validation.get("subjects")
    if not isinstance(subjects, list):
        raise DeployRefused("validation subjects are malformed")
    subject_digests = {}
    for subject in subjects:
        if (not isinstance(subject, dict)
                or set(subject) != {"kind", "digest"}
                or re.fullmatch(
                    r"[a-z][a-z0-9_]{0,95}",
                    str(subject.get("kind") or "")) is None
                or _HEX64.fullmatch(
                    str(subject.get("digest") or "")) is None):
            raise DeployRefused("validation subject binding is malformed")
        kind = str(subject["kind"])
        if kind in subject_digests:
            raise DeployRefused("validation subject kind is duplicated")
        subject_digests[kind] = str(subject["digest"])
    shadow_configuration_digest = subject_digests.get("shadow_configuration")
    data_publication_digest = subject_digests.get("data_publication")
    if mode in {"shadow", "dual"} and (
            shadow_configuration_digest is None
            or data_publication_digest is None):
        raise DeployRefused(
            "SHADOW_GO lacks model-configuration or data-publication binding")

    _require_exact_keys(tests, {
        "schema", "candidate_image_digest", "runtime_image_digest",
        "source_identity_sha256", "passed", "failed", "errors", "skipped",
        "xfailed", "xpassed", "exit_code", "suites_completed",
        "auxiliary_image_digests", "non_forward_historical_exclusions",
        "complete",
    }, label="test summary")
    auxiliary = tests.get("auxiliary_image_digests")
    if (tests.get("schema") != VALIDATION_TEST_SCHEMA
            or tests.get("candidate_image_digest") != candidate_digest
            or tests.get("runtime_image_digest") != runtime_digest
            or tests.get("source_identity_sha256") != source_identity
            or tests.get("complete") is not True
            or tests.get("exit_code") != 0
            or not isinstance(tests.get("passed"), int)
            or tests.get("passed") <= 0
            or any(tests.get(field) != 0 for field in (
                "failed", "errors", "skipped", "xfailed", "xpassed"))
            or tests.get("suites_completed") != 3
            or tests.get("non_forward_historical_exclusions")
            != list(NON_FORWARD_HISTORICAL_EXCLUSIONS)
            or not isinstance(auxiliary, list)
            or auxiliary != []):
        raise DeployRefused("validation certified test summary is incomplete")

    return ReviewedValidation(
        mode=mode, path=path, bundle_sha256=bundle_digest,
        git_commit=commit, runtime_image_digest=runtime_digest,
        test_image_digest=candidate_digest,
        source_identity_sha256=source_identity,
        auxiliary_image_digests=tuple(str(item) for item in auxiliary),
        shadow_configuration_sha256=shadow_configuration_digest,
        data_publication_sha256=data_publication_digest,
        validation=validation, test_summary=tests)


def _read_only_command(
        invoke, argv: Sequence[str], *,
        env: Optional[Mapping[str, str]] = None) -> subprocess.CompletedProcess:
    command = [str(item) for item in argv]
    try:
        return invoke(
            command, cwd=str(ROOT), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, check=False,
            env=(dict(env) if env is not None else None))
    except OSError as exc:
        raise DeployRefused(
            "required reviewed-bundle verification command is unavailable") from exc


def _current_data_publication_subject(
        reviewed: ReviewedValidation, *, env: Mapping[str, str],
        invoke) -> str:
    explained = _read_only_command(
        invoke, ["bash", "scripts/sentinel-compose.sh", "--explain"],
        env=env)
    if explained.returncode != 0:
        raise DeployRefused("reviewed data publication Compose graph is unavailable")
    try:
        compose_args = shlex.split((explained.stdout or "").strip())
    except ValueError as exc:
        raise DeployRefused(
            "reviewed data publication Compose graph is malformed") from exc
    if not compose_args or "-f" not in compose_args:
        raise DeployRefused("reviewed data publication Compose graph is unavailable")
    run_env = {
        key: value for key, value in env.items()
        if key not in {
            "ALPACA_API_KEY", "ALPACA_SECRET_KEY",
            "SENTINEL_PAPER_ACCOUNT_ID",
        }
    }
    run_env["SENTINEL_RUNTIME_IMAGE_REF"] = reviewed.runtime_image_digest
    completed = _read_only_command(invoke, [
        "docker", "compose", *compose_args, "--profile", "cli", "run",
        "--rm", "-T", "--no-deps", "--entrypoint", "python", "sentinel",
        "-c", _DATA_PUBLICATION_CODE,
    ], env=run_env)
    payload = _marked_json_output(
        completed, marker="SENTINEL_DEPLOY_DATA_BINDING=",
        label="current data publication")
    if payload.get("transaction_read_only") is not True:
        raise DeployRefused(
            "current data publication could not be read without mutation")
    return data_publication_subject_value(payload.get("binding"))


def _reviewed_shadow_lineage_preflight(
        reviewed: ReviewedValidation, *, env: Mapping[str, str],
        invoke) -> None:
    explained = _read_only_command(
        invoke, ["bash", "scripts/sentinel-compose.sh", "--explain"],
        env=env)
    if explained.returncode != 0:
        raise DeployRefused("shadow lineage Compose graph is unavailable")
    try:
        compose_args = shlex.split((explained.stdout or "").strip())
    except ValueError as exc:
        raise DeployRefused("shadow lineage Compose graph is malformed") from exc
    if not compose_args or "-f" not in compose_args:
        raise DeployRefused("shadow lineage Compose graph is unavailable")
    run_env = {
        key: value for key, value in env.items()
        if key not in {
            "ALPACA_API_KEY", "ALPACA_SECRET_KEY",
            "SENTINEL_PAPER_ACCOUNT_ID",
        }
    }
    retained_runtime_digest = str(
        env.get("SENTINEL_RUNTIME_IMAGE_DIGEST") or "").strip()
    runtime_artifact_digest = (
        retained_runtime_digest
        if _DIGEST.fullmatch(retained_runtime_digest)
        else reviewed.runtime_image_digest)
    run_env.update({
        "SENTINEL_RUNTIME_IMAGE_REF": reviewed.runtime_image_digest,
        "SENTINEL_SHADOW_OBSERVATION_ENABLED": "1",
        "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256": (
            reviewed.source_identity_sha256),
        "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256": (
            reviewed.shadow_configuration_sha256 or ""),
        "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256": (
            reviewed.data_publication_sha256 or ""),
        "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256": reviewed.bundle_sha256,
        "SENTINEL_REVIEWED_DEPLOYMENT_MODE": reviewed.mode,
        "SENTINEL_GIT_COMMIT": reviewed.git_commit,
        # Runtime identity keeps registry/deployment artifacts outside the
        # source hash but inside immutable lineage identity. Before promotion,
        # an existing lineage must therefore see its persisted RepoDigest;
        # after promotion the caller's env contains the intended RepoDigest.
        "SENTINEL_RUNTIME_IMAGE_DIGEST": runtime_artifact_digest,
    })
    forwarded = (
        "SENTINEL_SHADOW_OBSERVATION_ENABLED",
        "SENTINEL_SHADOW_OBSERVATION_ID",
        "SENTINEL_SHADOW_STARTING_CASH",
        "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256",
        "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256",
        "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256",
        "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256",
        "SENTINEL_REVIEWED_DEPLOYMENT_MODE",
        "SENTINEL_GIT_COMMIT",
        "SENTINEL_RUNTIME_IMAGE_DIGEST",
        "SENTINEL_TEST_IMAGE_DIGEST",
    )
    env_args = [item for name in forwarded for item in ("-e", name)]
    completed = _read_only_command(invoke, [
        "docker", "compose", *compose_args, "--profile", "cli", "run",
        "--rm", "-T", "--no-deps", *env_args,
        "--entrypoint", "python", "sentinel",
        "-m", "sentinel.shadow_service", "--preflight", "--operational-inputs",
    ], env=run_env)
    if completed.returncode != 0:
        raise DeployRefused(
            "configured shadow lineage is not safely resumable")
    payload = _json_output(completed, label="configured shadow lineage preflight")
    if (not isinstance(payload, dict)
            or payload.get("schema") != "sentinel.shadow-service-preflight/1"
            or payload.get("mode") != "BROKER_FREE_SHADOW"
            or payload.get("status") not in {
                "NOT_STARTED", "VERIFIED", "RECOVERY_REQUIRED"}
            or payload.get("broker_mutations_authorized") is not False):
        raise DeployRefused(
            "configured shadow lineage preflight did not prove safe state")


def verify_reviewed_shadow_bindings(
        reviewed: ReviewedValidation, *, env: Mapping[str, str], invoke) -> None:
    if reviewed.mode not in {"shadow", "dual"}:
        return
    configured = shadow_configuration_sha256(
        env, source_identity_sha256=reviewed.source_identity_sha256)
    if configured != reviewed.shadow_configuration_sha256:
        raise DeployRefused(
            "local shadow observation id/capital/model/source differs from review")
    current_data = _current_data_publication_subject(
        reviewed, env=env, invoke=invoke)
    if (_validation_subject_digest("data_publication", current_data)
            != reviewed.data_publication_sha256):
        raise DeployRefused(
            "current publication fingerprint/frontier differs from review")
    _reviewed_shadow_lineage_preflight(
        reviewed, env=env, invoke=invoke)


def verify_reviewed_software_environment(
        reviewed: ReviewedValidation, *, env: Mapping[str, str],
        invoke=subprocess.run, software_verification=None) -> None:
    """Bind reviewed bytes to the current checkout and exact local images."""
    def git_output(*args: str) -> str:
        completed = _read_only_command(invoke, ["git", *args])
        if completed.returncode != 0:
            raise DeployRefused("reviewed-bundle Git verification failed")
        return (completed.stdout or "").strip()

    dirty = git_output("status", "--porcelain", "--untracked-files=all")
    branch = git_output("symbolic-ref", "--quiet", "--short", "HEAD")
    head = git_output("rev-parse", "HEAD")
    origin = git_output("rev-parse", "origin/main")
    target = str(env.get("SENTINEL_DEPLOY_GIT_BRANCH", "main") or "main")
    if dirty:
        raise DeployRefused(
            "reviewed deployment requires an exact clean working tree")
    if branch != "main" or target != "main":
        raise DeployRefused("reviewed deployment requires checked-out main")
    if (head != reviewed.git_commit or origin != reviewed.git_commit
            or _HEX40.fullmatch(head) is None):
        raise DeployRefused(
            "reviewed bundle does not match exact local HEAD and origin/main")

    image_roles = (
        reviewed.runtime_image_digest,
        reviewed.test_image_digest,
        *reviewed.auxiliary_image_digests,
    )
    auxiliary = reviewed.auxiliary_image_digests
    if (len(set(auxiliary)) != len(auxiliary)
            or any(item in image_roles[:2] for item in auxiliary)):
        raise DeployRefused("reviewed auxiliary image identities are not distinct")
    image_ids = tuple(dict.fromkeys(image_roles))
    inspected = _read_only_command(
        invoke, ["docker", "image", "inspect", *image_ids])
    if inspected.returncode != 0:
        raise DeployRefused(
            "one or more reviewed local image identities are unavailable")
    try:
        records = _json_value(
            (inspected.stdout or "").encode("utf-8"),
            label="Docker image inspection")
    except UnicodeEncodeError as exc:
        raise DeployRefused("Docker image inspection is not UTF-8") from exc
    if not isinstance(records, list) or len(records) != len(image_ids):
        raise DeployRefused("Docker image inspection is incomplete")
    by_id = {}
    for record in records:
        if not isinstance(record, dict):
            raise DeployRefused("Docker image inspection record is malformed")
        image_id = str(record.get("Id") or "")
        if image_id in by_id or image_id not in image_ids:
            raise DeployRefused("Docker image inspection identity differs")
        labels = ((record.get("Config") or {}).get("Labels")
                  if isinstance(record.get("Config"), dict) else None)
        if (not isinstance(labels, dict)
                or labels.get("org.opencontainers.image.revision")
                != reviewed.git_commit):
            raise DeployRefused(
                "reviewed image revision does not match the reviewed commit")
        rootfs = record.get("RootFS")
        layers = rootfs.get("Layers") if isinstance(rootfs, dict) else None
        if (not isinstance(layers, list) or not layers
                or any(not isinstance(item, str) or not item for item in layers)):
            raise DeployRefused("reviewed image layer identity is malformed")
        by_id[image_id] = list(layers)
    if set(by_id) != set(image_ids):
        raise DeployRefused("Docker image identities are not exact")
    runtime_layers = by_id[reviewed.runtime_image_digest]
    test_layers = by_id[reviewed.test_image_digest]
    if test_layers[:len(runtime_layers)] != runtime_layers:
        raise DeployRefused(
            "reviewed test image is not layered on the reviewed runtime")

    identity = _read_only_command(invoke, [
        "docker", "run", "--rm", "--network", "none",
        "--entrypoint", "python", reviewed.runtime_image_digest,
        "-m", "sentinel", "identity", "--require-environment-compatible",
    ])
    if identity.returncode != 0:
        raise DeployRefused(
            "reviewed runtime could not reproduce its certified identity")
    runtime_identity = _json_value(
        (identity.stdout or "").encode("utf-8"),
        label="reviewed runtime identity")
    if (not isinstance(runtime_identity, dict)
            or runtime_identity.get("identity_hash")
            != reviewed.source_identity_sha256):
        raise DeployRefused(
            "reviewed runtime source identity differs from validation")
    if reviewed.test_image_digest == reviewed.runtime_image_digest:
        import sentinel_autonomous_deploy_ci_runtime as ci_runtime
        try:
            ci_runtime.verify_reviewed_runtime(
                reviewed, env=env, invoke=invoke, root=ROOT,
                software_verification=software_verification)
        except ci_runtime.CertifiedInstallRefused as exc:
            raise DeployRefused(str(exc)) from None


def verify_reviewed_validation_environment(
        reviewed: ReviewedValidation, *, env: Mapping[str, str],
        invoke=subprocess.run) -> None:
    """Complete standalone validation; activation owns a later fenced read."""
    verify_reviewed_software_environment(reviewed, env=env, invoke=invoke)
    verify_reviewed_shadow_bindings(reviewed, env=env, invoke=invoke)


def verify_reviewed_validation_bundle(
        path: Path, *, mode: str, confirmation: str,
        env: Mapping[str, str], now: Optional[datetime] = None,
        invoke=subprocess.run) -> ReviewedValidation:
    reviewed = parse_reviewed_validation_bundle(
        path, mode=mode, confirmation=confirmation, now=now)
    verify_reviewed_validation_environment(
        reviewed, env=env, invoke=invoke)
    return reviewed


def verify_reviewed_account_binding(
        reviewed: ReviewedValidation, account_id: str) -> None:
    """Bind a broker-capable activation to the account observed in review."""
    raw = str(account_id or "").strip()
    if not raw:
        raise DeployRefused("reviewed deployment account binding is empty")
    subjects = {
        str(item["kind"]): str(item["digest"])
        for item in reviewed.validation.get("subjects", [])
    }
    configured = subjects.get("configured_paper_account")
    observed = subjects.get("alpaca_paper_account")
    if configured is not None:
        matches = configured == _validation_subject_digest(
            "configured_paper_account", raw)
    else:
        matches = observed == _validation_subject_digest(
            "alpaca_paper_account", raw)
    if reviewed.mode in {"dual", "paper"} and not matches:
        raise DeployRefused(
            "reviewed PAPER account binding differs from deployment account")
    if configured is not None and not matches:
        raise DeployRefused(
            "reviewed configured account differs from deployment account")


def deployment_request(
        *, mode: Optional[str], validation_bundle: Optional[Path],
        confirmation: Optional[str], env: Mapping[str, str],
        now: Optional[datetime] = None,
        invoke=subprocess.run) -> Optional[ReviewedValidation]:
    supplied = (mode is not None, validation_bundle is not None,
                confirmation is not None)
    if not any(supplied):
        return None
    if not all(supplied):
        raise DeployRefused(
            "--mode, --validation-bundle, and --confirm-reviewed-go are one required set")
    assert mode is not None and validation_bundle is not None
    assert confirmation is not None
    return verify_reviewed_validation_bundle(
        validation_bundle, mode=mode, confirmation=confirmation,
        env=env, now=now, invoke=invoke)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_bool(value: str, *, name: str) -> bool:
    raw = str(value).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off", ""}:
        return False
    raise DeployRefused("%s must be 0/1 or true/false" % name)


def _int(value: str, *, name: str, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise DeployRefused("%s must be an integer" % name) from exc
    if parsed < minimum or parsed > maximum:
        raise DeployRefused(
            "%s must be in [%d, %d]" % (name, minimum, maximum))
    return parsed


def load_dotenv(path: Path) -> Dict[str, str]:
    """Use the canonical bounded, literal environment parser."""
    try:
        return sentinel_env.load(path, required=False)
    except sentinel_env.EnvRefused as exc:
        raise DeployRefused(str(exc)) from None


def merged_environment(path: Path = ENV_PATH) -> Dict[str, str]:
    env = dict(load_dotenv(path))
    try:
        return sentinel_env.merge(env, os.environ)
    except sentinel_env.EnvRefused as exc:
        raise DeployRefused(str(exc)) from None


def _require(env: Mapping[str, str], name: str) -> str:
    value = str(env.get(name, "")).strip()
    if not value:
        raise DeployRefused("%s is required in .env or the process environment" % name)
    return value


def _resolve_repo_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _under(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


class Config:
    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)
        self.deployment_id = _require(env, "SENTINEL_DEPLOYMENT_ID")
        self.account_id = _require(env, "SENTINEL_PAPER_ACCOUNT_ID")
        self.runtime_repository = _require(env, "SENTINEL_RUNTIME_IMAGE_REPOSITORY")
        self.test_repository = _require(env, "SENTINEL_TEST_IMAGE_REPOSITORY")
        self.signing_key_id = _require(env, "SENTINEL_DEPLOY_SIGNING_KEY_ID")
        self.signing_key = _resolve_repo_path(
            _require(env, "SENTINEL_DEPLOY_SIGNING_KEY_FILE"))
        self.authority_dir = _resolve_repo_path(
            _require(env, "SENTINEL_AUTHORITY_ARTIFACTS_DIR"))
        self.actor = str(env.get(
            "SENTINEL_DEPLOY_ACTOR", "sentinel-autonomous-deploy")).strip()
        self.reviewer = str(env.get(
            "SENTINEL_DEPLOY_REVIEWER", self.actor)).strip()
        self.ticket_prefix = str(env.get(
            "SENTINEL_DEPLOY_TICKET_PREFIX", "autonomous-deploy")).strip()
        self.max_exposure = str(env.get(
            "SENTINEL_DEPLOY_MAXIMUM_EXPOSURE", "1")).strip()
        self.not_before_margin = _int(
            env.get("SENTINEL_DEPLOY_NOT_BEFORE_MARGIN_SECONDS", "0"),
            name="SENTINEL_DEPLOY_NOT_BEFORE_MARGIN_SECONDS",
            minimum=0, maximum=1800)
        self.health_timeout = _int(
            env.get("SENTINEL_DEPLOY_HEALTH_TIMEOUT_SECONDS", "300"),
            name="SENTINEL_DEPLOY_HEALTH_TIMEOUT_SECONDS",
            minimum=30, maximum=1800)
        self.formation_timeout_seconds = _int(
            env.get("SENTINEL_DEPLOY_FORMATION_TIMEOUT_SECONDS", "7200"),
            name="SENTINEL_DEPLOY_FORMATION_TIMEOUT_SECONDS",
            minimum=30, maximum=7200)
        self.allow_empty_bind = _as_bool(
            env.get("SENTINEL_DEPLOY_ALLOW_EMPTY_BIND", "0"),
            name="SENTINEL_DEPLOY_ALLOW_EMPTY_BIND")
        self.heartbeat_seconds = _int(
            env.get("SENTINEL_AUTOMATION_HEARTBEAT_SECONDS", "10"),
            name="SENTINEL_AUTOMATION_HEARTBEAT_SECONDS",
            minimum=1, maximum=300)

        if str(env.get("ALPACA_BASE_URL", PAPER_URL)).rstrip("/") != PAPER_URL:
            raise DeployRefused(
                "ALPACA_BASE_URL must be exactly %s for autonomous deployment" % PAPER_URL)
        for name in (
                "SENTINEL_POSTGRES_PASSWORD", "SENTINEL_BACKUP_DIR",
                "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
            _require(env, name)
        if "@" in self.runtime_repository or "@" in self.test_repository:
            raise DeployRefused("image repositories must be mutable repository names, not digests")
        if not self.actor or not self.reviewer or not self.ticket_prefix:
            raise DeployRefused("deploy actor, reviewer, and ticket prefix must be non-empty")
        try:
            exposure = Decimal(self.max_exposure)
        except InvalidOperation as exc:
            raise DeployRefused("SENTINEL_DEPLOY_MAXIMUM_EXPOSURE is not a decimal") from exc
        if not exposure.is_finite() or exposure < 0 or exposure > 1:
            raise DeployRefused("SENTINEL_DEPLOY_MAXIMUM_EXPOSURE must be finite in [0,1]")
        if not self.signing_key.is_file():
            raise DeployRefused("signing key is not a readable file: %s" % self.signing_key)
        if _under(self.signing_key, ROOT):
            raise DeployRefused("private signing key must live outside the Git checkout")
        self.authority_dir.mkdir(parents=True, exist_ok=True)


class Runner:
    def __init__(self, env: Mapping[str, str], log_path: Path) -> None:
        self.env = dict(env)
        self.log_path = log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)

    def _stream(self, argv, *, cwd, timeout, env, capture=False):
        deadline = None if timeout is None else time.monotonic() + timeout
        stages = (deploy_progress.GoStages()
                  if argv[:2] == ["bash", "scripts/sentinel-go-validate.sh"] else None)
        output = []
        errors = []
        process = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if capture else subprocess.STDOUT, start_new_session=True)

        def remaining():
            if deadline is None:
                return None
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            return budget

        try:
            assert process.stdout is not None
            with selectors.DefaultSelector() as selector:
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                selector.register(process.stdout, selectors.EVENT_READ, (decoder, output, not capture))
                if capture:
                    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    selector.register(process.stderr, selectors.EVENT_READ, (decoder, errors, True))
                size = 0
                while selector.get_map():
                    events = selector.select(remaining())
                    if not events:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    for key, _ in events:
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        size += len(chunk)
                        if capture and size > 32 * 1024 * 1024:
                            raise DeployRefused('candidate output exceeded capture bound')
                        decoder, target, visible = key.data
                        decoded = decoder.decode(chunk, final=not chunk)
                        target.append(decoded)
                        if stages is not None and target is output:
                            stages.consume(decoded)
                        if visible:
                            print(decoded, end="", flush=True)
                        if not chunk:
                            selector.unregister(key.fileobj)
            returncode = process.wait(timeout=remaining())
            return subprocess.CompletedProcess(
                argv, returncode, stdout="".join(output), stderr="".join(errors))
        except BaseException as exc:
            # The group can outlive the direct child while retaining its pipe.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                exc.output = "".join(output)
            raise
        finally:
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

    def run(self, argv: Sequence[str], *, check: bool = True,
            capture: bool = False, stream: bool = False,
            cwd: Path = ROOT, timeout: Optional[float] = None,
            env: Optional[Mapping[str, str]] = None) -> subprocess.CompletedProcess:
        argv = [str(item) for item in argv]
        command_env = dict(self.env if env is None else env)
        stamp = _utc_text(_utcnow())
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write("\n[%s] $ %s\n" % (stamp, " ".join(shlex.quote(x) for x in argv)))
            log.flush()
        try:
            if stream:
                completed = self._stream(argv, cwd=cwd, timeout=timeout, env=command_env, capture=capture)
            else:
                completed = subprocess.run(
                    argv, cwd=str(cwd), env=command_env,
                    stdout=subprocess.PIPE if capture else None,
                    stderr=subprocess.PIPE if capture else None,
                    text=True, check=False, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            retained = exc.output or ""
            if isinstance(retained, bytes):
                retained = retained.decode("utf-8", errors="replace")
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(retained)
            if check:
                raise DeployRefused("deployment command exceeded its deadline") from None
            return subprocess.CompletedProcess(argv, 124, stdout=retained, stderr="")
        except OSError as exc:
            raise DeployRefused("could not execute %s: %s" % (argv[0], exc)) from exc
        if capture or stream:
            with self.log_path.open("a", encoding="utf-8") as log:
                if completed.stdout:
                    log.write(completed.stdout)
                if completed.stderr:
                    log.write(completed.stderr)
        if check and completed.returncode != 0:
            _raise_command_refusal(completed, argv)
        return completed


def _plan_preparation_refusal_reason(completed):
    """Public operator codes for the signed prepare-paper-plan CLI's terminal refusals."""
    known = {
        "REFUSED: account cash is not yet coherent with known positive native cash activity; "
        "preparation/recovery must wait for the full cash equation before adopting a new plan or baseline":
            "NATIVE_CREDIT_UNREFLECTED",
        "REFUSED: cash is unexplained by qualified native postings and exact fills":
            "PAPER_CASH_DIFFERENCE_UNEXPLAINED",
        "REFUSED: cash posting attribution is ambiguous": "PAPER_CASH_POSTING_AMBIGUOUS",
    }
    lines = (completed.stderr or "").splitlines()
    if (completed.returncode == 2 and not (completed.stdout or "").strip() and lines
            and sum(line.lstrip().startswith("REFUSED:") for line in lines) == 1):
        return known.get(lines[-1], "PAPER_PLAN_REFUSED")
    return "PAPER_PLAN_REFUSED"


def _raise_command_refusal(completed, argv, *, public_reason=None) -> None:
    detail = (getattr(completed, "stderr", None) or completed.stdout or "").strip().splitlines()
    tail = " | ".join(detail[-4:])[:1200]
    raise DeployRefused(
        "command failed (%d): %s%s" % (
            completed.returncode, " ".join(argv), (" — " + tail) if tail else ""),
        public_reason=public_reason)


class DeploymentLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise DeployRefused("another autonomous deployment holds %s" % self.path) from exc
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write("pid=%d started=%s\n" % (os.getpid(), _utc_text(_utcnow())))
        self.handle.flush()
        return self

    def __exit__(self, *_args):
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


def _json_output(completed: subprocess.CompletedProcess, *, label: str) -> Mapping:
    value = _json_value((completed.stdout or '').encode('utf-8'), label=label)
    if not isinstance(value, dict):
        raise DeployRefused('%s did not return a JSON object' % label)
    return value


def _marked_json_output(completed: subprocess.CompletedProcess, *,
                        marker: str, label: str) -> Mapping:
    """One successful command and one unambiguous strict object result."""
    records = [line[len(marker):]
               for line in (completed.stdout or "").splitlines()
               if line.startswith(marker)]
    if completed.returncode != 0 or len(records) != 1:
        raise DeployRefused("%s did not return one successful result" % label)
    value = _json_value(records[0].encode("utf-8"), label=label)
    if not isinstance(value, dict):
        raise DeployRefused("%s did not return a JSON object" % label)
    return value


def _repo_digest(value: str, expected_repository: str) -> Tuple[str, str]:
    value = value.strip()
    prefix = expected_repository + "@"
    if not value.startswith(prefix):
        raise DeployRefused("promotion returned a different repository: %s" % value)
    digest = value[len(prefix):]
    if _DIGEST.fullmatch(digest) is None:
        raise DeployRefused("promotion did not return an immutable SHA-256 digest")
    return value, digest


def validate_owned_status(status: Mapping, cfg: Config) -> str:
    state = status.get("ownership")
    if state == "UNKNOWN":
        raise DeployRefused("canonical account ownership is UNKNOWN")
    if state == "OWNED":
        if (status.get("broker") != "alpaca"
                or status.get("broker_account_id") != cfg.account_id
                or status.get("deployment_id") != cfg.deployment_id
                or type(status.get("takeover_epoch")) is not int
                or int(status["takeover_epoch"]) < 1):
            raise DeployRefused(
                "durable OWNED binding does not match configured deployment/account")
        return "OWNED"
    if state == "NOT_OWNED":
        if not cfg.allow_empty_bind:
            raise DeployRefused(
                "account is NOT_OWNED; set SENTINEL_DEPLOY_ALLOW_EMPTY_BIND=1 only for a known empty new paper account")
        return "NOT_OWNED"
    raise DeployRefused("canonical ownership state is malformed: %r" % (state,))


def validate_deployment_integrity_status(status: Mapping, cfg: Config) -> str:
    """Validate durable authority-bearing state without requiring readiness."""
    state = status.get("ownership")
    if state == "OWNED":
        if (status.get("broker") != "alpaca"
                or status.get("broker_account_id") != cfg.account_id
                or status.get("deployment_id") != cfg.deployment_id
                or type(status.get("takeover_epoch")) is not int
                or int(status["takeover_epoch"]) < 1):
            raise DeployRefused(
                "durable OWNED binding contradicts configured deployment/account")
    elif state == "NOT_OWNED":
        # Enrollment is an activation prerequisite, not an install prerequisite.
        pass
    elif state == "UNKNOWN":
        raise DeployRefused("canonical account ownership is UNKNOWN")
    else:
        raise DeployRefused("canonical ownership state is malformed: %r" % (state,))

    for field in ("paper_execution_authority", "administrative_authority"):
        value = status.get(field)
        if not isinstance(value, dict):
            raise DeployRefused("%s status is malformed" % field)
        if value.get("error"):
            raise DeployRefused(
                "%s durable state is unreadable: %s" % (field, value["error"]))
    return str(state)


def require_canonical_paper_account(payload: Mapping, cfg: Config) -> None:
    """Match execution's subject before signing any administrative authority."""
    if not isinstance(payload, dict):
        raise DeployRefused("Alpaca account response is not an object")
    canonical = str(payload.get("account_number") or payload.get("id") or "")
    identities = {
        str(payload.get("id") or "").strip(),
        str(payload.get("account_number") or "").strip(),
    }
    if canonical and cfg.account_id == canonical:
        return
    if cfg.account_id and cfg.account_id in identities:
        raise DeployRefused(
            "configured paper account uses a noncanonical UUID alias; "
            "use the execution account number and obtain fresh GO before enrollment")
    raise DeployRefused("Alpaca credentials resolve to a different paper account")


def classify_paper_account_for_deployment(payload: Mapping, cfg: Config) -> str:
    """Separate broker identity integrity from temporary operational readiness."""
    require_canonical_paper_account(payload, cfg)
    if str(payload.get("status") or "").upper() != "ACTIVE":
        return "BROKER_NOT_READY"
    for flag in ("trading_blocked", "account_blocked", "trade_suspended_by_user"):
        if payload.get(flag) is not False:
            return "BROKER_NOT_READY"
    return "BROKER_READY"


def health_heartbeat_proof(first: Mapping, second: Mapping, *, cfg: Config,
                           certificate_sha256: str) -> None:
    for label, health in (("first", first), ("second", second)):
        if health.get("operational_ready") is not True:
            raise DeployRefused("%s health sample is not operationally ready" % label)
        if health.get("policy_state") != "LEADER_ACTIVE":
            raise DeployRefused("%s health sample has no active leader" % label)
        if (health.get("deployment_id") != cfg.deployment_id
                or health.get("broker_account_id") != cfg.account_id
                or health.get("certificate_sha256") != certificate_sha256
                or health.get("authority_verdict") != "PASS"
                or health.get("authority_lifecycle_current") is not True):
            raise DeployRefused("%s health sample authority identity is not exact" % label)
        if int(health.get("dead_letter_alerts") or 0) != 0:
            raise DeployRefused("%s health sample has dead-letter alerts" % label)
        if health.get("latest_cycle_state") == "BLOCKED":
            raise DeployRefused("%s health sample contains a latched automation failure" % label)
    for field in ("control_generation", "leader_holder", "fencing_token"):
        if not first.get(field) or first.get(field) != second.get(field):
            raise DeployRefused("leader proof changed %s between heartbeat samples" % field)
    before = first.get("leader_heartbeat_at")
    after = second.get("leader_heartbeat_at")
    if not before or not after or str(after) <= str(before):
        raise DeployRefused("leader heartbeat did not advance between health samples")


class AutonomousDeploy:
    def __init__(self, cfg: Config, runner: Runner, attempt_dir: Path,
                 reviewed_validation: Optional[ReviewedValidation] = None, *,
                 environment_writer=None) -> None:
        self.cfg = cfg
        self.runner = runner
        self.attempt_dir = attempt_dir
        self.env = runner.env
        self.commit = ""
        self.base_compose: List[str] = []
        self.automation_overlay = "docker-compose.sentinel-automation.yml"
        self.runtime_repo_digest = ""
        self.test_repo_digest = ""
        self.runtime_digest = ""
        self.test_digest = ""
        self.transition_started = False
        self.active_certificate = ""
        self.new_certificate = ""
        self.account_equity = Decimal(0)
        self.broker_readiness = "BROKER_NOT_CHECKED"
        self.ownership_state = "UNKNOWN"
        self.reviewed_validation = reviewed_validation
        self._environment_writer = environment_writer

    def software_verification(self):
        """Only this deployment instance may reuse its signed software result."""
        if not hasattr(self, '_software_verification'):
            from sentinel_autonomous_deploy_ci_runtime import SoftwareVerification
            self._software_verification = SoftwareVerification()
        return self._software_verification

    def phase(self, text: str) -> None:
        deploy_progress.phase(text)
        print("\n== %s" % text, flush=True)

    def git_preflight(self) -> None:
        self.phase("preflight: exact clean Git checkout")
        dirty = self.runner.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            capture=True).stdout.strip()
        if dirty:
            raise DeployRefused("working tree became dirty after fast-forward")
        branch = self.runner.run(
            ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
            capture=True).stdout.strip()
        target = self.env.get("SENTINEL_DEPLOY_GIT_BRANCH", "main")
        if branch != target:
            raise DeployRefused("checkout branch %s is not deployment branch %s" % (branch, target))
        self.commit = self.runner.run(
            ["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
        if _HEX40.fullmatch(self.commit) is None:
            raise DeployRefused("Git HEAD is not an exact 40-hex commit")

    def verify_reviewed_preflight(self) -> None:
        """Recheck reviewed bytes/Git/images before any deploy-side change."""
        reviewed = self.reviewed_validation
        if reviewed is None:
            return
        try:
            current_digest = _sha256(reviewed.path.read_bytes())
        except OSError as exc:
            raise DeployRefused(
                "reviewed validation bundle disappeared before deployment") from exc
        if (current_digest != reviewed.bundle_sha256
                or (self.commit and self.commit != reviewed.git_commit)):
            raise DeployRefused(
                "reviewed validation identity changed before deployment")

        verify_reviewed_software_environment(
            reviewed, env=self.env, invoke=self._reviewed_invoke,
            software_verification=self.software_verification())
        self._verify_reviewed_account(reviewed)
        self.commit = reviewed.git_commit

    def _verify_reviewed_account(self, reviewed):
        verify_reviewed_account_binding(reviewed, self.cfg.account_id)

    def _reviewed_invoke(self, argv, *, cwd=ROOT, env=None, check=False,
                         timeout=None, stdout=None, stderr=None, text=True):
        # Reviewed readers deliberately narrow credentials and pin runtime/bindings.
        # Capture matches their PIPE/text contract; preserve unchecked refusals.
        return self.runner.run(argv, capture=True, cwd=cwd, env=env,
                               check=check, timeout=timeout)

    def verify_reviewed_shadow_bindings_quiesced(self) -> None:
        """Recheck reviewed corpus/lineage after all old writers are stopped."""
        reviewed = self.reviewed_validation
        if reviewed is None or reviewed.mode not in {"shadow", "dual"}:
            return
        self.phase(
            "review: recheck exact publication and lineage under writer fence")

        verify_reviewed_shadow_bindings(
            reviewed, env=self.env, invoke=self._reviewed_invoke)

    def read_paper_account(self) -> None:
        self.phase("preflight: read-only Alpaca paper account identity")
        request = urllib.request.Request(
            PAPER_URL + "/v2/account",
            headers={
                "APCA-API-KEY-ID": _require(self.env, "ALPACA_API_KEY"),
                "APCA-API-SECRET-KEY": _require(self.env, "ALPACA_SECRET_KEY"),
                "Accept": "application/json",
            }, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = _json_value(response.read(), label="Alpaca paper account")
        except urllib.error.HTTPError as exc:
            raise DeployRefused("Alpaca paper account read returned HTTP %d" % exc.code) from exc
        except (OSError, ValueError) as exc:
            raise DeployRefused("Alpaca paper account read failed: %s" % type(exc).__name__) from exc
        if not isinstance(payload, dict):
            raise DeployRefused("Alpaca account response is not an object")
        identities = {str(payload.get("id") or ""), str(payload.get("account_number") or "")}
        if self.cfg.account_id not in identities:
            raise DeployRefused("Alpaca credentials resolve to a different paper account")
        if str(payload.get("status") or "").upper() != "ACTIVE":
            raise DeployRefused("Alpaca paper account is not ACTIVE")
        for flag in ("trading_blocked", "account_blocked", "trade_suspended_by_user"):
            if payload.get(flag) is not False:
                raise DeployRefused("Alpaca paper account flag %s is not false" % flag)
        try:
            multiplier = Decimal(str(payload["multiplier"]))
            equity = Decimal(str(payload["equity"]))
            cash = Decimal(str(payload["cash"]))
            buying_power = Decimal(str(payload["buying_power"]))
        except (KeyError, InvalidOperation) as exc:
            raise DeployRefused("Alpaca paper account monetary fields are malformed") from exc
        if not all(x.is_finite() for x in (multiplier, equity, cash, buying_power)):
            raise DeployRefused("Alpaca paper account contains non-finite monetary fields")
        if multiplier != 1 or equity <= 0 or cash < 0 or buying_power < 0:
            raise DeployRefused("Alpaca paper account is not a positive cash-only account")
        if abs(buying_power - cash) > Decimal("1.00"):
            raise DeployRefused("Alpaca paper buying power differs from cash by more than $1")
        self.account_equity = equity

    def check_paper_account_deployment_integrity(self) -> str:
        """Read broker identity if reachable; never require broker readiness."""
        self.phase("preflight: broker identity integrity (readiness may be unavailable)")
        request = urllib.request.Request(
            PAPER_URL + "/v2/account",
            headers={
                "APCA-API-KEY-ID": _require(self.env, "ALPACA_API_KEY"),
                "APCA-API-SECRET-KEY": _require(self.env, "ALPACA_SECRET_KEY"),
                "Accept": "application/json",
            }, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = _json_value(response.read(), label="Alpaca paper account integrity")
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403, 408, 425, 429} or 500 <= exc.code <= 599:
                self.broker_readiness = "BROKER_NOT_READY"
                return self.broker_readiness
            raise DeployRefused(
                "Alpaca paper account integrity probe returned unexpected HTTP %d"
                % exc.code) from exc
        except OSError:
            self.broker_readiness = "BROKER_NOT_READY"
            return self.broker_readiness
        except ValueError as exc:
            raise DeployRefused("Alpaca paper account response is malformed") from exc
        self.broker_readiness = classify_paper_account_for_deployment(
            payload, self.cfg)
        return self.broker_readiness

    def check_durable_deployment_integrity(self) -> Mapping:
        """Refuse contradictory durable authority while allowing not-ready state."""
        self.phase("integrity: durable ownership/authority state (readiness not required)")
        status = self._status()
        self.ownership_state = validate_deployment_integrity_status(
            status, self.cfg)
        return status

    def resolve_compose(self) -> None:
        from sentinel_compose_context import ComposeContext
        if not hasattr(self, '_compose_context'):
            self._compose_context = ComposeContext()
        try:
            args = self._compose_context.resolve(root=ROOT, env=self.env,
                invoke=lambda argv:self.runner.run(argv,capture=True))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise DeployRefused('Sentinel Compose resolver returned no exact graph') from exc
        self.base_compose = ["docker", "compose"] + args
        if any("nocpu" in part for part in args):
            generated = self.attempt_dir / "docker-compose.sentinel-automation.nocpu.yml"
            self.runner.run([
                self.env.get("SENTINEL_HOST_PYTHON", sys.executable),
                "scripts/sentinel_strip_cpu_limits.py",
                "docker-compose.sentinel-automation.yml", str(generated)])
            self.automation_overlay = str(generated)

    def build_promote(self) -> None:
        if getattr(self, '_installation_only', False):
            from sentinel_installation_phase import select_certified_runtime
            return select_certified_runtime(self)
        reviewed = self.reviewed_validation
        self.phase(
            "promote: exact reviewed runtime and test lens" if reviewed
            else "build: exact Sentinel runtime, authorized runtime, and test lens")
        self.resolve_compose()
        if reviewed is None:
            self.runner.run([
                "docker", "build", "--network", "host", "--build-arg",
                "SOURCE_GIT_SHA=" + self.commit, "-t", "sentinel:latest",
                "-f", "Dockerfile.sentinel", "."])
            self.runner.run([
                "docker", "tag", "sentinel:latest", "sentinel-authorized:latest"])
            self.runner.run([
                "docker", "build", "--network", "host",
                "--build-arg", "SENTINEL_IMAGE=sentinel-authorized:latest",
                "--build-arg", "SOURCE_GIT_SHA=" + self.commit,
                "-t", "sentinel-test:latest", "-f",
                "Dockerfile.sentinel-test", "."])
        else:
            # The validator already built and tested these exact content IDs.
            # Tagging those IDs avoids rebuilding a different artefact after
            # review while retaining the existing promotion machinery.
            self.runner.run([
                "docker", "tag", reviewed.runtime_image_digest,
                "sentinel-authorized:latest"])
            self.runner.run([
                "docker", "tag", reviewed.test_image_digest,
                "sentinel-test:latest"])

        build_record = self.attempt_dir / "image-build.json"
        self.runner.run([
            sys.executable, "scripts/sentinel_certification_state.py", "capture-build",
            "--git-commit", self.commit,
            "--runtime-ref", "sentinel-authorized:latest",
            "--test-ref", "sentinel-test:latest", "--output", str(build_record)])

        if reviewed is None:
            self.phase("test: complete Sentinel suite in the exact new test image")
            suite = self.runner.run([
                "docker", "run", "--rm", "--network", "none",
                "sentinel-test:latest", "tests/sentinel", "-q", "-ra"], stream=True)
            combined = (suite.stdout or "") + "\n" + (suite.stderr or "")
            if re.search(r"(^|, )\d+ skipped(,| in |$)", combined, re.M):
                raise DeployRefused(
                    "complete Sentinel deployment suite skipped tests")

        self.runner.run([
            "docker", "run", "--rm", "--network", "none",
            "--entrypoint", "python", "sentinel-authorized:latest",
            "-m", "sentinel", "identity", "--require-environment-compatible"])
        self.runner.run([
            sys.executable, "scripts/sentinel_certification_state.py", "verify-build",
            "--record", str(build_record)])

        self.phase("promote: push exact image IDs and freeze immutable RepoDigests")
        runtime_tag = self.cfg.runtime_repository + ":" + self.commit
        test_tag = self.cfg.test_repository + ":" + self.commit
        self.runner.run(["docker", "tag", "sentinel-authorized:latest", runtime_tag])
        self.runner.run(["docker", "tag", "sentinel-test:latest", test_tag])
        self.runner.run(["docker", "push", runtime_tag])
        self.runner.run(["docker", "push", test_tag])
        promotion = self.attempt_dir / "image-promotion.json"
        self.runner.run([
            sys.executable, "scripts/sentinel_certification_state.py", "capture-promotion",
            "--build-record", str(build_record), "--runtime-tag", runtime_tag,
            "--test-tag", test_tag, "--output", str(promotion)])
        runtime = self.runner.run([
            sys.executable, "scripts/sentinel_certification_state.py", "resolve-promotion",
            "--record", str(promotion), "--git-commit", self.commit,
            "--kind", "runtime"], capture=True).stdout.strip()
        test = self.runner.run([
            sys.executable, "scripts/sentinel_certification_state.py", "resolve-promotion",
            "--record", str(promotion), "--git-commit", self.commit,
            "--kind", "test"], capture=True).stdout.strip()
        self.runtime_repo_digest, self.runtime_digest = _repo_digest(
            runtime, self.cfg.runtime_repository)
        self.test_repo_digest, self.test_digest = _repo_digest(
            test, self.cfg.test_repository)
        self.env.update({
            "SENTINEL_GIT_COMMIT": self.commit,
            "SENTINEL_RUNTIME_IMAGE_REF": self.runtime_repo_digest,
            "SENTINEL_RUNTIME_IMAGE_REPOSITORY": self.cfg.runtime_repository,
            "SENTINEL_RUNTIME_IMAGE_DIGEST": self.runtime_digest,
            "SENTINEL_TEST_IMAGE_DIGEST": self.test_digest,
            "SENTINEL_FEED_AUTHORIZED": "DEPLOYED_REVIEWED_IMAGE_V1",
            "SENTINEL_FEED_SERVICE_MODE": "DEPLOY",
            "SENTINEL_FEED_GIT_COMMIT": self.commit,
            "SENTINEL_FEED_RUNTIME_IMAGE_DIGEST": self.runtime_digest,
            "SENTINEL_AUTHORITY_ARTIFACTS_DIR": str(self.cfg.authority_dir),
        })
        self.runner.env.update(self.env)
        if reviewed is None or reviewed.mode in {"dual", "paper"}:
            self._verify_signing_key_is_trusted()

    def _verify_signing_key_is_trusted(self) -> None:
        code = (
            "import sys; from sentinel.authority import load_trust_roots; "
            "r=load_trust_roots().get(sys.argv[1]); "
            "assert r is not None and r.status == 'ACTIVE', "
            "'configured signing key is not an ACTIVE trust root'; print(r.key_id)")
        self.runner.run([
            "docker", "run", "--rm", "--network", "none",
            "--entrypoint", "python", "sentinel-test:latest",
            "-c", code, self.cfg.signing_key_id])

    def _running_automation_containers(self, *, timeout: Optional[float] = None) -> List[str]:
        out = self.runner.run([
            "docker", "ps", "-q",
            "--filter", "label=com.docker.compose.project=sentinel",
            "--filter", "label=com.docker.compose.service=sentinel-automation"],
            capture=True, timeout=timeout).stdout
        return [line.strip() for line in out.splitlines() if line.strip()]

    def _running_shadow_containers(self, *, timeout: Optional[float] = None) -> List[str]:
        out = self.runner.run([
            "docker", "ps", "-q",
            "--filter", "label=com.docker.compose.project=sentinel",
            "--filter", "label=com.docker.compose.service=sentinel-shadow"],
            capture=True, timeout=timeout).stdout
        return [line.strip() for line in out.splitlines() if line.strip()]

    def _direct_stop_automation(self) -> None:
        ids = self._running_automation_containers()
        if ids:
            self.runner.run(["docker", "stop"] + ids)

    def _direct_stop_shadow(self, *, grace_seconds: Optional[int] = None) -> None:
        ids = self._running_shadow_containers()
        if ids:
            if grace_seconds is None:
                grace_seconds = max(30, getattr(self.cfg, 'health_timeout', 30))
            self.runner.run(["docker", "stop", "--time", str(grace_seconds)] + ids,
                            timeout=grace_seconds + 5)

    def _application_role_ids(self, role: str, *, include_stopped: bool = False) -> List[str]:
        roles = {"sentinel-panel", "sentinel-verifier", "sentinel-alert-dispatcher",
                 "sentinel-execution-collector", "sentinel-shadow", "sentinel-automation"}
        if role not in roles:
            raise DeployRefused("unknown application lifecycle role")
        args = ["docker", "ps", "-q", "--no-trunc"]
        if include_stopped:
            args.append("-a")
        result = self.runner.run(args + [
            "--filter", "label=com.docker.compose.project=sentinel",
            "--filter", "label=com.docker.compose.service=" + role], capture=True, timeout=15)
        ids = (result.stdout or "").split()
        if len(ids) > 1 or any(re.fullmatch(r"[0-9a-f]{64}", value) is None for value in ids):
            raise DeployRefused("application role identity is ambiguous or malformed")
        return ids

    def _direct_stop_observers(self) -> None:
        """Quiesce bounded read/receipt writers before a database transition."""
        grace = max(30, getattr(self.cfg, "health_timeout", 300))
        for role in ("sentinel-execution-collector", "sentinel-verifier"):
            ids = self._application_role_ids(role)
            if ids:
                self.runner.run(["docker", "stop", "--time", str(grace), ids[0]], timeout=grace + 5)

    def _verify_role_images(self, roles: Sequence[str], *, running: bool = True) -> None:
        """Inspect only non-secret immutable image and process facts."""
        if not getattr(self, "_ci_single_runtime", False):
            return  # Historical local build fixtures retain their original scope.
        selected = getattr(self, "_selected_role_image", None)
        if selected and selected[0] == self.runtime_repo_digest:
            expected = selected[1]
        else:
            expected = self.runner.run(["docker", "image", "inspect", "--format", "{{.Id}}",
                self.runtime_repo_digest], capture=True, timeout=15).stdout.strip()
            if _DIGEST.fullmatch(expected) is None:
                raise DeployRefused("selected runtime image identity is malformed")
        for role in roles:
            ids = self._application_role_ids(role, include_stopped=True)
            if len(ids) != 1:
                raise DeployRefused("required application role is absent: " + role)
            facts = self.runner.run(["docker", "inspect", "--format",
                "{{.Image}} {{.Config.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                ids[0]], capture=True, timeout=15).stdout.split()
            if (len(facts) != 4 or facts[0] != expected or facts[1] != self.runtime_repo_digest
                    or facts[2] != str(running).lower() or (running and facts[3] != "healthy")):
                raise DeployRefused("application role image/process identity differs: " + role)

    def _try_emergency_kill(self) -> bool:
        result = self.runner.run([
            "bash", "scripts/sentinel-emergency-kill.sh",
            "--actor", self.cfg.actor,
            "--reason", "autonomous deploy fail-closed fence"],
            capture=True, check=False, timeout=15)
        text = (result.stdout or "") + "\n" + (result.stderr or "")
        return result.returncode == 0 or "already engaged" in text.lower()

    def fail_close(self) -> None:
        print("\n!! deployment failed after transition boundary; fencing automation", file=sys.stderr)
        try:
            if not self._try_emergency_kill():
                print("!! durable emergency fence could not be confirmed", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - best-effort emergency path
            print("!! emergency fence error: %s" % exc, file=sys.stderr)
        for name, stop in (("automation", self._direct_stop_automation),
                           ("shadow", self._direct_stop_shadow)):
            try:
                stop()
            except Exception as exc:  # noqa: BLE001 - independent best-effort stops
                print("!! %s stop error: %s" % (name, exc), file=sys.stderr)

    @contextlib.contextmanager
    def transition(self):
        self.transition_started = True
        try:
            yield
        except BaseException:
            self.fail_close()
            raise

    @contextlib.contextmanager
    def activation_transition(self):
        """Availability fences execution without stopping broker-free preparation."""
        try:
            yield
        except ActivationPending:
            if not self._try_emergency_kill():
                self.fail_close()
                raise DeployRefused("activation wait could not confirm the trading fence")
            self._direct_stop_automation()
            raise
        except BaseException:
            self.fail_close()
            raise

    def _retained_reader_args(self) -> List[str]:
        """Bind only nonsecret executable/book identity after image selection."""
        if (not isinstance(self.commit, str) or _HEX40.fullmatch(self.commit) is None
                or not isinstance(self.runtime_digest, str)
                or _DIGEST.fullmatch(self.runtime_digest) is None
                or not isinstance(self.test_digest, str)
                or _DIGEST.fullmatch(self.test_digest) is None):
            raise DeployRefused("retained reader requires selected commit and immutable runtime and test images")
        values = {"SENTINEL_GIT_COMMIT": self.commit,
                  "SENTINEL_RUNTIME_IMAGE_DIGEST": self.runtime_digest,
                  "SENTINEL_TEST_IMAGE_DIGEST": self.test_digest}
        for key in ("SENTINEL_SHADOW_OBSERVATION_ID", "SENTINEL_SHADOW_STARTING_CASH"):
            if key in self.env:
                values[key] = self.env[key]
        return [item for key, value in values.items() for item in ("--env", key + "=" + value)]

    def _base_cli(self, args: Sequence[str], *, capture: bool = False,
                  check: bool = True, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
        reader_args = []
        if args and args[0] == "check-data":
            reader_args = self._retained_reader_args()
        elif args and args[0] == "current-paper-plan":
            reader_args = self._current_plan_reader_args()
            if list(args) == ["current-paper-plan", "--for-dual-activation"]:
                import sentinel_activation_read as read_probe
                return read_probe.run(self, self.base_compose + [
                    "--profile", "cli", "run", "--rm", "-T", "--no-deps",
                    *reader_args, "sentinel", *args], "current PAPER activation plan",
                    timeout=timeout, budget_seconds=300)
        return self.runner.run(self.base_compose + [
            "--profile", "cli", "run", "--rm", "-T", *reader_args, "sentinel"]
            + list(args), capture=capture, check=check, timeout=timeout)

    def _current_plan_reader_args(self) -> List[str]:
        """Inspect the reviewed book without granting the CLI broker authority."""
        args = self._retained_reader_args()
        policy_values = {key: self.env.get(key, "") for key in (
            "SENTINEL_PAPER_BUY_POLICY", "SENTINEL_PAPER_BUY_CAP_BPS")}
        args += [item for key, value in policy_values.items()
                 for item in ("--env", key + "=" + value)]
        reviewed = self.reviewed_validation
        if reviewed is None or reviewed.mode != "dual":
            return args
        values = {
            "SENTINEL_SHADOW_OBSERVATION_ENABLED": self.env.get(
                "SENTINEL_SHADOW_OBSERVATION_ENABLED", "0"),
            "SENTINEL_REVIEWED_DEPLOYMENT_MODE": reviewed.mode,
            "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256": reviewed.source_identity_sha256,
            "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256": reviewed.shadow_configuration_sha256 or "",
            "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256": reviewed.data_publication_sha256 or "",
            "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256": reviewed.bundle_sha256,
        }
        return args + [item for key, value in values.items()
                       for item in ("--env", key + "=" + value)]

    def _authorized_compose(self) -> List[str]:
        return self.base_compose + ["-f", self.automation_overlay]

    def _notification_transport_configured(self) -> bool:
        return any(self.env.get(key, "").strip() for key in (
            "SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY",
            "SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY",
            "SENTINEL_WEB_PUSH_VAPID_SUBJECT",
            "SENTINEL_AUTOMATION_ALERT_WEBHOOK_URL"))

    def start_operator_services(self) -> None:
        self.phase("install: dashboard and configured notification sender")
        self.runner.run(self.base_compose + [
            "up", "-d", "--wait", "--wait-timeout",
            str(self.cfg.health_timeout), "sentinel-panel"])
        if self._notification_transport_configured():
            self.runner.run(self._authorized_compose() + [
                "--profile", "automation", "up", "-d", "--no-deps",
                "--wait", "--wait-timeout", str(self.cfg.health_timeout),
                "sentinel-alert-dispatcher"])
        self.runner.run(self._authorized_compose() + [
            "--profile", "automation", "up", "-d", "--no-deps",
            "--wait", "--wait-timeout", str(self.cfg.health_timeout), "sentinel-verifier"])
        self.verify_operator_services()

    def verify_operator_services(self) -> None:
        # exec fails for an absent/stopped service; probe durable health freshly.
        self.runner.run(self.base_compose + [
            "exec", "-T", "sentinel-panel", "python", "-c",
            "import urllib.request; "
            "assert urllib.request.urlopen('http://127.0.0.1:8000/health',"
            "timeout=3).status==200"], timeout=10)
        if self._notification_transport_configured():
            self.runner.run(self._authorized_compose() + [
                "--profile", "automation", "exec", "-T",
                "sentinel-alert-dispatcher", "python", "-m",
                "sentinel.alert_liveness"], timeout=10)
        self.runner.run(self._authorized_compose() + [
            "--profile", "automation", "exec", "-T", "sentinel-verifier",
            "python", "-m", "sentinel.panel.verification_service", "--health"], timeout=10)
        roles = ["sentinel-panel", "sentinel-verifier"]
        if self._notification_transport_configured():
            roles.append("sentinel-alert-dispatcher")
        self._verify_role_images(roles)

    def _authorized_cli(self, args: Sequence[str], *, capture: bool = False,
                        check: bool = True,
                        timeout: Optional[float] = None) -> subprocess.CompletedProcess:
        if not getattr(self, '_authorized_dependencies_ready', False):
            self.runner.run(self._authorized_compose() + [
                '--profile', 'authorized-cli', 'up', '-d', '--wait',
                '--wait-timeout', str(self.cfg.health_timeout),
                'sentinel-postgres'])
            self.runner.run(self._authorized_compose() + [
                '--profile', 'authorized-cli', 'run', '--rm', '-T', '--no-deps',
                'sentinel-authority-permissions'])
            self._authorized_dependencies_ready = True
        if args and args[0] in {'install-system-certificate', 'install-administrative-certificate'}:
            # A freshly issued file needs permissions even after dependency setup.
            self.runner.run(self._authorized_compose() + [
                '--profile', 'authorized-cli', 'run', '--rm', '-T', '--no-deps',
                'sentinel-authority-permissions'])
        command = self._authorized_compose() + [
            "--profile", "authorized-cli", "run", "--rm", "-T", '--no-deps',
            "sentinel-authorized-cli"] + list(args)
        if timeout is not None:
            from sentinel_go_process import owned_command
            with owned_command(command) as owner:
                return self.runner.run(owner["command"], capture=capture, check=check,
                                       timeout=timeout)
        return self.runner.run(command, capture=capture, check=check,
            stream=bool(capture and args and args[0] in {
                'create-paper-observation-candidate', 'create-empty-paper-binding-candidate'}))

    def _status(self) -> Mapping:
        return _json_output(self._base_cli(["status"], capture=True), label="status")

    def _automation_status(self, *, timeout: Optional[float] = None) -> Mapping:
        if getattr(self, '_installation_only', False):
            from sentinel_installation_phase import InstallationDeploy
            return InstallationDeploy._installation_control(self, timeout=timeout)
        return _json_output(
            self._base_cli(["automation-status"], capture=True, timeout=timeout),
            label="automation-status")

    def _quiesce_database(self) -> bool:
        self.phase("transition: fence and stop old automation")
        first_kill = self._try_emergency_kill()
        self._direct_stop_automation()
        self._direct_stop_shadow()
        self._direct_stop_observers()
        self.phase("transition: start only behavioral PostgreSQL on preserved volume")
        self.runner.run(self.base_compose + ["up", "-d", "--wait", "--wait-timeout",
                                            str(self.cfg.health_timeout), "sentinel-postgres"])
        if not first_kill:
            first_kill = self._try_emergency_kill()
        fence_code = (
            "import json,os; from sentinel import deployment_fence; from sentinel.feed import store; "
            "c=store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=2000); "
            "print(json.dumps(deployment_fence.require(c))); c.rollback(); c.close()")
        proof = _json_output(self.runner.run(self.base_compose + [
            "--profile", "cli", "run", "--rm", "-T", "--entrypoint", "python", "sentinel", "-c", fence_code],
            capture=True, timeout=15), label="pre-migration global fence")
        if proof.get("status") not in {"DURABLY_FENCED", "EMPTY_BEHAVIORAL_SCHEMA"}:
            raise DeployRefused("pre-migration global fence was not established")

        return first_kill

    def quiesce_backup_and_migrate(self) -> None:
        first_kill = self._quiesce_database()
        self.phase("durability: fresh pre-migration backup and physical replay")
        self.runner.run(["bash", "scripts/sentinel-base-backup.sh", "--wait-seconds", "3660"])
        self.runner.run(["bash", "scripts/sentinel-backup-status.sh"])
        self.runner.run([
            "bash", "scripts/sentinel-restore-drill.sh", "--physical-only"])

        self.phase("schema: explicit migration while automation is stopped")
        code = (
            "import os; from sentinel import schema,deployment_fence; from sentinel.feed import store; "
            "c=store.connect(os.environ['SENTINEL_DATABASE_URL']); "
            "deployment_fence.require(c); c.rollback(); "
            "schema.ensure_schema(c); from sentinel.feed.runtime_schema import FeedSchemaRefused; "
            "\ntry:\n store.require_feed_schema(c)\n"
            "except FeedSchemaRefused:\n c.rollback(); store.migrate_schema(c)\n"
            "finally:\n c.close()\n"
            "print('schema migration PASS')")
        self.runner.run(self.base_compose + [
            "--profile", "cli", "run", "--rm", "-T",
            "--entrypoint", "python", "sentinel", "-c", code])
        if not self._try_emergency_kill():
            raise DeployRefused(
                "durable automation kill could not be confirmed after schema migration")
        if not first_kill:
            print("  empty behavioral schema was proved before migration; durable kill is now confirmed")
        status = self._automation_status()
        if status.get("enabled"):
            self._base_cli([
                "deactivate-paper-automation", "--actor", self.cfg.actor,
                "--reason", "autonomous deployment configuration transition"])
            status = self._automation_status()
        if status.get("enabled") is not False or status.get("kill_switch_engaged") is not True:
            raise DeployRefused("automation did not reach disabled+killed deployment state")

    def refresh_data(self) -> None:
        raise DeployRefused(
            "base deployment cannot refresh market data; use the rolling "
            "source-aware deploy driver")

    def _artifact_rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.cfg.authority_dir).as_posix()
        except ValueError as exc:
            raise DeployRefused("authority artifact escaped configured directory") from exc

    def _authorized_artifact(self, path: Path) -> str:
        return "/var/lib/sentinel-authority/" + self._artifact_rel(path)

    def _sign(self, *, tool: str, candidate: Path, output: Path,
              confirmation: str) -> str:
        key_mount = "type=bind,src=%s,dst=/signing-key,readonly" % self.cfg.signing_key
        auth_mount = "type=bind,src=%s,dst=/authority" % self.cfg.authority_dir
        candidate_in = "/authority/" + self._artifact_rel(candidate)
        output_in = "/authority/" + self._artifact_rel(output)
        self.runner.run(self._offline_tool_argv([key_mount, auth_mount], [
            "-m", tool, "issue", "--candidate", candidate_in,
            "--private-key-file", "/signing-key", "--key-id",
            self.cfg.signing_key_id, "--output", output_in, confirmation]))
        if not output.is_file():
            raise DeployRefused("offline signer did not create %s" % output)
        return hashlib.sha256(output.read_bytes()).hexdigest()

    def _offline_tool_argv(self, mounts: Sequence[str],
                           arguments: Sequence[str]) -> List[str]:
        argv = ["docker", "run", "--rm", "--network", "none"]
        image = "sentinel-test:latest"
        if getattr(self, "_ci_single_runtime", False):
            # Only issuer tools are supplied by the exact reviewed checkout.
            # Production modules remain those inside the signed runtime.
            image = self.runtime_repo_digest
            argv += ["--user", "%d:%d" % (os.getuid(), os.getgid()),
                     "--mount", "type=bind,src=%s,dst=/app/tools,readonly"
                     % (ROOT / "tools")]
        for mount in mounts:
            argv += ["--mount", mount]
        return argv + ["--entrypoint", "python", image, *arguments]

    def _wait_for(self, instant: str) -> None:
        boundary = datetime.strptime(instant, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
        seconds = (boundary - datetime.now(timezone.utc)).total_seconds()
        if seconds > 0:
            print("  waiting %.0fs for signed not_before boundary" % seconds, flush=True)
            time.sleep(seconds + 1)

    def ensure_ownership(self) -> None:
        self.phase("ownership: verify canonical PostgreSQL account binding")
        status = self._status()
        state = validate_owned_status(status, self.cfg)
        if state == "OWNED":
            return
        self.phase("ownership: one-time strict empty-account enrollment")
        admin = status.get("administrative_authority") or {}
        highest = int(admin.get("highest_issuer_generation") or 0)
        generation = highest + 1
        candidate = self.attempt_dir / "empty-binding-candidate.json"
        cert = self.attempt_dir / "empty-binding-certificate.json"
        candidate_id = "empty-bind-%s-g%d" % (self.commit[:12], generation)
        result = self._authorized_cli([
            "create-empty-paper-binding-candidate",
            "--certificate-id", candidate_id,
            "--issuer-generation", str(generation),
            "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id,
            "--not-before-delay-seconds", str(self.cfg.not_before_margin),
            "--reviewer", self.cfg.reviewer,
            "--ticket", "%s-empty-%d" % (self.cfg.ticket_prefix, generation)],
            capture=True)
        candidate.write_text(result.stdout, encoding="utf-8")
        document = json.loads(result.stdout)
        actual_not_before = document["claims"]["not_before"]
        digest = self._sign(
            tool="tools.sentinel_empty_account_authority",
            candidate=candidate, output=cert,
            confirmation="--confirm-issue-empty-paper-binding")
        print('  enrollment permission issued; this permission cannot submit orders', flush=True)
        self._authorized_cli([
            "install-administrative-certificate", "--certificate",
            self._authorized_artifact(cert), "--confirm-certificate-sha256", digest,
            "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id, "--takeover-epoch", "1",
            "--reason", "autonomous strict-empty enrollment",
            "--confirm-install-administrative-certificate"])
        self._wait_for(actual_not_before)
        self._authorized_cli([
            "activate-administrative-certificate", "--certificate-sha256", digest,
            "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id, "--takeover-epoch", "1",
            "--reason", "autonomous strict-empty enrollment",
            "--confirm-activate-administrative-certificate"])
        inspected = _json_output(self._authorized_cli([
            "inspect-empty-paper-account", "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id], capture=True),
            label="empty account inspection")
        if (inspected.get("approval_ready") is not True
                or inspected.get("positions") != []
                or inspected.get("working_open_orders") != []):
            raise DeployRefused(
                "unbound account is not provably empty/stable; inherited books are never auto-migrated")
        self._authorized_cli([
            "bind-empty-paper-account", "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id,
            "--notes", "autonomous strict-empty enrollment"])
        validate_owned_status(self._status(), self.cfg)

    def _execution_authority_state(self) -> Mapping:
        code = (
            "import json,os; from sentinel.feed import store; "
            "c=store.connect(os.environ['SENTINEL_DATABASE_URL']); "
            "cur=c.cursor(); cur.execute(\"SELECT COALESCE((SELECT highest_issuer_generation FROM sentinel_execution_authority_state WHERE id=1),0), (SELECT active_certificate_sha256 FROM sentinel_execution_authority_state WHERE id=1)\"); "
            "r=cur.fetchone(); print(json.dumps({'highest_issuer_generation':int(r[0]),'active_certificate_sha256':r[1]})); c.rollback(); c.close()")
        result = self.runner.run(self._authorized_compose() + [
            "--profile", "authorized-cli", "run", "--rm", "-T",
            "--entrypoint", "python", "sentinel-authorized-cli", "-c", code],
            capture=True)
        return _json_output(result, label="execution authority state")

    def rotate_observation_authority(self) -> Tuple[str, str]:
        self.phase("authority: build and offline-sign renewable paper observation lease")
        state = self._execution_authority_state()
        generation = int(state.get("highest_issuer_generation") or 0) + 1
        predecessor = state.get("active_certificate_sha256")
        if predecessor is not None and re.fullmatch(r"[0-9a-f]{64}", str(predecessor)) is None:
            raise DeployRefused("active execution certificate identity is malformed")
        candidate = self.attempt_dir / "paper-observation-candidate.json"
        cert = self.attempt_dir / "paper-observation-certificate.json"
        certificate_id = "paper-observation-%s-g%d" % (self.commit[:12], generation)
        result = self._authorized_cli([
            "create-paper-observation-candidate",
            "--certificate-id", certificate_id,
            "--issuer-generation", str(generation),
            "--deployment-id", self.cfg.deployment_id,
            "--expect-account", self.cfg.account_id,
            "--not-before-delay-seconds", str(self.cfg.not_before_margin),
            "--maximum-exposure", self.cfg.max_exposure,
            "--cash", self._observation_starting_cash(),
            "--reviewer", self.cfg.reviewer,
            "--ticket", "%s-observation-%d" % (self.cfg.ticket_prefix, generation)],
            capture=True)
        candidate.write_text(result.stdout, encoding="utf-8")
        document = json.loads(result.stdout)
        claims = document["claims"]
        evidence = document["retained_evidence"]
        decision_session = evidence["warmup"]["decision_session"]
        actual_not_before = claims["not_before"]
        if claims.get("supersedes_certificate_sha256") != predecessor:
            raise DeployRefused("candidate predecessor differs from durable authority")
        digest = self._sign(
            tool="tools.sentinel_observation_authority",
            candidate=candidate, output=cert,
            confirmation="--confirm-issue-paper-observation-only")
        self._activation_backup_cli([
            "install-system-certificate", "--certificate",
            self._authorized_artifact(cert), "--confirm-certificate-sha256", digest,
            "--reason", "autonomous renewable paper observation deploy",
            "--confirm-install-alpaca-paper-execution-certificate"],
            certificate_sha256=predecessor)
        self._wait_for(actual_not_before)
        if predecessor:
            self._activation_backup_cli([
                "rotate-system-certificate", "--certificate-sha256", digest,
                "--confirm-supersedes-certificate-sha256", str(predecessor),
                "--confirm-paper-account", self.cfg.account_id,
                "--confirm-deployment-id", self.cfg.deployment_id,
                "--reason", "autonomous renewable paper observation deploy",
                "--confirm-rotate-alpaca-paper-execution-certificate",
                "--confirm-controller-rollout"], certificate_sha256=predecessor)
        else:
            self._activation_backup_cli([
                "activate-system-certificate", "--certificate-sha256", digest,
                "--confirm-paper-account", self.cfg.account_id,
                "--confirm-deployment-id", self.cfg.deployment_id,
                "--reason", "autonomous first paper observation deploy",
                "--confirm-activate-alpaca-paper-execution-certificate",
                "--confirm-controller-rollout"])
        self.active_certificate = str(predecessor or "")
        self.new_certificate = digest
        return digest, decision_session

    def _observation_starting_cash(self) -> str:
        if self.reviewed_validation is not None and self.reviewed_validation.mode == 'dual':
            return shadow_configuration_document(self.env,
                source_identity_sha256=self.reviewed_validation.source_identity_sha256)['starting_cash']
        return str(self.account_equity)

    def assert_activation_timing(self, decision_session: str, *,
                                 timeout: Optional[float] = None) -> Optional[Mapping]:
        """Install overlays may recheck the actual prospective decision window."""

    @staticmethod
    def _native_fee_wait_seconds(deadline: Tuple[datetime, float]) -> float:
        wall, monotonic = deadline
        remaining = min((wall - _utcnow()).total_seconds(), monotonic - time.monotonic())
        if remaining <= 0:
            raise DeployRefused("native fee posting wait reached the original validation or opening cutoff")
        return remaining

    def _require_native_fee_wait_authority(
            self, certificate_sha256: Optional[str], *, timeout: float,
            decision_session: Optional[str] = None, deadline: Optional[datetime] = None,
            clear: bool = False, enabled: bool = False, refresh_display: bool = True,
    ) -> Optional[Mapping]:
        from sentinel_go_process import owned_command

        code = r'''
from datetime import datetime
import json, os, sys
from sentinel import activation_fee_wait
from sentinel.feed import store
certificate, decision_session, deadline, operation, wait_reason = sys.argv[1:]
with store.connect(os.environ['SENTINEL_DATABASE_URL'],
        connect_timeout=3, statement_timeout_ms=5000) as conn:
    with conn.cursor() as cursor:
        cursor.execute('SET TRANSACTION READ ONLY')
        if operation == 'clear':
            activation_fee_wait.clear_owned(conn, decision_session=decision_session,
                certificate_sha256=certificate)
            raise SystemExit(0)
        cursor.execute(
            'SELECT c.enabled,c.kill_switch_engaged,a.active_certificate_sha256,c.generation '
            'FROM sentinel_automation_control c CROSS JOIN sentinel_execution_authority_state a '
            'WHERE c.id=1 AND a.id=1')
        row = cursor.fetchone()
    if row is None:
        raise RuntimeError('fenced activation control or authority is missing')
    if operation == 'observe' and decision_session and row[:3] == (False, True, certificate):
        try:
            activation_fee_wait.publish_owned(conn, decision_session=decision_session,
                deadline=datetime.fromisoformat(deadline), certificate_sha256=certificate, reason=wait_reason)
        except (OSError, ValueError):
            print('Fee wait dashboard observation unavailable', file=sys.stderr)
    print(json.dumps(dict(enabled=row[0], killed=row[1], certificate_sha256=row[2],
                          generation=row[3])))
'''.strip()
        command = self._authorized_compose() + [
            "--profile", "authorized-cli", "run", "--rm", "-T", "--no-deps",
            "--entrypoint", "python", "sentinel-authorized-cli", "-c", code,
            certificate_sha256 or "", decision_session or "", deadline.isoformat() if deadline else "",
            "clear" if clear else "observe" if refresh_display else "check",
            getattr(self, "_preparation_wait_reason", "FEE_POSTING_PENDING")]
        with owned_command(command) as owner:
            result = self.runner.run(owner["command"], capture=True, timeout=timeout)
        if clear:
            return
        state = _json_output(result, label="native fee posting wait authority")
        if (set(state) != {"enabled", "killed", "certificate_sha256", "generation"}
                or state["enabled"] is not enabled or state["killed"] is not True
                or type(state["generation"]) is not int or state["generation"] < 1
                or certificate_sha256 is not None and state["certificate_sha256"] != certificate_sha256):
            raise DeployRefused("activation wait lost the expected control, kill or signed authority")
        return state

    @staticmethod
    def _load_activation_protocol(name):
        # The inspection checkout must remain off the module search path.
        path = ROOT / "sentinel" / (name + ".py")
        if not path.is_file() and os.environ.get("SENTINEL_IN_IMAGE") == "1":
            return importlib.import_module("sentinel." + name)
        spec = importlib.util.spec_from_file_location("sentinel_host_" + name, path)
        if spec is None or spec.loader is None:
            raise DeployRefused("activation protocol loader is unavailable")
        protocol = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(protocol)
        return protocol

    @staticmethod
    def _load_native_fee_protocol():
        return AutonomousDeploy._load_activation_protocol("paper_fee_wait_protocol")

    def _activation_backup_cli(
            self, args: Sequence[str], *, certificate_sha256: Optional[str] = None,
            enabled: bool = False, deadline: Optional[Tuple[datetime, float]] = None,
            cutoff: Optional[str] = None, decision_session: Optional[str] = None,
            capture: bool = False, check: bool = True,
    ) -> subprocess.CompletedProcess:
        """Retry one typed pre-mutation refusal under its original activation clocks."""
        protocol = self._load_activation_protocol("activation_backup_protocol")
        step_deadline = None
        retained_fence = None
        while True:
            clocks = [clock for clock in (deadline, step_deadline) if clock is not None]
            options = {"timeout": min(self._native_fee_wait_seconds(clock) for clock in clocks)} if clocks else {}
            result = self._authorized_cli(args, capture=True, check=False, **options)
            stdout, stderr = result.stdout or "", getattr(result, "stderr", None) or ""
            marker = protocol.BACKUP_PROOF_BUSY_MARKER
            if result.returncode != protocol.EXIT_BACKUP_PROOF_BUSY:
                if marker in stdout or marker in stderr:
                    raise DeployRefused("backup proof wait contradicted the command exit status")
                if check and result.returncode != 0:
                    _raise_command_refusal(result, getattr(result, "args", args))
                if step_deadline is not None:
                    self._native_fee_wait_seconds(step_deadline)
                if not capture and stdout:
                    print(stdout, end="")
                return result
            if (stdout.splitlines() != [protocol.backup_proof_busy_record(args[0])]
                    or marker in stderr or "SENTINEL_NATIVE_FEE_WAIT=" in stderr
                    or any(line.lstrip().startswith("REFUSED:") for line in stderr.splitlines())):
                raise DeployRefused("activation backup proof wait result is malformed")
            if step_deadline is None:
                now = _utcnow()
                wall = now + timedelta(minutes=5)
                review = getattr(self.reviewed_validation, "validation", None)
                if not isinstance(review, Mapping):
                    raise DeployRefused("activation backup proof wait requires reviewed readiness")
                wall = min(wall, _parse_validation_time(review.get("valid_until"), field="valid_until"))
                if cutoff is not None:
                    wall = min(wall, _backup_opening_time(cutoff))
                step_deadline = (wall, time.monotonic() + (wall - now).total_seconds())
                self.phase("backup: waiting for current proof before " + args[0])
            clocks = [clock for clock in (deadline, step_deadline) if clock is not None]
            try:
                time.sleep(min(5, *(self._native_fee_wait_seconds(clock) for clock in clocks)))
                remaining = min(self._native_fee_wait_seconds(clock) for clock in clocks)
            except DeployRefused as exc:
                raise DeployRefused("activation backup proof wait reached its original cutoff") from exc
            if cutoff is None and decision_session is not None:
                self.assert_activation_timing(decision_session, timeout=remaining)
                remaining = min(self._native_fee_wait_seconds(clock) for clock in clocks)
            self._require_activation_writers_stopped(timeout=min(15, remaining / 2))
            fence = self._require_native_fee_wait_authority(
                certificate_sha256, timeout=min(30, remaining), enabled=enabled)
            if retained_fence is not None and fence != retained_fence:
                raise DeployRefused("activation fence changed while waiting for backup proof")
            retained_fence = fence

    def _activation_backup_cutoff(self, timing: Optional[Mapping]) -> Optional[str]:
        return timing.get("execution_open_at") if isinstance(timing, Mapping) else None

    def _prepare_activation_plan(
            self, prepare_args: Sequence[str], certificate_sha256: str,
            decision_session: str, timing: Optional[Mapping],
    ) -> Tuple[Mapping, Optional[Tuple[datetime, float]]]:
        """Keep fee re-observation under the current owned and signed activation."""
        requested = getattr(self, 'requested_policy_replacement', None)
        if requested is not None:
            from sentinel_activation_recovery import policy_replacement_args
            prepare_args = [*prepare_args, *policy_replacement_args(
                requested, getattr(self.reviewed_validation, 'mode', None))]
        protocol = self._load_native_fee_protocol()
        deadline = None
        opening_cutoff = self._activation_backup_cutoff(timing)
        witness_attempted = False
        try:
            while True:
                result = self._activation_backup_cli(prepare_args, certificate_sha256=certificate_sha256,
                    deadline=deadline, cutoff=opening_cutoff, decision_session=decision_session,
                    capture=True, check=False)
                stdout, stderr = result.stdout or "", getattr(result, "stderr", None) or ""
                if result.returncode != protocol.EXIT_NATIVE_FEE_WAIT:
                    if (protocol.NATIVE_FEE_WAIT_MARKER in stdout
                            or protocol.NATIVE_FEE_WAIT_MARKER in stderr):
                        raise DeployRefused("native fee posting wait contradicted the command exit status")
                    if result.returncode != 0:
                        _raise_command_refusal(result, getattr(result, "args", prepare_args),
                                               public_reason=_plan_preparation_refusal_reason(result))
                    if deadline:
                        self._native_fee_wait_seconds(deadline)
                    return _json_output(result, label="prepared paper plan"), deadline
                try:
                    self._preparation_wait_reason = protocol.parse_wait_record(
                        stdout, stderr, decision_session=decision_session)
                except ValueError as exc:
                    raise DeployRefused("native fee posting wait result is malformed") from exc
                if deadline is None:
                    reviewed = self.reviewed_validation
                    validation = getattr(reviewed, "validation", None)
                    if (getattr(reviewed, "mode", None) not in {"dual", "paper"}
                            or not isinstance(validation, Mapping) or not isinstance(timing, Mapping)
                            or timing.get("target") != decision_session):
                        raise DeployRefused("native fee posting wait requires a reviewed exchange session")
                    open_text = timing.get("execution_open_at")
                    try:
                        exchange_open = datetime.fromisoformat(open_text)
                        if exchange_open.utcoffset() != timedelta(0):
                            raise ValueError("non-UTC opening time")
                    except (TypeError, ValueError) as exc:
                        raise DeployRefused("native fee posting wait opening time is malformed") from exc
                    cutoff = min(exchange_open, _parse_validation_time(
                        validation.get("valid_until"), field="valid_until"))
                    request_path = getattr(self, "activation_request_path", None)
                    if request_path is not None:
                        from sentinel_preparation_wait import retain_deadline
                        try:
                            cutoff = retain_deadline(request_path,
                                installation_sha256=self.activation_request_installation_sha256,
                                source_commit=self.commit, decision_session=decision_session, cutoff=cutoff)
                        except (OSError, ValueError) as exc:
                            raise DeployRefused("preparation wait lost its original durable cutoff") from exc
                    deadline = (cutoff, time.monotonic() + (cutoff - _utcnow()).total_seconds())
                    self._native_fee_wait_seconds(deadline)
                    self.phase("plan: " + protocol.WAIT_LABELS[self._preparation_wait_reason])
                remaining = self._native_fee_wait_seconds(deadline)
                self._require_activation_writers_stopped(timeout=min(15, remaining / 2))
                witness_attempted = True
                self._require_native_fee_wait_authority(
                    certificate_sha256, timeout=min(30, remaining), decision_session=decision_session,
                    deadline=min(deadline[0], _utcnow() + timedelta(seconds=remaining)))
                if self._cash_amount_scheduler_handoff_allowed():
                    pending = dict(schema='sentinel.scheduler-cash-preparation/1',
                        decision_session=decision_session, reason='CASH_AMOUNT_PENDING',
                        deadline=_utc_text(deadline[0]), financial_readiness='PENDING')
                    self._cash_amount_scheduler_handoff = pending
                    return pending, deadline
                time.sleep(min(60, self._native_fee_wait_seconds(deadline)))
                remaining = self._native_fee_wait_seconds(deadline)
                try:
                    timing = self.assert_activation_timing(decision_session, timeout=remaining)
                except ActivationPending as exc:
                    raise DeployRefused("native fee posting wait lost the reviewed publication") from exc
                if (not isinstance(timing, Mapping) or timing.get("target") != decision_session
                        or timing.get("execution_open_at") != open_text
                        or timing.get("prospective") is not True):
                    raise DeployRefused("native fee posting wait lost the original exchange opening")
                self._require_activation_writers_stopped(timeout=min(
                    15, self._native_fee_wait_seconds(deadline) / 2))
                remaining = self._native_fee_wait_seconds(deadline)
                self._require_native_fee_wait_authority(
                    certificate_sha256, timeout=min(30, remaining), decision_session=decision_session,
                    deadline=min(deadline[0], _utcnow() + timedelta(seconds=remaining)), refresh_display=False)
        finally:
            if witness_attempted:
                try:
                    self._require_native_fee_wait_authority(certificate_sha256, timeout=15,
                        decision_session=decision_session, clear=True)
                except (DeployRefused, OSError, subprocess.TimeoutExpired):
                    # The witness also expires independently of cleanup.
                    pass

    def _cash_amount_scheduler_handoff_allowed(self):
        """Only the reviewed operational PAPER scheduler may own this wait."""
        return (getattr(self, '_preparation_wait_reason', None) == 'CASH_AMOUNT_PENDING'
                and self.reviewed_validation is not None and self.reviewed_validation.mode == 'dual'
                and getattr(self, '_operational_source_only', False) is True
                and self.env.get('SENTINEL_LOCAL_PAPER_MODE') == 'OWNER_AUTHORIZED_FUNCTION_FIRST_V1'
                and self.env.get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY') == 'REQUIRED_V1'
                and self.env.get('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets').rstrip('/')
                    == 'https://paper-api.alpaca.markets'
                and all(getattr(self, name, None) is None for name in (
                    'requested_policy_replacement', 'requested_initial_paper_recovery',
                    'requested_unsent_recovery')))

    def _initial_paper_recovery_args(self):
        requested = getattr(self, 'requested_initial_paper_recovery', None)
        if requested is None:
            return []
        from sentinel_activation_recovery import validate_initial
        initial = validate_initial(requested)
        if self.reviewed_validation is None or self.reviewed_validation.mode != 'dual':
            raise DeployRefused('initial paper recovery requires attended informational dual activation')
        return ['--initial-paper-recovery-system-identifier', initial['system_identifier'],
                '--initial-paper-recovery-actor', initial['actor'],
                '--initial-paper-recovery-reason', initial['reason'],
                '--confirm-initial-paper-recovery', '--confirm-retain-current-paper-credentials']

    def _check_prepared_activation_plan(self, prepared, decision_session):
        pending = getattr(self, '_cash_amount_scheduler_handoff', None)
        if pending is not None and prepared is pending:
            if (not self._cash_amount_scheduler_handoff_allowed()
                    or pending['decision_session'] != decision_session):
                raise DeployRefused('pending cash scheduler handoff lost its reviewed scope')
            self.assert_activation_timing(decision_session)
            return pending
        dual = self.reviewed_validation is not None and self.reviewed_validation.mode == "dual"
        args = ["current-paper-plan"]
        if dual:
            args.append("--for-dual-activation")
        current = _json_output(self._base_cli(args, capture=True), label="current paper plan")
        plan = prepared.get("plan") or {}
        reread = current.get("plan") or {}
        if plan.get("decision_session") != decision_session:
            raise DeployRefused("prepared plan decision session differs from signed warmup")
        if current.get("database_authorities_match") is not True:
            raise DeployRefused("current plan database authorities do not match")
        if (not plan.get("plan_id") or reread.get("plan_id") != plan.get("plan_id")
                or reread.get("decision_session") != decision_session):
            raise DeployRefused("current plan re-read is not the exact plan just prepared")
        if dual:
            if current.get("activation_restore_checked") is not True:
                raise DeployRefused("current plan activation restore identity was not checked")
            match = self._require_dual_match(current.get("dual_reconciliation"))
            if (reread["plan_id"] != "sentinel-" + match["plan_fingerprint"]
                    or match.get("decision_session") != decision_session
                    or not reread.get("effective_session")
                    or match.get("effective_session") != reread["effective_session"]
                    or match["state_sha256"] != reread.get("shadow_snapshot_hash")):
                raise DeployRefused("PAPER reconciliation does not identify the exact prepared plan")
        return current

    def prepare_activate_start(self, certificate_sha256: str,
                               decision_session: str) -> Mapping:
        timing = self.assert_activation_timing(decision_session)
        opening_cutoff = self._activation_backup_cutoff(timing)
        self.quiesce_activation_writers()
        self.phase("plan: prepare one current durable paper plan")
        prepare_args = [
            "prepare-paper-plan", "--through", decision_session,
            "--warmup-sessions", "252", "--expect-account", self.cfg.account_id]
        if (self.reviewed_validation is not None
                and self.reviewed_validation.mode == "dual"):
            prepare_args.append("--reviewed-informational-dual")
        prepare_args += self._initial_paper_recovery_args()
        prepared, fee_deadline = self._prepare_activation_plan(
            prepare_args, certificate_sha256, decision_session, timing)
        current = self._check_prepared_activation_plan(prepared, decision_session)

        if fee_deadline:
            self._native_fee_wait_seconds(fee_deadline)
        self.phase("automation: activate behind kill with financial services stopped")
        self._activation_backup_cli([
            "activate-paper-automation",
            "--confirm-paper-account", self.cfg.account_id,
            "--confirm-deployment-id", self.cfg.deployment_id,
            "--confirm-certificate-sha256", certificate_sha256,
            "--confirm-old-writer-fenced", "--actor", self.cfg.actor,
            "--reason", "autonomous deployment",
            "--confirm-enable-unattended-alpaca-paper-automation"],
            certificate_sha256=certificate_sha256, deadline=fee_deadline, cutoff=opening_cutoff,
            decision_session=decision_session)
        killed = self._automation_status()
        if (killed.get("enabled") is not True
                or killed.get("kill_switch_engaged") is not True
                or killed.get("certificate_sha256") != certificate_sha256):
            raise DeployRefused("automation control did not retain the expected kill fence")
        self.verify_operator_services()
        self.establish_activation_backup()
        self.assert_activation_timing(decision_session)
        self._require_activation_writers_stopped()
        from sentinel_activation_recovery import authorize_requested
        if fee_deadline:
            self._native_fee_wait_seconds(fee_deadline)
        authorize_requested(self, certificate_sha256, decision_session)
        if fee_deadline:
            self._native_fee_wait_seconds(fee_deadline)
        self._activation_backup_cli([
            "release-paper-automation-kill-switch",
            "--confirm-paper-account", self.cfg.account_id,
            "--confirm-deployment-id", self.cfg.deployment_id,
            "--confirm-certificate-sha256", certificate_sha256,
            "--actor", self.cfg.actor, "--reason", "autonomous deployment verified",
            "--confirm-release-unattended-paper-kill-switch"],
            certificate_sha256=certificate_sha256, enabled=True, deadline=fee_deadline, cutoff=opening_cutoff,
            decision_session=decision_session)
        self.start_activated_runtime(certificate_sha256, decision_session)
        return current

    def _require_activation_writers_stopped(self, *, timeout: Optional[float] = None) -> None:
        options = {"timeout": timeout} if timeout is not None else {}
        if (self._running_automation_containers(**options)
                or self._running_shadow_containers(**options)):
            raise DeployRefused("activation writer handoff requires stopped financial services")

    def quiesce_activation_writers(self) -> None:
        """Hand the attested publisher's writer slot back to administrative CLI."""
        self.phase("activation: quiesce attested publisher before plan/control writes")
        before = self._automation_status()
        if (before.get("enabled") is not False
                or before.get("kill_switch_engaged") is not True):
            raise DeployRefused("activation writer handoff requires disabled+killed automation")
        self._direct_stop_automation()
        # Allow child termination, durable acknowledgement and cleanup within
        # the reviewed host health budget instead of Docker's ten-second default.
        self._direct_stop_shadow(grace_seconds=max(30, getattr(self.cfg, 'health_timeout', 30)))
        self._require_activation_writers_stopped()
        after = self._automation_status()
        if (after.get("enabled") is not False
                or after.get("kill_switch_engaged") is not True):
            raise DeployRefused("automation fence changed during activation writer handoff")

    def confirm_disabled_activation_fence(self) -> None:
        """A readiness retry may inherit enabled control behind its durable kill."""
        self._require_activation_writers_stopped()
        status = self._automation_status()
        if status.get("kill_switch_engaged") is not True:
            raise DeployRefused("activation retry has no durable kill fence")
        if status.get("enabled") is True:
            self._base_cli([
                "deactivate-paper-automation", "--actor", self.cfg.actor,
                "--reason", "separate activation disabled while re-earning readiness"])
            status = self._automation_status()
        if (status.get("enabled") is not False
                or status.get("kill_switch_engaged") is not True):
            raise DeployRefused("activation retry did not reach disabled+killed control")

    def start_activated_runtime(self, certificate_sha256: str,
                                decision_session: str) -> None:
        """Prove the resumed shadow before allowing the dispatcher to start."""
        self._require_activation_writers_stopped()
        self._require_released_activation_control(certificate_sha256)
        if (self.reviewed_validation is not None
                and self.reviewed_validation.mode == "dual"):
            self.phase("activation: resume and verify shadow before starting automation")
            self.runner.run(self._authorized_compose() + [
                "--profile", "shadow", "up", "-d", "sentinel-shadow"])
            self.wait_shadow_process()
            attested = self._wait_for_dual_shadow_session(decision_session)
            if attested.get("session", "") > decision_session:
                raise ActivationPending("resumed shadow advanced beyond the prepared decision; re-earn the current plan")
            if attested.get("session") != decision_session:
                raise DeployRefused("resumed shadow changed the prepared decision session")
            if getattr(self, '_cash_amount_scheduler_handoff', None) is None:
                self._verify_dual_plan_shadow_reconciliation()
            else:
                self.phase('activation: current shadow verified; PAPER cash preparation belongs to automation')
            self.wait_shadow_process()
        self.assert_activation_timing(decision_session)
        self._require_released_activation_control(certificate_sha256)
        if self._running_automation_containers():
            raise DeployRefused("automation appeared before resumed shadow verification")
        self.runner.run(self._authorized_compose() + [
            "--profile", "automation", "up", "-d", "--no-deps", "--wait", "--wait-timeout",
            str(getattr(self.cfg, "health_timeout", 300)), "sentinel-execution-collector"])
        self.runner.run(self._authorized_compose() + [
            "--profile", "automation", "up", "-d", "sentinel-automation"])

    def _require_released_activation_control(self, certificate_sha256: str) -> None:
        control = self._automation_status()
        if (control.get("enabled") is not True
                or control.get("kill_switch_engaged") is not False
                or control.get("certificate_sha256") != certificate_sha256):
            raise DeployRefused("released automation control differs from activation authority")

    def establish_activation_backup(self) -> None:
        self.phase('durability: archive saved plan and authority using proven recovery while paper remains killed')
        self._activation_backup = self._post_deploy_backup()

    def _verify_dual_plan_shadow_reconciliation(self) -> Mapping:
        """Re-earn the exact plan/shadow bridge inside the promoted runtime."""
        import sentinel_activation_read as read_probe
        self.phase(
            "reconcile: exact certified shadow intent versus PAPER plan")
        code = (
            "import json,os; from decimal import Decimal; "
            "from sentinel import dual_reconciliation; "
            "from sentinel.execution import journal; "
            "from sentinel.execution.alpaca import upgrade_restore_reason; "
            "from sentinel.feed import store; "
            "c=store.connect(os.environ['SENTINEL_DATABASE_URL']); "
            "\ntry:\n"
            "    c.execute('BEGIN TRANSACTION READ ONLY')\n"
            "    reason=upgrade_restore_reason(c)\n"
            "    if reason:\n"
            "        raise RuntimeError(reason)\n"
            "    p=journal.latest_plan(c)\n"
            "    assert p is not None, 'current PAPER plan is absent'\n"
            "    r=dual_reconciliation.require_plan_matches_verified_shadow("
            "c,plan=p,observation_id=os.environ.get("
            "'SENTINEL_SHADOW_OBSERVATION_ID','primary'),"
            "starting_cash=Decimal(os.environ.get("
            "'SENTINEL_SHADOW_STARTING_CASH','50000')))\n"
            "    print('SENTINEL_DUAL_RECONCILIATION='+json.dumps(r,sort_keys=True))\n"
            "finally:\n"
            "    try:\n"
            "        c.rollback()\n"
            "    finally:\n"
            "        c.close()")
        completed = read_probe.run(self, self._authorized_compose() + [
            "--profile", "authorized-cli", "run", "--rm", "-T",
            "--entrypoint", "python", "sentinel-authorized-cli",
            "-c", read_probe.child_code(code)], 'PAPER reconciliation', budget_seconds=300)
        payload = _marked_json_output(
            completed, marker="SENTINEL_DUAL_RECONCILIATION=",
            label="PAPER reconciliation")
        return self._require_dual_match(payload)

    @staticmethod
    def _require_dual_match(payload) -> Mapping:
        if (not isinstance(payload, dict)
                or payload.get("schema")
                != "sentinel.dual-plan-shadow-reconciliation/1"
                or payload.get("verdict") != "MATCH"
                or any(not isinstance(payload.get(key), str) or not _HEX64.fullmatch(payload[key])
                       for key in ("state_sha256", "shadow_runtime_authority_sha256",
                                   "sizing_authority_sha256", "plan_fingerprint"))):
            raise DeployRefused(
                "PAPER plan did not exactly match certified shadow intent")
        return payload

    def _wait_for_dual_shadow_session(self, decision_session: str) -> Mapping:
        """Wait only for the already-started broker-free service to attest."""
        import sentinel_activation_read as read_probe
        import sentinel_activation_shadow as shadow_probe
        self.phase(
            "shadow: wait for current decision-close runtime attestation")
        started = time.monotonic()
        deadline = started + max(self.cfg.formation_timeout_seconds,
                                 getattr(self.cfg, 'data_wait_timeout_seconds', 0))
        last_report = started
        last = None
        while time.monotonic() < deadline:
            completed = read_probe.run(self, self._authorized_compose() + [
                "--profile", "shadow", "run", "--rm", "-T", "--no-deps",
                "--entrypoint", "python", "sentinel-shadow", "-c",
                read_probe.child_code(shadow_probe.code()),
                'shadow-status'], 'shadow attestation', deadline=deadline,
                timeout=min(300, max(0.001, deadline - time.monotonic())),
                allowed_returncodes=(2, shadow_probe.FORMATION_EXIT), budget_seconds=300)
            if time.monotonic() >= deadline:
                break
            try:
                forming = shadow_probe.decode_result(completed)
            except ValueError as exc:
                raise DeployRefused('shadow formation response is malformed or expired') from exc
            if forming is not None:
                last = forming
            elif completed.returncode == 2:
                last = _json_output(completed, label="shadow readiness wait")
                if (last != {'mode': 'BROKER_FREE_SHADOW', 'status': 'NOT_STARTED',
                             'broker_mutations_authorized': False}
                        or last.get('broker_mutations_authorized') is not False):
                    raise DeployRefused('shadow attestation failure is not a readiness wait')
            else:
                last = _json_output(completed, label="shadow attestation")
                session = last.get('session')
                if (session is None and last.get("shadow_verdict") == "SHADOW_GO"
                        and last.get("verification") == "VERIFIED"):
                    raise DeployRefused("verified shadow attestation has no decision session")
                if session is not None:
                    try:
                        if (not isinstance(session, str)
                                or re.fullmatch(r"\d{4}-\d{2}-\d{2}", session) is None):
                            raise ValueError
                        datetime.strptime(session, "%Y-%m-%d")
                    except ValueError:
                        raise DeployRefused("shadow attestation contains an invalid decision session")
                if (last.get("mode") != 'BROKER_FREE_SHADOW'
                        or last.get("broker_mutations_authorized") is not False
                        or last.get("shadow_verdict") != "SHADOW_GO"
                        or last.get("verification") != "VERIFIED"):
                    raise DeployRefused('shadow attestation is contradictory or unverified')
                if session is not None and session >= decision_session:
                    return last
            now = time.monotonic()
            if now - last_report >= 10:
                print("[WAIT] shadow attestation for %s; elapsed %ds; data-work budget remaining %ds" %
                      (decision_session, now - started, max(0, deadline - now)), flush=True)
                last_report = now
            delay = (30 if forming is not None
                     and forming['state'] == 'HEALTH_REBINDING' else 3)
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
        raise ActivationPending(
            "certified shadow did not attest the PAPER decision close before "
            "the activation attempt timeout")

    def _wait_operational(self) -> Mapping:
        deadline = time.monotonic() + self.cfg.health_timeout
        last = None
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            last = self._automation_status(timeout=remaining)
            if time.monotonic() >= deadline:
                break
            if last.get("latest_cycle_state") == "BLOCKED":
                raise DeployRefused("automation latched a failure while becoming operational")
            if (last.get("operational_ready") is True
                    and last.get("policy_state") == "LEADER_ACTIVE"):
                return last
            time.sleep(min(3, max(0, deadline - time.monotonic())))
        raise ActivationPending(
            "automation did not become operational before timeout; last policy=%r" %
            ((last or {}).get("policy_state"),))

    def verify_operational(self, certificate_sha256: str) -> Mapping:
        self.phase("prove: active leader, exact authority, and advancing heartbeat")
        first = self._wait_operational()
        time.sleep(self.cfg.heartbeat_seconds + 2)
        second = self._automation_status()
        health_heartbeat_proof(
            first, second, cfg=self.cfg,
            certificate_sha256=certificate_sha256)
        if getattr(self, '_cash_amount_scheduler_handoff', None) is not None:
            second = self._verify_cash_amount_scheduler(second)
        status = self._status()
        validate_owned_status(status, self.cfg)
        authority = status.get("paper_execution_authority") or {}
        if (authority.get("authority_mode") != "PAPER_OBSERVATION_ONLY"
                or authority.get("lifecycle_current") is not True):
            raise DeployRefused("final status does not show current PAPER_OBSERVATION_ONLY authority")
        self.runner.run(self._authorized_compose() + [
            "--profile", "automation", "exec", "-T", "sentinel-execution-collector",
            "python", "-m", "sentinel.execution_collector", "--health"], timeout=10)
        self.verify_operator_services()
        roles = ["sentinel-panel", "sentinel-verifier", "sentinel-execution-collector",
                 "sentinel-shadow", "sentinel-automation"]
        if self._notification_transport_configured():
            roles.append("sentinel-alert-dispatcher")
        self._verify_role_images(roles)
        return second

    def _verify_cash_amount_scheduler(self, health):
        """Observe the real scheduler owning the wait, or a genuinely prepared plan."""
        pending = self._cash_amount_scheduler_handoff
        remaining = (_parse_validation_time(pending['deadline'], field='deadline') - _utcnow()).total_seconds()
        deadline = time.monotonic() + min(self.cfg.health_timeout, remaining)
        identity = {key: health.get(key) for key in (
            'control_generation', 'leader_holder', 'fencing_token', 'certificate_sha256',
            'deployment_id', 'broker_account_id')}
        while time.monotonic() < deadline:
            if (health.get('operational_ready') is not True
                    or health.get('policy_state') != 'LEADER_ACTIVE'
                    or health.get('broker_outcome_unresolved') != 0
                    or health.get('authority_verdict') != 'PASS'
                    or health.get('authority_lifecycle_current') is not True
                    or any(health.get(key) != value for key, value in identity.items())):
                raise DeployRefused('pending cash scheduler lacks a healthy, certain account owner')
            state = health.get('latest_cycle_state')
            if (state == 'RETRY_WAIT' and health.get('latest_failure_code') == 'NativeCashAmountWait'
                    and health.get('latest_failure_detail') == 'CASH_AMOUNT_PENDING'
                    and health.get('next_wake_at') and not health.get('terminal_reason')):
                wake = _backup_opening_time(health['next_wake_at'])
                if not _utcnow() < wake <= _parse_validation_time(pending['deadline'], field='deadline'):
                    raise DeployRefused('pending cash scheduler wake is outside its original handoff boundary')
                return health
            if state in {'PLAN_READY', 'WAITING_OPEN'} and not health.get('latest_failure_code'):
                self._verify_dual_plan_shadow_reconciliation()
                self._cash_amount_scheduler_handoff = None
                return health
            if state in {'BLOCKED', 'SUPERSEDED', 'MISSED_STATE_ONLY'}:
                raise DeployRefused('pending cash scheduler did not retain its eligible preparation')
            time.sleep(min(3, max(0, deadline-time.monotonic())))
            health = self._automation_status(timeout=max(0.1, deadline-time.monotonic()))
        raise ActivationPending('automation has not yet independently observed its cash preparation state')

    def start_fenced_runtime(self) -> Mapping:
        """Start the exact promoted runtime while durable trading fences stay on."""
        self.phase("install: start exact promoted runtime in DEPLOYED/FENCED state")
        before = self._automation_status()
        if (before.get("enabled") is not False
                or before.get("kill_switch_engaged") is not True):
            raise DeployRefused(
                "fenced runtime install requires disabled+killed automation")
        reviewed_shadow = (
            self.reviewed_validation is not None
            and self.reviewed_validation.mode in {"shadow", "dual"})
        if reviewed_shadow:
            self._direct_stop_automation()
            if self._running_automation_containers():
                raise DeployRefused(
                    "broker-capable automation remains running in shadow mode")
            self.runner.run(self._authorized_compose() + [
                "--profile", "shadow", "up", "-d", "sentinel-shadow"])
            self.wait_shadow_process()
        else:
            # Fenced/no-args deployments may not inherit a previously reviewed
            # shadow process after its reviewed facts have been cleared.
            self._direct_stop_shadow()
            self.runner.run(self._authorized_compose() + [
                "--profile", "automation", "up", "-d",
                "sentinel-automation"])
        after = self._automation_status()
        if (after.get("enabled") is not False
                or after.get("kill_switch_engaged") is not True):
            raise DeployRefused(
                "new runtime did not remain disabled+killed after install")
        return after

    def wait_shadow_process(self) -> None:
        """Require process/structural readiness; never a financial attestation."""
        deadline = time.monotonic() + self.cfg.health_timeout
        while time.monotonic() < deadline:
            result = self.runner.run(self._authorized_compose() + [
                '--profile', 'shadow', 'exec', '-T', 'sentinel-shadow',
                'python', '-m', 'sentinel.shadow_supervisor', '--service-health'],
                capture=True, check=False, timeout=min(10, max(.001, deadline-time.monotonic())))
            if result.returncode == 0 and time.monotonic() < deadline:
                return
            time.sleep(min(1, max(0, deadline-time.monotonic())))
        raise DeployRefused('shadow process did not establish safe structural liveness')

    def configure_reviewed_mode_while_fenced(self) -> None:
        """Persist reviewed mode, or force unreviewed installs shadow-off."""
        reviewed = self.reviewed_validation
        status = self._automation_status()
        if (status.get("enabled") is not False
                or status.get("kill_switch_engaged") is not True):
            raise DeployRefused(
                "reviewed mode may be persisted only while automation is disabled+killed")
        enabled = (
            "1" if reviewed is not None
            and reviewed.mode in {"shadow", "dual"} else "0")
        updates = {
            "SENTINEL_SHADOW_OBSERVATION_ENABLED": enabled,
            "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256": (
                reviewed.source_identity_sha256 if reviewed is not None else ""),
            "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256": (
                reviewed.bundle_sha256 if reviewed is not None else ""),
            "SENTINEL_REVIEWED_DEPLOYMENT_MODE": (
                reviewed.mode if reviewed is not None else ""),
            "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256": (
                reviewed.shadow_configuration_sha256
                if reviewed is not None
                and reviewed.mode in {"shadow", "dual"} else ""),
            "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256": (
                reviewed.data_publication_sha256
                if reviewed is not None
                and reviewed.mode in {"shadow", "dual"} else ""),
        }
        self._persist_deploy_facts(updates)
        self.env.update(updates)
        self.runner.env.update(updates)

    def _persist_deploy_facts(self, updates: Mapping[str, str]) -> None:
        writer = getattr(self, '_environment_writer', None) or update_dotenv
        writer(ENV_PATH, updates)

    def _post_deploy_backup(self) -> Optional[str]:
        self.runner.run(["bash", "scripts/sentinel-base-backup.sh", "--wait-seconds", "3660"])
        self.runner.run(["bash", "scripts/sentinel-backup-status.sh"])
        self.runner.run(["bash", "scripts/sentinel-restore-drill.sh"])
        return None

    def persist_deployed(self, status: Mapping) -> None:
        """Persist installation success independently of operational readiness."""
        self.phase("finalize: persist immutable DEPLOYED facts while fenced")
        if (status.get("enabled") is not False
                or status.get("kill_switch_engaged") is not True):
            raise DeployRefused(
                "deployment receipt requires disabled+killed automation")
        # Schema changes already proved their exact physical recovery before
        # DDL. Financial backup readiness and the full semantic restore belong
        # to activation; receipt publication cannot reintroduce that coupling.
        post_backup = None
        self.verify_operator_services()
        managed = {
            "SENTINEL_GIT_COMMIT": self.commit,
            "SENTINEL_RUNTIME_IMAGE_REF": self.runtime_repo_digest,
            "SENTINEL_RUNTIME_IMAGE_REPOSITORY": self.cfg.runtime_repository,
            "SENTINEL_RUNTIME_IMAGE_DIGEST": self.runtime_digest,
            "SENTINEL_TEST_IMAGE_REPOSITORY": self.cfg.test_repository,
            "SENTINEL_TEST_IMAGE_DIGEST": self.test_digest,
        }
        if self.reviewed_validation is not None:
            managed.update({
                "SENTINEL_SHADOW_OBSERVATION_ENABLED": (
                    "1" if self.reviewed_validation.mode in {
                        "shadow", "dual"} else "0"),
                "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256": (
                    self.reviewed_validation.source_identity_sha256),
                "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256": (
                    self.reviewed_validation.bundle_sha256),
                "SENTINEL_REVIEWED_DEPLOYMENT_MODE": (
                    self.reviewed_validation.mode),
                "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256": (
                    self.reviewed_validation.shadow_configuration_sha256 or ""),
                "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256": (
                    self.reviewed_validation.data_publication_sha256 or ""),
            })
        self._persist_deploy_facts(managed)
        activation_mode = (
            self.reviewed_validation.mode
            if self.reviewed_validation is not None else "fenced")
        reviewed_shadow_configuration = (
            shadow_configuration_document(
                self.env,
                source_identity_sha256=(
                    self.reviewed_validation.source_identity_sha256))
            if self.reviewed_validation is not None
            and self.reviewed_validation.mode in {"shadow", "dual"} else None)
        receipt = {
            "schema": "sentinel.installation-receipt/1",
            "installation_state": "INSTALLED",
            "activation_state": "FENCED",
            "requested_mode": getattr(self.cfg, "requested_mode", activation_mode),
            "completed_at": _utc_text(_utcnow()),
            "git_commit": self.commit,
            "runtime_image": self.runtime_repo_digest,
            "test_image": self.test_repo_digest,
            "deployment_id": self.cfg.deployment_id,
            "paper_account_id": self.cfg.account_id,
            "deployment_state": "DEPLOYED",
            "operational_state": (
                "SHADOW_OBSERVATION"
                if activation_mode == "shadow" else "FENCED"),
            "activation_mode": activation_mode,
            "reviewed_validation_bundle_sha256": (
                self.reviewed_validation.bundle_sha256
                if self.reviewed_validation is not None else None),
            "validated_source_identity_sha256": (
                self.reviewed_validation.source_identity_sha256
                if self.reviewed_validation is not None else None),
            "validated_shadow_config_sha256": (
                self.reviewed_validation.shadow_configuration_sha256
                if self.reviewed_validation is not None else None),
            "reviewed_shadow_configuration": reviewed_shadow_configuration,
            "validated_data_publication_sha256": (
                self.reviewed_validation.data_publication_sha256
                if self.reviewed_validation is not None else None),
            "shadow_observation_enabled": activation_mode in {"shadow", "dual"},
            "automation_enabled": False,
            "kill_switch_engaged": True,
            "operational_ready": False,
            "policy_state": status.get("policy_state"),
            "active_certificate_sha256_at_install": status.get("certificate_sha256"),
            "broker_readiness_at_install": self.broker_readiness,
            "ownership_at_install": self.ownership_state,
            "post_deploy_backup": post_backup,
        }
        from sentinel_phase_records import publish_immutable
        path = self.attempt_dir / "installation-receipt.json"
        publish_immutable(path, receipt)
        self.installation_receipt = path
        if activation_mode == "shadow":
            print(
                "\nDEPLOYMENT PASS: reviewed broker-free shadow observation is active")
            print("trading automation: disabled and kill switch engaged")
        else:
            print(
                "\nDEPLOYMENT PASS: exact Sentinel runtime is installed and durably fenced")
            print(
                "operational state: FENCED (runtime readiness owns later progression)")
        print("receipt: %s" % path)

    def persist_success(self, health: Mapping) -> None:
        self.phase("finalize: persist immutable deploy facts and post-deploy backup")
        activation_mode = (
            self.reviewed_validation.mode
            if self.reviewed_validation is not None else "paper")
        dual = activation_mode == "dual"
        managed = {
            "SENTINEL_GIT_COMMIT": self.commit,
            "SENTINEL_RUNTIME_IMAGE_REPOSITORY": self.cfg.runtime_repository,
            "SENTINEL_RUNTIME_IMAGE_DIGEST": self.runtime_digest,
            "SENTINEL_TEST_IMAGE_REPOSITORY": self.cfg.test_repository,
            "SENTINEL_TEST_IMAGE_DIGEST": self.test_digest,
        }
        if self.reviewed_validation is not None:
            managed.update({
                "SENTINEL_SHADOW_OBSERVATION_ENABLED": "1" if dual else "0",
                "SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256": (
                    self.reviewed_validation.source_identity_sha256),
                "SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256": (
                    self.reviewed_validation.bundle_sha256),
                "SENTINEL_REVIEWED_DEPLOYMENT_MODE": activation_mode,
                "SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256": (
                    self.reviewed_validation.shadow_configuration_sha256 or ""
                    if dual else ""),
                "SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256": (
                    self.reviewed_validation.data_publication_sha256 or ""
                    if dual else ""),
            })
        self._persist_deploy_facts(managed)
        self.runner.run(["bash", "scripts/sentinel-base-backup.sh", "--wait-seconds", "3660"])
        self.runner.run(["bash", "scripts/sentinel-backup-status.sh"])
        self.runner.run(["bash", "scripts/sentinel-restore-drill.sh"])
        self.verify_operator_services()
        receipt = {
            "schema": DEPLOY_SCHEMA,
            "completed_at": _utc_text(_utcnow()),
            "git_commit": self.commit,
            "runtime_image": self.runtime_repo_digest,
            "test_image": self.test_repo_digest,
            "deployment_id": self.cfg.deployment_id,
            "paper_account_id": self.cfg.account_id,
            "certificate_sha256": self.new_certificate,
            "predecessor_certificate_sha256": self.active_certificate or None,
            "control_generation": health.get("control_generation"),
            "leader_holder": health.get("leader_holder"),
            "fencing_token": health.get("fencing_token"),
            "leader_heartbeat_at": health.get("leader_heartbeat_at"),
            "policy_state": health.get("policy_state"),
            "operational_ready": health.get("operational_ready"),
            "activation_mode": activation_mode,
            "certified_performance_authority": (
                "BROKER_FREE_SHADOW_LEDGER" if dual else "PAPER_TRIAL"),
            "paper_accounting_authoritative": not dual,
            "reviewed_validation_bundle_sha256": (
                self.reviewed_validation.bundle_sha256
                if self.reviewed_validation is not None else None),
        }
        receipt["schema"] = "sentinel.activation-receipt/1"
        path = self.attempt_dir / "activation-receipt.json"
        from sentinel_phase_records import publish_immutable
        publish_immutable(path, receipt)
        if dual:
            print(
                "\nDEPLOYMENT PASS: certified shadow plus reconciled Alpaca "
                "PAPER transport is operational")
            print(
                "performance authority: broker-free shadow ledger; PAPER "
                "accounting is display/reconciliation evidence only")
        else:
            print("\nDEPLOYMENT PASS: autonomous Alpaca PAPER trading is authorized and operational")
        print("receipt: %s" % path)

    def run(self) -> None:
        # Deployment establishes software/schema identity and a safe writer fence.
        # Operational readiness (data, broker, ownership, authority, plan, leader)
        # is deliberately not part of this success boundary.
        self.git_preflight()
        if self.reviewed_validation is not None:
            self.cfg.requested_mode = self.reviewed_validation.mode
        # Financial review belongs exclusively to the separate activation phase.
        self.reviewed_validation = None
        self._installation_only = True
        self.build_promote()
        with self.transition():
            self.quiesce_backup_and_migrate()
            self.check_durable_deployment_integrity()
            self.configure_reviewed_mode_while_fenced()
            self.start_operator_services()
            status = self.start_fenced_runtime()
            self.persist_deployed(status)

    def run_activation(self) -> None:
        """The separate host coordinator owns financial readiness and authority."""
        reviewed = self.reviewed_validation
        if reviewed is None:
            raise DeployRefused('activation requires its own exact financial admission')
        self._installation_only = False
        # The reviewed preflight binds clean main, exact HEAD and origin/main
        # in a single fresh observation after GO returns.
        self.verify_reviewed_preflight()
        self.check_paper_account_deployment_integrity()
        self.build_promote()
        with self.activation_transition():
            if not self._quiesce_database():
                raise DeployRefused('activation could not establish its durable fence')
            self.confirm_disabled_activation_fence()
            self.check_durable_deployment_integrity()
            self.verify_reviewed_shadow_bindings_quiesced()
            self.configure_reviewed_mode_while_fenced()
            self.start_operator_services()
            if reviewed is not None and reviewed.mode == "dual":
                # Enrollment and authority installation share the formation
                # writer lock. Finish them while the publisher is quiesced.
                # PAPER remains killed until the subsequently attested shadow
                # and its immutable plan prove the same decision-close intent.
                self.read_paper_account()
                self.ensure_ownership()
                certificate, decision_session = (
                    self.rotate_observation_authority())
                self.start_fenced_runtime()
                shadow_ready = self._wait_for_dual_shadow_session(decision_session)
                # A midday origin is state-only. The first prospective shadow
                # decision may be the next close; activation uses that actual
                # attested session, never the origin's expired execution date.
                decision_session = shadow_ready['session']
                self.prepare_activate_start(certificate, decision_session)
                health = self.verify_operational(certificate)
                self.persist_success(health)
            elif reviewed is not None and reviewed.mode == "paper":
                # This branch is unreachable for the current two-source bundle,
                # whose PAPER_EXECUTION verdict is NO_GO.  If every paper gate
                # is eventually proved, it reuses the existing signed, killed-
                # first activation transaction rather than inventing a bypass.
                self.read_paper_account()
                self.refresh_data()
                self.ensure_ownership()
                certificate, decision_session = (
                    self.rotate_observation_authority())
                self.prepare_activate_start(certificate, decision_session)
                health = self.verify_operational(certificate)
                self.persist_success(health)
            else:
                status = self.start_fenced_runtime()
                from sentinel_phase_records import publish_immutable
                publish_immutable(self.attempt_dir / 'activation-receipt.json', {
                    'schema': 'sentinel.activation-receipt/1',
                    'activation_mode': 'shadow', 'operational_state': 'SHADOW_OBSERVATION',
                    'git_commit': self.commit, 'runtime_image': self.runtime_repo_digest,
                    'automation_enabled': status.get('enabled'),
                    'kill_switch_engaged': status.get('kill_switch_engaged'),
                    'broker_mutations_authorized': False})


def update_dotenv(path: Path, updates: Mapping[str, str]) -> None:
    """Atomically update only named non-secret deploy facts, preserving .env."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    remaining = dict((str(k), str(v)) for k, v in updates.items())
    out: List[str] = []
    for line in lines:
        stripped = line.strip()
        candidate = re.sub(r"^export[ \t]+", "", stripped)
        if "=" in candidate:
            key = candidate.split("=", 1)[0].strip()
            if key in remaining:
                out.append("%s=%s" % (key, remaining.pop(key)))
                continue
        out.append(line)
    if remaining:
        if out and out[-1] != "":
            out.append("")
        out.append("# Managed by scripts/sentinel-autonomous-deploy.sh after PASS.")
        for key in sorted(remaining):
            out.append("%s=%s" % (key, remaining[key]))
    temporary = path.with_name(path.name + ".deploy.tmp")
    temporary.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(str(temporary), str(path))


def _attempt_dir(cfg: Config, commit_hint: str = "pending") -> Path:
    stamp = _utcnow().strftime("%Y%m%dT%H%M%SZ")
    base = cfg.authority_dir / "deployments"
    base.mkdir(parents=True, exist_ok=True)
    path = base / (stamp + "-" + commit_hint[:12])
    counter = 0
    while path.exists():
        counter += 1
        path = base / (stamp + "-" + commit_hint[:12] + "-%d" % counter)
    path.mkdir(mode=0o700)
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    # Every historical operator entry selects the same software-only boundary.
    from sentinel_installation_phase import main as installation_main
    return installation_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
