# Testudo retry receipt checks

When a retry may request market data, read the compact journal checkpoint
and the independent observation index under the existing Testudo writer
lock. Compare receipt digests for every day shared by the sealed file
index and the database. A discrepancy requires investigation before any
request. Protect all indexed dates from replacement, including dates
ahead of strategy replay. If a prior sealed database date has disappeared
from the current observation index, require manual restoration.

A current journal boundary may use its database receipt when the source
file is absent. This permits collection for a later session even when
replay has already consumed a database-only day. A file that still exists
must agree. Never waive the boundary file requirement for a previously
sealed file or let the retry job replace a missing retained receipt.
The sealed, already-current fast path still checks the sealed receipt
without opening the journal or collector. Full observation verification
remains mandatory for strategy replay and for restore.
