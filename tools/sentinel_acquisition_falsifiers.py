"""Break acquisition guards in memory; require behavioral failures, not errors."""
import argparse
import subprocess
import sys

from tools.sentinel_rolling_storage_falsifiers import child

MUTANTS = {
    "identity_projection_retention": ("sentinel.feed.symbol_identity",
        'if str(row.get("action") or "").lower() in RENAME_TYPES)', 'if True)',
        "test_projection_retains_only_copied_rename_evidence"),
    "resume_bounded_reference_storage": ("sentinel.feed.acquisition_parts",
        'large = packed is not None or (encoded is not None and len(encoded) > JSONB_REFERENCE_BYTES)', 'large = False',
        "test_reference_storage_roundtrip_and_sql_integrity[True]"),
    "resume_reference_byte_limit": ("sentinel.feed.acquisition_parts",
        "check('ACQUISITION_REFERENCE_BYTES', len(encoded), MAX_REFERENCE_BYTES)\n        packed = None",
        'pass\n        packed = None',
        "test_oversized_reference_refuses_before_part_insert"),
    "resume_reference_sql_checksum": ("sentinel.feed.acquisition_part_schema",
        "AND encode(sha256(convert_to(canonical_reference,'UTF8')),'hex')=\n            COALESCE(manifest->>'reference_sha256',manifest->>'content_sha256')",
        "AND (encode(sha256(convert_to(canonical_reference,'UTF8')),'hex')=\n            COALESCE(manifest->>'reference_sha256',manifest->>'content_sha256') OR TRUE)",
        "test_reference_storage_roundtrip_and_sql_integrity[True]"),
    "resume_legacy_reference_upgrade": ("sentinel.feed.acquisition_part_schema",
        '"ALTER TABLE sentinel_acquisition_parts DROP CONSTRAINT IF EXISTS sentinel_acquisition_parts_check",',
        '"SELECT 1",',
        "test_reference_checksum_schema_upgrade_preserves_both_payload_domains[True]"),
    "resume_ticker_packaging": ("sentinel.feed.retained_source",
        'keys = ordered(keys)', 'pass',
        "test_reordered_ticker_export_has_same_content_commitment"),
    "resume_manifest_integrity": ("sentinel.feed.acquisition_parts",
        'if digest(manifest) != part_id or manifest.get("schema") not in (LEGACY_SCHEMA, SCHEMA, compact_prices.SCHEMA):', 'if False:',
        "test_retained_identity_corruption_refuses[manifest]"),
    "resume_binding_identity": ("sentinel.feed.acquisition_parts",
        'if manifest["component"] != component:', 'if False:',
        "test_retained_identity_corruption_refuses[binding]"),
    "resume_price_key": ("sentinel.feed.acquisition_parts",
        '                    if row["date"] != str(day) or row["ticker"] != ticker:',
        '                    if False:',
        "test_retained_identity_corruption_refuses[price_key]"),
    "resume_append_guard": ("sentinel.feed.acquisition_part_schema",
        'IF EXISTS(SELECT 1 FROM sentinel_acquisition_bindings WHERE part_id=NEW.part_id) THEN',
        'IF FALSE THEN', "test_price_payload_is_immutable_after_binding"),
    "resume_price_integrity": ("sentinel.feed.acquisition_parts",
        "if not valid:", "if False:",
        "test_corrupt_retained_payload_refuses_before_source_io[SEP.2025-03-12.2025-03-31]"),
    "resume_reference_integrity": ("sentinel.feed.acquisition_parts",
        "if not valid:", "if False:",
        "test_legacy_reference_payload_checksum_refuses_before_source_io"),
    "resume_auxiliary_reference_integrity": ("sentinel.feed.acquisition_parts",
        "if manifest['schema'] == SCHEMA and manifest.get('reference_sha256') != (\n                digest(payload) if payload is not None else None):", "if False:",
        "test_retained_partition_auxiliary_missing_key_evidence_is_authenticated"),
    "resume_generation": ("sentinel.feed.acquisition_parts",
        'if manifest["generation"] == generation:', 'if True:',
        "test_sep_refresh_invalidates_old_prices_but_reuses_references"),
    "resume_restart_limit": ("sentinel.feed.acquisition_parts",
        "depth >= MAX_SUCCESSORS or", "depth > MAX_SUCCESSORS or",
        "test_persistent_reference_instability_stops_at_durable_restart_limit[123456]"),
    "resume_final_fence": ("sentinel.feed.acquisition_parts",
        "jobs._owned(self.conn, self.lease)\n        self.conn.execute(\"INSERT INTO sentinel_acquisition_bindings",
        "pass\n        self.conn.execute(\"INSERT INTO sentinel_acquisition_bindings",
        "test_write_rechecks_fence_after_copy"),
    "resume_retention_pin": ("sentinel.feed.acquisition_part_schema",
        "WHERE b.part_id=target OR l.payload_part_id=target)",
        "WHERE (b.part_id=target OR l.payload_part_id=target) AND FALSE)",
        "test_retention_pins_parts_until_successor_finishes"),
    "resume_active_shared_price_pin": ("sentinel.feed.acquisition_part_schema",
        "WHERE b.part_id=target OR l.payload_part_id=target)", "WHERE b.part_id=target)",
        "test_active_shared_price_part_pins_terminal_payload_owner"),
    "resume_published_shared_price_pin": ("sentinel.feed.acquisition_part_schema",
        "WHERE (b.part_id=target OR l.payload_part_id=target)", "WHERE b.part_id=target",
        "test_fresh_equal_partitions_share_verified_payload_without_reusing_observation[c-close_unadjusted]"),
    "resume_deadline": ("sentinel.feed.acquisition_parts",
        'absolute_deadline=current["deadline"]', 'absolute_deadline=None',
        "test_reference_revision_reuses_prices_and_preserves_deadline[TICKERS]"),
    "first_pending_aborts": ("sentinel.feed.export_readiness",
        "pending = pending or exc", "raise",
        "test_all_exports_requested_before_pending_is_returned[pending0]"),
    "pending_accepted": ("sentinel.feed.export_readiness",
        "raise pending", "return snapshots",
        "test_all_exports_requested_before_pending_is_returned[pending0]"),
    "retry_time_ignored": ("sentinel.feed.preparation_wait",
        'min(state["retry_seconds"], state["remaining_seconds"], 10.0)', '0',
        "test_wait_respects_retry_time_and_reuses_exact_job"),
    "deadline_ignored": ("sentinel.feed.preparation_wait",
        'if state["remaining_seconds"] <= 0:', 'if False:',
        "test_deadline_expires_without_retrying_or_renewing"),
    "transaction_left_open": ("sentinel.feed.preparation_wait",
        'conn.rollback()  # No open transaction while sleeping.', 'pass',
        "test_wait_respects_retry_time_and_reuses_exact_job"),
    "integrity_retried": ("sentinel.feed.preparation_wait",
        'jobs.JobWaiting, SourceCoveragePending, AlpacaSourcePending,\n'
        '                AlpacaTransportUnavailable) as exc:',
        'jobs.JobWaiting, SourceCoveragePending, AlpacaSourcePending,\n'
        '                AlpacaTransportUnavailable, ValueError) as exc:',
        "test_integrity_failure_is_not_retried_even_if_job_was_waiting"),
    "go_wait_bypassed": ("sentinel.feed.rolling_go_inputs",
        'if wait else preparation_wait.once(', 'if False else preparation_wait.once(',
        "test_go_waits_for_all_exports_then_publishes_same_job"),
    "provider_job_deadline": ("sentinel.feed.alpaca_transport",
        'if left is not None and seconds >= left:', 'if False:',
        "test_job_deadline_and_private_cooldown_across_client_restart[alpaca]"),
    "provider_socket_deadline": ("sentinel.feed.provider_http",
        'asyncio.timeout(left)', 'asyncio.timeout(None)',
        "test_production_socket_cancels_slow_continuous_response[openfigi]"),
    "archive_cache_checksum": ("sentinel.feed.acquisition_work",
        'return blob if hashlib.sha256(blob).hexdigest().encode("ascii") == expected else None',
        'return blob', "test_historical_archive_is_explicit_and_corrupt_bytes_are_preserved"),
    "resource_zip_entries": ("sentinel.feed.acquisition_limits",
        'check("ZIP_ENTRIES", count, ZIP_ENTRIES)', 'pass',
        "test_directory_bounds_precede_zipfile_allocation[ZIP_ENTRIES]"),
    "resource_zip_bytes": ("sentinel.feed.acquisition_limits",
        'check("ZIP_BYTES", len(blob), ZIP_BYTES)', 'pass',
        "test_directory_bounds_precede_zipfile_allocation[ZIP_BYTES]"),
    "resource_directory": ("sentinel.feed.acquisition_limits",
        'check("DIRECTORY_BYTES", size, DIRECTORY_BYTES)', 'pass',
        "test_directory_bounds_precede_zipfile_allocation[DIRECTORY_BYTES]"),
    "resource_expansion_declared": ("sentinel.feed.snapshot_export",
        'limits.check("CSV_BYTES", info.file_size, limits.CSV_BYTES)', 'pass',
        "test_expansion_refused_before_opening_member"),
    "resource_expansion_observed": ("sentinel.feed.acquisition_limits",
        'check("CSV_BYTES", self.total, CSV_BYTES)', 'pass',
        "test_observed_expansion_bound_is_independent_of_metadata"),
    "resource_rows": ("sentinel.feed.snapshot_export",
        'limits.check("ROWS", len(rows) + 1, limits.ROWS)', 'pass',
        "test_csv_exact_limit_then_one_less_refuses[ROWS]"),
    "resource_cells": ("sentinel.feed.snapshot_export",
        'limits.check("CELLS", (len(rows) + 1) * len(fields), limits.CELLS)', 'pass',
        "test_csv_exact_limit_then_one_less_refuses[CELLS]"),
    "resource_columns": ("sentinel.feed.snapshot_export",
        'limits.check("COLUMNS", len(fields), limits.COLUMNS)', 'pass',
        "test_csv_exact_limit_then_one_less_refuses[COLUMNS]"),
    "resource_zip_codec": ("sentinel.feed.snapshot_export",
        'info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED} or info.flag_bits & 1', 'False',
        "test_alternative_zip_decoder_refused_before_open"),
    "resource_record": ("sentinel.feed.acquisition_limits",
        'check("RECORD_CHARS", self.total, RECORD_CHARS)', 'pass',
        "test_csv_exact_limit_then_one_less_refuses[RECORD_CHARS]"),
}


