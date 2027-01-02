"""CI-only evidence for the rebuild. Local pytest selection stays unchanged."""

import argparse
import json
from pathlib import Path
import subprocess
from xml.etree import ElementTree


REQUIRED = frozenset({
    "tests.test_aegis_roth_runtime::test_independent_candidate_inventory",
    "tests.test_aegis_roth_runtime::test_untrusted_kit_cannot_qualify[rule]",
    "tests.test_aegis_roth_runtime::test_untrusted_kit_cannot_qualify[spin]",
    "tests.test_roth_lab::test_lab_reproduces_identity_refusal_after_detached_seed_restore",
    "tests.test_roth_lab::test_mixed_or_nonmarket_export_never_reaches_restore[account]",
    "tests.test_roth_lab::test_lab_rejects_nonisolated_or_writable_inputs",
    "tests.test_roth_lab_runner::test_preflight_failure_does_not_mount_export",
    "tests.test_roth_watch::test_future_watch_is_not_an_identity_binding_or_a_delivery[True-True]",
    "tests.test_roth_watch::test_postclose_cannot_introduce_exposure_or_lose_either_watch[peer]",
    "tests.test_roth_watch_replay::test_generic_replay_checks_unmodified_economics_on_both_builds",
    "tests.test_roth_watch_replay::test_no_witness_on_disagreement[old-only-44]",
    "tests.test_roth_watch_journal::test_native_cold_replay_matches_held_journal_and_carries_risk",
    "tests.test_roth_watch_runtime::test_same_reader_in_guest_and_portable_kit",
    "tests.test_roth_watch_runtime::test_bad_reader_refused_before_import[pin]",
    "tests.test_roth_spin::test_inventory_reports_independent_simultaneous_findings",
    "tests.test_roth_spin::test_identity_inventory_reproduces_only_the_typed_refusal",
    "tests.test_roth_spin_reader::test_native_pair_requires_the_original_conflict_and_exact_inputs",
    "tests.test_roth_spin_reader::test_second_announcement_conflict_survives_the_flex_substitution",
    "tests.test_roth_spin_reader::test_post_book_check_precedes_controller_and_writes[entry]",
    "tests.test_roth_spin_reader::test_warm_restart_requires_helper_and_rejects_unapproved_spin_alone",
    "tests.test_roth_spin_witness::test_held_hashes_match_independent_archive_and_roll_forward",
    "tests.test_aegis_roth_runtime::test_untrusted_kit_cannot_qualify[release]",
    "tests.test_aegis_roth_runtime::test_untrusted_kit_cannot_qualify[storage]",
    "tests.test_aegis_roth_runtime::test_packaged_rule_loads_without_checkout",
    "tests.test_roth_reviewed_restore::test_reviewed_close_detached_restore_and_january_projection",
    "tests.test_roth_spin_restore::test_spin_detached_watch_ex_date_and_next_restart",
    "tests.test_roth_spin_restore::test_duplicate_parent_rebuilds_and_restores_native_watch_privately",
    "tests.test_roth_spin::test_duplicate_is_private_and_reproved_on_each_independent_build",
    "tests.test_roth_spin::test_unrelated_identifier_has_identical_prior_refusal_but_no_conditional_run",
    "tests.test_roth_spin::test_duplicate_cannot_excuse_other_changes_or_exposure[rights-38]",
    "tests.test_roth_spin::test_matching_spin_requires_two_cold_builds_and_existing_paths_stay_held",
    "tests.test_roth_spin::test_ex_date_uses_new_terms_once_and_old_or_missing_terms_still_block",
    "tests.test_roth_spin::test_identity_or_exposure_disagreement_stops_comparison[entry]",
    "tests.test_roth_spin::test_failed_conditional_replay_never_reports_a_match[changed-frame-28]",
    "tests.test_roth_announcements::test_real_trace_is_held_on_original_replay_and_separate_protocol_reports",
    "tests.test_roth_announcements::test_ordinary_success_cannot_become_an_announcement_report",
    "tests.test_roth_announcements::test_only_exact_refusal_and_unchanged_inputs_after_cleanup[scratch]",
    "tests.test_roth_announcements::test_only_exact_refusal_and_unchanged_inputs_after_cleanup[hold]",
    "tests.test_roth_announcements::test_lookalike_refusal_wrong_path_and_inconsistent_reconstruction_rejected",
    "tests.test_roth_announcements::test_prior_carry_rollover_revision_and_due_in_original_order",
    "tests.test_roth_announcements::test_carry_only_distinct_revisions_keep_separate_rows_and_no_guessed_terms",
    "tests.test_roth_announcements::test_dependencies_across_books_and_ambiguous_attribution",
    "tests.test_roth_announcements::test_public_terms_only_with_no_private_text_or_unbounded_numbers",
    "tests.test_roth_rate_replay::test_witness_requires_intact_unapproved_guest",
    "tests.test_roth_rate_replay::test_witness_encoder_requires_fresh_well_formed_pins_and_exact_order[same-shared]",
    "tests.test_roth_rate_replay::test_witness_binds_both_histories_and_only_the_nine_pins[single]",
    "tests.test_roth_rate_replay::test_witness_binds_both_histories_and_only_the_nine_pins[paired]",
    "tests.test_roth_rate_replay::test_witness_rejects_unrelated_expected_result_before_work",
    "tests.test_roth_rate_replay::test_witness_refuses_approval_changes[after]",
    "tests.test_roth_rate_replay::test_witness_refuses_disagreement_and_preserves_privacy[changed-frame]",
    "tests.test_roth_rate_replay::test_witness_discards_success_on_late_cleanup_failure",
    "tests.test_roth_rate_replay::test_witness_refuses_reordered_members_even_if_both_entries_match",
    "tests.test_roth_rate_replay::test_witness_rechecks_custody_after_cleanup[HOLD]",
    "tests.test_ira_funding_entry::test_isolated_funding_guest_uses_the_packaged_rounding_reserve",
    "tests.test_ira_funding_entry::test_isolated_funding_account_requires_the_four_wire_modules",
    "tests.test_roth_reviewed::test_witness_is_private_even_on_failure",
    "tests.test_roth_reviewed::test_release_mismatch_blocks_cached_restart[missing]",
    "tests.test_roth_reviewed::test_release_mismatch_blocks_cached_restart[runtime]",
    "tests.test_roth_reviewed::test_refusal_precedes_controller_and_writes[owned]",
    "tests.test_roth_reviewed::test_refusal_precedes_controller_and_writes[lineage]",
    "tests.test_ira_dispatch::test_conflicting_final_cannot_release_sibling[expired_at-after_partial]",
    "tests.test_ira_dispatch::test_conflicting_final_cannot_release_sibling[currency-submit]",
    "tests.test_roth_rate_replay::test_two_verified_reviews_survive_independent_restore",
    "tests.test_roth_rate_replay::test_two_distinct_action_refusals_cannot_share_the_same_code",
    "tests.test_roth_rate_rule::test_paired_corrections_need_both_directions_and_keep_native_events[False]",
    "tests.test_roth_rate_rule::test_paired_corrections_need_both_directions_and_keep_native_events[True]",
    "tests.test_roth_rate_rule::test_an_unresolved_announcement_is_not_an_overlap_correction",
    "tests.test_roth_rate_rule::test_historical_proof_must_hold_after_projecting_only_the_ordinary_change",
    "tests.test_ira_reentry::test_precrash_witness_still_latest_cannot_erase_committed_attempt",
    "tests.test_ira_offline_package::test_isolated_module_set",
    "tests.test_ira_offline_package::test_old_list_would_miss_deferred_import",
    "tests.test_ira_lots::test_single_net_sale_and_retained_quantity[True]",
    "tests.test_ira_lots::test_single_net_sale_and_retained_quantity[False]",
    "tests.test_ira_lots::test_ownership_scope_and_missing_evidence",
    "tests.test_ira_roundtrip::test_exact_basket_rotates_to_bill_and_back_without_resizing_orders",
    "tests.test_ira_roundtrip::test_exact_return_needs_permission_before_selling_bill",
    "tests.test_ira_roundtrip::test_exact_return_needs_posted_power_even_if_cash_covers_the_basket",
    "tests.test_ira_roundtrip::test_one_cent_worse_bill_sale_cannot_trim_the_last_stock_again",
    "tests.test_ira_rounding::test_bounded_rounding_only_trims_the_last_leg",
    "tests.test_roth_rate_rollover::test_reconstruct_twice_and_restart_across_payment_and_monthly_formation",
    "tests.test_roth_rate_rollover::test_identifiers_from_excluded_listings_are_checked_before_absence_proof[composite]",
    "tests.test_roth_rate_rollover::test_identifiers_from_excluded_listings_are_checked_before_absence_proof[share_class]",
    "tests.test_roth_rate_rollover::test_identifiers_from_excluded_listings_are_checked_before_absence_proof[unrelated_warrant]",
    "tests.test_testudo_archive::test_local_dump_and_logical_restore",
    "tests.test_testudo_restore::test_blank_host_continuation",
    "tests.test_provision::test_real_restart_and_journal_separation",
    "tests.test_shadow_host::test_private_database_start",
    "tests.test_rc1_paper_host::test_separate_staging_private_journal_and_revocation",
    "tests.test_rc1_database::test_drill",
    "tests.test_rc1_backup_recovery::test_backup_prepared_next_opening_and_recover_original",
    "tests.test_rc1_backup_recovery::test_review_correction_survives_rotation_and_restore",
    "tests.test_rc1_paper_state::test_paper_drill",
    "tests.test_rc1_paper_retention::test_daily_backup_protects_interrupted_paper_history",
    "tests.test_rc1_receipt_history::test_repair_before_publication_restores_retained_receipts",
    "tests.test_rc1_receipt_history::test_prior_missing_receipt_alerts_despite_current_capture",
    "tests.test_rc1_receipt_history::test_source_and_drill_verify_published_input_pins",
    "tests.test_rc1_receipt_history::test_exact_receipt_repair_preserves_next_backup",
    "tests.test_rc1_review_continuity::test_missing_automatic_review_alerts_on_source_drill_and_restore",
    "tests.test_rc1_review_continuity::test_conflicting_automatic_review_blocks_first_backup",
    "tests.test_rc1_automated_resize::test_automated_defense_waits_for_first_sale",
    "tests.test_ira_idle_restart::test_idle_recovery_and_next_session_without_new_orders[before_claim]",
    "tests.test_ira_idle_restart::test_idle_recovery_and_next_session_without_new_orders[after_claim]",
    "tests.test_ira_idle_restart::test_idle_recovery_and_next_session_without_new_orders[after_confirmation]",
    "tests.test_ira_roundtrip::test_twenty_stocks_to_bill_and_back_on_posted_funds",
    "tests.test_ira_defensive::test_reduced_bill_split_fill_matches_paired_history_on_cold_restore",
    "tests.test_ira_uncertain_bill::test_lost_defensive_bill_requires_the_effective_amount_and_every_sale",
    "tests.test_ira_admission::test_transfer_before_formation_survives_clean_restart_and_cold_restore",
    "tests.test_ira_admission::test_transfer_before_idle_claim_stops_without_advancing_checkpoint_history",
    "tests.test_ira_defensive::test_posted_bill_requires_the_original_decision_limits",
    "tests.test_ira_roundtrip::test_last_sale_must_reach_both_balances_before_bill_purchase[cash]",
    "tests.test_ira_roundtrip::test_last_sale_must_reach_both_balances_before_bill_purchase[power]",
    "tests.test_ira_roundtrip::test_bill_sale_without_fee_evidence_stays_unknown",
    "tests.test_ira_roundtrip::test_exact_formation_cannot_claim_twenty_buys_without_rounding_reserve",
    "tests.test_ira_roundtrip::test_exact_return_blocks_before_selling_bill",
    "tests.test_ira_admission::test_full_capture_before_read_and_exact_two_second_admission",
    "tests.test_ira_admission::test_final_clock_cannot_rewrite_a_provisional_row_in_place",
    "tests.test_ira_admission::test_final_readback_time_cannot_extend_the_two_second_budget",
    "tests.test_ira_capacity::test_next_idle_opening_rolls_back_before_outgrowing_the_prior_image",
    "tests.test_ira_capacity::test_rotation_must_fit_before_any_sale_and_recheck_at_the_purchase",
    "tests.test_ira_capacity::test_quiet_continuation_retains_prior_image_and_stops",
    "tests.test_ira_burst::test_compound_burst_holds_before_the_next_order_and_restores",
    "tests.test_ira_roundtrip::test_rotation_cutoff_during_provisional_sale_leaves_no_identities",
})

