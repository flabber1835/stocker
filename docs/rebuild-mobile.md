# Caesar’s Palace

Use this title on both displays and in notifications. Stocker remains the
internal name. The owner uses Snowball for balances and broker positions.
The primary display shows the Wealth Core book, with its next decisions
beside each slot, then the confirmed trading journal. Never load Alpaca
balances, credentials or positions into this display. Read journal records
from the local execution journal. Never substitute intent for a fill.

The version 2 object at /view.json retains its five required fields. observed is the UTC time
of the observation. plan contains the close and opening ISO session dates,
a fractional target as a decimal string and 20 ordered slots. A null plan
means unavailable. Slots carry numbers 1 to 20 for canonical indices
0 to 19. Each carries number, symbol, shares, exit, entry and cooldown.
Numbers and model quantities stay in the snapshot only. On exits,
the screen keeps the current holding visible. An entry
ticker belongs to the displayed plan, never to current holdings. Label
slot decisions with their planned opening date in System checks. Keep that date through
the session until a later plan replaces it, even if all slots stay the
same or confirmed fills already appear in the journal. Show remaining
cooldown in trading sessions. Do not rank or choose a security here.
Keep fractional journal shares compact on phones. A dotted underline
opens the exact quantity when the display would otherwise need to round it.
Keep the exact quantity open when the table has not changed. This affects
the presentation only. fills contains confirmed journal entries with an opaque event
id, day, side, symbol and decimal shares, or null for unavailable. health is
a list of named checks, each with an ok boolean and short detail.

The mobile theme owns its colors and font in `rebuild/mobile/theme.css`.
Use the Roman Forum character artwork, a plain light blue border and
company names, dark blue screen, white tickers and one type size. Use
yellow for headings and the selected exposure. Pair red and green with
explicit action text. Preserve
the session date on planned actions and show confirmed trades separately.
The app uses real text, including when a quantity expands or the font fails
to load. Keep the layout in `mobile.css` and leave the standalone report's
`dashboard.css` self-contained. See the [local font installation](rebuild-private-display.md#local-font).

Show the plan target at 0%, 55% or 100%. These are read-only indicators.
Select none without a plan. Count down to the exchange's next opening using
the optional UTC nextOpen value, including before the first publication.
Hide elapsed countdowns. If the next opening is for a different session
or unknown, show the plan date instead. Keep the plan session and observation time in
System checks. Keep warnings visible above the list.

Show TICKER and TRADE above the twenty ordered rows. Use OPEN for a
planned entry and CLOSE for an exit. For continuing positions compare
target with the approved plan's previous exposure. Use ADD on an increase,
TRIM on a decrease and HOLD when unchanged. These are Wealth Core plan
directions. They cannot predict account quantities or confirm executions.
Use a dash if previous is absent on older reports. Mark a cooling slot
with ----, remaining sessions and COOL. Distinguish idle cash from cooling.
Never fill gaps with example positions.

No broker or execution controls. While visible, refresh each
minute and on return. Show local time and hide stale or invalid snapshots
even during an outstanding request. Allow 30 seconds of clock drift and
expire at 15 minutes. During a page visit remember the latest accepted
observation time. Hide a report that moves backward even within that
15-minute window and warn until a current report catches up. Never
cache financial responses. A checkout, build
or test does not deploy or activate the system.
