# Rebuild backtest sessions

The rebuild entry point for historical strategy evaluation is
`stocker_batch.rc1_backtest.sessions(panel, cash, plan=..., histories=...)`.
Supply a verified historical panel, initial Decimal capital and, where
available, a separately prepared spin plan and reviewed depositary
histories. The evidence preparation tools check the original captures
and approval scope. The session engine does not acquire data or grant
approval. The protected reference backtest remains available for
comparison.

Use one consecutive XNYS calendar. Validate benchmark coverage,
permanent IDs, unique symbols, aligned bars and event coordinates.
The first 300 sessions establish the signal window and initial
decision. From the next opening, read complete groups for holdings
and planned entries through the shared historical adapter. Check
continuing leaders, then advance the same Wealth Core book, measure
the resulting state and update the exposure controller. Yield one
completed close at a time. Carry forward the book, prior measurements,
peak and controller. A later observation cannot change a previous
close. Consumers must drain the iterator before reporting a complete
result. A truncated prefix does not qualify a cold start.

The restart check serializes those four state components between
closes and requires equal reconstructed objects before proceeding.
It does not authorize a different start date or a second seed.
A held parent needs its separately verified structural evidence.
Missing permissions remain a refusal in every adapter.

The bounded cold-start reader uses exactly 426 input sessions and
requires simulated ownership. Its prior sealed-report verifier can
select the previous interpretation explicitly. The remaining steps,
including the controller, are common. No account or simulator state
enters the historical loop.
