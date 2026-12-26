# Checking the rolling Testudo window

Keep the complete epoch and subsequent observations independently of the
working price window. On a real advance, lock and validate the journal once,
load its matching rolling inputs and use that same locked predecessor for
the single append. Any error rolls back the close and its new inputs.

Routine status and catch-up probes need the verified tip, identities and
receipt boundary. A new rolling input stores the original 32-byte digest
followed by the SHA-256 of the raw price history and a domain-separated
SHA-256 over the original digest and the exact compressed history digest.
This lets PostgreSQL hash the packed bytes and return only the proof,
identities and boundary for these probes. Verify all three bindings and
the journal before reporting health. A compact result carries no usable
price history. Actual advances, backups and manual restores require full
history verification. Older 32-byte rows take the original full verification
path until a successful close writes a new checkpoint. Do not rewrite a
checkpoint merely to optimize a read. Use a compatible reader after the
first new write.