def test_file(name):
    if name == "identity_projection_retention":
        return "tests/sentinel/test_symbol_identity_recovery.py"
    if name in {"resume_auxiliary_reference_integrity", "resume_published_shared_price_pin"}:
        return "tests/sentinel/test_alpaca_revision_recovery.py"
    if name.startswith("resume_"):
        return "tests/sentinel/test_acquisition_resumption.py"
    if name.startswith("resource_"):
        return "tests/sentinel/test_acquisition_resource_containment.py"
    if name.startswith("provider_"):
        return "tests/sentinel/test_provider_budget.py"
    if name == "archive_cache_checksum":
        return "tests/sentinel/test_source_acquisition_lifecycle.py"
    if name == "go_wait_bypassed":
        return "tests/sentinel/test_rolling_go_inputs.py"
    return "tests/sentinel/test_" + (
        "export_readiness" if name in {"first_pending_aborts", "pending_accepted"}
        else "acquisition_wait") + ".py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=MUTANTS)
    args = parser.parse_args()
    if args.child:
        return child(args.child, mutants=MUTANTS, test_file=test_file(args.child))
    failed = []
    for name in MUTANTS:
        result = subprocess.run([sys.executable, "-m", __spec__.name, "--child", name],
                                capture_output=True, text=True, timeout=180)
        killed = result.returncode == 1 and "1 failed" in result.stdout
        print(name + (": KILLED" if killed else ": NOT PROVED"), flush=True)
        if not killed:
            print(result.stdout + result.stderr, flush=True)
            failed.append(name)
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
