"""Exercise CI evidence checks without requiring host tools or a coverage install."""

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tools import offline_ci


@pytest.mark.parametrize("missing", [None, "pg_ctl", "systemd-analyze", "/usr/bin/logger"])
def test_preflight_requires_local_tools(monkeypatch, missing):
    calls = []

    def run(command, **options):
        name = str(command[0])
        if name == missing:
            raise FileNotFoundError(name)
        calls.append(name)
        return f"{name} (PostgreSQL) 16.16"

    monkeypatch.setattr(offline_ci.subprocess, "check_output", run)
    monkeypatch.setattr(offline_ci.subprocess, "run", run)
    if missing:
        with pytest.raises(FileNotFoundError):
            offline_ci.preflight(Path("."))
    else:
        offline_ci.preflight(Path("."))
        assert set(calls) == {"initdb", "pg_ctl", "pg_controldata", "postgres", "psql", "pg_dump", "pg_restore", "systemd-analyze",
                             "/usr/bin/logger"}


def test_wrong_postgres_major_is_rejected(monkeypatch):
    monkeypatch.setattr(offline_ci.subprocess, "check_output", lambda *a, **kw: "initdb (PostgreSQL) 17.1")
    with pytest.raises(ValueError, match="PostgreSQL 16"):
        offline_ci.preflight(Path("."))


