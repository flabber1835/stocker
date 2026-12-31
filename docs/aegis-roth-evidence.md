# Held Roth evidence through release 5.15

## Observation boundary

The caller verifies the current held boot, independent publication, receipt,
projection and absence of a blocked decision before requesting an observation.
It rechecks the generation and hold on return. Pass the adjacent XNYS
close and next opening dates, deadline in UTC milliseconds, verified
lineage, Shared and receipt digests and the projected identities and raw
close marks including BIL. Reject a future close, nonadjacent
opening or time past the next close plus 45 minutes. Keep the existing
private credentials and independently entered account number inside the
isolated read process. Use the same TLS and response checks as the
[account observation](aegis-roth-observation.md), with no retries, redirects,
proxy, automatic order actions, or widening of older readers' allowlists.

Read the account first and verify its number and UUID. Check active
unrestricted USD status, 1× settings, fractional capability, positions and
open orders before checking the clock. Match each expected tradable fractional US
equity and BIL by UUID and symbol. Verify unchanged account, configuration,
positions and orders again. A changed or incomplete second read never
establishes identity. These reads cannot freeze an account or prove
exclusive control. Report owner evidence separately from an explicit Roth
subtype. No API key grants capital authority.

For a paired session read, keep the stable account UUID in process only.
Hand it directly to the session reader after the second matching snapshot,
even if a later clock is unavailable. Require this exact UUID
and account number before the history request and on the final account
read. An explicit UUID or account type contradiction takes precedence
over generic drift or missing balance evidence. Never serialize the pin.

For [5.15 prior-close pricing](aegis-roth-paper-pricing.md), the separate
515 private cache binds the boot, pricing version and exact selected
generation. Select exactly one projected mark per requested UUID and
symbol, in asset order. Reject ambiguous identities including a second
symbol for one UUID or another UUID for the same symbol. Match each
session to the selected close. Preserve positive Decimal strings at up
to nine fractional places. Validate on both sides of the read boundary.
Never include unrelated marks or the entire book in a credentialed
request. Count verified marks only after all asset checks. Keep the
historical date distinct from the current account timestamp.

Use only the documented [US clock](https://docs.alpaca.markets/us/reference/legacyclock)
in addition to account, asset and limited activity reads. Remove the
5.11 latest-quote request completely. No quote fallback is permitted.
Match the clock's current state and following bells to XNYS,
including holidays and early closes. Require two-second freshness of
the clock and final account observation for an opening sample.
Only 09:32 inclusive through 09:45 exclusive Eastern on the expected
opening can satisfy the timing check. Outside that interval an observation
can check availability but remains blocked. The close cannot establish
an executable price, absence of a halt or an acceptable spread.

## Accounting and privacy

Review a complete bounded [activity page](https://docs.alpaca.markets/us/reference/getaccountactivities-2)
from just before the model close. These filters apply to creation times.
Any unresolved activity, open order, nonempty inventory or ambiguous
obligation blocks a clean first formation. Preserve the joint account,
instrument, balance, activity, clock and prior-close observations only as a
typed in-memory result. Leave unknown balances unknown. Distinguish
reported cash and buying power from verified settled cash. No unsettled
credit, forecast proceeds or asset liquidation value funds a purchase.
Even matching positive cash and buying power at 1× cannot establish
settlement, authority or a live capital limit.

Report a redacted integer `missing` on the operations evidence record only.
Use -1 until the first account passes identity and restriction checks
and the obligation fields can be inspected. Use 0 for complete field
visibility. Set bits 0 through 4 for missing or null accrued_fees,
pending_transfer_in, pending_transfer_out, pending_reg_taf_fees and
intraday_adjustments respectively. A zero mask says only that all five
fields were supplied. It cannot clear a nonzero obligation, malformed
amount or inconsistent second read. No dollar amounts travel in this mask.

Return only fixed issue and state tokens, boolean flags and counts from
the guest. No private observation, amount, ID, endpoint error, key or
asset list goes to a report, dashboard, journal, log or backup. A clean
read still reports held, unbound and trading disabled. This mode cannot
dispatch, clear a stop or declare any account ready for orders.

## Session performance

For the existing [session result](aegis-roth-session.md), distinguish
historical account return from the availability of funds. The
[Alpaca account model](https://alpaca.markets/sdks/python/api_reference/trading/models.html)
describes transfer and fee fields as optional. Consistently absent or
null pending transfer amounts may coexist with a verifiable historical
return. Require the same field availability on both account reads, no
positive or negative pending amount, a complete non-trade activity page
without external or unidentified postings, and the existing dated
[equity history](https://docs.alpaca.markets/us/reference/getaccountportfoliohistory-1)
and cent-exact dollar-change checks. Require independent corroboration of
the prior balance during the session and of missing or ambiguous closing
labels after hours. Reject any external flow in the supplied series,
even when entries net to zero. Preserve posted income and ordinary fees.
Retain distinct private diagnostics for changes in field availability,
pending amounts, incomplete or unexplained activity and history flows.
Map these to the established cashflow issue on the existing wire.
Never propagate a performance inference into funding or settlement.

Qualification uses only synthetic in-memory transports. Test endpoint
selection and refusal, unknown and contradictory evidence, duplicate or
missing symbols, mismatched dates or marks, clock boundaries, inconsistent
inventory, missing transfer amounts and redaction. No test may call a
broker, a deployed account, an installed service or an external clock.
