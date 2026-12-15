# What the Stocker RC1 evidence establishes

[Handover and evidence recovery](../HANDOVER.md) · [Proposed research](RESEARCH-ROADMAP.md)

**Decision at [#815](https://github.com/flabber1835/stocker/pull/815).**
Keep Release Candidate 1 (RC1) as the frozen comparison. The retained runs
reproduced the strategy on like inputs. Historical growth and drawdown
met the comparative criteria. Two separate sensitivity checks failed.
Operational equivalence and unattended PAPER remain open. A month of
Dell returns cannot resolve those questions.

## What is frozen

The historical study pinned `stocker.wealth-core-v3/1` and
`compact-champion-owned55-xnys-v1` at
[92e1938c](https://github.com/flabber1835/stocker/commit/92e1938c76952e0b02eb431e311c090d276b698a).
Its `candidate.json` records the files. PR #815 is the later integration
checkpoint. Preserve the original inputs, decisions and results when
comparing a new profile.

- [Wealth Core V3](wealth-core-v3.md) owns a stateful shadow portfolio.
  Median-5 selection can fill up to 20 slots at formation. A previously
  formed book may admit at most one name per close, even after returning
  entirely to cash. Fractional buys reduce rounding effects. Cash timing
  can still change which name gets the next slot. A modeled miss or a
  known delayed deal credit can preserve one preference for a fresh
  eligibility check. It creates no standing order.
- [Sentinel](../rebuild/stocker_batch/sentinel_replay.py) measures shadow
  losses, breadth of damage and recovery among holdings, stops, SPY returns
  and volatility, and the strength of recent leaders. Acute or prolonged
  stress can take Core exposure to zero. Leadership confirmation can keep
  it there. Persistent impairment or divergence can cap exposure at 55%.
  A 100% target allows Core to hold cash. The balance outside Core goes
  to the defensive Treasury sleeve.
- [Execution sizing](rebuild-trading-day.md#historical-entries-sized-from-account-equity)
  uses prior simulated account equity divided by 20 and scaled by exposure
  for a new admission, subject to spendable funds. The shadow selection
  remains independent. Never infer a broker cash receipt from a payable date.

For economic comparisons, fix the input history and starting state, compare
each close and locate the first difference in identity, ranks, selections,
claims, fills, cash, net asset value or Sentinel state. Check the shadow
book against the frozen model and reconcile the account against broker
records separately. Equal final wealth alone could hide a wrong trade.
The Dell installation is useful
evidence but can share the same input errors.

## Twenty-year comparison

The RC1 replay began with $50,000 on 30 January 2006 and fractional buys
from formation. The first 126 closes precede the 31 July 2006 anchor.
The 5,031 returns through 31 July 2026 give 5,158 closes including the
anchor and formation. The final next-open target has no scored return.
The earlier study that inherited whole shares and the offline
[300-session start](rebuild-trading-day.md#offline-300-session-rc1-start)
answer different questions.

| Historical model | Compound annual growth | Maximum closing drawdown |
| --- | ---: | ---: |
| SPY total return | 11.26% | −55.20% |
| Wealth Core V3 alone | 16.38% | −45.24% |
| **V3 with Sentinel, research portfolio** | **19.67%** | **−23.21%** |
| Same, switches one opening later at double the switch fee | 19.54% | −25.98% |
| Same baseline with the best defensive stretch removed | 17.57% | −45.24% |
| Separate simulated account with account-based sizing | 19.51% | −23.51% |

The research portfolio charges 10 basis points per side on stocks and
10 basis points per unit of exposure switched at the next opening. The
old weight earns the overnight return. Unchanged 55% exposure implies
daily weighting. The defensive return uses a Treasury proxy and then BIL.
The simulated account models trades and costs separately. Neither row
establishes achievable fills, tax outcomes or future returns.

The combined portfolio beat SPY for growth in 15 of 16 overlapping
five-year windows. The same history informed development. The owner's
preference for robust growth around 18% over a fragile higher return
guides interpretation. It is neither a guaranteed return nor a trading rule.

## How much confidence to place in Sentinel

There were 27 target changes in the scored period. Removing protection
from 3 July 2008 through 1 April 2009 while holding later targets fixed
restored Core's full maximum drawdown. This hindsight diagnostic shows
how much the result depends on one episode.

At the opening of the day Core first closed down 10% from a peak, Sentinel
had already reduced exposure in only **1 of 17** declines. It helped at
the Core trough in all seven declines that eventually reached 20%. Their
eventual depth was unknowable at entry. In December 2018 the advantage of
2.95 percentage points at the trough became a deficit of 4.60 points by
Core's recovery. In March 2020 the 17.87-point advantage grew to 20.57.
These comparisons use Core's dates. Each portfolio can have its own low.

### Recovery diagnostic after the archive was sealed

A read-only calculation changed the exposure **only** during the 319
sessions in 12 contiguous waits after the main stress rules cleared.
It kept Core and subsequent controller decisions fixed.

| Exposure during the wait | Annual growth | Maximum closing drawdown |
| --- | ---: | ---: |
| RC1 keeps 0% | 19.67% | −23.21% |
| Return to 55% immediately | 18.48% | −28.91% |
| Return to 100% subject to the existing 55% caps | 17.71% | −33.64% |

Early partial exposure helped in six waits and hurt in six, including the
first session after each wait to capture the transition cost. The sizes
of the losses mattered. The evidence argues against universally earlier
re-entry. It does not establish recovery as the main weakness or show
that a model can identify the good cases in advance.

To reproduce this later diagnostic, use `decisions.csv` and
`measurements.csv` in the RC1 evidence below. Align `opening` dates to
the following measurement session. Keep `target` unchanged except where
`waiting == 1`. For the second variant set those rows to 0.55. For the
third use 0.55 if `owned` or `divergence` is 1, otherwise 1. Reprice the
whole series using the `reconstruct` function in the Sentinel evidence
with fee 0.001. First match `daily.csv` column `combined`. Rebase each
path at index 126, annualize over 20 years and reset the running peak at
that anchor. The ZIPs predate these two variants.

## Data and settlement risk

The separate R1 sensitivity study carried a portfolio from 31 December
2015. Its provisional limits were a two percentage point growth loss and
three points of additional drawdown. **Both failed checks matter.**

- Substituting screened Alpaca SIP volume where available while keeping
  archive prices and fallback volume reduced annual growth by 1.86 points
  and deepened drawdown by **9.37 points**.
- Delaying all dividend and cash merger credits one trading session reduced
  growth by **3.50 points** on the archive feed and 0.79 on the hybrid.
  A changed admission can affect years of ownership.

R1 uses different identity and cash assumptions. These results flag
sensitivity rather than estimate the future RC1 loss or establish vendor
fault. Two historical dividends also belonged to the wrong issuer. Removing
them barely moved combined growth, yet the entitlements were wrong. The
2005 warm-up source retains failed validation flags for FCEC and FSNMQ.

For current operations, Alpaca supplies primary prices and actions.
[OpenFIGI classification](rebuild-trading-day.md#rc1-universe-classification)
alone cannot prove who owned a ticker on an earlier date. Preserve dated
identities and independent distribution reviews. [SEC filing alerts](rebuild-trading-day.md#independent-pre-open-filing-alerts-for-held-securities)
are an offline review aid. An alert cannot credit cash or authorize a trade.

## The recent rehearsal

From 19 October through 11 December 2026, the reconstructed shadow portfolio
returned −9.38% against SPY's −7.98%. Sentinel stayed at 100%. At the low,
14 of 17 holdings were impaired, below the 88% threshold. The simulator
ended at $113,405.56 from $125,000. The shadow book ended at $113,275.86.
Different fills and payment rules explain why these balances can differ.

The Brookfield case exercised a general rule for unheld leaders exchanged
one-for-one into a new listing. The successor can price yesterday's cohort
once, without inheriting the predecessors' histories. Held deals require
separate settlement evidence. Of 29 stock merger records examined at
16:16 New York time on the effective day, 11 matched final terms, 17 were
absent and one differed. Retrospective lookups cannot prove timely delivery.

## Evidence map

All paths below are inside [volume 01](../HANDOVER.md#recover-the-research-evidence).

| Question | Private file |
| --- | --- |
| Which rules, decisions, limits and daily paths were tested? | `scratch/stocker-rc1-20261214/Stocker-RC1-Evidence.zip` contains `criteria.md`, `candidate.json`, `performance.csv`, `episodes.csv` and `timing-tests.csv` |
| How did account sizing affect the simulation? | `reports/Stocker-RC1-execution.pdf` |
| Which declines benefited? | `reports/Stocker-Sentinel-declines.pdf` and `reports/Stocker-Sentinel-evidence.zip` with `research.py` and `declines.csv` |
| What did the 39 closes establish? | `reports/Stocker-RC1-Alpaca-39.pdf`, `reports/Stocker-RC1-rehearsal-815.pdf` and `reports/Stocker-RC1-rehearsal-815.zip` |

To check the historical arithmetic, extract the nested RC1 evidence ZIP
in a new private directory. Inspect `verify_rc1.py` before running
`python3 -IB verify_rc1.py` there with Python 3.10 or later. Its expected
pass includes reproducing the two failed screens. It does not regenerate
stock selections from licensed source data or certify historical availability.
