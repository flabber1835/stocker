# Verifying a simulated adjustment

Before simulating any opening, recompute the adjustment from Wealth Core's
previous holdings, raw closing marks, total value and elapsed sessions.
Require the exact recorded decision, including the absence of a decision.
A missing, spurious or altered adjustment requires review, even when cash
and total value still match. Reuse the same calculation as the execution
preview. Never use next-day prices to decide whether to rebalance.

When the verified exposure target is zero, the account still follows the
defensive allocation. A genuine shadow adjustment does not trigger an
account top-up in that case.
