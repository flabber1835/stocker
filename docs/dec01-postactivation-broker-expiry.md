# Broker display after intraday activation

Decision, 2026-12-01, before implementation. The PR 659 installation completed
at 17:28Z with current checks clear. At 17:33:59Z its activation observation
expired because a historical never-sent BUY was again counted as active.
Activation had replaced the completed opening plan with a same-session successor
and advanced control generation from 310 to 314. The display retirement proof
required the completed plan to remain unsuperseded and match current control.
The collector correctly continued collecting account facts; it does not renew
the full execution observation while idle. Restarting it cannot repair this.

For the panel's completed-cycle retirement proof only, follow the completed
plan's durable successor chain to the unique unsuperseded plan. Every link must
retain the exact decision/effective sessions, deployment, account and takeover.
The completed cycle may precede current control generation, while a same-control
cycle must retain its certificate/configuration match. Current enabled, killed,
authority and ownership checks remain mandatory. The complete global command
set must still consist solely of proven retired, unfilled, never-transported
BUYs; native absence, clean completion and identical latest positions remain
required. A changed session, broken chain, UNKNOWN, new active command, native
match, changed position or failed completion refuses the exemption.

This recognizes recorded history, not current execution authority. Keep the
observation's original timestamp and next required observation deadline. A new
close cannot renew an observation predating its preflight. Keep collector and
financial execution contracts unchanged. Qualify same-generation completion,
activation replacement, planless close after replacement, and negative guards
in private PostgreSQL, with executed omission falsifiers. Preserve complete
source inventories for the installed 2a343c542757 release before delivery.

The bounded SELECT-only probe against the actual retained state returned false
for the installed proof and true for the candidate in 0.2305 seconds combined.
It preserved the observation at 17:23:59.692118Z and the original idle deadline
at 21:00Z. The one historical PLANNED command was neither changed nor deleted.
The first isolated Python 3.12/private PostgreSQL cohort passed 366 cases in
50.26 seconds, including activation replacements and following-close guards.
One existing Starlette/httpx deprecation warning remained. A proposed session
falsifier was already blocked by the independent retirement lineage guard; the
executed replacement removes the current-generation upper bound and proves
that the future-generation negative oracle detects the broken guard.

The final sealed cohort passed 419 tests in 134.31 seconds, with the same
existing deprecation warning. It includes strict opening collection, exact
same-generation certificate/configuration negatives and the retained source
boundaries. The installed inventory has 540 modules and closure
`f80efe02712ac1561219a04799eb0db4aeeb7d9668b8af961c3d4fc2e0df4762`.
Only `execution/retired_unsent.py` and the source checker differ among Python
modules. Syntax parsing and `git diff --check` pass.

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_panel_opening_cutoff.py
tests/sentinel/test_close_dashboard_handoffs.py
tests/sentinel/test_panel_closing_preparation_health.py
tests/sentinel/test_opening_display_observation.py
tests/sentinel/test_postactivation_broker_source_handover.py
tests/sentinel/test_dec01_opening_source_handover.py
tests/sentinel/test_transition_registry.py::test_current_full_refactor_seal_preserves_exact_baseline_and_refuses_unknown_bytes
tests/sentinel/test_economic_implementation_boundary.py::test_operational_sources_are_not_read_as_economic_contributors
tests/sentinel/test_economic_implementation_boundary.py::test_retired_supersession_reader_preserves_only_the_reviewed_economic_identity
tests/sentinel/test_economic_implementation_boundary.py::test_pure_economic_contracts_cannot_import_operational_owners
```
