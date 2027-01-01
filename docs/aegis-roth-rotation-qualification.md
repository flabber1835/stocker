# Aegis 5.45 — Rotation and idle-session continuity

The January launch needs reproducible evidence for two PAPER scenarios. Keep both
in the mandatory offline CI set. Require each interruption and failure case
by its full test name, so dropping one parameter cannot pass on the strength
of its siblings. Exercise the Roth journal, dispatcher and
recovery checks through their normal interfaces on disposable PostgreSQL.
Use synthetic observations and an in-memory broker transport. These tests have
no production account access and confer no execution authority.

## No orders due (PAPER comparison 120)

Disconnect before an idle claim, after the claim, and after confirmation.
Reconnect using a new database connection and reconcile two independent
all-status order sweeps. Verify the same durable history after a repeated
recovery and a private restore. The next no-order session must also confirm
without another simulated order. This exercises committed boundaries. A
database connection close does not simulate a power failure or missing WAL.

## Two consecutive rotations (PAPER comparison 133)

Use three consecutive sessions to form twenty stock positions, move entirely
into BIL, then return to twenty stocks. Validate each client identifier, side,
size and inventory change. Use the PAPER timing sample with simulated partial
fills, separately delayed cash and buying power, and a finite opening window.
The positive scenario assumes explicit eligibility for posted proceeds, zero
verified selling fees, fixed prices and some cash retained by the shadow book.
It does not establish broker eligibility, settlement, latency or actual fills.

Check the refusal paths separately. Missing proceeds, absent fee evidence and
insufficient reserve must never authorize replacement orders. In particular,
an exactly exhausted target cannot be forced through the existing funding
guard. Keep the guard and capital policy unchanged in this qualification.
Compare the old PAPER rounding decision on the identical twenty gross budgets.
PAPER may clip the final purchase. The present Roth guard refuses a clipped
group, including one that needs only ten cents of additional reserve.
Do not infer a completed sale from an ambiguous terminal message. Preserve
its identity for reconciliation. These tests leave the January launch held.
