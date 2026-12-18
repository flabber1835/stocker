# Corporate actions in fresh RC1 formation

Apply the shared corporate action rules to the 126 modeled openings in
[fresh formation](rebuild-formation.md). Preserve the 299 feature-only
closes, the first decision, the 127 controller observations, the exact
capital binding and the two independent calculations before publication.
No changes to acquisition sources, account authority or online access
are needed. Verification and handover remain offline.

Use the sealed OpenFIGI classifications, dated CUSIP lookups, action
records and SIP prices. For depositary receipts these rules supersede
the earlier price-only eligibility for ordinary foreign dividends.
A valid unpriced right remains in the [shadow book](rebuild-pending-dividends.md)
on handover. The cold start has no independent approval for its final
USD amount. Its presence cannot increase value, spendable cash or
simulator claims. A later [scheduled confirmation](rebuild-dividend-approvals.md)
can recognize the amount going forward. Never infer a final payment
from an adjusted price. Incomplete ownership evidence, unsupported
structural events and missing prices still stop formation.

## Sealed requests and reproducibility

New acquisitions write version 2 of `request.json`. Bind the canonical
request bytes to the session, capital and exact starting directory digest
inside the acquisition seal. An older version 1 request can finish an
interrupted acquisition or a sealed calculation without rewriting its
inputs. Every new result uses `rc1-formation-4`, including a resumed
version 1 run with no completed report.

Only offline verification of an existing `rc1-formation-3` report with
the original version 1 request and matching sealed input digest uses
the prior calculation. This includes the verification required for
handover. Verify each report with its own reader twice and require the
original canonical report bytes. Handover also requires the independently
supplied report hash. Reject an unknown or mismatched version. Never
retry a failed calculation with older rules. No switch can create a
new report using the compatibility reader.
