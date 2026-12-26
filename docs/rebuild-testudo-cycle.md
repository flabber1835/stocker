# Automatic Testudo simulation

Use only a dedicated [Testudo research journal](rebuild-testudo-daily.md).
Start once at its approved, mature initial close with the dated market,
BIL closing price and a separate simulated cash amount. Retain the returned
account origin key independently of the shadow origin. No broker access,
submission, schedule, automatic seeding or trading permission is included.

For each completed session the caller supplies the verified daily tape,
explicit BIL raw open, raw close and dividend per share (including zero),
and the SHA-256 of the dated source evidence. The caller owns source
verification. Keep reconstructed inputs labeled and separate. In one
transaction under the shadow writer lock, simulate the [opening](rebuild-testudo-opening.md)
from the previous close, reconcile every fill to opening cash and shares,
advance the independent shadow and Sentinel once, and mark the simulated
account on the same close. Closing equity includes cash and raw position
values. Require the prior Sentinel target, the original raw opening prices,
the modeled fee on each fill and post-cost opening equity independently
marked from pre-fill shares. Recompute dividend entitlements from those
same pre-fill shares, including BIL. Add them to outstanding receivables,
outside cash and marked equity. No account values enter the strategy.

Keep effects in a separate chain in the same database. Each account record
binds the previous record, exact shadow key, external evidence, bill inputs,
opening result and closing equity. The shadow key already pins the original
tape. Replay missing sessions in exchange order. On interruption resume from
the last committed pair. Only a retry with identical tape, evidence, BIL
terms and predecessor returns the existing result. Reject a broken chain,
an independent shadow advance, stale writer or unresolved opening. Retain
the latest account key outside the journal to detect loss of a full suffix.
The capture process remains independent if a simulation stops.
