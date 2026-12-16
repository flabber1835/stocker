# Persist unresolved account verification across supervised sessions

Use a nullable final verification timestamp on the exact approval. An RC1
supervised opening with a committed intent, submission claim or quiet-day
receipt and no verification timestamp is pending. This makes the existing
synchronous pre-dispatch intent the durable start marker. No new gap opens
between a separate flag and the first intent. An unused approval with no
side effects is not an attempted opening. Upgrading the dedicated journal
through its existing initialization treats prior attempts as unverified.

Only independent checks of the entire ordered fill sequence, broker activity,
cash, holdings and any required quiet receipt can set the timestamp. Clear a
previous attestation before repeating verification, so a crash or a new
discrepancy remains visible. Status lookup alone never clears it.

Show all pending dates in the read-only journal. Block new approvals and
other openings under the account lock while retaining exact same-opening
resumption, lookup recovery and verification. No schema changes are applied
to an installation by this change.
