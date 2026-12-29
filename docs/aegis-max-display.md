# Aegis Max private display

Publish a separate, read-only research display for the installed Aegis Max
daily continuation. Keep the current Paper display, its hostname and port
mapping, and all trading and collection tasks untouched. The display never
writes into a model directory. No account data, database access, order
interface or trading credentials are needed.

## Projection

After a conversion, two strategy lots can share a security. Keep both
slots and each slot's own proposed action. Aggregate quantities only for
the activity cursor. Suppress ambiguous activity when either side has
multiple lots in that security or a replaced listing has disappeared.
Report any omitted changes with the existing activity gap. Verify the
cached quantities against that session's journal before extending it.
Leave the voting geometry, timing and execution records untouched.

The isolated Testudo user reads the reviewed v7 archive once to seed a
private display cache. Take the 60 voting helpers in launch order for each
of the last 16 closes. Carry their opening gaps and the warming helpers
through the December 24 boundary. Verify per-session warning counts using
the unrounded sum of the last five opening gaps below -2%. Keep near
threshold amber below -1.5% for display only. On subsequent runs follow
the accepted daily lineage, compare each ballot, verify the checkpoint
hash and require agreement with published status. Never advance or repair
the ledger. Show the actual close date, mark delayed updates, and refuse
invalid data. Refresh independently of phone requests and publish only a
complete, sanitized JSON projection by atomic rename.

Skip the refresh during a cold switch. On Linux take a nonblocking shared
lock on the same installation directory that the switch locks exclusively.
Check for `max-switch.pending` before reading the model and again before
each publication. A pending switch leaves the previous check time unchanged.
Use the existing attention flag when the accepted checkpoint contains
input warnings, including announced actions needing review. Keep warning
details private and preserve the helper votes, risk indicators and target.

Source the initial risk indicators from the reviewed K60 flags and retain
the last 20 gated observations. For each accepted close verify that the
peer warning is active exactly when this window includes a gate. Verify
the rates flag against the recorded Treasury change of at least 75 basis
points, and require the combined warning to agree with either signal.
A visible count of zero can coincide with a peer latch or a rate alert.
Treat missing fields and inconsistency as unavailable data.

Use the main shadow book's twenty slots and show open, close, cooldown and
exposure change indications like Paper. Show variable next-open targets.
If the model has queued a band rebalance at unchanged positive exposure,
show its above-mean trims and below-mean additions. These are model
directions only. Additions depend on sale proceeds. If a positive target
change coincides with a band, flag review and withhold conflicting actions
because the preview cannot combine them.
For a band at unchanged positive exposure also flag the need to check a
first allocation, which has no previous broker exposure to compare.
Recent activity describes modeled changes in held quantities. Keep these
separate from broker fills. Prefer an unavailable label to inventing a
security name or a trade. The tables and hub always represent the latest
accepted close.

## Presentation and serving

Keep the passive 60 by 8 disc pinned above the Paper tables. Use the last
eight closes in chronological order from hub to rim. The outermost ring
is the latest accepted close. Show its date and warning count in the hub.
Rotate once a minute at constant speed. Time only changes the viewing
angle. A newly accepted close moves every earlier session one ring inward.
Frame the rim close to the screen edges. Allow for the highest block
through a full revolution so the camera stays still as warnings rotate.
No history playback or touch, mouse, or keyboard controls on the disc.
Pause when hidden and respect reduced motion.

Keep the model date, target, helper warning count, peer flag, rate flag,
combined alert, projection check time and PAPER unverified label pinned
with the disc. The check time indicates when the projector verified the
ledger. It says nothing about broker activity. Show the dated model plan
as prior from 09:30 New York time on its scheduled opening day. Flag a
delayed close from 17:20 that day even if the projector continues to run.
The dashboard has no visibility into actual PAPER inventory, fills,
execution mandates or holds. Check those independently in the account
and execution records.

Use the [private display](rebuild-private-display.md) trust boundary, a
separate least-privilege Windows Node process on 127.0.0.1 port 8186 and
an owner-only Tailscale Serve HTTPS origin on port 8444. Allow only an
explicit list of static resources and the validated projection. Keep the
C64 font, owner identity, name directory settings, and all data off Git.
Reuse Paper's local font, theme and optional bulk company directory. Never
send displayed symbols to a third party or expose the site via Funnel.
Losing this display must have no effect on research, Paper, or execution.

## Host setup and checks

Run `python -IB rebuild/aegis_display/test_project.py` and
`node --test rebuild/aegis_display/*.test.mjs` from the release root.
The optional font test checks the same digest as Paper. Keep the private
font beside `rebuild/mobile/theme.css` with its original filename.

On the isolated research host stage the reviewed projector under
`~/testudo/display/<revision>/`. In the private `~/testudo/display/paths.env`
set PROJECTOR to the absolute project.py path and DESTINATION to the
absolute WSL path of a separate Windows view.json. Use a directory
restricted to the owner and system administrators. Install only the two
aegis-max-display units in the Testudo user's systemd directory, reload,
start the service once and enable the timer. It checks the accepted tip
every ten minutes. After 45 minutes without a refresh the display service
rejects the file. A late close or research alert is flagged separately.
The private projection cache must stay on Linux. It contains the
boundary data and latest position identifiers.

Stage the web files with the sibling mobile theme.css, mobile.css,
names.mjs and font. Include `readout.mjs` alongside the other display
modules. Set STOCKER_MOBILE_ORIGIN to the new tailnet URL,
STOCKER_MOBILE_LOGIN to the same operator as Paper and STOCKER_MOBILE_VIEW
to the Windows view.json path. Keep the optional SEC contact private.
Start Node 24 with its permission model restricted to read the display
release, its environment file and view only. Verify a request without the
forwarded identity fails before adding the dedicated Serve proxy. Check
the phone over the private network and verify Paper's route still works.

The initial activity covers the last 30 sessions. Retain up to 60 changes
thereafter. Omit changes on ambiguous corporate-action days and uncertain
resizes or exits when no previous security mapping is available. Mark the
history partial and show the latest omission date, including after a
restart. Clear the warning once all 60 retained rows are newer than the
last gap. A missing change is never evidence of a missing broker order.

## Updating an existing private display

1. Stage the matching projector and web release separately. Retain the
   current private files, task settings and prior release for rollback.
   Keep credential material, the existing owner-only settings and the
   local font outside the source tree.
2. Pause only the display timer and wait for any running projection to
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
`aegis-max-display.timer` user unit. Leave the daily research timer, the
research ledger, the Paper service and all other Serve routes in place.
