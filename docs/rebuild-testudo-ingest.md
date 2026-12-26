# Testudo observation ingestion and replay

The isolated close worker retains all available native daily captures
through the due session before reading the strategy journal. Start with
the latest date and work back through any unimported files. Commit each
verified observation separately. A strategy halt, absent predecessor,
damaged older file or interrupted journal update cannot roll back a later
market observation. Retry ingestion on the next close invocation.

Use the existing private receipt and host checks. Do not acquire a
provider client or alter the collector. Open its read-only connection
only when an import or a file-based verification requires it. Never
automatically import a retrospective repair. Owner review remains
mandatory for it, including its first advance from the database.

For scheduling and health, read only the date and receipt digest index.
Before advancing a session, validate its complete observation and the
previous one against the pinned journal boundary or seed. The collector
files may be absent once stored. If a receipt file still exists, it must
agree with the database. Reject any corrupt observation in place.
Use the older file-based verifier only for dates absent from the database,
including a journal that predates this schema. Preserve all sequential
replay, prior action, identity, eligibility and signal checks.

Use the compact strategy read for status and close bookkeeping. A backup
still reads the full checkpoint. No trading authority, broker connection
or release switch is part of this change.
