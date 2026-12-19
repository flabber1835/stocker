# Corporate actions across ranking, ownership and recovery

This design extends the [event contract](rebuild-corporate-actions.md).
Use the [US market-data endpoint](https://docs.alpaca.markets/us/reference/corporateactions-1)
as the inventory of provider families. One event can have several parties,
affect several uses, and arrive late. A family name alone grants no rights.
The table describes the most permissive supported case. Every row still
requires the applicable evidence and dated review. A blocked use cannot
publish a dependent decision. Continue independent data collection.

| Alpaca family | Ordinary candidate | Previously ranked leader | Holding or pending order |
| --- | --- | --- | --- |
| Cash dividend | Preserve price history | Actual close | Verified payments or a qualifying pending right. An entry alone earns nothing |
| Forward split | Verified ratio | Verified adjustment | Reviewed quantity and price conversion |
| Reverse split | Verified ratio | Verified adjustment | As above, with separate approval for changed identity |
| Cash merger | Break at both parties | Separate buyer proof below, otherwise review | Only verified target terms. Cancel unfilled target entry without credit |
| Stock merger | Break at both parties | Proven buyer or reviewed terminal exchange | Reviewed conversion only |
| Stock and cash merger | Break at both parties | Proven buyer or reviewed terminal terms | Reviewed conversion and cash terms only |
| Spin-off | Break at both parties | Proven surviving parent | Separate reviewed spin plan required |
| Name change | Break unless proved | Require continuous identity | Dated rename review |
| Stock dividend | Break | Review | Review |
| Capital gains distribution | Break | Review | Review |
| Unit split | Break including alternate | Review | Review |
| Rights distribution | Break on both sides | Review | Review |
| Reorganization | Break including deliveries | Review | Review |
| Redemption | Break or review if undated | Review | Review |
| Partial call | Break or review | Review | Review |
| Worthless removal | Break or review | Review | Review |

Automatic daily review is narrower than this table. It checks both complete
captures and only passes supported cash groups. A structural event in scope
requires its own reviewed path. Recovery must replay the original dated
evidence and permissions. A retrospective study cannot settle a claim or
supply a missing daily observation. Use actual broker evidence for account
cash, shares and fills. Neither an opening price nor a processed date proves
payment. Unresolved overlapping roles block the affected use. A recognized
family may have entirely unsupported terms.

## Scope and compatibility

For current decisions, check the family before participant or date filtering.
An unknown group cannot be declared unrelated. Keep complete raw data
available for review. Treat redemption as a possible security movement
and require an explicit economic date for use. Never infer a payoff.
An undated redemption in a market-wide history stops that history even
when the portfolio has no obvious match. A scoped opening can still
exclude an unrelated security. All 16 historical redemptions in this
sample were undated and occurred in 2023.
A same-role symbol and CUSIP pair observed on or before an event can
expose an additional conflict for a missing buyer or alternate symbol.
Use it only to break price history. Never join histories, infer a holding
or authorize settlement this way. Do not use a later association.
New decisions select `participant-v3`. Preserve the former `delivery-v2`
and unversioned behavior only when verifying a saved report, including
an already published handover. Never fall back to them on failure.

The 2016–2026 research inventory contained all 16 families. About 95% of
events were cash dividends. Among 2,128 cash mergers, only 214 carried
both buyer identifiers. Of those, 113 shared an effective date with
another merger missing a buyer identifier. Treat uncertainty as an
ordinary condition. Prioritize identity, overlap and dividend checks over
adding rare unverified settlement paths. These are market-wide counts,
not frequencies for the portfolio. The dated sample ends December 14,
2026 and does not establish when the data first became available.

## Continuing cash buyers

The [cash buyer study](rebuild-buyer-qualification.md) can test a separately
identified retrospective calculation beginning with the first of the 40
initial returns. Attribute each use to its actual session, including uses
stored in the first decision. Verify exactly one use per requested proof.
Preserve the old study and reject attempts to qualify the initial ranking
itself. Use the same ownership, conflict, effective date and price checks
on both sides of the first simulated opening.

In a new cold start, collect independent buyer identity with the dated market
inputs and bind it to the capture. Permit one previous-basket close for an
unheld, unqueued continuing buyer in a uniquely identified cash merger.
Verify both parties, dates, price basis, prior mark, listing and all competing
roles on both sessions. A missing buyer or possible overlapping role needs
proof before this rule can apply. Keep the ranking break. The rule neither
adds a candidate nor creates consideration, shares, cash or an order.
Retrospective supplemental evidence must never grant daily authority.

Exercise each family, all unordered family pairs at the overlap boundary,
a quiet control, missing and conflicting identities and the point where a
newly supported use changes a result. Confirm interruption and replay keep
the same evidence. Retain the original unidentified-buyer capture as a
refusal test. Review the catalog against each provider change. A sample
cannot establish completeness of future terms or combinations.
