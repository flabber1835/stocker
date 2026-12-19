# Mobile snapshot sources

The private display reads three independent observations. Missing, stale
or inconsistent evidence makes only its own section unavailable. No reader
changes data, places orders or certifies that automation is running.

* An optional dedicated PAPER binding permits only account and position
  reads through the existing client. Require the pinned account, USD,
  finite balances, unique long positions and reported market values.
  Use the time just before requesting data as the snapshot timestamp.
  Never estimate balances from approvals or the shadow book.
* For planning, require the expected shadow owner, most recent published
  close, matching panel digest, undisputed plan and its checkpoint in one
  repeatable read. Use the same approved decision as the dashboard. Display
  model entries and exits, never account order instructions. This read
  does not rerun historical simulation or rehash the rolling panel every
  five minutes. Full replay and panel verification remain independent.
* For PAPER, require the pinned, dedicated journal and no unresolved
  attempts. Check the latest five approvals against their stored proposals,
  submission ownership and outcomes. Emit only confirmed fills, with a
  stable SHA-256 identifier derived from the local order ID. Publish no
  original ID, raw evidence, account number or broker message.

Use the exchange calendar and New York time. Accept today's plan only
after close and require it from 17:10. Accept today's verified opening
only after the exchange opens and require it when the opening window
ends. On non-session days use the preceding session. An expired observation
is a failed display check, never a reason to alter trading.
