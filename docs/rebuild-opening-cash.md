# Supervised opening with confirmed cash activity

An ordinary opening requires no activity except proven delayed regulatory
fees. For a supervised opening only, an operator can review cash
already posted to the dedicated account before any order. Include
`cash_review` in the private Account input and confirm the exact preview
digest as usual. Omit it entirely on ordinary days. Old approvals retain
their identity. The account's `cash` is the actual posted balance.

Use the preceding verified opening's reconstructed closing cash as
`previous_cash` and supply the independently reviewed links described in
[statement resolution](rebuild-reviewed-resolution.md). For the opening
use a lowercase SHA-256 digest of each private evidence reference in
`reference`. Keep account identifiers and source documents out of the
links. For example, after a $1.25 payment on a $200 balance use the
following object and set the Account cash to $201.25.

```json
{
  "previous_cash": "200",
  "links": [{
    "reference": "cf2e403f14f232e885d5de33b1594d7c78ef0257f32b724a0461cbf4911df97a",
    "identifier": "payment-1",
    "code": "DIV",
    "amount": "1.25",
    "claim": {
      "action": "00000000-0000-0000-0000-000000000071",
      "symbol": "ABC",
      "payable": "2026-12-09",
      "kind": "dividend",
      "gross": "1.25"
    }
  }]
}
```

Require every link to match the complete authenticated activity list,
including the exact date, asset symbol, executed USD amount and activity
ID. Use the existing cash reconciliation for dividends, cash consideration
and related same-day dividend tax. Refuse reversals, unsupported
entries and duplicate entitlements. Require the preceding verified opening
with identical positions and asset IDs. Recheck its
closing cash and prior reviewed payments under the account lock. A
missing receipt or a changed position requires separate resolution.

The separate [regulatory fee proof](rebuild-automatic-paper.md#delayed-regulatory-charges)
uses an empty links list and a nonempty fees list. It cannot be combined
with entitlement links or used to release cash. All other fees still block.

Bind the links to the approved proposal. Recheck the same activities
alongside each full progress check and final verification. Never add the
amounts to opening cash a second time. A later statement review accounts
for any additional cash separately. Preserve the links as evidence when
checking for duplicate payments across dates. This path grants no
automatic approval, order submission, change of exposure or shadow credit.

## Dividend reported after verification

If the broker later lists a dividend against an already verified day,
keep that day's approval, receipts, statement and verification unchanged.
On the next supervised opening, include the credit and any matching tax
in the new approval's `cash_review`. Add `"posted": "2026-12-09"` to
each earlier link in the example above when the broker lists it on
December 9 and the new opening is December 10. Use the actual broker
activity date. Leave `posted` absent on links for the new opening.
Use the original verified closing cash as `previous_cash`. The new
balance must include each confirmed adjustment exactly once.

After missed openings use the normal supervised `recover_from` procedure.
The eligible interval starts at that last verified opening and ends
before the new one. Only dated exchange-session dividend credits and
their matching same-day withholding qualify as earlier adjustments.
Reject duplicate IDs or claims, missing or changed payments, unrelated
activity and any change to positions. A wholly unused approval cannot
consume a payment. An attempted opening still needs its own resolution.

Re-read authenticated activities at observed review, approval, opening
and verification, including a later manual resolution. For the prior
verified day remove only independently proven additional rows from the
comparison. The remainder must still reproduce the original fills and
other approved activity or the exact reviewed statement digest. Every
intervening date must otherwise be quiet. Retain the new links and their
dates in the private approval and backup. Never alter an earlier record,
backdate a trade, issue a credit or enable automatic reconciliation.
