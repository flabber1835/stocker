# December 1 close risk audit

Decision, 2026-12-01, before implementation. Audit the unchanged installed
`8c99a398c611` close path against the opening failures. The child-exit health
race is shared with close publication and is already repaired in PR 659.
Close acquisition and verifier loops retry their bounded deferrals rather than
using the opening prewarm's consumed process-wide flag. Keep their clocks,
ownership, resource admission and financial checks unchanged.

## Negative checkpoint lookups

The readiness handoff's composition worker retries a missing candidate witness.
Each attempt currently reads/authenticates the complete previous checkpoint
before comparing its session to the newly published close. A negative result
is not memoized, so this repeats while the new checkpoint is absent. A bounded
read-only reproduction with authentic retained prior-session bytes and a
synthetic next-session publication performed two full reads: 14,592,859 received
bytes, 4.7993 seconds and 359,752 KiB peak RSS. It returned no progress proof.
This is a direct helper measurement, not an actual new publication or forecast
of whole-close latency.

Read only the native checkpoint cursor's session first, inside the caller's
existing repeatable-read snapshot. An absent or different session can only
return no witness. A matching session still runs the complete canonical
reader, archive authentication, shape, exact publication/snapshot, predecessor
authority and precommit-timing checks. No negative memo is added; the next
snapshot can immediately see a new checkpoint. No clock or permission is
cached, extended or inferred from the small header.

## Retired command lifetime across a planless close

The completed-cycle display exemption in the opening correction disappears
when a new planless close cycle becomes the latest cycle. The old never-sent
stub then selects a ten-minute command cap and can also suppress the bounded
preflight refresh display. Separately, an old broker observation can acquire
the new cycle's later wake or next-decision boundary even though that cycle
has not reobserved the broker.

For a current planless close, identify exactly one successful cycle for the
still-current unsuperseded plan. Require matching current control generation,
certificate, configuration, deployment, account and takeover; a nonhistorical
new cycle in its original prepare-to-following-open interval; and an immediately
preceding successful plan whose effective session is this decision close.
Only ordinary discovery/data/preparation phases and their explicit source/pin
waits qualify. The completed-cycle proof must still authenticate its own clean
observation, identical latest positions, the complete global retired command
set, no fills, native absence and the never-transported event chain. Ambiguity,
new commands, UNKNOWN, a changed position or broken lineage withdraws it.

This only excludes historical command hazards from the panel. Preserve the
old observation's original due-at-prepare boundary until the broker is actually
reobserved. A still-live fenced preflight callback may explain an expired dated
observation through the existing bounded warning; absent/expired recovery still
fails. Newly recorded preflight observations retain the existing next required
observation rules. Collector, broker guards and financial verification are
unchanged.

## Delivery and qualification

The close retirement repair shares the opening correction's source. Consolidate
the complete candidate into PR 659 as a fast-forward update, rather than publish
two independently sealed packages whose combined source is unqualified. Keep
every published commit, independently pinned main inventory and earlier release
inventory. Regenerate the exact complete candidate seal from the existing
serializer against main `8c99a398c611d55bf61f79b1454ea7aeb2f8ed3a` (540 modules,
closure `09ed636ab71dd74d1f1af459df15d6119b3138749f480e6a768f6a6998d67bc5`).

Use private PostgreSQL and authentic signed checkpoint/authority records for
missing, previous, current, malformed and newly published checkpoint cases;
count full reads and execute omission falsifiers. Exercise planless close
phases, original observation deadlines, changed controls/positions/commands,
and negative-result precedence. Preserve PAPER-only authority, command history,
UNKNOWN outcomes, long-only/unlevered guards and the protected backtest.

## Measured correction

The candidate's same two negative lookups performed zero full checkpoint reads,
received 644 bytes, took 0.0045 s and peaked at 128,060 KiB RSS. Both returned
no witness, exactly as the baseline. These are bounded, read-only helper probes
against retained bytes with an explicitly synthetic successor publication;
they do not claim a whole-close latency result.

The isolated Python 3.12/PostgreSQL regression command passed 292 cases in
49.59 s, with one existing Starlette/httpx deprecation warning:

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_panel_opening_cutoff.py
tests/sentinel/test_close_dashboard_handoffs.py
tests/sentinel/test_panel_closing_preparation_health.py
```

The broad close review found no matching consumed one-shot retry flag in the
publisher's acquisition or verifier loops. Existing close waits retain finite
job/worker/owner budgets, and source or financial failures retain precedence.
The shared worker acknowledgement race is covered by the opening correction.
Necessary publication/attestation handoffs still withdraw strict health and ACK.

The signed checkpoint, concurrent-publication, close-composition and pending
readiness cohort passed 112 cases in 88.82 s:

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_close_checkpoint_probe_cost.py
tests/sentinel/test_close_projection_coherence.py
tests/sentinel/test_panel_readiness_handoff.py
```

The initial positive fixture was correctly refused because it encoded the
exchange-local open rather than the contract's exact UTC `Z` representation.
Correcting the fixture preserved the real reader and timing checks. Matching
headers still failed for bad HMAC, malformed shape, missing archive, broken
authority, wrong publication and invalid timing. Independent transactions
observed a newly committed checkpoint; an existing repeatable-read miss did
not cross that commit. Executed omission falsifiers detected the missing
session probe, close-interval check and original-observation deadline cap.

After adding the explicit next-session/calendar-open guards and regenerating
the combined source seal, the final close cohort passed 441 cases in 56.34 s
(one existing Starlette/httpx warning):

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_panel_opening_cutoff.py
tests/sentinel/test_close_dashboard_handoffs.py
tests/sentinel/test_panel_closing_preparation_health.py
tests/sentinel/test_closing_data_notifications.py
tests/sentinel/test_prepare_shadow_wait.py
```

All seven Python files changed in this close audit parse under Python 3.12,
and `git diff --check` passes. No production broker observations, orders,
journal/control/review mutations, merge or installation were performed.

The final full-package seal, December 1 and prior-release source falsifiers,
and three economic-boundary cases passed 44 tests in 76.53 s:

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_transition_registry.py::test_current_full_refactor_seal_preserves_exact_baseline_and_refuses_unknown_bytes
tests/sentinel/test_dec01_opening_source_handover.py
tests/sentinel/test_install_resource_source_handover.py
tests/sentinel/test_economic_implementation_boundary.py::test_operational_sources_are_not_read_as_economic_contributors
tests/sentinel/test_economic_implementation_boundary.py::test_retired_supersession_reader_preserves_only_the_reviewed_economic_identity
tests/sentinel/test_economic_implementation_boundary.py::test_pure_economic_contracts_cannot_import_operational_owners
```
