# 5.73 · Rehearse account-level fees with the simulated Roth connection

## Decision and boundary

Add an opt-in `simulated-daily-v1` binding only for compound exercises on a
disposable test database. It uses the same synchronous in-memory HTTP
endpoint, original order identity, delivery gate, durable stop and lookup
rules as [5.72](aegis-roth-order-connection.md). The peer and binding must
agree. Preserve the original fixtures and archive bytes. This adds no
installed code, network connection, account read, trading authority,
change to order principal or approval to spend unsettled funds.

The [December 11, 2026 US retail schedule, pages 3–4](https://files.alpaca.markets/disclosures/library/BrokFeeSched.pdf)
is a dated simulation fixture for NMS stocks and ETFs. For one account
and one trading day sum exact equivalent shares on both sides for CAT
at 0.000003 dollars per share and exact executed sale value for SEC at
0.0000206 dollars per dollar. The TAF rate in this fixture is zero.
Round each type upward to cents once on each cumulative total. An
individual order receipt alone cannot establish daily charges. The fixture
assumes an exact cumulative execution price, a complete exclusive account
and independent evidence of the totals. Real-life applicability, fee
exemptions, execution precision and the broker's balance representation
still need verification before any live use.

## Intraday and restart

Require a separate simulator observation of accrued charges for every
completed order, including when the daily amount did not grow. Match
account, session, order ID and exact quantity. Verify totals from scratch
over the confirmed prefix including earlier sales on a rotation. Store
the verified daily totals with the observation. For ledger bookkeeping
only, the current expense is the change in those totals. A positive buy
expense must fit inside that purchase's existing dollar headroom. Keep
the full principal check. Debit once and include the expense in both
settled and eligible budget checks. Keep exact cash, buying power and
inventory checks before the next order and at the end.

For this protocol preserve a durable stop on any terminal partial with
unknown economics. Once an incident is recorded for a request, the
automated poller stops instead of accumulating duplicate incidents.
A lost response without a contradiction still permits the original lookup.

Keep missing proof and partial fills unresolved. Retain cumulative order
observations for lookup. Do not credit any part of an incomplete order,
send siblings or fall back to the per-order protocol. A canceled partial
or contradictory evidence requires review. Validate the protocol and
recompute accruals on active continuation and archive recovery. Keep
legacy direct reconciliation, uncertain-order inference, late comparison
without the matching daily evidence and quiet catch-up closed on this
binding. An idle day can still be claimed during the normal window.

### Claim integrity before a handoff or export

For each simulated daily opening, match the recorded plan, time, ordered
requests and decision against the saved stage. An unfinished rotation
has only the sale decision. A completed rotation retains both claims.
Each intent must have the exact issue time of its own claim, including
an untouched sibling or an order with an unknown outcome. Idle days
have no requests. Check the time in the existing delivery read so this
adds no per-order query. Reject disagreement on lookup and capture
before it reaches a backup. Dispatch must preserve its first stop and
leave the delivery record available for inspection. No repair in place,
new order identity or change to stored bytes follows.

## Following opening

Require a complete simulated statement for the exact previous account
day and plan before admitting the next compound day. Match every positive
fee type to one separately identified executed USD debit. Reject missing,
extra, duplicated, reused or out-of-window activities. Allow creation
after the effective day, bounded by the new observation. Verify both
prior debits and current balances. The posting settles an expense already
charged and cannot debit cash again. Preserve the statement in the new
stage. Store its digest separately in the new protocol's opening row.
Recheck that digest on every continuation, including a purchase leg
after sales, and validate the chain again on restore. Require buying
power to change by the exact same amount as cash. First opening and same-day
legs have no new statement. A completed idle day requires a complete
empty statement.

These are explicit synthetic supplements. [Alpaca activity records](https://docs.alpaca.markets/us/docs/account-activities)
need not expose an order link or a fee subtype. [Creation timestamps](https://docs.alpaca.markets/us/reference/getaccountactivities-2)
can fall on another UTC date. Never invent a missing field or silently
accept an unexplained cash difference. Real statement collection and
reconciliation remain separate release work.

## Regulatory posting labels in the simulator

The [Trading REST schema](https://docs.alpaca.markets/us/openapi/trading-api.json)
lists `REG` under FEE in `ActivitySubType`. The
[activity glossary](https://docs.alpaca.markets/us/docs/activity-sse)
identifies that charge as the SEC fee. Accept `REG` alongside the existing
simulated `SEC` spelling. Both consume the same single daily SEC amount.
Require the full exact debit once even when two records have different
IDs. Preserve the literal code and ID in the statement, journal, digest
and restore. A posting still settles an existing expense. Keep all existing
rates, cash checks and transfer holds.

For paired simulation require both REST observations to agree on
`activity_sub_type` and match the original statement exactly. A conflicting
`activity_subtype` event field on a fee invalidates the observation.
Never infer a REST subtype from that field, free text or the ID. The
statement-only exercise continues to have no paired observation. Existing
SEC archives retain their original encoding. A reader predating this
change cannot recover a REG archive. Keep the matching recovery software.
This simulation does not establish which fields an actual Roth will receive.

During paired capture, use the existing account-wide request and issue
time comparison against the original stage history. Verify each delivery
in the bounded opening join once. Ordinary lookup and unpaired recovery
compare each request's issue time with its own side in the daily read.
Both paths require the same exact command set and replay charges in
the original order. A new accrual follows the checked opening.

## Qualification

Exercise account-day rounding, fractional stocks and BIL, purchase fees,
delayed posting, incomplete observations, recovery and changed evidence.
Use disposable PostgreSQL, synthetic HTTP only and no service changes.
Keep the regression module and its import boundary in offline CI.
