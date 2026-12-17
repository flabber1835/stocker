# RC1 atomic close publication

The [local restart](rebuild-local-replay.md) and ordinary simulated evening
use the same publication boundary. Commit the prepared opening and simulated
order outcomes as before. Once the opening is complete, roll the panel and
publish the projection, checkpoint and closing mark in one PostgreSQL
transaction under the offline writer lock. Qualification can still roll back
its first projection to a savepoint and compare the second to it.

An interruption before commit leaves the previous published panel available
for assessment and [backup](rebuild-local-backups.md). Preserve the staged
opening and its fills. On retry check the original directory-bound review,
sealed observations, quotes, plan and simulator receipts again. Reuse the
completed opening without creating orders, replacing quotes or applying
fills again. Rebuild the panel from the same inputs. The offline restrictions
on terminal marks and leader confirmation still apply.

A panel already ahead of the publication, including one left by an earlier
release or separate collection, still requires explicit review. Do not
infer its provenance or roll it back. Independent daily collection and
standalone panel collection keep their existing transaction boundaries.
