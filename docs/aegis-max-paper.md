# Aegis Max isolated PAPER opening

The initial approval below covers one opening. See [recurring authorization](aegis-autonomy.md),
[continuation sizing](aegis-continuation.md) and [action evidence](aegis-events.md)
for the separately authorized recurring PAPER mode.

## Max opening reliability

See [opening qualification](aegis-execution-stress.md) for the timed
rehearsals and handling of delayed balance updates.

The recurring worker can repeat a transient broker read once while the original
opening is still authorized. The retry requires a clean journal, no session
approval, claim or intent and enough time for a fresh observation. Keep the
account lock and request budget across both attempts. Never retry a submission.

For the synchronous opening only, gather inventory first. The immediately
following approval review independently checks every asset and brackets the
asset sweep with fresh account evidence. Repeat the asset checks before
dispatch and for the individual orders. Standalone preflight and preview
observers still complete their own sweeps.

A broker acknowledgement may precede a sequence of fills. For Max only, poll
the original identity through bounded additional waits while authority, clock,
time limit and request capacity permit. A temporary status is never success.
After uncertainty, preserve the intent for an original-ID lookup. A missed
trade, formation or unresolved approval still requires review. Never send
orders from recovery.

### Proving a missed zero-trade day

For a recurring Max continuation only, the same-day recovery worker can
record a verified zero-trade day after the cutoff and before market close.
It requires a complete pair of source archives, the exact preceding verified
book, no approval or intent for the day, no hold, unchanged ownership and
exposure, and an empty plan. Require the usual issuer, asset, price, posting,
cash, position and market clock checks. Reject unsettled rights, changes of
ownership, structural events, cash adjustments, residual funding and trims.

