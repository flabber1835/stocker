# Daily Testudo research recovery

Resume an explicitly accepted [offline Testudo](rebuild-testudo.md) snapshot
in a dedicated PostgreSQL database. This database has no PAPER journal and
no execution authority. A separately retained SHA-256 of the initial snapshot
pins the portfolio, ordered leadership prices, peer identities, measurement
history, peak and Sentinel decision. Retain its evidence receipt separately.
Reject a partial snapshot, including one without the original peer keys.
Never initialize a missing journal during ordinary daily processing.
Before import require a complete basket of leader prices. Momentum and
recent-return leaders can differ, but use the same population size. Require
consistent calendar and controller counters. Reject simulated faults,
duplicate JSON fields and databases containing the operational schemas.

Accept only frozen Wealth Core markets and RC1 windows produced from dated
evidence in the same permanent IDs and signal-price units as the snapshot.
The caller supplies the complete rated universe, resolved events, leader
marks and consecutive histories. It owns evidence qualification and issuer
mapping. Keep the original ranking order when saving leader prices.
Advance the same Testudo and Sentinel functions used in historical replay.
Keep research and provider verification separate. No broker data enters
the calculation. No feed, order, schedule or controller changes are implied.

Commit one close per transaction under an exclusive writer lock. Bind the
prior record, exact input bytes and output in a digest. Compare anchors and
check the chain on restart. Repeating the current close with identical inputs
and predecessor is safe. Reject gaps, conflicting inputs and stale writers.
After an outage, supply each missing exchange close in order. On an error
keep the last committed prefix and retry from there. Compare the restored
tip to any independently retained checkpoint before continuing. An external
pin is necessary to detect loss of a complete suffix including its metadata.

Verify the complete chain inside PostgreSQL in a single statement. Use the
existing versioned digest byte for byte, including the zero byte after the
version, the ISO date, the UTF-8 parent, the binary input hash and the
unmodified output. Check the first key, every preceding link in session
order and each input's presence. Transfer only the verified latest payload
and the exact latest input required for retry comparison. Keep the original
Python digest for inserts. No migration or change to existing pins is needed.

The rolling writer may reuse that verification for a single append within
the same locked transaction. The journal writer lock and a table write
lock span verification, calculation and commit. Only the callback issued
inside the transaction can append from the captured predecessor. Invalidate
it on use or on scope exit. A rollback must discard the journal and the
rolling inputs together. Do not reuse evidence between transactions.
