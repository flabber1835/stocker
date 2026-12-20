# Caesar’s Palace

Use this title on both displays and in notifications. Stocker remains the
internal name. The owner uses Snowball for balances and broker positions.
The primary display shows the Wealth Core book, with its next decisions
beside each slot, then the confirmed trading journal. Never load Alpaca
balances, credentials or positions into this display. Read journal records
from the local execution journal. Never substitute intent for a fill.

The version 2 object at /view.json has five fields. observed is the UTC time
of the observation. plan contains the close and opening ISO session dates,
a fractional target as a decimal string and 20 ordered slots. A null plan
means unavailable. Slots use display numbers 01 to 20 for canonical indices
0 to 19. Each carries number, symbol, shares, exit, entry and cooldown.
Current holdings and model quantities remain visible on exits. An entry
ticker belongs to the displayed plan, never to current holdings. Label
slot decisions with their planned opening date. Keep that date through
the session until a later plan replaces it, even if all slots stay the
same or confirmed fills already appear in the journal. Show remaining
cooldown in trading sessions. No action is a dash. Do not rank or choose a
security here. Keep fractional shares compact on phones. A dotted underline
opens the exact quantity when the display would otherwise need to round it.
Keep the exact quantity open when the table has not changed. This affects
the presentation only. fills contains confirmed journal entries with an opaque event
id, day, side, symbol and decimal shares, or null for unavailable. health is
a list of named checks, each with an ok boolean and short detail.

The mobile theme owns its colors and font in `rebuild/mobile/theme.css`.
Use the full RGB palette with a blue screen, cyan headings, black tables
and yellow labels. Pair red and green with explicit action text. Preserve
the session date on planned actions and show confirmed trades separately.
The app uses real text, including when a quantity expands or the font fails
to load. Keep the layout in `mobile.css` and leave the standalone report's
`dashboard.css` self-contained. See the [local font installation](rebuild-private-display.md#local-font).

No broker or execution controls. While visible, refresh each
minute and on return. Show local time and hide stale or invalid snapshots
even during an outstanding request. Allow 30 seconds of clock drift and
expire at 15 minutes. During a page visit remember the latest accepted
observation time. Hide a report that moves backward even within that
15-minute window and warn until a current report catches up. Never
cache financial responses. A checkout, build
or test does not deploy or activate the system.
