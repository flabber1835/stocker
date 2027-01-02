# 5.90 · Compare a posted Roth close with both copies of the execution journal

## Scope and decision

Use only the disarmed paired simulator and a separate, permanently fenced
restore in disposable databases. Compare the first recognized cash
dividend day and fee-only or empty closes after trading. Keep the existing
[order checks](aegis-roth-paired-dispatch.md) unchanged. The active
simulation must already have all confirmations. A confirmed sale in a
rotation that still requires a purchase cannot close the session.
Only a completed buy, standalone sale or idle session qualifies. A new observation does
not supply a missing one. Do not write a balance, stage, incident, order,
permission, pin or hold. Return private comparison evidence only. A match
cannot enter dispatch, clear a stop or establish spendable funds.

The old late comparison expects the full intraday accrual even after
posting. A test with one BIL buy, a one-cent accrued charge, unchanged
cash and buying power and the matching executed debit stopped at reentry.
Use a separate post-close comparison. Require zero residual accrual, the
complete independent fee statement for this opening and its exact postings
in both reads. Check each charge type against the final cumulative accrual,
including a complete empty statement for an idle day. Match earlier
postings in the existing overlap. Preserve the literal regulatory label
and posting IDs. Fees reduced cash and power at execution. Do not debit
them again. Do not infer posting from a zero balance. This is a synthetic
representation of the [fee schedule, page 4](https://files.alpaca.markets/disclosures/library/BrokFeeSched.pdf#page=4).

## Posting identities

Paired activity comparison requires a structured identifier containing
`::`. A test reproduced a daily charge with a slash-only identifier
accepted at claim and rejected by the required confirmation. For this
protocol only, check every statement key against the same activity rule
before recording a claim and on archive verification. Never normalize
an observed key. Preserve the original statement-only exercises.

An activity ID used for an earlier fee stays consumed after the posting
leaves the two-session window. Reject a fill that reuses such an ID on
paired dispatch, late comparison, cold order reconstruction and a posted
close. Match current debits, payments and fills one-to-one. These checks
can veto a comparison and never allow a previously forbidden instruction.

## Dividend evidence

The [customer agreement §28](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf#page=15)
and [annual disclosure](https://files.alpaca.markets/disclosures/library/AnnualClientDisclosureNotice.pdf#page=6)
specify the lower cent for dividends on fractional holdings. The
[fractional guide](https://docs.alpaca.markets/us/docs/fractional-trading)
gives a nearest-cent generalization. For the Roth exercise calculate the
positive aggregate right in high precision from exact confirmed shares
and the gross rate. Apply the lower cent once for nonintegral shares.
Preserve the existing nearest-cent rule for whole shares. Do not try a
second rounding method to make a difference disappear. Qualify this as
an explicit simulation convention pending real evidence of aggregation.
Leave the shared PAPER implementation, backtest and stored archives alone.
A right rounded to zero cents retains its original terms through its due date
and creates no credit.

Use [5.41](aegis-roth-income.md) for the independent income histories.
Bind a separately pinned synthetic terms projection to the exact execution
anchor, including every session and its decision lineage. An independently
held digest checks integrity, not the completeness of a vendor feed.
Derive pre-sale quantities from each original verified opening, once per
rotation. Preserve an earned right on disposal. The two complete income
histories cover inception through this close with explicit empty days.
The current journal cannot incorporate earlier paid income. Reject any
prior posting, tax, correction or unrecognized income in this exercise.
Require each current executed USD dividend to appear byte-equivalently
in both paired activity reads and in the separate income histories.
Require a creation time strictly after the final fill observation or idle
claim and no later than acquisition. The confirmation has no timestamp
and cannot establish the exact order of posting versus confirmation.

Use the actual change from fill-derived cash to observed cash as the
terminal income difference. Require that exact increase in buying power.
Reconcile unchanged positions, pending obligations, transfer evidence,
all orders including partial executions, earlier postings and current
debits with the existing checks. No transfer or extra activity can
explain a cash adjustment. Preserve the independent account histories,
timing, receipt identities and the existing inventory proof. Require the
same pinned journal on both databases before reporting and recheck the
original pin, archive and row versions around the comparison.

## Limits and qualification

The input pair is a historical post-close sample before the next open.
Its recorded acquisition times must be consistent. This offline replay
does not certify current latency or the broker's ability to supply these
fields. It cannot serve as an account-wide cursor for older fill IDs.
A spending integration still needs independently sourced terms, complete
historical identities, settlement and transfers, durable posting continuity
into the following opening and validated replay across multiple paid days.
A dividend alone cannot trigger a trade.

Exercise matching fee-only, idle and dividend closes on both journals,
including a sold fractional holding. Reject stale or mismatched copies,
duplicate, premature, missing or altered postings, changed terms, different
cash or buying power, offsets from transfers, missing fill evidence and
inconsistent fees. Retain existing holds and verify no new simulated order.
Test rounding boundaries and falsify the adverse cases.
