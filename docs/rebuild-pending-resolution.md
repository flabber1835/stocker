# Resolving a pending dividend

Both readers use the existing complete depositary history parser. Its
reviewed request, receipt timestamp and response digest identify the proof.
The parser now lives in the runtime package so a scheduled review and a
retrospective replay use one implementation. There is no new network client.

Match the original CUSIP and record date. Require a complete revision
history with distinct final payments. The set of payment dates and gross
USD rates must equal the entire frozen set, one for one. Reject ambiguity
with a different net rate. Require the original price and precision tests.
Do not split a group or accept a higher precision estimate as a correction.
Absence of an approval, a disputed price, a provisional amount or a
different payment leaves the right open. Invalid supplied evidence stops
that review. There is no timeout or automatic write-off.

A historical study may use a later verified archive to establish publication
dates. Release only on a later trading date than both the ex-date and the
last final announcement. In scheduled processing the receipt itself must
also have arrived by the review timestamp. The scheduled review carries
the approved response, receipt time and approval digest for any release,
keyed by CUSIP. Reject unused proofs. Recreate releases against the prior
approved book before applying them, including after a sale or restart.
Do not derive an approval from a candidate response. The private approval
input is separate from market collection and is never broker cash.