@pytest.mark.parametrize("fault", [None, "missing", "skipped", "failure", "error", "duplicate"])
@pytest.mark.parametrize("target", [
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
    "tests.test_ira_funding::test_preserve",
    "tests.test_ira_funding_entry::test_preserve",
    "tests.test_ira_timing::test_preserve",
    "tests.test_ira_timing_entry::test_preserve",
    "tests.test_roth_diagnose::test_preserve",
    "tests.test_roth_difference::test_preserve",
    "tests.test_roth_preserve::test_preserve",
    "tests.test_roth_rate::test_preserve",
    "tests.test_roth_rate_rule::test_preserve",
    "tests.test_roth_rate_replay::test_preserve",
    "tests.test_roth_reviewed::test_preserve",
    "tests.test_roth_reviewed_restore::test_preserve",
    "tests.test_roth_spin::test_preserve",
    "tests.test_roth_watch::test_preserve",
    "tests.test_roth_watch_replay::test_preserve",
    "tests.test_roth_watch_journal::test_preserve",
    "tests.test_roth_watch_runtime::test_preserve",
    "tests.test_roth_spin_witness::test_preserve",
    "tests.test_rc1_paper_retention::test_daily_backup_protects_interrupted_paper_history",
    "tests.test_aegis_archive_days::test_day[True]",
    "tests.test_aegis_preserve_epoch::test_preserve",
    "tests.test_ira_capital::test_preserve",
    "tests.test_ira_income::test_preserve",
    "tests.test_ira_posted_close::test_preserve",
    "tests.test_ira_income_carry::test_preserve",
    "tests.test_ira_income_restore::test_preserve",
    "tests.test_ira_uncertain::test_preserve",
    "tests.test_ira_cold_orders::test_preserve",
    "tests.test_ira_defensive::test_preserve",
    "tests.test_ira_uncertain_bill::test_preserve",
    "tests.test_ira_recheck::test_preserve",
    "tests.test_ira_admission::test_preserve",
    "tests.test_ira_capacity::test_preserve",
    "tests.test_ira_burst::test_preserve",
    "tests.test_ira_dispatch::test_preserve",
    "tests.test_ira_daily_fees::test_preserve",
    "tests.test_ira_paired_dispatch::test_preserve",
    "tests.test_ira_stage_checkpoint::test_preserve",
    "tests.test_ira_paired_faults::test_preserve",
    "tests.test_ira_paired_recovery::test_preserve",
    "tests.test_ira_restart_lookup::test_preserve",
    "tests.test_ira_return_budget::test_preserve",
    "tests.test_ira_return_evidence::test_preserve",
    "tests.test_ira_stock_return::test_preserve",
    "tests.test_ira_fixed_sale::test_preserve",
    "tests.test_ira_entry_limits::test_preserve",
    "tests.test_ira_settled_entry::test_preserve",
    "tests.test_ira_order_wire::test_preserve",
    "tests.test_ira_sender::test_preserve",
    "tests.test_ira_sender_ledger::test_preserve",
    "tests.test_ira_sender_response::test_preserve",
    "tests.test_ira_sender_connection::test_preserve",
    "tests.test_ira_portfolio_transport::test_preserve",
    "tests.test_ira_portfolio_recovery::test_preserve",
    "tests.test_ira_transfer_review::test_preserve",
    "tests.test_ira_suspension_study::test_preserve",
    "tests.test_ira_offline_package::test_preserve",
    "tests.test_roth_rate_rollover::test_preserve",
    "tests.test_ira_lots::test_preserve",
    "tests.test_ira_rounding::test_preserve",
    "tests.test_ira_reentry::test_preserve",
    "tests.test_ira_reentry_reads::test_preserve",
    "tests.test_ira_reentry_orders::test_preserve",
    "tests.test_ira_quiet::test_preserve",
    "tests.test_ira_quiet_journal::test_preserve",
    "tests.test_ira_quiet_source::test_preserve",
    "tests.test_ira_rotation::test_preserve",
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
    "tests.test_ira_checkpoint::test_preserve",
    "tests.test_ira_checkpoint_store::test_preserve",
    "tests.test_ira_inventory::test_preserve",
    "tests.test_ira_acquisition::test_preserve",
    "tests.test_ira_directory::test_preserve",
    "tests.test_ira_pacing::test_preserve",
    "tests.test_ira_opening_run::test_preserve",
    "tests.test_ira_mandate::test_preserve",
])
def test_required_deployment_evidence(tmp_path, fault, target):
    root = ElementTree.Element("testsuite")
    assert len(offline_ci.REQUIRED) == 122
    assert "tests.test_testudo_restore::test_blank_host_continuation" in offline_ci.REQUIRED
    assert "tests.test_testudo_archive::test_local_dump_and_logical_restore" in offline_ci.REQUIRED
    assert "tests.test_rc1_automated_resize::test_automated_defense_waits_for_first_sale" in offline_ci.REQUIRED
    archive = {f"{module}::test_preserve" for module in offline_ci.ARCHIVE_MODULES}
    archive.remove("tests.test_aegis_archive_days::test_preserve")
    archive.add("tests.test_aegis_archive_days::test_day[True]")
    if fault != "missing" or target != "tests.test_aegis_archive_days::test_day[True]":
        archive.add("tests.test_aegis_archive_days::test_day[False]")
    for key in offline_ci.REQUIRED | archive:
        module, name = key.split("::")
        # A synthetic module sentinel represents removal of the whole
        # module. For a named scenario, omit that case alone.
        if fault == "missing" and target == f"{module}::test_preserve":
            continue
        case = ElementTree.SubElement(root, "testcase", classname=module, name=name)
        if key == target and fault:
            if fault == "missing":
                root.remove(case)
            elif fault == "duplicate":
                root.append(case)
            else:
                ElementTree.SubElement(case, fault)
    report = tmp_path / "results.xml"
    ElementTree.ElementTree(root).write(report)
    if fault:
        with pytest.raises(ValueError, match=target.split("::")[0]):
            offline_ci.verify(report)
    else:
        offline_ci.verify(report)


