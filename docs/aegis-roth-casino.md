# Roth dashboard entry and result

This presentation change builds on the [held dashboard](aegis-roth-corona.md).
Keep its status line, market calendar, account evidence, inline assets,
Home Screen welcome, navigation and access rules. The countdown now says
“Casino opens in” or “Casino closes in” on both initial render and refresh.
The times remain exchange times.

## Two gestures

The existing logo button still says “Click to enter”. Keep the installed
app permission request on that first trusted gesture. On a fresh dashboard,
even if the result is unavailable, show five stationary mixed symbols
and “Click to start”. These decorations carry no information about the
account. A refresh on this
screen keeps the machine ready without revealing a number or playing sound.

On the second gesture, check the latest session again and start the existing
right-to-left reveal. Fill unused places with random temporary digits.
Clear them one at a time from the right before stopping the sign. Display
rounded zero as green +0 with three bells. Preserve the distinction between
no change and a move that rounds to zero in the spoken description.
Keep the loss buzzer, positive cues, reduced motion, final time label
and click-to-return action. Leave the area below the spinning reels empty.

## Interruption and recovery

Every cold launch, return from the app selector and restoration from the
back-forward cache starts at the Caesar logo. When the document goes into
the background, cancel the reveal and queued sounds, clear any ticker
selection, collapse the details and discard the visible reading. Require a
fresh response before displaying the dashboard again. A page can emit
both visibility and page lifecycle events for one departure. Reset once.
Focus changes alone, including an in-place permission dialog, leave an
otherwise visible screen alone.

Use the start gesture for Web Audio. Dispose of interrupted or stale audio
and create a fresh context on the next start. A delayed resume must still
belong to this spin and its current, visible evidence. Never restart sound
on a poll, resume from the background or restoration of a cached page.
Audio failure must not stop the visual result. Hide stale data immediately.
The second gesture shows “Unavailable” if the session cannot be verified.
A screen waiting for the second gesture remains at that step when the
dashboard refreshes while visible. An already requested result can
refresh silently in place.

Test both gestures, changes of session, a last-moment expiry, sign timing,
idle state on refresh, three bells at zero, the loss cue and interruption
with synthetic audio contexts. Check layout with narrow screens.
