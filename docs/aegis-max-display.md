# Aegis Max private display

For optional, separate device enrollment and the passive Linux heartbeat
see [Aegis Max private notifications](aegis-max-notifications.md).
The dashboard uses push_ui.mjs, push_worker.js, max_push.mjs, max_queue.mjs,
max_events.mjs and the source copy of mobile/push.mjs. Only the first two
are public browser modules. Keep all sender and queue state private.

## Full-screen suspension warning

Show **Trading suspended** and **Contact Mipsu** over the entire viewport on
an explicit PAPER hold from a current, authenticated Linux heartbeat. The
automatic incident and operator hold have identical presentation. A late
close, pending plan, failed display, portfolio warning or stale heartbeat
alone must never create a suspension. Observe the markers by presence only.
If another scheduled check cannot be assessed while a marker is present,
report the hold and a check failure without exposing diagnostic content.

Keep the warning independent of push enrollment, the model, broker preview
and artwork. Keep polling while the warning is open. A details button
reveals the read-only dashboard with a persistent warning and a way back.
Hide proposals during a hold and reject pre-clear proposals afterwards.
There is no approval, trading or restart control. Existing orders may fill.

Only a newer valid heartbeat reporting no hold can clear a witnessed stop.
On lost monitoring show the last known suspension with an explicit current
status unavailable message. Retain only the last confirmed hold timestamp
in this tab's session storage when available, never model or account data.
Recheck freshness on resume. Keep the four-minute heartbeat expiry, generic
push payloads, no-store responses and the existing authenticated endpoints.
Install matching HTML, CSS and browser modules and reload open tabs.

## PAPER account and next opening

This revision replaces the model-only trade table. The corona and risk signal
still describe the model. The first table lists the verified PAPER preview for
the next trading session, including the defensive sleeve. Show proposed buys
in dollars and sells in shares. Conditional purchases depend on proceeds.
The separate holdings and transaction tables are sourced only from the
dedicated PAPER account. Never publish research activity as account history.
Use the mandate's first session as the lower bound for fills. A successful
read of an empty journal and empty account is different from unavailable data.
Only a hard close gate should label a close blocked. Show counts of pending
events separately. A warning from the Treasury signal does not block a close.

Keep the server and model projector credential-free. Use a separately scheduled,
read-only observer under the isolated Testudo user. It may use verified planning
code, read the PAPER journal and request data by GET only. It cannot submit an
order or write an approval. Keep it away from the opening and recovery windows.
Pass only an atomic, bounded, sanitized snapshot to the model projector. Bind
it to the mandate, reviewed close, lineage and next opening. On a mismatch or
an old reading show the account data as unavailable. Never revive a stale plan.
Do not modify either trading or model history, the timers that order and
recover, the benchmark, or Rebuild. The account is dedicated to this strategy.
Positions come from Alpaca PAPER. The fill list represents up to 60 recent
executions since the first mandated session in New York, including partial
fills separately. Never infer missing broker history from a change in shares.

On a weekend or holiday strictly between an accepted close and the
next exchange session, the private observer can rebuild a fresh preview.
Verify the exchange calendar, broker clock, actual observation date, prior
receipts and all intervening activity. Preserve the ordinary expiration,
hold and lineage checks. This read-only path confers no order authority
and does not change the trading schedule.

The opening and recovery reports include a pending payment count and
the earliest contractual due date while receivables remain. An upcoming
or same-day payment is informational. A verified opening with a past-due
payment, or a payment proof failure, raises the existing corporate-action
signal. Evaluate lateness against the verified opening date so that a
calendar rollover alone cannot manufacture a missed credit. Preserve the
public heartbeat and dashboard formats.

## Projection

After a conversion, two strategy lots can share a security. Keep both
slots and each slot's own proposed action. Aggregate quantities only for
the activity cursor. Suppress ambiguous activity when either side has
multiple lots in that security or a replaced listing has disappeared.
Keep that activity cursor and any gaps strictly in the private cache. Verify the
cached quantities against that session's journal before extending it.
Leave the voting geometry, timing and execution records untouched.

The isolated Testudo user reads the reviewed v7 archive once to seed a
private display cache. Take the 60 voting helpers in launch order for each
of the last 16 closes. Carry their opening gaps and the warming helpers
through the December 24 boundary. Verify per-session warning counts using
the unrounded sum of the last five opening gaps below -2%. Keep these
counts independent of the color scale. On subsequent runs follow
the accepted daily lineage, compare each ballot, verify the checkpoint
hash and require agreement with published status. Never advance or repair
the ledger. Show the actual close date, mark delayed updates, and refuse
invalid data. Refresh independently of phone requests and publish only a
complete, sanitized JSON projection by atomic rename.

Skip the refresh during a cold switch. On Linux take a nonblocking shared
lock on the same installation directory that the switch locks exclusively.
Check for `max-switch.pending` before reading the model and again before
each publication. A pending switch leaves the previous check time unchanged.
Use the daily ATTENTION marker or a conflicting resize for close review.
Count advisory input warnings separately. Keep warning details private
and preserve the helper votes, risk indicators and target.

