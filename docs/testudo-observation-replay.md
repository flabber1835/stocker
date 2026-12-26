# Rolling forward without the collector

Prefer the complete, validated local observation for both sides of a daily
transition. The epoch keeps its own approved corporate action boundary.
After the epoch, match the previous receipt to the rolling checkpoint.
When receipts also exist on disk require byte identity. A disagreement
or damaged database record stops the transition. Never substitute a file
to hide the conflict. Use the previous collector path only when a dated
record is genuinely absent, to support existing installations.

Retrospective records retain the reviewed predecessor and approval. Require
the same owner approval again when explicitly advancing that transition.
The unattended worker cannot authorize this. Already committed transitions
can be checked and retried without changing state. The replay reads no
account information. It neither restores a host nor authorizes trading.

With a local observation schema, first store any reviewed recovery using
`testudo_evidence.append` with the exact session, receipt SHA-256,
predecessor and approval digest. Refuse a file-only transition until
enrollment succeeds. An interrupted advance may reuse that same stored
record. The collector lock ends at the end of ingestion, before replay.
