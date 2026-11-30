# November 30 pre-open account and dashboard handoff

A private, read-only replay of the verified 09:04 UTC PostgreSQL backup and archived WAL reproduced four distinct pre-open health reads. At 06:00:33, 06:01:33, 06:21:03 and 06:28:18 Pacific, the signed dashboard's PAPER revision was respectively 24350, 24351, 24370 and 24377. The current revision and account sequence were each exactly one ahead. The dashboard and both financial receipts were inside their published windows. The financial receipt versions, clean reconciliation 689, review head and active automation lease term still matched their signed coordinates. Later recovered snapshots had caught up. The first two failures followed separate writes a minute apart.

The first three account appends changed equity alone. The human dashboard remained current. The last append also added the one-time opening observation. The independent collector had checked native positions against the clean journal, found no open orders and confirmed the waiting plan and automation term. WebKit rendered a dated status at 06:28:18.764 and returned to healthy at 06:28:23.786. Its earlier dashboard receipt was still within its ten-second window when the marker was inserted.

| Strict 503, Pacific | Account transaction committed | Next dashboard commit after sample | Next sampled strict 200 |
| --- | --- | --- | --- |
| 06:00:33.558 | 06:00:31.019 | 06:00:34.048 | 06:02:33.556 |
| 06:01:33.553 | 06:01:32.614 | 06:01:34.951 | 06:02:33.556 |
| 06:21:03.558 | 06:21:02.650 | 06:21:04.244 | 06:21:18.542 |
| 06:28:18.551 | 06:28:15.496 | 06:28:19.736 | 06:28:33.547 |

Commit times come from the archived WAL. The monitor recorded HTTP at discrete intervals. At 06:00:31.038 a publisher that had already sampled the prior revision committed 19 milliseconds after the new account transaction. The dashboard generated at 06:01:31.831 had caught up to that first account before the separate 06:01:32.614 transaction advanced it again.

## Decision

Strict health and acknowledgement require current, independently published dashboard subjects. Preserve the 503 between an account commit and the publication covering it. When a superseded fast publisher is waiting on full composition, completion of that work wakes the existing publisher once. Keep the normal fallback timer and the one existing publisher.

For a human read before the bell, prove one newly appended opening observation on the current owned PAPER plan in the request's read-only transaction. Use the signed account and observation anchors, exact guarded revision change, physical row versions and the original trigger predicate. Compare every account field except sequence, observation time and positive equity. The new row may additionally contain one previously absent opening receipt. Revalidate its complete contents against the current native owner, waiting cycle, execution time, lease fence and latest clean reconciliation. Require the original PAPER and SHADOW financial receipt versions and prior signed broker row to stay current. Reject additional changes, malformed or mismatched receipts, expired evidence and clock crossings. Preserve the original dated broker facts and resource deadlines. The next composition can publish the newer observation clock. The proof has no financial verification or acknowledgement authority.
