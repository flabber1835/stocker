# Budget the automated opening

The automatic RC1 opening has one local budget per account-lock invocation.
It covers the PAPER client's reads and submissions. It does not change the
data provider, simulator, supervised recovery or the account authorization.
Charge each transport call once, including negative lookups and failed
requests. Allow at most 512 calls, enough for a 20-stock exit, BIL entry
and four pairs of order and account reads per leg under ordinary paging.
This is a local limit, independent of the provider's limits.

Pace successful reads to half a second each including transport time.
Never wait between the final authority check and submission, before storing
a submission response, or after a failed read. Never retry a POST or
automatically repeat a rate-limited request.

Before starting a nonempty batch, budget eight remaining calls per sale,
seven per purchase and six for final observation. Use at least the greater
of the pacing interval and observed mean request time. Reserve ten more
seconds for other work. Refuse a batch that already appears too large for
the remaining time or request allowance. This estimate cannot predict
later latency, partial fills, database work or pagination. Continue to
enforce the earlier local or broker deadline before each dispatch. If
the hard request limit is reached after a claim, preserve the unresolved
evidence. Never skip identity or account checks to fit the budget.