Source the initial risk indicators from the reviewed K60 flags and retain
the last 20 gated observations. For each accepted close verify that the
peer warning is active exactly when this window includes a gate. Verify
the rates flag against the recorded Treasury change of at least 75 basis
points, and require the combined warning to agree with either signal.
A visible count of zero can coincide with a peer latch or a rate alert.
Treat missing fields and inconsistency as unavailable data.

Validate the main shadow book's twenty slots separately from the account.
The preview uses the installed PAPER formation and continuation calculations
and rechecks authority, inventory and the market clock. A purchase dependent
on sales can show a cap. A band allocation depending on actual proceeds stays
unsized until those proceeds are known. A simultaneous positive target
change and band require review. The preview cannot approve, submit or
reconcile an order. The scheduled opening still performs its own checks.

## Presentation and serving

Start the portrait with the existing corona, about ten percent smaller.
Center the Caesar’s Palace mark in the opening above two equally small lines,
“Trading enabled” (or disabled or unavailable) and “Exposure: 55%”, using
the actual accepted model target in gold. Tap the center or activate it
with the keyboard to pause or resume the animation. Omit the
market caption, clock face, date labels and date selection. Keep the
model date in the operational readout below the holdings.

Preserve the light pattern across all 16 closes. The latest close sits at
the top. Map the history clockwise from oldest to latest over 322.5 degrees
by elapsed UTC calendar days. Use the nearest endpoint in the remaining arc.

Draw the star field and flowing light locally in the browser using Canvas 2D.
Each of the 60 strands follows one helper lane across the whole history.
Preserve continuing helper identities across rotation using the first helper
index. Interpolate scores only for painting light between closes.

Choose the dominant hue from the last three accepted closes. For each,
average the 60 projected five-gap scores. Weight the latest mean 60%,
the previous mean 30% and the oldest mean 10%, independent of weekends
and holidays. Map the weighted score continuously from calm blue through
violet near zero to intense red at −2% and below. Use the same hue for
the strands, plumes, rays, dust and glow. Keep the 16-close pattern in
the shape and brightness. Avoid clipping the brightest strands to a flat
color by adding light to the highlights.

Make flares stronger and longer when the latest mean falls below the
oldest of the three and quieter when it rises. Bound the effect at a
one-percentage-point change in either direction. A flat trend leaves the
flare strength unchanged. This is display only. It cannot change the
published warning counts, risk flags, exposure or trading status. Use
the verified warning count for exact totals.
Motion changes brightness and shape without advancing dates. Pause when offscreen
or hidden and start still for reduced motion. No image service or language
model participates in rendering. If the browser cannot draw the portrait,
hide it and keep the independent model readout, PAPER tables and alerts
available. Retry the artwork on the next update.

Keep the independent risk notice separate from the trading status.
Keep the five-column grid below the corona and the
PAPER designation in the operational readout and account tables.

The trading status describes the monitored PAPER schedule. Show enabled only
on a current, issue-free heartbeat that verifies the enabled timers and
absence of a hold. Show disabled for a confirmed hold. Treat other faults,
unavailable monitoring and stale evidence as unavailable. Do not infer this
status from exposure, the research-only trading flag, device enrollment or
market alerts. A close review or late close must suppress any enabled label.
This is a read-only indicator, never a switch or assurance of execution.
Keep operational issues and delayed close notices visible above the art.

Show occupied Core model slots and cooldowns in slot order, including
pending exits and separate lots. Omit planned entries and ordinary
vacancies. Show each cooldown as a noninteractive tile with the remaining
trading days from the projection. Display only the number in the ticker
typeface and size. Provide the cooldown meaning and units to screen
readers. Never decrement it by wall time.
Start each row at the left edge, including an incomplete final row.
Keep the grid distinct from actual PAPER positions and fills.

Selecting a symbol highlights its tile and displays its local company
name, falling back to the symbol. Only following that link opens the
symbol’s Yahoo Finance quote in a new tab without a referrer or opener.
Use a hyphen for a share class separator and the ordinary quote URL.
Clear the selection upon following the link so the default grid heading
is back on return. Do not fetch or preload quotes.

Allow the portrait panel to scroll away to give the tables the full screen.
Retain the model date, target, helper warning count, peer flag, rate flag,
combined alert, projection check time and separate PAPER observation time
above the tables. Expire proposals and pre-open balances at 09:30 New
York time on the scheduled opening day. Wait for a post-open broker reading.
Flag a delayed close from 17:20 even if the projector continues to run.

