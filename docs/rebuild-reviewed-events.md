# Handle reviewed cash takeovers and ticker changes at the daily close

Pass reviewed same-asset ticker changes to the existing dated action
validator. Require the prior listing, the inactive old ticker, an unchanged
exchange and asset, an unambiguous newly observed ticker, unchanged CUSIP
and a matching provider record. Preserve a fingerprint of that record with
the other accepted continuity events. Use the new ticker for the current
quote and next plan, keeping the permanent security ID.

For a reviewed cash takeover of a holding, require retirement, the prior
series, independent deal terms and the existing confirmed position movement
if funded. Do not request a nonexistent opening quote or place a sale.
Use the cash price in the prior signal units to mark a departing leader.
Settlement continues through the existing claim and matching credit path.
Never create a broker credit. Refuse missing or contradictory evidence.

An in-scope dividend or split on a non-trading day must stop formation or
the daily transition for review. Never move the event onto an adjacent day.
