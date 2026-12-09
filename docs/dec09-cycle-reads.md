# Cycle history reads at the December 9 open

During 354 seconds before the open, PostgreSQL recorded 204 sequential scans
and 512,856 tuples read from the 2,514-row cycle event journal. The journal
received no writes in that interval. Read-only plans on the installed database
showed that the latest-cycle and generation-presence queries built a set of
event owners by reading the entire journal, even when the newest cycle belonged
directly to the requested generation.

For latest-cycle reads, sort the narrow cycle identities in the established
session and creation order. Test direct generation membership first. Only a
candidate owned by another generation needs an adoption lookup in the existing
cycle/event index. Stop at the first qualifying cycle and fetch its projected
fields in the same SQL statement. For presence or absence, test for a directly
owned cycle first. If necessary, look for an event in the requested generation
joined to its parent cycle. Use these rules in both the health reader and the
dashboard, including the scheduler discovery proof. Honor the caller's database
snapshot and visibility rules throughout. Generation-free reads retain their
ordinary latest-cycle selection.

The parked scheduler and collector also scanned every event to find a BLOCKED
event for a currently blocked parent. The installed database held five such
parent cycles. Probe only those parents through the existing cycle/event index
in the scheduler, collector and blocked-cycle store read. Preserve each caller's
original authority generation comparison, terminal event and fence checks.
The measured interval had 65 parked scheduler checks, ten collector checks
and 127 latest-cycle or generation-presence checks.

Notification repair separately examines source tuple versions against durable
completions at its ten-second cadence. Its source query uses the sequence index.
An eligible low sequence committed after a higher sequence, a rewritten tuple
and an interrupted materialization must all remain discoverable.

Qualify the common and fallback paths on PostgreSQL with unrelated history,
an adopted newer cycle, an absent generation and a later committed change.
Check actual event scan loops and buffers with the planner's normal settings.