Use the [private display](rebuild-private-display.md) trust boundary, a
separate least-privilege Windows Node process on 127.0.0.1 port 8186 and
an owner-only Tailscale Serve HTTPS origin on port 8444. Allow only an
explicit list of static resources and the validated projection. Keep the
C64 font, owner identity, name directory settings, and all data off Git.
Reuse Paper's local font, theme and optional bulk company directory. Only an
explicit quote link activation may send the selected symbol to Yahoo
Finance. Keep the rest of the model private. Never use Funnel.
Losing this display must have no effect on research, Paper, or execution.

## Host setup and checks

Run `python -IB -m unittest discover -s rebuild/aegis_display` on Linux and
`node --test rebuild/aegis_display/*.test.mjs` from the release root.
The optional font test checks the same digest as Paper. Keep the private
font beside `rebuild/mobile/theme.css` with its original filename.

On the isolated research host stage project.py, paper_view.py, broker_report.py,
opening_report.py and paper_snapshot.py under `~/testudo/display/<revision>/`.
Render the observer units with `paper_timer.units(display, revision, pin, app)`
using the display commit, installed PAPER revision, mandate SHA256 and PAPER
application SHA256. Verify both releases and the rendered bytes before
enabling the observer. Repin when upgrading or replacing the PAPER release.
Use the dedicated Testudo user and a private Linux display directory.

On each observation the reader's service requests `stocker-rc1-db.service`
with `Wants=` and waits for its startup attempt with `After=`. Ordering alone
left PostgreSQL stopped after a restart until another job requested it.
The existing private database unit validates the release and waits for
PostgreSQL readiness. If startup fails, the reader must still run its
normal failure path so it can invalidate the old snapshot and report the
failure. A hard `Requires=` combined with `After=` would skip that path.
Keep the read-only database checks, switch fence and reserved windows.
No order worker is a dependency. Leave the database's boot policy and
the observation schedule unchanged. For maintenance that requires a
stopped database, pause the reader timer and drain any active observation
first. Service conditions alone do not prevent dependency startup.

The observer writes only the replaceable paper.json there. It runs at
minutes 07 and 37 New York time, except for 09:07, 09:57, 10:17 and 10:37
in the two opening hours. It skips protected windows, including delayed
starts. The next projector cycle picks up the result. The preview can be
pending on non-session days. A stale or mismatched observation suppresses
account data independently of the model. Keep credentials out of all units.

In the private `~/testudo/display/paths.env`
set PROJECTOR to the absolute project.py path and DESTINATION to the
absolute WSL path of a separate Windows view.json. Use a directory
restricted to the owner and system administrators. Install the two observer
units and two projection units in the Testudo user's systemd directory.
Reload and run the observer then projector before enabling their timers.
The projector checks the accepted tip
every ten minutes. After 45 minutes without a refresh the display service
rejects the file. A late close or research alert is flagged separately.
The private projection cache must stay on Linux. It contains the
boundary data and latest position identifiers.

Stage the web files with the sibling mobile theme.css, mobile.css,
forum.svg, names.mjs and font. Include `readout.mjs`, `calendar.mjs`,
`corona.mjs`, `motion.mjs` and `holdings.mjs` alongside the
app and notification modules. Set STOCKER_MOBILE_ORIGIN to the new tailnet URL,
STOCKER_MOBILE_LOGIN to the same operator as Paper and STOCKER_MOBILE_VIEW
to the Windows view.json path. Keep the optional SEC contact private.
Start Node 24 with its permission model restricted to read the display
release, its environment file and view. For enabled notifications add
only the separate files and queue permissions in the linked runbook.
Verify a request without the
forwarded identity fails before adding the dedicated Serve proxy. Check
the phone over the private network and verify Paper's route still works.

## Updating an existing private display

1. Stage the matching projector and web release separately. Retain the
   current private files, task settings and prior release for rollback.
   Keep credential material, the existing owner-only settings and the
   local font outside the source tree.
2. Pause only the display timers and wait for any running observation or projection to
   finish. With the matching accepted model revision installed, run the
   staged projector with the same read-only model root and **separate**
   private cache and candidate view paths. It rebuilds the display cache
   on a schema or seed change. It refuses a mismatched model identity.
   Verify session, target, flags, ballots, and holdings against the
   accepted close. Validate the candidate with the matching server's
   `validView` before switching. A new server rejects the old JSON schema.
3. Stop only the dedicated Aegis Max display process. Switch its web
   files, projector path and validated projection together. Keep the
   Windows task's read permissions confined to this release, settings
   and view. Start the display service once, check its result, then
   restart the dedicated Node task and timer. Preserve both private
   HTTPS routes and the separate Paper service.
4. Verify denial without the owner identity, the authenticated view and
   all module requests. Reload existing phone tabs for the new script.
   Revert the display files and settings together only if they match the
   installed model. Otherwise keep the display unavailable pending repair.

To retire only this display, remove the Serve handler on 8444, stop its
Windows process and disable its startup entry. Disable the
`aegis-max-display.timer` and `aegis-max-display-paper.timer` user units. Leave the daily research timer, the
research ledger, the Paper service and all other Serve routes in place.
