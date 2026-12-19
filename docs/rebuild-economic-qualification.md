# Economic qualification for the Stocker rebuild

Research plan, 2026-12-12. **Keep the unattended PAPER pilot off.**
The [trading-day contract](rebuild-trading-day.md#recovery-qualification)
governs recovery. This plan makes no change to the strategy, execution,
scheduling or authorization. LIVE requires a separate owner decision.

We want to know whether an economically correct implementation retains a
useful return after realistic costs, across starting conditions and through
data problems. A high compound annual growth rate (CAGR) cannot compensate
for unexplained decisions. Neither 18% nor 22% is a target or a pass mark.

## Evidence available now

Treat each history as evidence for a specific question. Neither the running
Dell system nor a historical research run can settle a disputed rule on
its own. Preserve all original results, including failed assessments.

| Source | What we can do in Cloud | Limit |
| --- | --- | --- |
| [Original research, #352](https://github.com/flabber1835/stocker/tree/2a1bd486241ae524eac395490b135cc79715e497/research/champion-certification-20y-v1/results/34544522249-1) | Check 5,176 controller observations, 106,532 portfolio rows and 5,032 measured closes. Revalue the original decisions and test controller faults on the fixed book. | The 22.32% historical CAGR predates Owned55. Saved holdings cannot regenerate the eligible universe. |
| [Later replay, #434](https://github.com/flabber1835/stocker/tree/7b5dda96ce4235363c5c6ded3974d3fb2970f432/audit/economic-replay-resume-430) and [diagnostics, #435](https://github.com/flabber1835/stocker/tree/b446e7e02f7257c17c4c57cd1c74eefcd1243303/audit/economic-diagnosis) | Reconcile the 18.39% parent result and isolate differences in stock returns and exposure. Inspect 101 detailed observations across 2011, 2018 and 2026. | Mixed sources, known classification errors and supplemental actions. Daily outputs do not supply all controller inputs. |
| [Owned55, #437](https://github.com/flabber1835/stocker/tree/181dfef1682b1351fe715059dd5ad99329321f5a/audit/owned55-twenty-year) | Apply five recorded active intervals to the later book and check the reported 18.67% result. | Eight segment hashes survive. Independently deriving each ceiling from inputs still needs the observations or a verified reconstruction. |
| [Recovery cases, #439](https://github.com/flabber1835/stocker/tree/a7c954bf1f9b6a2f2b647999310401396b1cd234/audit/recovery-relapse-screen) and [earlier startup study, #441](https://github.com/flabber1835/stocker/pull/441) | Use eight synthetic 120-close paths to probe renewed losses. Preserve the earlier 252 + 126 startup as a separate experiment. | Synthetic shocks establish no frequency of loss. No verified complete result here for the earlier formed start. |
| Private Dell exports | Continue the October 15 checkpoint through October 16, 2026. Cross-check selected prices against the later 136-session publication with 45 rank dates. | The 426 dates survived. The original full price and identity grid did not. A later publication cannot prove what was known earlier. No broker fills are established. |

### What the existing returns tell us

Both January 2006 histories started with $100,000. Measure from the
July 31, 2006 close through July 31, 2026, keeping the formed state and
using the value at the first measured close as the denominator. For the
later capped history use the #437 episode dates, old exposure overnight
and the next open for switches, with 10 basis points charged on the
absolute weight change. When the target stays unchanged, blend the full
day's Core and bill returns at that weight. This approximates execution at
the portfolio level. Separate whole-share shadow accounting from fractional
account orders throughout.

As an exploratory concentration check, divide each saved path at the last
July closes five years apart. Omit one block at a time. Multiply the three
retained close-to-close growth factors and annualize by raising the product
to 365.2425 divided by the sum of their elapsed calendar days, then subtract
one. Use identical dates for SPY.

| Block omitted | Original #352 | Later #434 | Later with #437 ceiling | SPY |
| --- | ---: | ---: | ---: | ---: |
| 2006–2011 | 22.38% | 17.83% | 18.21% | 14.40% |
| 2011–2016 | 25.18% | 21.03% | 20.93% | 10.60% |
| 2016–2021 | 22.31% | 18.44% | 18.92% | 9.32% |
| 2021–2026 | 19.49% | 16.28% | 16.65% | 10.76% |

Both histories beat SPY in all four comparisons. The later capped model
trailed SPY during 2011–2016 alone. Excluding those five years also removes
the ceiling's incremental return advantage on the later book. Evaluate its
drawdown protection separately. The comparisons overlap and carry the
effects of prior decisions through omitted periods. They measure where
returns accrued. They cannot tell us what a fresh start would have earned
or which data history was correct. All these years have been examined.

## Resolve the first disagreement

1. Freeze the [champion rules and source](production-compact-champion.md),
   [numerical corrections](economic-audit-399-remediation.md),
   [Owned55 policy](owned55-historical-startup.md) and
   [current formation policy](current-window-formation.md) as distinct,
   dated decisions. Maintain an independent worked example for each
   disputed boundary. Record the expected answer before checking code.
2. Start with fresh formation of up to 20 buys versus one after a return to
   cash. Check dollar sizing at the last affordable share, exact stop and
   review boundaries, a missing held price, two spin-off children, a dividend
   on an opening sale and a terminal payment. For Sentinel check breadth
   counts on either side of a threshold, the five-session echo, divergence
   entry and release, recovery, and the independent Owned55 ceiling.
3. In the Dell comparison 14 holdings and quantities agreed using a translated
   checkpoint and inherited ranking inputs. The next exposure for October 19
   was **55% versus 100%**. The saved restriction was a leadership divergence
   latch. Owned55 was inactive. Recover the earlier leadership, SPY, breadth,
   drawdown and controller history, then derive entry, persistence and release
   through the available dates. A copied flag cannot establish its origin.
   If original inputs are lost, mark that claim unresolved. Report a new,
   fully captured formation separately.
4. For the long histories begin at the September 20, 2006 AVL1 valuation
   difference. Trace the first affected slot, cash and next purchase.
   Resolve IIVI security type and Chesapeake and SILV issuer histories
   with dated evidence. Inspect the August 2011, October 2018 and March
   2026 exposure splits. Separate data, accounting, controller, execution
   and intended policy changes. Keep unknown causes open.

Start in Cloud with worked cases and a comparison of the first divergent
controller transition on the saved observations. Request the original
segment hashes and compact daily observations, the missing formation
diagnostics and a local inventory of the licensed files when the Dell is
available. If those files must stay there, run the frozen replay locally
and bring back only permitted summaries and discrepancy records.

## Freeze the next experiment before scoring it

Record a versioned run manifest with source and runner commits, rule and
calendar versions, input hashes and availability times, origin, capital,
benchmark, price domains, costs, rounding, end date, comparisons and stop
conditions. Record every attempt and reason for exclusion. A changed
assumption creates a new study. Reuse unchanged verified inputs and
completed results. Run the actual strategy transitions offline with no
broker access. Historical decisions are comparison outputs only.

For historical reproduction pin the [original dataset manifest](../audit/economic_399/local_closeout/pit-input-inventory.json)
with dataset hash `5bdc6b39e4a8ec4d3e4cebba6091b18a8b4032b41509581366bb60c0d0600993`.
It describes 31,820,893 observations. The archive, SPY/BIL price factors,
classification intervals and dated action supplements must match the
specific run. The archive digest and the dataset hash are distinct.
Check availability and hashes where the licensed data resides first.
Keep credentials, licensed inputs, journals and private exports out of Git.

For the corrected experiment retain both original and revised publications.
Use only evidence available by each decision, including delisted securities,
dated identifiers, eligibility and corporate actions. Audit missing records,
symbol reuse and carried marks. Separate raw trading prices, split-adjusted
signals and benchmark total returns. Never backfill a contemporary universe
into history. Label hindsight repairs separately. Stop the affected path on
unresolved material inputs and report the last trusted date.

### Proposed sequence and comparisons

These research choices can be reviewed before running the new histories.
Keep the strategy fixed. Change one factor per comparison.

1. **Reproduce the archives.** Match each recorded path under its own rules
   and inputs first. Preserve defects for that comparison only. Show the
   effect of each evidenced repair on the first decision and its descendants,
   then run all accepted corrections together on identical inputs in both
   implementations. Separate the effect of adding Owned55 on the same book.
2. **Test fresh starts.** Keep the January 2006 reproduction separate.
   For each first trading day of January with 425 preceding sessions and
   five complete years available, initialize a new $50,000 shadow book.
   Use 299 feature closes, 126 economic closes and the operating close,
   each decision seeing its own trailing 300 sessions. Measure from that
   close to the last close on or before its fifth anniversary. Pair each
   start with $100,000 shadow capital. The calendar allows 14 January starts
   from 2008 through 2021. This gives 28 planned paths before stresses.
   Keep account size separate. Use the earliest eligible start for each
   capital as a continuous control through July 2026. Compare over identical
   dates and report excluded years, first differences and any holdings or
   exposure gaps still open.
3. **Price execution.** Compare Core alone, Core with Sentinel, SPY total
   return and the defensive sleeve on matched dates. Preserve the historical
   scalar cost model for reproduction. Separately simulate
   [persistent targets](persistent-account-share-targets.md), fractional
   dollar buys and share exits with available cash, fees, spreads, opening
   gaps and liquidity constraints. Freeze cost sources and assumptions
   before scoring. Double modeled trading costs and delay execution one
   session in separate stress runs. Charge each simulated trade once
   and omit the scalar switch charge in this execution model.
4. **Test recovery.** Pair clean and faulty runs under identical subsequent
   inputs. Correct one stale price, missing candidate, misclassified holding,
   erroneous breadth reading, split or dividend at a time after 1, 5 and
   20 sessions. Exercise missed trades, partial fills and restart separately
   using the [recovery tests](rebuild-trading-day.md#recovery-qualification).
   Report changed decisions, time to sustained state and target agreement,
   peak and final wealth gaps, and cases still divergent at cutoff. Never
   erase executed losses or restore exposure on a timer.
5. **Confirm prospectively.** Freeze one candidate, the first future session
   and review date before observing new results. Record shadow plans before
   the next opening and retain each as-known publication. Keep the run
   broker-free. A revised candidate needs a new unseen period. Evaluate
   alternative strategy mechanics only under a separately recorded study.

## Evidence required for a decision

- **Economic equivalence.** Compare each session from origin, including
  warmup, eligibility, ranks, holdings, quantities, cash, claims, pending
  intents, cooldowns, peaks, controller memory, reasons and target exposure.
  Require exact discrete decisions and amounts at their specified precision.
  Use the [held-position tolerances](rebuild-trading-day.md#offline-held-position-replay)
  only within their declared scope. Freeze other numerical comparisons
  in advance. No tolerance can excuse a changed trade. A difference requires
  the first failing field, evidence,
  an independent expected result and a regression case. Review intentional
  changes separately. Any unexplained economic difference blocks equivalence.
- **Operational integrity.** Require uninterrupted and restarted runs to
  agree. Unchanged reruns add zero fetches, transitions, orders or credits.
  Broker problems never feed back into stock selection or risk signals.
  Reconcile any real PAPER comparison separately from redacted plans, fills,
  distributions, fees and balances, adjusting for deposits and withdrawals.
- **Investment evidence.** Report net CAGR, SPY excess, worst drawdown,
  time below peak, worst month and year, exposure, turnover, costs and
  concentration by security and period. Show the median and worst paired
  starts, including failures and missing coverage. Overlapping observations
  are dependent. Set owner limits for drawdown, tolerated loss and recovery
  time, and a minimum net comparison with the benchmark before scoring a
  candidate for acceptance. Missing limits or evidence leave the decision
  open. Never select a rule by its best historical return.

Keep small boundary and restart cases in required CI as each behavior is
implemented. Retain the full study separately with its manifest and first
differences. Passing CI, historical reproduction or a favorable backtest
alone cannot clear the pilot or establish future profitability.