ARCHIVE_MODULES = frozenset({
    "tests.test_aegis_archive",
    "tests.test_aegis_archive_account",
    "tests.test_aegis_archive_bridge",
    "tests.test_aegis_support_linux",
    "tests.test_aegis_archive_commit",
    "tests.test_aegis_archive_days",
    "tests.test_aegis_archive_replay",
    "tests.test_aegis_archive_rehearsal",
    "tests.test_aegis_rehearsal_image",
    "tests.test_aegis_roth_image",
    "tests.test_aegis_roth_runtime",
    "tests.test_aegis_roth_guest",
    "tests.test_roth_advance",
    "tests.test_roth_collect",
    "tests.test_roth_diagnose",
    "tests.test_roth_difference",
    "tests.test_roth_preserve",
    "tests.test_roth_rate",
    "tests.test_roth_rate_rule",
    "tests.test_roth_rate_replay",
    "tests.test_roth_reviewed",
    "tests.test_roth_reviewed_restore",
    "tests.test_roth_spin",
    "tests.test_roth_watch",
    "tests.test_roth_watch_replay",
    "tests.test_roth_watch_journal",
    "tests.test_roth_watch_runtime",
    "tests.test_roth_spin_reader",
    "tests.test_roth_spin_witness",
    "tests.test_roth_pipe",
    "tests.test_roth_bells",
    "tests.test_roth_corona",
    "tests.test_ira_entry",
    "tests.test_ira_session",
    "tests.test_ira_offline_package",
    "tests.test_roth_rate_rollover",
    "tests.test_ira_rounding",
    "tests.test_ira_lots",
    "tests.test_ira_execution",
    "tests.test_ira_dispatch",
    "tests.test_ira_reentry",
    "tests.test_ira_reentry_reads",
    "tests.test_ira_reentry_orders",
    "tests.test_ira_quiet",
    "tests.test_ira_quiet_journal",
    "tests.test_ira_quiet_source",
    "tests.test_ira_idle_restart",
    "tests.test_ira_rotation",
    "tests.test_ira_roundtrip",
    "tests.test_ira_defensive",
    "tests.test_ira_uncertain_bill",
    "tests.test_ira_capital",
    "tests.test_ira_income",
    "tests.test_ira_posted_close",
    "tests.test_ira_income_carry",
    "tests.test_ira_income_restore",
    "tests.test_ira_uncertain",
    "tests.test_ira_cold_orders",
    "tests.test_ira_recheck",
    "tests.test_ira_admission",
    "tests.test_ira_capacity",
    "tests.test_ira_burst",
    "tests.test_ira_inventory",
    "tests.test_ira_acquisition",
    "tests.test_ira_directory",
    "tests.test_ira_pacing",
    "tests.test_ira_opening_run",
    "tests.test_ira_mandate",
    "tests.test_ira_checkpoint",
    "tests.test_ira_checkpoint_store",
    "tests.test_ira_broker",
    "tests.test_ira_daily_fees",
    "tests.test_ira_paired_dispatch",
    "tests.test_ira_stage_checkpoint",
    "tests.test_ira_paired_faults",
    "tests.test_ira_paired_recovery",
    "tests.test_ira_restart_lookup",
    "tests.test_ira_return_budget",
    "tests.test_ira_return_evidence",
    "tests.test_ira_stock_return",
    "tests.test_ira_fixed_sale",
    "tests.test_ira_entry_limits",
    "tests.test_ira_settled_entry",
    "tests.test_ira_order_wire",
    "tests.test_ira_sender",
    "tests.test_ira_sender_opening",
    "tests.test_ira_sender_rotation",
    "tests.test_ira_sender_ledger",
    "tests.test_ira_sender_response",
    "tests.test_ira_sender_connection",
    "tests.test_ira_portfolio_transport",
    "tests.test_ira_portfolio_recovery",
    "tests.test_ira_transfer_review",
    "tests.test_ira_suspension_study",
    "tests.test_ira_evidence",
    "tests.test_ira_transition",
    "tests.test_ira_qualification",
    "tests.test_ira_ops_entry",
    "tests.test_ira_funding",
    "tests.test_ira_funding_entry",
    "tests.test_ira_timing",
    "tests.test_ira_timing_entry",
    "tests.test_ira_opening",
    "tests.test_ira_projection",
    "tests.test_ira_sizing",
    "tests.test_ira_observer",
    "tests.test_ira_guard",
    "tests.test_ira_guard_journal",
    "tests.test_ira_guard_recovery",
    "tests.test_aegis_archive_store",
    "tests.test_aegis_backup_database",
    "tests.test_aegis_backup_envelope",
    "tests.test_aegis_backup_journal",
    "tests.test_aegis_backup_recovery",
    "tests.test_aegis_preserve_epoch",
    "tests.test_aegis_publish",
})


