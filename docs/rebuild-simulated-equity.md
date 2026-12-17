# Verify RC1 simulated closing equity

Before reporting the latest close, preparing or resuming a rehearsal,
sizing a simulated opening from the close or publishing a projection,
replay the account's own receipts and compare the saved equity for the
exact publication and session. Use posted cash and the positive positions
at that close, before any successor postings or fills. Continue replaying
to check current balances without resolving an UNKNOWN outcome. Direct
projections can still use manually prepared openings. Restart and backup
still require scheduled rehearsal evidence.

Use the frozen raw stock closes and the verified panel's BIL close. When
collection replaces the single rolling panel, carry the preceding panel
digest and BIL close for one session in the new panel. This permits a
publication retry even after the BIL price changes. Keep origin captures
unchanged. Previously published panels remain readable. If a pending roll
lacks evidence for a held BIL position, block for review. Never substitute
an opening quote, a newer close or a shadow value for a missing mark.

A mismatch blocks the operation without returning an equity figure or
rewriting the journal. The extra panel evidence stays outside strategy
inputs, plans and PAPER execution.
