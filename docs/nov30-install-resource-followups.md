# November 30 installation resource follow-ups

Decision before implementation. The owner requested root-cause repairs for the
spill, heavy reads and transient dashboard loss captured while installing PR657.
Deliver through a qualified PR; this work does not activate an unreviewed image.

The retained publication query sorts one wide JSON aggregate per predecessor.
A read-only replay with version 31, coverage basis 2025-02-06 and end 2026-11-30
reproduced its exact 14,098,432-byte external merge file. Preserve ascending
publication interpretation through explicit per-day publication precedence.
Stream one parent at a time without sorting or retaining all decoded parents;
never sort the expanded JSON result in PostgreSQL. Do not increase
PostgreSQL work memory or change publication economics.

Each action-window request also transfers and canonical-hashes the full coverage
prefix. Most bytes are old correction evidence that this reader never uses.
Keep a bounded process-local memo of successfully verified predecessor content:
its canonical digest plus only basis, through and added-day commitments. On
every read PostgreSQL hashes the complete current JSONB text with SHA-256 in the
same statement snapshot. Only an exact content-hash match may omit the old full
payload. Fresh publication commitments, coverage digests, dates and requested
child hashes must still agree. The current publication always supplies its full
payload. Missing, changed or unauthenticated evidence still refuses. Cache loss,
eviction or process restart uses the complete reader. No persisted new authority,
financial verdict, broker state or deadline is cached.

The original 503 capture omitted its detailed observation clocks and changed
scopes, so its precise invalidation cannot be recovered from that sample alone.
A complete native observation occurred at 21:43:46 UTC during PREPARING; the plan
became ready at 21:44:01 and WAITING_OPEN at 21:44:04. No review event occurred
during the intervening minute. Source changes legitimately withdraw old status.
The publisher has a separate reproducible delivery gap: a completed fresh full
composition wakes the fast publisher only after that publisher has already seen
the old composition fail. A sleeping publisher can therefore delay a ready
replacement. Every completed composition must coalesce a fast-publication wake,
without changing freshness, ownership or source validation. Retain bounded
non-current observation diagnostics so expiry and subject invalidation can be
distinguished in subsequent traces. Do not label an unproven historical causal
link as established.

Qualification must include large historical coverage, cold/warm read parity,
parent and leaf corruption/deletion, changed commitments, eviction, complete
date bounds, and an unforced PostgreSQL spill witness. Exercise composition
completion before the fast publisher notices invalidation, multiple coalesced
completions, and shutdown. Removing each new guard must fail its falsifier.
Retain the economic source identity only for the exact reviewed traversal and
helper bytes after parity passes; unknown source changes keep their new identity.

## Measured comparison

Read-only `EXPLAIN (ANALYZE, BUFFERS)` against the installed retained inputs
reproduced an external merge of 13,768 KiB (14,098,432 bytes) in the predecessor.
The new statement on the same version and date bounds reported no temporary
reads or writes. These diagnostic probes did not install the candidate code.

The 32 current coverage documents contain 160,999,910 bytes of PostgreSQL JSON
text, of which the current document contains 9,001,714 bytes. A fully warmed
process omits approximately 94.4% of this parent-payload transfer; requested
child records and small commitments still travel, and cold processes still
verify every complete parent. This is not a claim of a 94.4% reduction in total
installation traffic or time. The fresh database hashing adds server CPU
(the measured cold statement was about 1.10 seconds versus 0.42 seconds for the
old statement); the intended savings are repeated transfer, Python decoding and
hashing, and peak parent-memory ownership. Production installation latency must
be remeasured after a separately authorized release.

The economic manifest's implementation and historical strategy identities stay
unchanged. Its reader authentication digest changes to admit only the exact new
compiler and helper bytes. Existing historical source fixtures are not re-pinned.

## Local qualification

CI follow-up: the initial patch updated economic source identity but omitted
the separate complete-release source seal. Historical transition and retained
activation checks correctly refused the resulting unsealed package. Restore
the existing contract through the canonical `sentinel_source_history.py seal`
serializer: preserve the independently verified installed `bd25f16d` inventory
and every earlier inventory, and admit only the exact complete candidate.
This grants no financial authority. Missing, extra or changed neighboring
source must still refuse. Qualification must include this complete-package
seal and retained-source transitions, as well as the economic identity tests.
Run the existing complete-package release gate immediately after the CI image
build and before exporting the bundle to parallel workers. An unsealed image
must fail there instead of consuming all eight general lanes before refusal.

In the existing `sentinel-test:ci` image, with network disabled, at most two
CPUs and 2 GiB per test container, the final focused command passed 79 tests:

```text
python -m pytest tests/sentinel/test_action_coverage_read_cost.py tests/sentinel/test_physical_read_source_basis.py tests/sentinel/test_operational_projection_runtime.py tests/sentinel/test_panel_freshness_diagnostics.py -q -p no:cacheprovider --tb=short -x
```

This includes executed falsifiers for trusting a stored digest instead of the
fresh payload hash, reintroducing the wide SQL sort, and waiting for a prior
composition miss before delivering a replacement. Both new test modules are
owned exactly once by the existing 882-module CI partition (general lanes 6
and 4, respectively). No Wealth Core implementation or golden fixture changed.
