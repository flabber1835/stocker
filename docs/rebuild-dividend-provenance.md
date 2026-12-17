# RC1 simulator dividend rounding evidence

The [posting contract](rebuild-trading-day.md#post-an-rc1-simulator-entitlement-once)
allows the unique nearest cent only for an identified ordinary dividend.
Use the original action evidence to determine whether rounding was supported
when the simulator created the claim. A change to the claims table alone
cannot authorize rounding.

PR #807 introduced the claim flag, defaulting older records to false.
PR #812 first recorded an explicit `acquisition` field on every opening
term, with JSON null for ordinary dividends. Earlier dividend terms can
therefore correspond to either flag value. Accept either for these records
when checking an exact gross payment. An absent field cannot justify a
rounded payment, including one already in the journal. Preserve the
original evidence and require review if a payment cannot be verified.

For a new credit, use the ordinary dividend observed in the current
transaction or the matching frozen term from the registered opening for
the account, action, security and payable date. Require the ordinary
claim flag as well. Replay applies the same term interpretation before
checking the actual posted cash. Merger proceeds remain exact. This
rule concerns only offline simulator cash.