def test_separate_branch_and_line_counts(tmp_path, capsys):
    totals = dict(covered_branches=1, num_branches=4, covered_lines=7, num_statements=8)
    report = tmp_path / "coverage.json"
    backup = Path(__file__).resolve().parents[1] / "aegis_backup"
    files = {f"aegis_backup/{p.name}": dict(executed_lines=[1]) for p in backup.glob("*.py")}
    for directory in ("aegis_roth", "aegis_corona", "aegis_ira", "aegis_ops", "aegis_funding", "aegis_timing",
                      "aegis_capture", "aegis_sender"):
        for file in (backup.parent / directory).glob("*.py"):
            files[f"{directory}/{file.name}"] = dict(executed_lines=[1])
    files["tools/aegis_preserve_epoch.py"] = dict(executed_lines=[1])
    files["stocker_batch/aegis_reviewed.py"] = dict(executed_lines=[1])
    report.write_text(json.dumps(dict(meta=dict(branch_coverage=True), totals=totals, files=files)))
    offline_ci.coverage(report)
    output = capsys.readouterr().out
    assert "Branches 1 / 4 (25.00%)" in output and "Lines 7 / 8 (87.50%)" in output
    assert "aegis_backup" in output and "tools/aegis_preserve_epoch.py" in output
    for source in ("aegis_ira/guard_recovery.py", "aegis_roth/collect.py", "aegis_corona/projection.py",
                   "aegis_ira/funding.py", "aegis_funding/funding_entry.py",
                   "aegis_ira/timing.py", "aegis_timing/timing_entry.py",
                   "aegis_capture/diagnose.py",
                   "aegis_capture/difference.py", "aegis_capture/preserve.py", "aegis_capture/rate.py",
                   "aegis_capture/rate_rule.py", "aegis_capture/replay.py",
                   "aegis_capture/spin.py", "aegis_capture/lab.py", "aegis_capture/watch.py",
                   "aegis_capture/daily.py", "aegis_backup/watch_runtime.py",
                   "stocker_batch/aegis_reviewed.py", "aegis_backup/roth_runtime.py",
                   "aegis_ops/ops_entry.py", "aegis_ira/evidence.py", "aegis_ira/broker.py", "aegis_ira/execution.py",
                   "aegis_ira/order_wire.py",
                   "aegis_sender/ledger.py", "aegis_sender/response.py", "aegis_sender/sender.py",
                   "aegis_sender/connection.py", "aegis_sender/transfer_review.py",
                   "aegis_sender/portfolio.py",
                   "aegis_ira/suspension_study.py",
                   "aegis_ira/daily_fees.py", "aegis_ira/daily_pair.py", "aegis_ira/daily_statement.py",
                   "aegis_ira/execution_recovery.py", "aegis_ira/vault.py", "aegis_ira/transition.py",
                   "aegis_ira/qualification.py",
                   "aegis_ira/dispatch.py", "aegis_ira/capital.py", "aegis_ira/inventory.py",
                   "aegis_ira/checkpoint.py", "aegis_ira/checkpoint_store.py", "aegis_ira/acquisition.py",
                   "aegis_ira/reentry.py", "aegis_ira/reentry_reads.py", "aegis_ira/reentry_orders.py",
                   "aegis_ira/quiet.py", "aegis_ira/quiet_source.py", "aegis_ira/income.py", "aegis_ira/uncertain.py",
                   "aegis_ira/posted_close.py",
                   "aegis_ira/income_carry.py",
                   "aegis_ira/recheck.py", "aegis_ira/capacity.py",
                   "aegis_ira/directory.py", "aegis_ira/pacing.py",
                   "aegis_backup/archive.py", "aegis_backup/portable.py", "aegis_backup/publish.py",
                   "tools/aegis_preserve_epoch.py"):
        for broken in ({}, {source: dict(executed_lines=[])}):
            partial = {k: v for k, v in files.items() if k != source} | broken
            report.write_text(json.dumps(dict(meta=dict(branch_coverage=True), totals=totals, files=partial)))
            with pytest.raises(ValueError, match=source):
                offline_ci.coverage(report)
    report.write_text(json.dumps(dict(meta=dict(branch_coverage=False), totals=totals)))
    with pytest.raises(ValueError, match="Missing branch"):
        offline_ci.coverage(report)
