# 5.38 · Record an interrupted market acquisition

Extend [market retention](aegis-roth-retention.md) in the offline support
package. This record has no admission, trading or scheduler authority.
It is local to one attempt and is never part of a Shared archive.

For a verified non-probe Market collection, validate the existing binding
and establish private custody before starting the worker's WSL child.
Exclusively create, flush and read back an immutable attempt record before
asking for any provider data. Reject setup on failure. Retain the random
attempt ID, expected date, selected pins, any predecessor, a version,
held/unadmitted/trading-off flags, UTC creation time and a fixed safe
state indicating that acquisition is unconfirmed. This records intent to
attempt acquisition. It cannot assert that a request reached any provider.
No free-form diagnostic, credential, provider payload or command belongs
in this record.

On a caught failure retain, where custody remains valid, a distinct
exclusive failure marker linked to the start by its digest. Use bounded
constant reason codes for which boundary failed (before native seal,
before supplement seal, after supplement seal), without guessing at a
provider cause. Retain the original error even if the marker cannot be
written. A hard kill can leave only the start file. Its absence of a
later seal means incomplete evidence. A partial or invalid record never
proves success. Do not overwrite any start, checkpoint or failure. Always
use a new attempt directory on retry. Bind the native seal to the original
attempt file. Include the marker in custody verification without accepting
it as a market input. Preserve existing legacy and Display boundaries,
wire limits, original hashes, collector timing, and the independent final
publication checks.

Test an empty or corrupt first packet, interrupted stream, interrupted
checkpoint, later review failure and successful retry, including tamper,
ordering, exact files and confidentiality. Confirm the ordinary worker
preserves publication rules. Keep this source change separate from
production installation and release approval.