Check both open orders and [all order statuses](https://docs.alpaca.markets/us/reference/getallorders-1)
since just before the preceding close, before approval and before commit.
Even a canceled order prevents this proof. The broker interface is GET-only.
Save the empty approval, no-trade receipt and verification together. Report
`AEGIS_NO_TRADE_VERIFIED` with zero fills. Any drift rolls back all three.
The normal opening and original-ID lookup windows stay unchanged.

### Repeated work

Reuse the just-built Max preview only before the broker observation in this
invocation. Rebuild it after that observation and again before execution.
A fresh empty approval with no adjustments may reuse its asset sweep.
The next sweep detects later asset status changes. Continue independent
account verification before and after the receipt. Keep all pre-send checks
for orders and repeat the history checks at approval and execution. Avoid
the adjacent duplicate history pass when no account adjustment requires it.
No broker data carries across invocations.

The daily worker checks the decoded supplement before publishing it.
The transition checks the stored bytes independently. Unsupported legacy
consideration still reserves its symbol for conflict detection.

Use separate budgets for stock entries and the defensive fund. The stock
allocation deducts outstanding stock obligations once. Actual posted cash and
power still constrain every purchase. On new Max purchase groups with tight
capacity reserve an extra half cent per possible preceding rounded debit,
rounded up to whole cents, before freezing the orders. Original approvals and
their original pricing rules remain reproducible. Never reduce the per-buy
dollar reserve or count unposted income as available cash.

## Formation evidence

For each new purchase compare the broker clock to the host within two seconds,
require both clocks to have reached the scheduled start and require the
exchange calendar close. Under the existing account lock a
broker order ID may identify only one intent. Reject conflicting acknowledgments
before a further claim. Preserve an uncertain submission for lookup only.

Formation receipts and fill activity must occur within regular hours from the
scheduled opening attempt onward. Allow two seconds for clock differences
at dispatch and observation. The latest component execution must agree with
the completed order within two seconds, in either order of arrival. This is
an evidence tolerance, not an extension of the dispatch window. A late fill
can be confirmed during read-only recovery. Recheck the same conditions when
reading receipts. Re-entering an already verified opening requires fresh
account, positions and activities just like verification in recovery. Neither
entry point may submit a replacement. For a canceled or expired partial order
check the times of the individual executions without requiring a completion
timestamp. It remains a partial outcome under review.

Record the local time of each durable Max intent before dispatch. Forbid
execution evidence earlier than that intent beyond the two-second tolerance.
When provided, broker creation and submission times must also fit between
the intent and the observed completion. Preserve the same checks on lookup.
The isolated formation starts with an empty journal. Existing non-Max
receipts do not acquire new requirements.

Keep the explicitly reported six-place price on a canceled or expired
partial buy. Apply the same independent component and cent checks used for
a full execution during manual reconciliation. Never promote it to filled.

## Post-audit verification rules

Immediately before each Max submission, including BIL, compare the complete
observed position set, asset identities and quantities to starting positions
and the ordered prefix of confirmed executions. Hold on disagreement.
Keep claims durable and never repeat an uncertain submission. A replay of an
already verified opening checks the local receipt chain without sending orders.
Scheduled observation rechecks the account without clearing its earlier
attestation. Report batch progress separately from an individual order lookup.
A held installation may only inspect an existing claim under its recorded
authority through a read-only path. A hold must never enable dispatch.

Require corroborated execution identities, quantities, principal, rounded and
ceiling cents and posted cash for any provider-specific precision treatment.
If that proof is unavailable or ambiguous retain the strict refusal. Preserve
other execution contracts, the original single-session scope and account.

The $125k Testudo PAPER account has independent opening authority. Production
credentials, Rebuild, the research collector and the offline rehearsals are
outside that authority. The collector remains disabled for trading. An owner
mandate binds the PAPER UUID, BIL UUID, starting cash and allowed opening dates.
There is no authority from a preview, telemetry, the display or a saved order file.

The opener locks the installed daily chain and reads the immediate predecessor
close from the reviewed epoch, the full 60 helper set and the native collector.
Reject stale or missing closes, divergent lineage, ambiguous identities, review
flags, a mismatch in valuations, or an unexpected account or journal. Today's
opening must be the reading's next session. Use the continuous controller and
the strategy's sizing with actual 1x PAPER buying power and verified identity.
A dedicated guarded projection enters the same admission, dispute, funding,
approval, claim, submission and reconciliation checks as supervised Testudo.
For every proposed equity purchase, resolve the issuer using the current SEC
reference and reject a changed CIK when the model has a historical CIK.
Ignore leading zeros. One documented succession below binds the exact older
model identity to its current listing for this formation. Historical SID labels provide
no CIK evidence and still require a unique current issuer. A pending strategy
band adjustment cannot be combined with initial sizing at positive exposure.

### FTI issuer evidence

The reviewed v7 book carries the earlier FMC Technologies CIK 1135152 for
security 13303. [The former issuer](https://www.sec.gov/Archives/edgar/data/1135152/000119312516793130/d312502d8k.htm)
reported the business combination. [TechnipFMC confirmed the completed merger](https://www.sec.gov/Archives/edgar/data/1681459/000168145919000084/technipfmc-20181231x11xk.htm)
on January 16, 2017 and trading under FTI. The [September 2026 Form 10-Q](https://www.sec.gov/Archives/edgar/data/1681459/000168145926000053/R1.htm)
identifies the NYSE ordinary shares as CIK 1681459. For December 29 only,
require the precise listing UUID and composite and share class FIGIs from the
reviewed book, fresh native confirmation and this current SEC identity.
Record the link in the approved proposal. The research issuer is unchanged.

### Dispatch
Leave the original rehearsal refusal in force. Recheck authority and source at
dispatch. Never replay an uncertain submission. Recovery may look up only the
previously claimed client order ID. A complete sequence of receipts may be
verified against the broker and attested locally. A partial sequence cannot
trigger another order or count as a completed opening. Recheck the receipts
even for a previously verified session.

Run checks after collection and before the next open. Begin at 09:32 New York
time within the existing opening window. Fail closed on a missed session, stale
data, an unverified predecessor, unexpected cash or positions, a disputed issuer,
an expired mandate or loss of authority. A timer is never approval by itself.
The public status must distinguish a model projection from broker executions.

## December 29, 2026 formation

This release covers the initial allocation from exactly $124,999.68 of USD
cash in one unlevered simulated account. It expires after this opening.
It cannot import positions or carry fractional obligations across sessions.
Continue daily research as usual. Before automating a later rebalance, verify
the first approval and its receipts, the continuous exposure of the previous
session, the surviving lot identities, fees and any unspent budgets. The older
three-setting continuation is ineligible for this purpose.

The owner file lives at `~/testudo/paper-state/mandate.json` and is pinned by
digest in the user units. Creating `~/testudo/paper-state/HOLD` as the Testudo
user prevents new dispatches. It does not cancel an order already sent.
Consult the private PAPER journal and the broker before any recovery action.
Use `journalctl --user -u 'aegis-max-paper-*'` for redacted outcomes.
The preflight runs at 17:45, 19:45, 21:45 and 23:45 Eastern after Monday's
collection and at 08:45 and 09:20 Tuesday. Each is read-only at the broker.
The 09:32 opener independently repeats the checks, even if a preflight failed
or the machine missed it. No late replay is scheduled. At 09:47 and 10:05
the lookup worker checks receipts. An unresolved outcome requires review.
The display continues to show the strategy book. Use Alpaca PAPER for fills.

### Native prices on a fully filled buy

When the broker reports a six-place weighted average, reconstruct the
trade from every native fill. A higher reported average can agree on
the cash debit and cross the next cent when rounded up for sizing.
For a completed Max multi-fill buy, require the average to be within
the observed prices and less than one millionth of a dollar per share
above the exact mean. A one-cent ceiling difference requires the native
ceiling to equal the posted debit and the higher ceiling to equal the
unclipped principal. Both calculations must preserve the same principal
and reserve. Verify the entire account against independent activity.
Other discrepancies still require investigation.

### One-time completion evidence

The operator authorized completion of the 18 remaining purchases from the
December 29 formation. Ten were submitted under that authorization. A
separate authorization covers the eight that had never been submitted. The
regular opener and lookup worker retain their existing hours and permissions.
Receipt validation grants no dispatch authority and creates no new plan,
approval or order IDs.

Retain the original two receipts, approval, funded amounts and claim history.
Each additional intent must preserve its real timestamp and a
`max_completion` record in the journal before submission. Retain both consumed
authorizations for audit. The fixed December 29, 2026 receipt sequence is

- Purchases 1–2 retain their ordinary opening evidence.
- Purchases 3–12 retain the original `aegis-completion/1` manifest and its
  actual start of 15:50:30.865429 UTC. Its 18 purchase fingerprints remain
  unchanged. This marker is invalid for the final eight purchases.
- Purchases 13–20 require `aegis-completion/2`. Its separate digest binds
  the eight remaining purchase identities, original permit digest and
  original launch time. All eight must share a single new start. The full
  interval must fit between 16:06 and 20:30 UTC.

Each interval lasts 15 minutes. The first two minutes are reserved for checks
and the end is exclusive. An incomplete opening must match an exact prefix of
the approved sequence.

Replay checks the journal evidence independently of any running recovery
process. Existing account, broker, fill, cash, position, clock skew and
regular-session close checks still apply. A fill can arrive later than its
submission window. Keep the receipt validator in future releases.
