# Can cold-start checks recover a gap?

**Use the cold-start checks to investigate a gap.** The model reproduced the December 16 investment decision with that day's stock list withheld, using recorded prices and explicit assumptions. It missed changes in the eligible list. In a separate test, a simulated one-day interruption changed holdings in four of 125 two-session windows. Exposure agreed every time. See the [restricted comparison](#4-can-the-model-predict-the-close-without-seeing-the-daily-list) and [interruption tests](#5-what-if-one-stock-disappears-for-one-day).

Read the [updated design](rebuild-startup-recovery.md) and [remaining acceptance tests](rebuild-startup-recovery-tests.md). No recovery behavior has been deployed.

## What was tested

The study used [rebuild 4983a0c4](https://github.com/flabber1835/stocker/tree/4983a0c43846f2440371300bbfc979d62d50e9d3) and the Dell's verified RC1 captures. It ran as temporary analysis in isolated Linux with external networking disabled and the originals read-only. The original database stayed stopped. No legacy source data, broker call, credential, backup or NAS was needed. Nothing here adds a recovery command or changes eligibility rules.

**Known results.** The December 15 formation contains 426 exchange sessions. The first 299 supply history. The following 127 decisions cover June 16 through December 15, 2026. The separate December 16 close starts with an already formed strategy and a newly funded simulated account. Two dated inventories cover only one transition. They cannot supply an uninterrupted reference for a multi-day outage.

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

## 4. Can the model predict the close without seeing the daily list?

**December 16 matched on the investment decision and missed on the directory.** This follow-up kept the day's eligibility answers out of the calculation. The earlier result was already known, so this is a retrospective check of the data flow. It cannot establish how often this will work.

The earlier RC1 inventory store contains December 15 only. All 13,280 identities and classification answers matched the formation inputs. The handover records that the formation directory retrieval began on December 15 in New York and the classification batches finished on December 16. The session label does not prove every answer was available by the previous close. The subsequent store contains December 16 only. That gives one transition across two stores. It does not add a third observation or establish independent providers. The original databases remained stopped. Temporary isolated views used read-only transactions.

1. A separate process used the verified December 15 formation, prior observations and 127 controller decisions. Before requesting prices it committed to three lists by hash. Each list included the asset ID, ticker, exchange and full classification decision. The process requested quotes for the 2,864 supported names plus BIL and the SPY benchmark.
2. A scorer used the observed inventory to resolve the [original price batches](../rebuild/stocker_batch/rc1_prices.py#L90-L129) and checked their combined digest with the actions. It returned flat quotes for the requested names only, benchmark values and the market-wide action groups. All 2,865 requested rows including BIL had a bar. It supplied no batch keys, daily directory, classifications, opening receipts, review, subsequent book or reference decision to the predictor.
3. The normal [inventory check](../rebuild/stocker_batch/rc1_collect.py#L184-L188) on the earlier store stopped with `RC1_COLLECTION_INVENTORY_REQUIRED`. Passing the old list directly to the next day's history check stopped with `RC1_CATALOG_INCOMPLETE`. Only the separate calculation assumed the earlier supported identities remained eligible, preserving their prior observation dates in memory. It assumed no held events or exceptional leader adjustments. It issued no review or approval.
4. After freezing the output, the scorer compared it with the saved projection and controller record. The recorded market also had no held events. This test did not simulate the account opening, execution or fills. The separate 17-fill check in section 2 belongs to the full reference.

| Earlier group | Earlier size | Same ID, ticker, exchange and decision on December 16 |
| --- | ---: | ---: |
| All listings | 13,280 | 13,273 |
| Eligible listings | 5,905 | 5,904 |
| Supported price histories | 2,864 | 2,864 |

The eligible list gained an ID and one existing identity changed. One earlier eligible ticker had no coverage in the observed price map. Treat that request as unresolved. Lack of a captured quote cannot establish a delisting.

**What matched.** The entire projected market with 1,440 securities, the controller observation and all nine [projection fields](../rebuild/stocker_batch/v3_cycle.py#L154-L167) agreed, including the checkpoint, measurement state, book, value of $97,429.86 and next exposure of 55%. The strategy kept 16 holdings with zero modeled purchases or sales. The only difference in the input measurement window was the closing price map, with 2,864 versus 5,776 entries. The calculation used recorded prices selected by the scorer. Reacquiring those inputs after an outage and verifying the full rolling panel remain open questions.

For a repeat comparison, sort each group by asset UUID. Hash the canonical JSON array of rows containing UUID text, ticker, exchange and the classification decision in JSON mode, including null fields. The predictor committed to these SHA-256 values before receiving the new quotes.

| Prediction | SHA-256 |
| --- | --- |
| All prior listings | `d73f1f7153957e94d40b544ad2640cbaff85bd5d4fa4477bd76a8e36d0afa862` |
| Earlier eligible listings | `2cbb5ce2e0e3c27a7be84bfc73ba70949affb9f72219a329bcdf8e0346bc1441` |
| Supported earlier group | `402c6d874aaf96f62270c43bc0ca8b28a2594551b61dead01da2299b527f8c11` |

## 5. What if one stock disappears for one day?

**Controlled changes to historical inputs.** The uninterrupted control again matched the 127 saved decisions and the formation report hash. Each trial restored a verified predecessor. One stock was omitted on the first close and returned under the same identity on the second. Prices, actions and the other histories were unchanged. The returning stock started with its current observation and 299 empty slots, following the [daily continuity rule](../rebuild/stocker_batch/rc1_panel.py#L219-L255). Its old prices remained available in the source, while the ranking required 127 qualifying closes. These are simulated changes to eligibility in the formation calculation. The underlying population still comes from retrospective formation.

### Selection using only the preceding decision

For every overlapping two-session window after the first close, choose the first stock in the previous [durable ranking](../rebuild/stocker_batch/ranking.py#L110-L114) outside holdings, pending entries, claims, cooling periods, any temporary preference and the controller's previous [recent-return leaders](../rebuild/stocker_batch/v3_warmup.py#L64-L73). Freeze that choice before checking either later decision. This deliberately stresses highly ranked names. The test found a candidate in all 125 windows and completed every window without a refusal.

| Result compared with uninterrupted calculation | Windows with a difference on either close |
| --- | ---: |
| Rank history | 124 |
| Book including rank history | 124 |
| Controller's recent-return leader set | 26 |
| Measurement state | 30 |
| Pending entry records | 6 |
| Identity of stocks held | 4 |
| Strategy value | 4 |
| Controller checkpoint value | 1 |
| Target exposure | 0 |

Counts overlap. The four holding changes followed interruptions on August 14, August 24, August 25 and October 2, 2026. Only one window matched both daily records and the compared book, measurements, controller and peak on both closes. Even there the stock history had changed. These counts cannot estimate the chance of a real outage producing a wrong trade.

### Controls and deliberate stress cases

- **A direct purchase test.** Select each post-initialization entry that became a modeled holding the following session. For all 17 cases, exclude that stock on the selection date and return it on the modeled purchase date. All 34 unchanged control steps matched. All 17 interrupted cases bought a different stock, changed the holding set and changed portfolio value. None changed the exposure percentage. Choosing the eventual purchase uses hindsight by design.
- **A distant candidate.** On December 14 a lower-ranked interruption outside both leading groups left both daily records and the compared strategy state unchanged through December 15. Removing a held name instead stopped with `RC1_FORMATION_MARK_REQUIRED`. Removing a required unheld leader stopped with `RC1_CONTINUING_LEADER_UNPROVEN`.
- **A threshold case.** On June 25 removing a name outside both leading groups reduced the ranked count from 1,451 to 1,450. Both top groups shrank from 146 to 145. Rank history and leader membership changed. Pending entries, holdings and exposure agreed over the two sessions.
- **Return before the decision.** Move the interruption one session earlier for those same 17 entries. The candidate was already back on the selection date. For each candidate, exercise the daily panel builder separately with the recorded prices and actions, a synthetic continuing listing and a separate reappearance after absence. Confirm the same identity and same latest bar, at least 127 consecutive bars on the continuing path and exactly one bar on the other. The subsequent three-close formation comparison matched all 51 unchanged control steps. All 17 interrupted choices changed on the return date and produced different modeled purchases, holdings and portfolio values the next session. Exposure agreed throughout. This reuses the same selected examples and adds no independent observations.

For example, in the simulated July 28 interruption the stock reappeared on July 29. The day's quoted price and listing matched across both paths, while the histories differed. The July 29 choice changed and the July 30 book held a different stock. The exercise tests the effect of a hypothetical gap. It makes no claim that this stock actually left the market.

## Decision and next test

1. **Reuse the verified book and available data.** Never restart the 126-day formation to erase a gap. Use the cold-start proof checks to investigate continuity and identify exactly which evidence is missing.
2. **Separate an exact result from an estimate.** Complete dated records can support normal replay. An approximate reconstruction remains a research result even if a target, final balance or entire economic plan happens to match. Keep the original dated inventory and all account approvals intact.
3. **Run a multi-day comparison with independently acquired data.** Start with four dated closes. Keep the predecessor, hide one session's inventory and compare the return day and the following decision. Keep the reference results and batch identities away from the predictor. Include a real change in identity or eligibility. Repeat over longer, non-overlapping intervals. Score missing coverage, refusals and economic matches separately.
4. **No automatic release on gap length alone.** A short gap can matter. No fixed maximum gap is established here. Data recovery, account reconciliation and authority to submit orders remain separate. A restored copy requires the same historical checks plus proof that any later account activity has been resolved.

This study did not validate a powered-off host, point-in-time recovery of a full universe, end-to-end trading after a restore, or backup portability. The remaining steps are in the [acceptance plan](rebuild-startup-recovery-tests.md#next-experiment-with-real-dated-inventories).
