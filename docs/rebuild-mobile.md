# Caesar’s Palace

Use this title for both displays, the installed mobile app and its alerts.
Stocker remains the internal software and service name. Identify actual
positions and balances by Alpaca and the model by Wealth Core. Show
simulation on the local simulation report. Show the effective day on targets
and date the holdings at the close. Remove repeated captions and manual
refresh. While visible the app polls once per minute, and immediately when
the user returns. Show the observation in the viewer's local time.

Use a separate, read-only phone and TV view. It has no order buttons, broker
connection or access to the planning and execution databases. The nightly
local dashboard remains usable on its own. The mobile page reuses its theme
at /theme.css and owns its presentation in mobile.css. Neither stylesheet
is a trading input. Keep the view, publisher, private transport and optional
notifications independently testable.

A local publisher supplies a compact version 1 snapshot at /view.json.
Use UTC ISO timestamps for observed, ISO session dates for the strategy,
and decimal strings for dollar values and share quantities. Account contains
equity, cash and positions (symbol, shares and value). Plan contains the close,
opening, fractional target, simulated holdings and proposed changes. The
health list contains named checks with an ok boolean and a short explanation.
Fills contain a stable event identifier, date, side, symbol and shares.
Only confirmed outcomes belong in fills. Never include a raw broker response,
account identifier, database address or credential. Missing account or plan
data must be explicit. Never substitute a model balance for a broker balance.

Show the observation time. Remove old numbers on a failed refresh, clock
anomaly or snapshot older than 15 minutes. Refresh only while visible and
resume on return. The countdown to expiry also runs while an HTTP request
is pending. An installed app never caches a financial response. A successful
refresh cannot authorize execution. Nothing is installed on the Dell by a
checkout, a build or a test.
