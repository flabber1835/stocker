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

For every opening interval starting just after the 300th close, require
distribution ex-dates on trading sessions. Include holidays and weekends
before the first modeled opening in that check. The empty book at this
boundary earns no payment.

Measure each prior leader's return only with a traded mark, including the
40 returns used to initialize leadership. A nonzero provider price with
missing or zero volume cannot establish a return. Preserve unrelated
candidates' price histories and the existing checks for exceptional marks.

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
Version 5 derives each of these 41 observations from the history through
that observation's close. A later break in price basis or identity cannot
erase an earlier ranking. Reuse a screened row across the window when it
still covers the first measurement date. For a shortened row reconstruct
the affected prefixes from the original dated bars and action boundaries.
At each step require the prior leaders' returns, including the same checks
on non-session events and independently confirmed survivor marks as during
the following simulation. A separate origin leader proof covers the first
40 returns on new acquisitions. Never infer missing evidence on old ones.
If a pre-version-5 acquisition already sealed `leader-proof` or
`special-proof`, it cannot take a supplement. When the corrected
calculation requires missing origin evidence, leave that directory intact
and start a fresh acquisition in a new directory. The new evidence must
still prove the return before formation can continue.

New qualifications and initial handovers require `rc1-formation-5`.
Versions 3 and 4 retain their original calculations only for byte-exact
verification of existing reports and retries of their recorded handovers.
No fallback to an older calculation follows a failed current qualification.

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

## Foreign cash dividends in retrospective formation

For this rehearsal only, review one ordinary foreign cash dividend
against a separate dividend-adjusted SIP series for the same literal US
listing. Keep the original foreign flag and exact reported gross rate.
Require independent CUSIP confirmation, a unique event, matching
effective date, an explicit valid payable date, no special or due-bill
terms, no other effective action and no conflicting currency. An absent
currency is insufficient on its own. Reject an explicit non-USD rate.

Compare the preceding session and ex-date. Match the raw bars to the
formation panel. For each day require positive identical volume and a
single scale factor consistent with all four raw and dividend-adjusted
prices. Bound rounding by half the last displayed place, capped at half
a cent. The factor before the event divided by the one after must agree
with one minus the reported per-share rate divided by the previous raw
close. Require evidence of a strictly positive change, with no possible
rate a cent above or below the stated one. Reject inconsistent or absent
prices, overlapping zero-change intervals and ambiguous terms. Bind
the extra responses to the same acquisition and verify offline.

This is a model of the gross distribution only. The two series are
different Alpaca products and share a provider. They cannot prove actual
currency conversion, withholding, fees, or credit to a broker account.
Count the reviewed events in each daily record. Retain all existing
limits on PAPER, account cash, daily feeds and execution.

## Review special dividends in the offline rehearsal

For a single special cash dividend, domestic or foreign, require the
same source identity, single event, explicit flags, payment terms,
currency and separate four-price checks as for foreign cash above.
Require a record date equal to the ex-date and a payable date on or
after it. Refuse a conflicting effective date, mixed components, a
subtype, a due bill or a second effective action. Keep the provider's
original flags and exact gross rate. Include separate counts of foreign
and special events in the trail. A foreign special event counts in both
and creates at most one entitlement. Daily processing, broker cash and
trading permissions are unchanged.

Preserve the existing foreign price requests and receipt byte for byte.
Fetch and bind a second set of raw and dividend-adjusted bars for domestic
special dividends on new acquisitions. Older sealed runs may have only
the foreign receipt. Never amend them or use the absence of a receipt to
waive a price check. If a required price is missing, stop. Verification
uses only the evidence captured for that run.

## Continuing leadership prices across a ranking boundary

During replay, stop if a structural action falls strictly between two
consecutive trading sessions for a prior leader, a holding or a pending
entry. A traded Monday close after a Saturday rights distribution cannot
establish a return from Friday. For other stocks, keep the normal history
cut and allow prices after the action to start a new series. Actions on a
trading session still follow the dated evidence checks below.

An action can end a usable ranking window while the same stock continues
trading. For yesterday's unheld leadership member only, use its actual
split-adjusted close once when it remains the parent in a spin-off or
is the continuing buyer in a stock or mixed merger. Match the effective
role, date, identifiers, literal ticker, current asset and exchange.
Require the existing dated auction evidence, positive traded closes on
both consecutive sessions, unchanged price basis, a matching prior mark
and one unambiguous event. Reject an overlapping cash action, missing
quote, terminal name, substitution, unconfirmed identity or changed
basis. Require the ordinary close for holdings and pending admissions.
Never repair a ranking, extend the history, import a successor price,
award a distribution or change portfolio ownership through this rule.
Record the exact action fingerprint and price used for each such return.
Continue to use the ordinary split-only leadership calculation.

