# Proving startup and restore recovery

**Proposed acceptance tests for [the recovery design](rebuild-startup-recovery.md).** The [historical investigation](rebuild-recovery-evidence.md) tested calculation restart, one restricted daily prediction and simulated interruptions. The full acceptance protocol, multi-day data acquisition and replacement host remain untested. No operational backup, NAS access, physical shutdown, broker connection or order is needed for the first tests.

## Pass conditions

A qualifying run must give three independent answers.

1. **Model continuity.** Given the same verified predecessor, decisions, source versions and rules, do all daily results agree with an uninterrupted reference?
2. **Evidence availability.** When the Dell really missed observations, can the selected independent source supply everything required, on time and without future knowledge?
3. **Account integrity.** Does the recovery report exactly what happened at the account, identify what remains unknown and avoid every historical submission?

A successful first result says nothing about the second. A safe refusal passes a negative test but does not count as a successfully recovered outage. Count dates actually recovered and report every stop.

## Next experiment with real dated inventories

Begin with four ordinary closes under the same rules. Keep the first as the verified predecessor. Hide the second session's inventory, test the third as the first day back and compare the fourth for delayed effects. The two available dated inventories allow only [one restricted comparison](rebuild-recovery-evidence.md#4-can-the-model-predict-the-close-without-seeing-the-daily-list). For a twenty-session gap obtain a predecessor, twenty intervening observations and subsequent decisions. Include non-overlapping short gaps, a change of membership, a dividend, an adjustment and a day with missing confirmation. Test absent events separately in labeled fixtures. Claim historical coverage only for observed events.

- Before revealing the reference, freeze the starting state, earlier eligible and excluded names, classification dependencies, permitted later sources, method, retry limits and evidence cutoff. The test driver may extract rows for that predeclared group from common market batches. Record dependencies on any data chosen using the withheld list.
- First test a local reconstruction using the last verified population and records actually retrievable after the outage. Preserve the date on every response. Keep the ordinary daily inventories, decisions, prices as originally seen and reviews hidden unless the proposed source really supplies them independently. Never feed the withheld daily eligibility answers into this lane.
- Separately supply identical recorded inputs to test the calculation path. Report the two lanes independently. Do not count a preselected subset verified against the observed directory as a blind reconstruction.
- At each date report the first mismatch in identities, eligibility, ranking, measurement history, book, pending decisions, exposure and plan. Compare the economic result and its evidence separately. An economic match with a changed digest still fails exact equivalence. Compare the following decisions to catch delayed divergence.
- Reproduce the August 20 missing-print pattern and the June 24 extra action case. A disappearing print must not erase earlier membership. An extra holding without independent terms must not silently receive either a credit or a zero. Show that a matching target percentage with a different book fails.

### Controls against accidental disclosure

Freeze the predicted directory, complete eligible decisions and supported histories separately before accessing the next day's capture. Keep the scorer and predictor separate. The scorer can unpack the original batches, whose membership and keys reveal the answer. Return only flat, predeclared quotes and permitted evidence. Record unknown coverage separately from delisting. Exclude future classification and continuity dates, reviews, receipts, plan identifiers and ledger results. Seal the prediction before scoring. Repeat using independently reacquired inputs to test actual availability.

Replay two synthetic histories with identical visible endpoint identities, prices and actions. Interrupt a mature listing for one hidden day in only one history. Require distinct rolling histories on return. Test a real ranking cutoff, a lower-ranked name away from the cutoff, a required holding and a previous leader. Report changed pending entries, held identities and controller state separately from exposure. The predictor must declare uncertainty when indistinguishable evidence permits different outcomes. With each complete dated history supplied, it must reproduce that history's own control. Repeat until different start dates have ceased to affect the retained state or the first unresolved effect is documented.

## The decisive experiment

Pick five consecutive exchange sessions beginning with a verified close on Friday and ending at the next Thursday opening, with three intervening closes. Use a separate case for a holiday week. Pin the same release, calendar, rule versions, starting book, controller, panel, simulated account and evidence. Use disposable private databases, a controlled clock, no broker connection and execution disabled.

| Lane | Starting point | Evidence available to the lane |
| --- | --- | --- |
| A. Reference | Verified Friday close | Process Monday through Wednesday as they arrive. Preserve independent expected daily records before testing the other lanes. |
| B. Ordinary restart | Same Friday state and installation | First inject identical sealed inputs to prove mechanics. Then withhold Monday through Wednesday local observations and allow only the proposed real recovery source. |
| C. Replacement host | Same logical Friday state, freshly provisioned private instance at a different path | Manually supply a fixture with identical logical records. Use the same entry point and run both evidence cases from B. Test an in-progress session separately. |
| D. Stale copy after activity | Friday state plus a separate simulated broker that continued accepting events | Omit some later local records deliberately. Include a fill, pending order or local dispute after Friday. Keep the reference journal hidden from recovery. |
| E. No independent source | Friday state without Monday's inventory | Offer later bars and Thursday's current directory, even if all tickers appear unchanged. Expect a dated stop, zero fabricated observations and zero orders. |

Compare A, B and C **after every session**, including the first Thursday proposal. Compare D's model to A with identical inputs, then compare its account result to a separate event ledger. B and D may legitimately have different cash, holdings, readiness and proposed adjustments. Never require an account that missed a fill to report the return of one that traded.

For the genuine source trial, keep the ordinary reference and the candidate source isolated. Do not let a recovery job read the reference store, reference answers or the uninterrupted results. Seal each source independently at its true observation time. On Thursday, recover with only what a powered-off host would actually have. Compare the available evidence before comparing the outputs. If the candidate is built from later downloads, distinguish proof of original values from agreement by coincidence. Record unsupported days as failures of unattended coverage.

