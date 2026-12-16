# Fresh RC1 book formation

A new offline cold start requests a new Alpaca stock directory and
OpenFIGI classifications. It retrieves SIP bars, corporate actions,
expired contract reference data, dated stock identifiers and official
closing prints from Alpaca. An empty directory is required. Never use
the original rehearsal, a legacy installation, a research archive or
a previous run as the source for a new start. Resume explicitly in the
same private directory after an interruption. Ordinary restarts preserve
the existing book. No broker holdings, balances, orders or trading
journal may be used. Confirm the dedicated identity before online reads.

Follow the [current-window contract](current-window-formation.md). Take
426 completed XNYS sessions ending with the selected close. There are
299 feature-only closes, 126 formation decisions and one final decision.
Use the pinned 300-close strategy start at session 300. The next 126
sessions apply the pending opening, then measure ownership, leadership,
drawdown and Sentinel at the close. Never seed from an earlier plan
or copy its controller. Use the explicitly reviewed simulated capital.
Leave any existing journal intact. This is a separate rehearsal and
cannot authorize execution.

## Acquisition

Record the actual acquisition times of the starting directory and each
classification batch. Use the most recently completed close after the
SIP delay. The reference information is current at acquisition. A run
can take over an hour and cross midnight. Preserve the actual timestamps
and verify the same directory again before sealing. Never insert these
observations as historical directory snapshots. This is retrospective
research on the current universe. It can exclude delistings and stocks
with limited evidence and cannot establish point-in-time equivalence.

Classify in directory order. Request literal raw and split SIP bars
for eligible stocks in groups derived from 200 consecutive directory
rows. Require raw BIL and total-return SPY data across the entire axis.
Bind saved pages to session, route, query, adjustment and continuation.
Use the existing dated-evidence rules. Seek a monthly expiry at or
before the 252-session feature history, the first 167-session ranking
window and the final ranking window. Dividend identifiers with fresh
CUSIP confirmation may supply earlier dates. Exclude conflicting
identities and require primary-market close evidence. Keep short
histories short. Never use a later bar to price an earlier position.
Checksummed inputs are private to this acquisition. Fail closed on
mismatch. No secret, broker identity or market payload belongs in Git.

## Historical ownership

Replay on the frozen candidate universe with 300 sessions per close.
Use the native 41 leader marks and four earlier rankings exactly once.
At each next open apply effective splits and ordinary USD dividend
entitlements before the modeled sells and buys. Require the same stock
in a separate CUSIP lookup for an effective distribution or split.
Reject ambiguous terms, unsupported transformations affecting a held
name, a missing leader, or unverified prices. Use V3's modeled next-open
dividend credit only inside the shadow book. It cannot establish receipt
or spendable broker cash.

Use the canonical V3 book, RC1 measurement history and Sentinel decision
for every close. Roll forward ownership, outstanding claims, rank history,
peaks, cooldowns and controller state without reading any broker outcome.
The current-universe membership and retrospective identity test are
limitations of this rehearsal. Within that universe the strategy sees
only the current and preceding prices. Use a distinct final checkpoint
and daily audit trail. Recompute independently before saving results.
No simulated execution requests or PAPER publications are created.

## Run a new cold start

From the reviewed Linux rebuild directory with the dedicated read-only
provider bindings, choose a **new, nonexistent** absolute directory under
a private parent and the reviewed simulated cash. For example, after the
December 15 close and the publication delay that same New York evening:

```sh
python -B -m stocker_batch.rc1_cold_start 2026-12-15 "$HOME/private/new-run" --cash 125000
```

Append `--resume` only to continue an interrupted acquisition or
calculation for that same close, directory and capital. A completed run
cannot be resumed. For an independent offline check use `--verify` with
the same arguments and no provider bindings. The command acquires a
directory lock, checks the current identity list again on completion of
acquisition, then binds the source file names and SHA-256 digests,
session and capital in a private receipt. After that point no network
access is needed. Check the receipt before and after calculation.
Compare two full calculations before publishing the private
`formation.json` once. Verification must reproduce it exactly. Only
a summary is printed. A failed run confers no authority to trade.