def preflight(binaries: Path) -> None:
    for name in ("initdb", "pg_ctl", "pg_controldata", "postgres", "psql", "pg_dump", "pg_restore"):
        version = subprocess.check_output([binaries / name, "--version"], text=True)
        if "(PostgreSQL) 16." not in version:
            raise ValueError(f"Expected PostgreSQL 16 for {name}")
    for name in ("systemd-analyze", "/usr/bin/logger"):
        subprocess.run([name, "--version"], check=True)


def verify(report: Path) -> None:
    cases = {}
    modules = set()
    for case in ElementTree.parse(report).iter("testcase"):
        module = case.get("classname")
        key = f"{module}::{case.get('name')}"
        if key in REQUIRED or module in ARCHIVE_MODULES:
            modules.add(module)
            passed = all(case.find(tag) is None for tag in ("skipped", "error", "failure"))
            cases[key] = passed and key not in cases
    missing = sorted(ARCHIVE_MODULES - modules) + sorted(key for key in REQUIRED | cases.keys() if not cases.get(key))
    if missing:
        raise ValueError("Expected one pass per required test\n" + "\n".join(missing))
    print(f"Verified {len(cases)} required deployment and recovery tests.")


def coverage(report: Path) -> None:
    data = json.loads(report.read_text(encoding="utf-8"))
    if not data["meta"]["branch_coverage"]:
        raise ValueError("Missing branch coverage")
    backup = Path(__file__).resolve().parents[1] / "aegis_backup"
    supporting = [backup / f"{name}.py" for name in (
        "portable", "publish", "database", "envelope", "journal", "recovery", "roth_image", "roth_guest", "roth_runtime",
    )]
    for module in ("aegis_roth/advance", "aegis_roth/collect", "aegis_roth/guest", "aegis_roth/provider",
                   "aegis_corona/projection", "aegis_ira/session", "aegis_ira/opening", "aegis_ira/observer",
                   "aegis_ira/funding", "aegis_funding/funding_entry",
                   "aegis_ira/timing", "aegis_timing/timing_entry", "aegis_capture/diagnose",
                   "aegis_capture/difference", "aegis_capture/preserve", "aegis_capture/rate",
                   "aegis_capture/rate_rule", "aegis_capture/replay",
                   "aegis_capture/spin", "aegis_capture/lab", "aegis_capture/watch",
                   "aegis_capture/daily", "aegis_backup/watch_runtime",
                   "stocker_batch/aegis_reviewed",
                   "aegis_ira/guard", "aegis_ira/guard_exercise", "aegis_ira/entry",
                   "aegis_ira/transition", "aegis_ira/vault", "aegis_ira/qualification", "aegis_ops/ops_entry",
                   "aegis_ira/evidence", "aegis_ira/execution", "aegis_ira/execution_recovery", "aegis_ira/broker",
                   "aegis_ira/dispatch", "aegis_ira/capital", "aegis_ira/inventory", "aegis_ira/checkpoint",
                   "aegis_ira/checkpoint_store", "aegis_ira/order_wire",
                   "aegis_sender/ledger", "aegis_sender/response", "aegis_sender/sender", "aegis_sender/opening",
                   "aegis_sender/connection", "aegis_sender/transfer_review",
                   "aegis_sender/portfolio",
                   "aegis_ira/suspension_study",
                   "aegis_ira/daily_fees", "aegis_ira/daily_pair", "aegis_ira/daily_statement",
                   "aegis_ira/reentry", "aegis_ira/reentry_reads", "aegis_ira/reentry_orders",
                   "aegis_ira/quiet", "aegis_ira/quiet_source", "aegis_ira/income", "aegis_ira/uncertain",
                   "aegis_ira/posted_close",
                   "aegis_ira/income_carry",
                   "aegis_ira/recheck", "aegis_ira/capacity",
                   "aegis_ira/acquisition", "aegis_ira/directory", "aegis_ira/pacing",
                   "aegis_ira/sizing", "aegis_ira/projection", "aegis_ira/guard_journal", "aegis_ira/guard_recovery"):
        supporting.append(backup.parent / f"{module}.py")
    for source in (*backup.glob("archive*.py"), *supporting, backup.parent / "tools/aegis_preserve_epoch.py"):
        name = source.relative_to(backup.parent).as_posix()
        if not data["files"].get(name, {}).get("executed_lines"):
            raise ValueError(f"Missing archive coverage for {name}")
    totals = data["totals"]
    print("### Rebuild Python coverage in the pytest process")
    print("Includes `stocker_batch`, `deploy`, `aegis_backup`, `aegis_ira`, `aegis_sender`, `aegis_roth`, "
          "`aegis_corona`, `aegis_ops` and `tools/aegis_preserve_epoch.py`. "
          "Child processes are outside the measurement.\n")
    for label, hits, count in (("Lines", "covered_lines", "num_statements"),
                               ("Branches", "covered_branches", "num_branches")):
        covered, total = totals[hits], totals[count]
        if not 0 <= covered <= total or not total:
            raise ValueError(f"Invalid coverage totals for {label}")
        print(f"- {label} {covered:,} / {total:,} ({covered / total:.2%})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "verify", "coverage"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    {"preflight": preflight, "verify": verify, "coverage": coverage}[args.command](args.path)
