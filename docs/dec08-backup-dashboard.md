# December 8 PAPER renewal and current dashboard health

The 353-segment cold scrub finished in 308 seconds. Starting five minutes
after publication left 300 seconds before the previous runtime chain expired.
Calculate the next wake from both the original byte deadline and the cost of
reading the last proved WAL range twice. Budget 32 MiB/s across both passes
(the observed rate was about 37 MiB/s), plus 30 seconds for metadata, worker
startup and publication. Cap the ordinary delay at five minutes and floor
the size-based delay at 30 seconds. Near byte expiry the existing byte clock
may wake the reader sooner. Each attempt still proves the entire selected
range under the existing integrity and expiry rules. A sufficiently slow or
oversized scrub can still expire and must be reported.

For a current PAPER observation with a previously acknowledged baseline,
an outstanding review of historical events alone may coexist with green
current health. Keep all events, review status and the explicit acknowledgement
control. Active failures, warnings, missed opening windows, missing review
evidence and expired observations retain their current presentation rules.

## Reopening the installed dashboard

The service worker paints a local dashboard layout on launch. The page can
restore one bounded, text-only overview from this browser's origin storage.
Save the rendered plan, run, account and strategy card summaries after a
current document or snapshot passes its normal freshness checks. Retain the
observation time, omit relative countdowns and keep the source dates on the
cards. The launch view labels every restored value as last known. It has no
financial controls, acknowledgement token, or current health verdict.
Empty or unavailable storage gives the same layout with empty placeholders.
The existing foreground controller takes over once a fresh response arrives.

For the local post-trade handoff, the only approved browser identity change is
the exact installed worker to the qualified successor worker embedding this
launch view. Compare both worker hashes and every other canonical proof field.
The push event handlers, subscriptions and financial authority keep their
existing identities.

Paired reads reproduced brief strict-health failures while both dashboard
routes returned current content. A recorded account valuation or an automation
lease returning to its parked state can commit seconds before the verifier
publishes the next signed snapshot. For a still-valid display with only PAPER
changed and no active warning, the health endpoint can briefly wait and read
the successor. Coalesce simultaneous waits and accept only a fully current
strict observation. All other failures take the immediate reporting path.
The browser routes continue serving independently. Account only once for work
already performed inside the HTML request when checking its original deadline.

Live verification also reproduced a changed PAPER valuation with a pending
historical review and no current warnings. Use the authenticated review and
current conditions to decide whether to await the next publication. A review
label alone cannot distinguish this case. Under an independently revalidated
PAPER display, historical review has the same presentation as on the strict
snapshot. Partial displays can await publication with their existing expiry;
only a genuinely current read can produce successful machine readiness.

The same historical-review rule applies when SHADOW alone, or SHADOW and
PAPER together, renew before the next full snapshot. This includes a saved
plan waiting for the open and a completed run waiting for the next decision.
Use the existing complete-receipt-handoff proof, which requires a current
display, every changed financial row revalidated, and an unexpired original
deadline. When the current checks pass and the outstanding review concerns
history after an acknowledged baseline, keep the healthy headline and show
that review separately. Acknowledgement still requires a strict snapshot.
