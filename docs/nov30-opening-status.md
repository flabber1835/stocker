# November 30 PAPER opening status

The browser can receive a valid same-origin response whose time limit expired during delivery at the opening bell or the scheduled execution time. It must discard that document. The loaded dashboard retries once promptly when this happens. Further expired responses use the ordinary retry delay. Invalid documents, network failures and offline behavior keep their existing handling. The browser never extends a document's lifetime.

The response server time distinguishes two expiry cases. A document already at or past its deadline at that timestamp withdraws current status immediately and uses the five-second backoff. If the document was still valid at the server timestamp and the bounded request duration takes it past the deadline, the previous proof may last only until its own expiry while the client makes one prompt reread.

During opening reconciliation, a funded dollar purchase can reserve cash while the current account collector and command journal agree that its order is working. The display may report a pending check when the verified funded-basket receipt belongs to the same account and plan, its working orders match the journal and clean reconciliation, and either the scheduled wake is still ahead or the current fenced recovery callback is running. The earliest applicable evidence expiry still governs. A broker contradiction, unknown outcome, or unrelated retry cannot supply that proof.

The machine health route requires a current strict observation. A browser can display independently revalidated rows during a handoff. An HTTP 503 accompanied by a current dashboard can reflect this difference. The retry warning at 06:39 Pacific was delivered once through the alert outbox. Its WARN severity does not contribute to the critical acknowledgement count.

At 06:33:07 Pacific the operator history recorded warnings on automation,
transport, broker and trading run. At 06:33:31 it recorded their recovery.
The 06:33:33 and 06:33:48 responses carried only the historical
`REVIEW_REQUIRED` reason, with empty current warning and blocking lists.
That acknowledgement concerned the earlier transition. It did not suspend
the pending order.

The verifier yields its child slot while a foreground writer owns the scan.
A changed subject keeps its original 300-second queue budget and 600-second
supersession deadline. At 14:39:40 UTC the coalesced SHADOW check reported
that its original queue budget had expired. At 14:41:34 the supersession
deadline elapsed during a subsequent foreground wait. The recorded exception
fingerprint identifies the latter cause, but the deferred path reported a
generic transport failure. Preserve the already latched supersession diagnosis
when a deferred wait exits. A foreground wait that exhausts its own budget
still reports that cause. A fresh completed check can restore current status.
