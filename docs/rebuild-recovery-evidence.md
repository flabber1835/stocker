# Can cold-start checks recover a gap?

**Use them to investigate a gap and to test a proposed reconstruction. They cannot certify an uninterrupted history on their own.** The most encouraging result was the separately observed December 16 close. A group selected solely from the previous price panel reproduced the investment plan after its identities and the day's evidence were confirmed. The full input record, request ID and plan digest differed. No account approval was requested or tested. Several short historical comparisons also changed the book, even where the percentage invested was unchanged.

Read the [updated design](rebuild-startup-recovery.md) and [remaining acceptance tests](rebuild-startup-recovery-tests.md). No recovery behavior has been deployed.

## What was tested

The study used [rebuild 4983a0c4](https://github.com/flabber1835/stocker/tree/4983a0c43846f2440371300bbfc979d62d50e9d3) and the Dell's verified RC1 captures. It ran as temporary analysis in isolated Linux with external networking disabled and the originals read-only. The original database stayed stopped. No legacy source data, broker call, credential, backup or NAS was needed. Nothing here adds a recovery command or changes eligibility rules.

**Known results.** The December 15 formation contains 426 exchange sessions. The first 299 supply history. The following 127 decisions cover June 16 through December 15, 2026. The separate December 16 close starts with an already formed strategy and a newly funded simulated account. There is only one independent daily listing observation after formation in this material. There are no consecutive daily inventories for a genuine multi-day comparison.

| Private reference | SHA-256 |
| --- | --- |
| Sealed formation report | `0e77f945571e173d9bf8e0be2a7c851bc1638903c8c9b0367225c35641bbe02f` |
| Independent December 16 closing ledger | `9df48ecd50b45dbd4b20a670a5c79680d103b26917ae663675868d168a508755` |

These are reproducibility checks. No market rows, identifiers, portfolio names or account details are in this report.

## 1. Does restarting the calculation change the result?

The [formation calculation](../rebuild/stocker_batch/rc1_formation.py#L146-L193) was instrumented in memory to serialize and restore the book, peak, measurement state and controller after every decision. Each controller record was verified against its predecessor. The run consumed the sealed market and reviewed action evidence. The stored report supplied the comparison, never the intermediate starting state.

**All 127 daily records matched.** The final result reproduced the full formation report hash above. The reference included 37 modeled purchases, 21 sales and 25 action events. The controller chose 100% on 70 closes and 55% on 57. The test exercised the calculation and state encoding in memory. It did not restart Windows or demonstrate crash-safe database publication.

This control reuses the same retrospectively selected stocks. It establishes that the calculations are repeatable given matching inputs. It cannot establish whether a day that Stocker missed can be reconstructed.

## 2. Does the previous stock list recover a separately observed close?

**The December 16 investment plan matched. The underlying evidence differed.** First freeze the prediction from December 15, then examine the next day's observations. Match by permanent asset ID, ticker and exchange. Keep the full classification comparison separate from the smaller set with an established price history.

| Check | December 15 | December 16 |
| --- | ---: | ---: |
| All directory entries | 13,280 | 13,287 |
| Classified eligible | 5,905 | 5,906 |
| Classified excluded | 6,700 | 6,706 |
| Classification unresolved | 675 | 675 |

Across the entire directory, 13,277 IDs persisted, three disappeared, ten appeared and four retained IDs changed listing details. Among eligible names, all 5,905 IDs persisted but one changed listing details and one ID was added. None of these changes touched the 2,864 stocks supported by the December 15 price panel. All 2,864 still matched identity and classification. Removing a held identity deliberately produced `RC1_HELD_IDENTITY_UNRESOLVED`.

The stock selection was fixed before the daily catalog was read. The SHA-256 of the canonical sorted triples of asset ID, ticker and exchange was `9dc91c6237bb3f526e7fbd313409f05e9968997fe93238d85d8b089ae53a1dc9`. The test verified those identities against the observed day before using that subset of the real catalog. It used the real day’s captured prices, review, action evidence and simulated opening for both calculations. The smaller calculation ran first in a transaction that was rolled back. The reference then ran with all eligible listings. Both used the existing [daily panel](../rebuild/stocker_batch/rc1_panel.py#L38-L74) and [projection](../rebuild/stocker_batch/v3_cycle.py#L72-L118).

| Close result | Previous supported group | Full dated group |
| --- | ---: | ---: |
| Eligible IDs supplied | 2,864 | 5,906 |
| Closing prices passed to the controller window | 2,864 | 5,776 |
| Securities in the projected market | 1,440 | 1,440 |
| Holdings in the strategy book | 16 | 16 |
| Strategy book value, rounded | $97,429.86 | $97,429.86 |
| Next target exposure | 55% | 55% |
| Investment plan contents | Same | Same |
| Complete signal window, request ID and plan digest | Different | Different |

The two market security mappings, opening quotes and market signals matched. The comparison checked the complete investment plan, including the book, measurement history and controller checkpoint. It did not compare actual broker portfolios. The full controller input included additional prices. Newly observed series begin with little history and cannot immediately satisfy the [127-close ranking requirement](../rebuild/stocker_batch/v3_warmup.py#L43-L61). The full reference also reproduced the separate $125,983.00 simulated closing account and original independent ledger after restart, with 17 opening prices checked and no differences. The restricted projection shared that opening. This was not a second independent simulation of broker activity.

**What this proves.** In this one transition, the smaller candidate set was sufficient for the same investment decision. It did not reproduce the complete input record. The observed day's identities, review and action evidence were available to the experiment. It did not independently recreate those records after a genuine blackout. A different request ID or digest cannot inherit a prior approval.

## 3. What changes if we stop using future closing confirmations to select earlier stocks?

The [identity checks](../rebuild/stocker_batch/rc1_formation_inputs.py#L160-L210) proposed 3,789 stocks for the exchange closing check. Of those, 2,864 survived the full recorded interval. The other 925 are not interchangeable. Most failed too early to affect this comparison. **290 more passed the closing check through June 16 but lost that evidence later.** Starting the study with only the final 2,864 would hide those cases.

The study intercepted the recorded auction batches before the [final interval filter](../rebuild/stocker_batch/rc1_reference.py#L84-L105). For each proposed asset, it used the original [primary exchange test](../rebuild/stocker_batch/rc1_evidence.py#L113-L128) on successively bounded date sets to locate the first session that failed. The preceding interval had to pass. A negative control removed a required close. Its earlier interval still passed and the complete interval failed.

The stock directory, classifications, identity anchors, some conflict checks and price adjustments still come from the December acquisition. This isolates the effect of the auction cutoff. It cannot recover every name missing from December or prove what was known in June. As a second sensitivity check, truncating the dividend evidence at June 16 changed the dividend identifier conflict set for 26 eligible names. At August 19 the difference was 19. By December 10 it was zero for that comparison.

### How often would a strict closing check need attention?

Across the 126 transitions, the 290 stocks first lost qualifying evidence on 11 separate dates. The counts below exhaust the overlapping windows starting at a known decision. They count a window once if any of those stocks first lost evidence inside it. They do not measure profitability, failure probabilities, actual delistings or the percentage of recoveries that would succeed.

| Missed sessions | Possible windows | No first loss | One or more first losses |
| ---: | ---: | ---: | ---: |
| 1 | 126 | 115 | 11 |
| 3 | 124 | 94 | 30 |
| 5 | 122 | 81 | 41 |
| 20 | 107 | 10 | 97 |

**August 20 was the clearest counterexample.** All 279 affected Nasdaq names had positive daily opening, closing and volume evidence in the price files. All 279 had an auction record. None had the required qualifying primary closing print. Of those records, 237 had no closing print in the returned list, 41 had only the venue and condition pair `P/M`, and one had `Q/6`. All 279 passed the closing-print check on the next session. This establishes an evidence gap. Its cause remains unknown. Treating all these stocks as delisted or accepting a price bar as identity proof would both be unsupported.

Across all 290 first failures, 287 had a row without the required print and three had no row. In 289 cases the very next session had a qualifying print. In the remaining case the search found no later qualifying print within the recorded interval. The initial price-page inspection omitted the benchmark requests and failed the sealed page check. Repeating it with the original SPY and BIL queries in the acquisition sequence passed the unchanged check. No manifest was refreshed.

### Replay from a known saved decision

For each row, regenerate the reference up to the last pre-gap close. Restore the serialized book, measurement state, controller and exact peak there. Preserve the original event and prior state rules. For the sensitivity run, also admit candidates that passed the auction test up to that cut. Include their price history while their required confirmations continue. A name without the next confirmation falls out of this **diagnostic variant only**. It stays out for that run even if the print reappears. Do not use a later observation to fill an earlier gap. Invoke the existing ranking and transition logic. Stop on an unproved required holding, leader or action. Compare daily book hashes, observations, decisions and final state to the known trail. This deliberately changes just one selection rule around an existing state. It does not claim the extra names were historically eligible.

| Last saved close | Through | Gap | Extra candidates at cut | First losses | Exact daily records | Result |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| Dec 14 | Dec 15 | 1 | 0 | 0 | 1 of 1 | All end state matched |
| Dec 10 | Dec 15 | 3 | 1 | 1 | 3 of 3 | All end state matched |
| Dec 8 | Dec 15 | 5 | 2 | 2 | 5 of 5 | All end state matched |
| Nov 16 | Dec 15 | 20 | 4 | 4 | 20 of 20 | All end state matched |
| Nov 19 | Nov 27 | 5 | 4 | 1 | 5 of 5 | All end state matched |
| Jun 16 | Jun 22 | 3 | 290 | 0 | 0 of 3 | Book and measurement state differed |
| Aug 14 | Aug 19 | 3 | 287 | 0 | 0 of 3 | Book and measurement state differed |
| Aug 17 | Aug 20 | 3 | 287 | 279 | 0 of 2 completed | Holding or pending entry needs a mark on Aug 20 |
| Aug 13 | Aug 20 | 5 | 287 | 279 | 0 of 4 completed | Holding or pending entry needs a mark on Aug 20 |
| Jul 23 | Aug 20 | 20 | 290 | 282 | 0 of 19 completed | Holding or pending entry needs a mark on Aug 20 |
| Sep 18 | Sep 25 | 5 | 7 | 2 | 0 of 2 completed | Leader evidence required on Sep 23 |

For the four windows ending December 15, a second control using the unchanged formation population also matched every daily record and every end state. These windows overlap. Matching a day means matching the stored trail fields. It does not mean every unselected stock or input was identical. In the June and August three-session comparisons that completed, the final controller and peak still matched despite the different books. Each cut starts with the original retrospective population’s earlier decisions. A stop can therefore reflect a mismatch between its saved state and the alternative population. Looking at exposure alone would miss the disagreement.

### Check the alternative against its own uninterrupted path

The previous comparison carries a state that itself came from the final screened universe. A second diagnostic formed its own book from the earlier closing evidence starting June 16. It checked newly held stocks for actions outside the sealed original scope. Its first five daily records differed from the original book and observations, yet its exposure matched on every one. Against **its own** uninterrupted reference through June 23, restarting from June 22, June 17 and June 16 reproduced all one, three and four subsequent records respectively, including the ending book, measurement state, controller and peak.

On June 24 an additional holding had a foreign cash dividend. The original run had no reason to collect the required identity link for this holding. None of the three available lookup stores contained the needed answer. The diagnostic stopped at this first missing check. An earlier exploratory run continued farther because the original event map omitted out-of-scope stocks. Discard its results after June 23. The guard against missing extra-stock action evidence was applied to the reported cut-by-cut comparisons above.

The conclusion is narrower than a successful outage drill. Replaying the same starting state and evidence is reproducible. Choosing a different historical population changes which evidence the book needs. In the real system, even a previously unheld name can affect leadership. A missing price or leader check in a sensitivity run establishes a limit of that variant, not a failure of the recorded ordinary day. The current daily path uses observed classifications. Applying the cold-start primary closing check to each missed day is a proposed diagnostic, not the normal membership rule.

## Decision and next test

1. **Reuse the verified book and available data.** Never restart the 126-day formation to erase a gap. Use the cold-start proof checks to investigate continuity and identify exactly which evidence is missing.
2. **Separate an exact result from an estimate.** Complete dated records can support normal replay. An approximate reconstruction remains a research result even if a target, final balance or entire economic plan happens to match. Keep the original dated inventory and all account approvals intact.
3. **Run a genuine withheld-data comparison before deciding on a second data source.** Use a run with independent daily observations for the predecessor, missing dates and subsequent sessions. Hide the middle inventories, later decisions and original answers from the recovery process. Measure what it can actually recover using the earlier state and independently accessible evidence. Compare every session and the following decisions against the untouched originals. Include a real change in identity or eligibility. Repeat with several non-overlapping intervals.
4. **No automatic release on gap length alone.** A short gap can matter. No fixed maximum gap is established here. Data recovery, account reconciliation and authority to submit orders remain separate. A restored copy requires the same historical checks plus proof that any later account activity has been resolved.

This study did not validate a powered-off host, point-in-time recovery of a full universe, end-to-end trading after a restore, or backup portability. The remaining steps are in the [acceptance plan](rebuild-startup-recovery-tests.md#next-experiment-with-real-dated-inventories).
