# Testudo shadow strategy

Testudo is an explicit offline alternative in the isolated development
installation. It has no trading authority. The default V3 book, ordinary
backtest, simulator, saved plans, execution, controller and PAPER
configuration keep their existing behavior. Testudo has its own continuation
state. Do not import that state as an ordinary plan or merge it with an
existing account journal. A future execution adapter requires separate review.

## Origin and evidence

Use the first XNYS decision close of 2016 (January 4), $50,000 simulated
cash and earlier observations for ranking and market signals only. No
opening holdings or purchased history. Use the preceding four ranks where
available. Start Sentinel on that decision close. The 126 opening
transitions run forward from origin. Keep one uninterrupted book. A change
of broker balance, including the later $125k account, cannot affect selection.
Scaling to a funded account is a later operation.

The previous study supplies a comparison, never an approval to trade.
Keep point-in-time evidence, disputed corporate-action assumptions and
reconstructions distinguishable. Label any run with unverified deal terms
or reconstructed listings as a simulation. Never treat later reconstructed
records as verified inputs or silently fill a gap. Preserve input hashes,
session range and origin with the result. No ticker-specific strategy rules.

## Portfolio drift

Keep the original 20 slots, issuer and eligibility checks, cooldowns,
30% individual trailing stops, and original Sentinel. After the first 126
opening transitions, consider a rebalance at each close. Require an initialized
book, at least two unique held securities, no duplicate lots, no pending
entry, preference, unresolved right or queued exit. Let each weight be the
raw closing value of a holding divided by total book NAV including claims
and cash. Sum all excesses above the mean of these weights. Strictly above
0.075 (with the study's 1e-9 tolerance), plan a full return to the mean.
Use the study's binary64 arithmetic for weights, their sum in slot order,
the mean and this strict comparison. At the tolerance boundary the binary
excess can be slightly above the corresponding decimal number.
This is a portfolio threshold, not a maximum weight per stock.

At the next opening only, after ownership events and ordinary fills, cancel
the adjustment on a release, changed holdings, overlapping terminal action,
unavailable price or ordinary trade. Never carry an unfilled instruction
to another opening. Use the previous close's sell fractions and distribute
the net sale proceeds in proportion to the previous shortfalls. Use raw
opens, nine-place shares rounded down and 10 basis points per side. Keep
unspent dust in cash. Preserve lots, peaks, reviews, slot ages and ordinary
stop counts. Never spend claims or pre-existing cash on this adjustment.

## Selective shared trailing stops

Check prior groups first. On at least two surviving legs, compare the old
floor to the weighted signal-price return using the prior raw position
values. Queue ordinary stop exits on breach (ratio at least 1 minus 1e-13).
Do not replace another exit reason. Only a complete unchanged group may
carry its floor. Recompute groups at close on surviving unflagged securities.
Use permanent IDs for tie breaks. Missing history and flat series remain
singletons. Prices must be known at the close. Use 63 simple daily returns
from 64 consecutive split-adjusted signal closes and sample covariance.
Merge the two most similar groups using their weakest pair correlation,
requiring at least 0.50 across every pair.

For group weight w, start with width 0.30 times min(1, sqrt(0.05/w)).
When all group volatilities are usable and unequal and some weight exceeds
5%, redistribute widths proportional to group volatility times sqrt(0.05/w),
capping each at 30% and preserving the sum of squared weight times width
products. Include singletons in this budget. Volatility uses within-group
value weights. Arm only when portfolio variance within the group exceeds
twice its diagonal contribution times (1 + 1e-12). For unchanged groups
never lower an existing floor, even when the arming condition expires.
Reset membership after testing the old floor. Sales use the ordinary next
opening, cooldown and Sentinel observation rules. No stop orders go to a broker.

For a spin, rebase the old signal price using the same factor as the
continuing lot's entry. For a conversion, first test each original basket
separately in the delivered security's units. Where two legs collapse
into one, combine their values and implied units. Two old baskets can
temporarily share a delivered security. Union their hits, but never carry
a floor from a changed member list into the next close.

## Validation

Test exact thresholds, missing histories, group identity, opening-only
pricing, turnover and cash conservation, restart and the untouched default.
Compare daily results against the frozen January 2016 research trajectory.
Keep divergence visible. An incomplete replay cannot certify a deployment.

Use `stocker_batch.testudo.sessions(panel, restart=True)` on the same
qualified historical panel type as `rc1_backtest.sessions`. Index 299 must
be the first 2016 decision, with 299 earlier sessions for ranking and
measurements. Each frame includes the standard close, Testudo portfolio
and shared hits. Keep the portfolio with its own measurement state, peak,
and controller checkpoint. A reconstructed curve alone cannot restart it.
