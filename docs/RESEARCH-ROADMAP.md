# Research roadmap for Sentinel

**Proposals only.** [RC1](RESEARCH.md) remains the reference. None of the
ideas below has been adopted or qualified for PAPER. The operational
work in the [handover](../HANDOVER.md) can proceed independently.

The question is whether a new signal can preserve Wealth Core's gains
through ordinary corrections while limiting severe losses. Historical
growth alone can reward a rule that happened to avoid one crisis.
Look for resilient performance across plausible markets and starting
portfolios. Leave the stock selection rules fixed throughout a comparison.

## First experiment to run

**Measure the existing controller before training a model.** Start with
one offline study of the timing of protection and re-entry. Separate
avoidable losses before a reduction from missed gains during a recovery.

1. Use the [evidence map](RESEARCH.md#evidence-map) to reproduce the 5,031
   scored returns, 27 exposure changes and 12 recovery waits. Reconcile
   the historical baseline and both earlier-entry calculations before
   interpreting any alternative.
2. Freeze a small set of scenarios, random seeds, cost assumptions, starting
   states and measures before inspecting results. Include quiet and rising
   markets as well as slow declines, crashes, rapid recoveries, false
   rebounds, sector rotation and rising correlations.
3. Start with paired paths that have identical histories through a decision
   close. Give one a continued decline and the other a rebound. Both must
   produce the same decision up to the split. Price orders at the following
   opening and include the overnight gap. A divergence before the split
   indicates leakage or a state problem.
4. Run Core alone and Core with unchanged Sentinel on each path. Report
   time to reduce risk, loss before protection, losses avoided, time to
   restore exposure, missed rebound, costs and final relative wealth.
   Include quiet periods where reducing exposure would have hurt.

The first deliverable is a reproducible comparison by episode and scenario,
including the worst failures. If errors come from listing history, missing
actions or spendability, address the input or execution problem separately.
A learned controller cannot repair an incorrect book.

## Build credible synthetic markets

Start with blocks of **joint** historical observations. Sample the same
dates across securities and benchmarks to retain co-movement. Simulate
overnight and intraday returns separately. Preserve coherent raw and
adjusted prices, volume, listing intervals, issuer links, event terms
and payment timing. Avoid stitching a split or delisting into the wrong
security history. Rebuild rankings and holdings from a valid warm-up on
every path. A replay of fixed portfolio returns can isolate exposure
timing but cannot test changes in selection or breadth.

Compare block resampling with an independently specified regime model
that changes trend, volatility, correlations and shock persistence.
Consider a learned generator only after both simpler methods work.
Check volatility clustering, market breadth, drawdown duration and
cross-sectional dispersion against real observations. Document where
the generator fails. Reserve a different scenario family for evaluation.
Thousands of generated paths still share assumptions and historical data.

## Candidate signals

| Candidate | What it could establish |
| --- | --- |
| Existing deterministic Sentinel | The benchmark for all claims about timing, costs and protection |
| Logistic regression | Whether the measured inputs contain a useful, calibrated probability signal |
| Gradient-boosted trees | Whether interactions between breadth, losses and market conditions add value |
| Small neural network | Whether a more flexible model improves on simpler models across unseen periods and generators |
| Hybrid controller | Whether one additional signal improves a specific decision while retaining fixed exposure limits |

For numerical models, propose two separate 20-session forecasts from the
next executable opening. One estimates the probability of a further loss
beyond a predefined threshold. The other estimates the probability of
outperforming Treasury bills by a predefined margin after costs. Specify
the loss basis, margin and treatment of missing observations before fitting.
Continue to measure the independent shadow book at zero exposure. Predict
economic outcomes instead of copying Sentinel's 27 historical switches.

Start with shadow returns, drawdown, damaged and healthy holdings, stops,
leader performance and SPY volatility. Add external credit or liquidity
series only with evidence of their publication time and revision history.

### Optional language-model experiment

Test whether time-stamped public statements add information about systemic
stress, liquidity or stabilization beyond the numerical inputs. Record
the source text available at the close, publication and retrieval times,
model version, prompt, structured assessment and abstentions. Exclude
private account information. Cache each observation for replay.

A contemporary model can remember how historical crises ended even when
dates are masked. Treat retrospective scores as exploratory. Collect
prospective, timestamped predictions before the outcome is known. A late,
missing or malformed assessment leaves the reference calculation unchanged.
Keep every proposed signal in shadow mode with no order authority.

## How to judge a challenger

- Split by time. Fit generators, preprocessing and models using only
  earlier data. Exclude training examples whose 20-session outcomes reach
  into the evaluation period. Keep overlapping paths together. Lock the
  model and decision rule before each forward evaluation.
- Show results separately for historical replays, synthetic stress tests
  and prospective observations. Previously examined history provides
  limited independent evidence. Report results with and without the most
  influential defensive episode.
- Compare annualized growth, maximum drawdown, recovery time, upside and
  downside participation, turnover and trading costs. Check probability
  calibration against observed frequencies. Stress opening delays, payment
  timing, data corrections, start dates and different initial holdings.
- Prefer the simpler rule when a gain disappears after costs, depends on
  a single event or fails on another generator. Document adverse results
  as well as successes. Require a new version and separate review for any
  proposed economic change. A successful experiment cannot enable trading.