A new download captures the extra identities before sealing. For the
already sealed rehearsal only, an explicit companion directory can bind
missing action identities and domestic special prices to the original
input digest. Create it with `--supplement PATH` on an interrupted run
with no final report and the same reviewed capital. Check the active
identities again. Use `--resume --evidence PATH` to replay and
`--verify --evidence PATH` to reproduce the report. Never change or
substitute any of the original inputs. Verify both receipts before and
after calculation. No new start can use an evidence directory.

## Fresh cash-buyer evidence

For a new 426-session capture with cash mergers, include the current
buyer receipt under the same seal. Preserve old acquisitions with no receipt.
Use the original action capture and the dated asset lookup in the
current acquisition. Store the lookup time and bind the lookup, action
fingerprint, asset, previous session and event session. Reconstruct the
proof offline before use. Bind each attempt to the hash of the original
listing response and require retrieval at or after that response. Keep a
negative or conflicting answer as an attempt. Use one response per buyer
CUSIP, bound to every eligible event and a single asset in this capture.
Never override a conflicting response with an offline study lookup.
A supplement, reviewed historical study or
daily adapter cannot populate this receipt for an existing capture.

Consider only a single cash acquisition by a continuing security.
Check explicit distinct identities, positive cash terms, eligibility,
the full participant index, both sessions and any intervening date for
overlaps, including unnamed or partially named buyers. Refuse aliases,
other relevant actions and unresolved removals. An unprovable candidate
receives no mark. An unavailable lookup or disputed receipt cannot grant
authority. Before using a mark require the unchanged prior leader price,
valid traded closes and consistent prices on both bases. Never use the
mark for a holding or queued purchase. Use the actual close once for
yesterday's basket while retaining the break for today's ranking.
No settlement or account movement follows from this proof.

### Cash buyer scope for new acquisitions

Use `buyer-close-v2` for new captures. Keep v1 replay and captures with
no receipt unchanged. Never combine versions. This policy concerns only
the actual close of a verified, unheld continuing buyer for the preceding
basket. Retain all source rows, every ranking break and the previous
membership. It grants no permission for settlement, daily review or orders.

Check the preceding session, intervening dates and effective session.
An unrelated **cash-only** row may omit both buyer fields. Require an
explicit target with valid identifiers, positive cash, dated payment
no earlier than the effective date, no extra terms, no repeated target
and no connection to either named party. Keep the target searchable
through identifier pairs, aliases, US ISINs and nested deliveries.
If the unspecified buyer were this same buyer, its existing shares would
still receive no distribution and undergo no conversion from that cash
purchase. Its actual traded price already reflects the cost. Never infer a
party, adjust the prior ranking or extend price history from this argument.
One supplied buyer hint without its partner still blocks.

An undated removal can be isolated only for the exact acquired security
of the named deal. Require a bare removal processed after the deal, a
dated cash payment term, and exactly these two mentions of that target
in the entire capture. Independently verify an inactive US listing by
the target CUSIP. Exclude its symbol and asset ID from the complete
active non-OTC directory and the strategy panel. Check earlier lookup responses for
conflicts. Do not date the removal or infer that payment happened.
Bind both lookups to the acquisition and the fingerprints of all relied-on
events. Recheck the proofs on offline replay. An absent or uncertain
proof supplies no price. Older retrospective approvals cannot supply it.

## Hand the verified book to the offline opening journal

Keep cold acquisition and verification independent of account execution.
Once a formation is complete, use a fresh offline database initialized
with `init-db`, the same session and capital, a nonzero simulator UUID and
the SHA-256 printed by the reviewed formation. From `rebuild/` run

```sh
python -B -m stocker_batch.rc1_handover "$CLOSE" "$RUN" "$SIM_UUID" \
    --cash "$CAPITAL" --sha256 "$FORMATION_SHA256"
```

Set only the offline `STOCKER_PLANNING_DSN`. Include `--evidence PATH`
for a formation with a bound supplement. This command independently
reproduces the sealed run offline. It checks the expected digest before
publishing anything. Under the offline writer lock, replay the 127
observations into the checkpoint journal. Save the final book, peak,
measurement history, screened 300-close panel, account binding, cash
and next opening together. Do not advance the book a second time at
the handover close. A repeat must verify the same publication without
resetting balances. Refuse a different origin or a later journal.

Keep the retrospective panel separate from dated OpenFIGI observations.
On the next consecutive close use a fresh inventory and carry history
only for identical verified listings. Require the usual independent
opening review and action evidence. A new listing starts its own history.

The first simulator opening starts entirely in the reviewed cash. Retain the true
previous controller decision for reporting. Size the initial allocation
from scratch even when exposure is unchanged, using the same transition
calculation as the simulator. No old positions, claims, modeled income
or fills enter the account. Recover by the original plan and order IDs.
Subsequent sessions use ordinary allocation rules. The handover supplies
a plan for simulation and comparison only. It grants no trading approval,
contacts no broker and starts no timer.

The separate execution-only [PAPER handover](rebuild-migration.md)
can reconcile an existing account to that target. This does not populate
the simulator from the account or change the ordinary first opening.
