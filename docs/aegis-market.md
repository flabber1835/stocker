# Aegis Max market inputs

The daily research job verifies the reviewed v7 archive before calling
`aegis_market.seed(rows)` with a CSV reader for `inputs/benchmark-raw.csv`.
Use the final 20 consecutive `spy_level` values, final raw `spy_ohlc` (close)
and `bil_close`. On December 24, 2026 these end at 8.439487757524365,
740.23 and 91.32. Keep the longer drawdown window in the existing controller.
Replay new observations in XNYS order. A retry starts from the same preceding
state and the retained data. Corrections require an explicit new replay.

## Equity coverage and action continuity

Before advancing any book, require a current positive-volume mark for every
still-eligible stock with 126 consecutive prior signal closes, a prior raw
close of at least $1, at least $5 million of turnover on the prior session
and at least $400 million across the prior 20 sessions. These are the
existing ranking thresholds applied to known data before today's marks.
The rule also protects challengers outside the prior leader and portfolio
sets. Missing marks in sparse or incomplete histories continue to break
the window. An eligibility gap starts a fresh window. Holdings, queued
entries and prior leaders retain their stricter mandatory quote checks.
Review a halted liquid stock or incomplete feed before accepting the close.

For a tracked listing, require the action family's economic date whenever
the family specifies one. A processing date cannot replace a missing
ex-date or effective date. Check every maturing watch against the current
capture, including notices already missing at the previous close. An
unmatched term blocks a required name and breaks price and turnover
continuity for an unrequired one. The retained fingerprints do not encode
a separately readable action class, so a missing term cannot be assumed
to be cash only. Preserve the existing watch format and frozen boundary.

## First-time listing identity

Keep a new UUID unresolved until a reviewed release carries dated issuer
evidence. The initial release has no additions. For a later addition retain
the canonical review bytes and independently pin their SHA-256 in the reviewed
release. Bind the effective session to the exact native observation digest,
listing UUID, ticker, venue, OpenFIGI classification and both FIGIs. Use the
retained SEC snapshot and the shared issuer resolver at the native capture
timestamp. The snapshot must fall within the listing's continuous eligibility
period, be current at capture and corroborate the stated CIK. Preserve the
unpadded v7 CIK representation for issuer grouping.

Only an unresolved UUID-based identity can receive this evidence. Persist the
review digest with the issuer through replay and eligibility gaps. Never load
the current SEC directory to resolve an earlier day, overwrite a known issuer,
derive a CUSIP or edit a committed checkpoint. Preserve uninterrupted prices
for a still-eligible listing. Restart its price window after any eligibility gap.

## Fund observations

The Testudo collector stores raw BIL open and close in `prices.equities["BIL"]`
and two all-adjusted SPY closes in `prices.spy`. The latter cannot reproduce
the reviewed SPY series. Require a separate dated raw SPY close. Check both
funds' preceding raw closes against the saved state before advancing. Resolve both
funds' cash per share on the ex-date from checked corporate actions. Supply
explicit zeros for confirmed no-cash days and a BIL share multiplier of one
unless a split is confirmed. The acquisition step must stop on unsupported
actions including SPY splits, conflicting terms or unavailable evidence.

For one new close, append the prior SPY level multiplied by
`(raw close + ex-cash) / prior raw close`. The 20-session return is the new
level divided by the oldest retained level minus one. Compute volatility as
the sample standard deviation of the most recent five simple returns divided
by the sample standard deviation of the last 20, minus one. Refuse a zero
denominator. BIL overnight growth is `share multiplier * (raw open + ex-cash)
/ prior raw close` and intraday growth is `raw close / raw open`.

## Treasury warning

Use the Treasury [daily par yield curve CSV](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&page&_format=csv).
Replace both year parameters and retain each year's bytes with the close.
The original research archive keeps the annual files under
`we-h/work/signals/UST{year}.csv` and the source digests in `sources.csv`.
Treasury observations are separate from the Alpaca collector. Source dates
are observation dates. The two-session lag is a strategy assumption and
does not establish a historical publication timestamp.

Parse `Date` and `2 Yr` in percent using exact basis points (4.85 becomes 485).
For close i use the latest observation on or before XNYS session i−2 and
subtract the latest on or before i−128. Set the warning at a rise of at
least 75 basis points. Both observation dates and the difference accompany
the result. The only XNYS-open gaps in the reviewed 2016–2026 data are
Columbus Day and Veterans Day (including Monday observance). On these dates
accept the preceding business day's rate. Stop on other missing endpoints
for review. On December 24, 2026 the December 22 and June 24 yields gave
485 − 411 = 74 basis points, one short of a warning.

`advance(state, observation, treasury)` is a pure calculation. The caller
owns provenance, verified storage and atomic advancement with the books and
controller. The market calculation cannot contact a broker or place orders.
