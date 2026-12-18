# Find the first economic difference between two RC1 runs

Compare an independent reference replay with the candidate from their
shared cash origin through an explicit final exchange date. Use two
separately named, offline planning databases in the same code release.
Use the same formation date, capital and reviewed identity evidence.
Change one economic input at a time, such as volume or settlement timing.
Neither journal can supply missing dates for the other.

```bash
python -B -m stocker_batch.rc1_compare "$FIRST" "$LAST"
```

Use STOCKER_REFERENCE_DSN for the reference and STOCKER_PLANNING_DSN for
the candidate. The two read-only snapshots must contain every XNYS session
in the requested interval. Validate each publication and its parent before
comparing. Omit simulated account IDs and request hashes from economic
equality. Keep full precision. Strict serialized differences, including
decimal formatting, require inspection before attributing a cause.

The first publication can be a cash capture or a warm handover. A capture
starts with an unused book and the origin checkpoint. A handover starts
with a funded simulator and an independently warmed shadow book. Verify
the handover's frozen formation against its approved plan, seed, opening
equity and publication capture. Verify the panel bytes when the rolling
panel still holds that formation. Later closes replace the panel, so a
historical comparison uses the capture recorded at handover.

Check the warm journal's 127 linked closes through the formation date and
match the final checkpoint to the published decision. Compare its Sentinel
observation, the stored measurement state and the available market for
held and pending names. A handover has no separate daily signal window.
Keep the frozen signal inputs for ordinary captures and subsequent closes.
Apply the same publication and account continuity checks after either
origin. A second formation cannot start a new chain inside the interval.

Report separately the first change in source panel, prepared market,
events, Sentinel inputs, cash, claims, holdings, entries, exposure,
remaining strategy state and simulator equity. A difference in one series
can precede differences in others. Investigate the first affected close
using its pinned reports and provider evidence. Missing or invalid rows
block the entire comparison. Agreement establishes equality of these
recorded fields only and cannot establish provider or broker correctness.