## What to compare and retain

- **Inputs per date.** Calendar and cutoff, inventory membership including rejected and unresolved entries, identity continuity, input hashes, raw and adjusted prices, volumes, SPY and BIL, reviews, event terms and settlements. Verify referenced files exist. Record retrieval times separately from economic dates.
- **Model per date.** Positions by permanent ID and holding period, share units, cash, claims, entry and exit state, ranking inputs and leaders, panel, controller measurements, peak, streaks, latches, exposure, next opening and deterministic plan digest. No second warm-up or initial cash seed.
- **Simulator per date.** One result per opening, simulated IDs, fills and no-trade receipts, closing equity, cash movements and reconciled quantities. Independently add cash and marked positions. No duplicate actions, dividends, fills, publications or checkpoints.
- **Account side.** Compare orders and every cash and share movement with the independent fixture. Include commitments, unknowns, pending approvals, original and superseded plans, conflicts and residuals. Verify all outbound order, replacement and cancellation counts are zero.
- **Reproducibility.** Require exact equality of canonical economic records and stable digests for identical inputs. Compare host-specific pins, execution times and storage paths separately. Document any allowed differences in advance. Never exclude a difference just to make a test pass.
- **Cost and timeliness.** Record source coverage, pages and throttles, acquisition and replay time per session, peak disk and memory, finish time versus opening cutoff, retries and the earliest blocker. Measure one, three, five and twenty missed sessions. Publish only a tested operating range. A late result cannot regain an expired opening.

## Required negative and boundary tests

| Case | Expected result |
| --- | --- |
| No gap, session in progress, holiday, early close, daylight-saving change, exact close plus data delay, unsupported calendar, bad clock | Select exactly the due exchange dates. No premature close or silent clock substitution. Check today's opening independently. |
| Thursday observation arrives while Monday is blocked | Keep Thursday's actual timestamp, raw evidence and any newly needed classification answers separately. On release, incorporate dates in order without backdating. |
| Same Thursday directory, different Monday survivor, delisting, reused ticker, changed classification, missing carried FIGI answer | Distinguish the histories using dated evidence or stop. Never bridge an unproved interval. |
| Tuesday split adjusts a Monday download, late action, changed SPY basis, missing BIL price, merger involving an unheld leader | Validate price units and identity at the boundary. Reject a silent history change or present-day substitution. |
| Empty action response without independent review, unsupported dividend, delayed payment, reversal, missing settlement | No inferred quiet day or invented credit. Apply each verified movement once. |
| Remove one referenced file, then supply a fresh file with different content | Reject the prepared retry. Recover only after the approved original evidence is supplied. |
| Kill the worker after preparation, after one simulated fill, after panel replacement, during publication and just after commit | Resume the original stage or reuse the committed result. Compare against A after restarting twice at each point. No partially published close. |
| Change path with a prepared review, change account identity, alter a digest or mix schema versions | Refuse mismatches. Separately prove a qualified compatible path or reviewed identity migration. |
| Two starts race, old process wakes after lease expiry, old host returns, dispute arrives during recovery | One authoritative writer. No stale publication, plan release or broker request from an excluded host. |
| Deadline passes during recovery, provider rate limit, low disk, restart during retry | Bound work, preserve verified progress and surface the reason. Never skip a day, exhaust trading storage or send a late order. |
| Unknown acceptance, partial fill, orphan order, missing approval, lost local hold, cash deposit and reversal, equal endpoint balances | Preserve uncertainty. Refuse unverified activity. A broker query cannot certify loss of a local hold. |
| One hundred activities, multiple order pages, duplicate boundary, status change under an existing ID, repeated cursor, missing page, event arrives during scan | Reconcile complete stable history once or stop. Reject truncation and inconsistent snapshots. |
| A to B rotation, entry then exit while offline, same ticker in a new holding period, split, 55% to 100% to 55% to 55%, normal price drift | Preview only the remaining verified difference. No stale order, phantom turnover or missed sleeve transition. |
| Inadequate settled cash, mixed lots, changed prices, stale approval or an unresolved dispute | Show the residual or an explicit review stop. Never borrow, spend estimated proceeds or silently change allocation. |
| NAS absent, no transfer service, no backup directory and no broker credentials in simulation | Local model recovery works with complete supplied evidence. Account status stays separate. No NAS dependency. |

## Delivery gates if approved later

1. **Read-only inspection.** Report the last verified close, due sessions, incomplete work, missing evidence and account status. Compare against known fixtures. No mutation or broker access.
2. **Prove evidence coverage before promising automation.** Run the source comparison. Without a viable source, limit the deliverable to recovery of captured days and clear instructions for the first gap. Do not describe this as automatic power-off recovery.
3. **Offline recovery.** Prove ordered replay, portability, interruption safety and equality in A through C. Test normal startup, a true gap, relocation and a second restart. Keep old and replacement journals isolated.
4. **Read-only account simulation.** Prove D and E, cash and position accounting, sole ownership, all holds and the current difference preview. Review the sizing policy separately. No account activation.
5. **Acceptance review.** Report supported gaps, exact source dependencies, failures, worst observed duration, residual review cases and differences against the reference. Resolve or explicitly narrow unsupported scenarios with the owner before any backup design proceeds.

Only after these gates should a later backup project determine the smallest portable state that can pass the same tests. A local drill would supply that state to the existing startup path. Manual copying and file transport remain outside recovery.
