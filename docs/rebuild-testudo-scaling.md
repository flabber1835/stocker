# Testudo initial account scaling

A [Testudo](rebuild-testudo.md) close can be projected onto independently
confirmed PAPER cash for an offline rehearsal. The account must be empty
of securities and open orders. The caller verifies this, the account
binding, available funds, the accepted research state, instrument identities
and dated raw prices before using the projection. Scaling does no I/O and
produces no executable or approvable plan. Reconstruction stays research only.

Require an initialized book after the first 126 openings. Bind the decision
to that book's close, epoch length and next exchange open. Check the target
against the original Sentinel checkpoint. At any positive equity target
refuse a pending band adjustment because opening prices are unknown.
At zero exposure only BIL may receive a budget. Verify the recorded
shadow adjustment against the closing market in the account rehearsal
even though no equities can be allocated.

Require a one-to-one mapping from each held or entering permanent security
ID and BIL to a dated symbol, asset UUID and positive raw close. Refuse
duplicate securities and issuers for this initial projection. Value all
held shares, including queued exits, plus model cash and priced claims.
An unpriced right contributes nothing. No model cash, claims or simulated
profits are posted to the account.

Retain up to 18 decimal places of confirmed cash under the closing equity
contract. Use the existing RC1 fractional resize with no starting positions. Each
continuing lot scales by the stock exposure times posted account cash
divided by Wealth Core's marked value. Cooldowns and exits receive no
purchases. New admissions use RC1 slot priority and remaining stock budget.
BIL receives the complement of Sentinel's target. Leave the stock sleeve's
unallocated share and rounding residuals in cash. Floor shares to billionths
and dollar budgets to cents under the existing allocator. These are gross
budgets before purchase headroom. Funding and instrument permission checks
are separate from sizing. No account information enters portfolio selection
or Sentinel.
