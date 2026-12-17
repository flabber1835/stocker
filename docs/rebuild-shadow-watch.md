# Refresh the shadow dashboard and detect missed closes

After a scheduled simulation succeeds, run a separate dashboard step in
the same isolated release. Use the read-only report for the exact expected
session. Pass JSON only to a separate offline renderer with a clean
environment. Publish the new file atomically as dashboard.html within the
private state directory, with owner-only access. The rolling page reloads
every five minutes. Ordinary exported snapshots stay immutable. If the
report is unavailable, replace the rolling page with a blocked notice and
fail the unit. Do not clear attention markers automatically.

After successful offline replay, refresh the same page for the exact due
session that recovery verified, even when waking on a weekend or retrying
with no remaining sessions. A failed refresh must signal attention and
preserve the completed replay count and verified date. A blocked replay
keeps its original reason. Assessment never writes the dashboard.

Stage a separate persistent user timer at 17:05 New York every weekday,
also on manager startup. Confirm the most recently due exchange session,
including on weekends or after an overnight sleep. Order the check after
pending evening and replay jobs. From the exchange close plus the SIP delay
until 17:00 New York time, defer the check so that an early close recovered
on startup cannot be replaced by an older page. A missing close or stale dashboard
must signal the existing alert without replaying a trade. After manual
recovery the operator may run the same refresh command. Neither report
command reads provider credentials. The timers remain unstaged on the Dell
until a separate installation decision.
