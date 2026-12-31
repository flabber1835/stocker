# Release 5.9 held Roth session result

This is a read-only input for the owner dashboard. It has no role in model
generation, order sizing, funding, readiness decisions or trading. The live
account stays held. No PAPER, modeled, sample or previous displayed amount
can substitute for missing data. Apply the [5.6 identity and guest
boundary](aegis-roth-observation.md) to a separate, explicitly authorized
reader. The guest receives a protected key pair, the independently confirmed
Roth number including any leading zeros and only a UTC millisecond deadline
at most 150 seconds ahead. Never pass them to the browser or write them,
responses, exceptions or intermediate account values to logs.

## Evidence for one result

* Use certificate-verified direct HTTPS GET on `api.alpaca.markets` only.
  Request [the account](https://docs.alpaca.markets/us/reference/getaccount-1)
  first and last. Require the exact owner-approved number and same canonical
  account UUID and reject conflicting subtype, currency, restrictions or
  pending transfer evidence. Never derive the Roth designation from funds.
  Use fixed endpoints, headers, bounds and timeouts. Do not follow redirects,
  use proxies, retry or page through ambiguous results.
* Use the same pinned XNYS calendar as the closing engine. During regular
  hours use this session. From the closing bell until the next regular open,
  including weekends, holidays and early closes, use the last completed
  regular session. Recheck the clock and session after reading.
* Request [portfolio history](https://docs.alpaca.markets/us/reference/getaccountportfoliohistory-1)
  at 1Min with explicit UTC start and end, `market_hours`, daily P&L reset
  and all cash flows. Require a contiguous matching grid starting at the
  open. Intraday use the last broker timestamp, less than six minutes old.
  For completed sessions prefer the point labeled with the exact close,
  as in Alpaca's [intraday example](https://github.com/alpacahq/alpaca-mcp-server/blob/main/src/alpaca_mcp_server/specs/trading-api.json).
  The schema also defines [left-labeled windows and end-of-window equity](https://github.com/alpacahq/alpaca-py/blob/master/alpaca/trading/models.py).
  Accept the last full minute ending at the close only when a separate
  1D history response corroborates both previous and final marks exactly.
  Require two matching XNYS labels, either both exact closing times or both
  next-midnight UTC labels as in Alpaca's daily examples, never in the future.
  Never infer a close from a nearby minute or current equity after hours.
* Compute the change from the broker's positive previous-session closing
  equity (`base_value` with the correct `base_value_asof`) to the last
  regular-session equity. During market hours also check the account's
  [prior closing equity](https://docs.alpaca.markets/us/docs/account-plans).
  If the as-of date is omitted, require that independent account field during
  market hours or the corroborating 1D pair after hours. Never accept a
  contradictory date. Require agreement with the broker's dollar change
  to the cent. Use decimal arithmetic and round to cents with half-even rounding.
  Missing prior valuation, gaps, conflicting evidence or null marks mean
  unavailable, including for a newly funded account with no prior close.
* Independently check [non-trade activities](https://docs.alpaca.markets/us/reference/getaccountactivities-2)
  created since just before the prior close through the read. A full page
  is incomplete. Creation time and settlement date can differ. Require both
  the activity record and any reported history cash flows to be free of
  external flows. Withhold the result for deposits, withdrawals, transfers,
  journals, in-kind moves, pending transfers or unfamiliar adjustments.
  Even a later deposit can temporarily suppress the completed result. Do not
  guess a posting time or subtract a flow twice. Recognized ordinary income,
  withholding and fees remain part of the account's return. See the
  [activity types](https://docs.alpaca.markets/us/docs/account-activities).
* Under the [5.11 evidence rules](aegis-roth-evidence.md), compare
  availability of optional pending transfers on both account reads.
  Any reported nonzero amount or change in availability blocks display.
  Stable omissions require the independently checked activity ledger
  and corroborated broker equity history above. Such omissions always
  leave funding unknown. Posted fees are part of the return. A nonzero
  accrued fee, pending regulatory fee or intraday adjustment still blocks
  attribution because it cannot be matched to a posting. Optional fee
  fields never establish that there are no obligations for trading.
  Percentage series are checked for shape and finite numbers only. Dollar
  results use the verified equity difference and the reported dollar
  change. The API can use a different denominator and rounding convention
  for percentages. Neither percentages nor their sign drive the display.

The dashboard observer returns JSON null for any uncertainty. The private
operator report instead returns one fixed `issue` (baseline, identity,
history, cashflow, stale, transport, account or unavailable). No issue names
are derived from external text. A successful result contains only
signed integer `cents`, XNYS session `date` (YYYY-MM-DD), `kind` (intraday
or close) and broker point `timestamp` (UTC milliseconds). The host owns
the observation time, independent freshness check, validation and expiry.
A zero result must pass the same checks as any other value. These reads are
sequential and depend on broker reporting. A delayed or corrected posting
can change a later result. CI uses synthetic responses only.
