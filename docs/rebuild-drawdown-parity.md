# Drawdown at the research thresholds

Formation, daily planning, breadth and replay use the same calculation as
the frozen reference at `769230484355b7a8b8c77c748956b6cbd930ee41`.
Divide the binary64 mark by the updated binary64 peak and then subtract
one. Keep the original comparisons and checkpoint encoding. A displayed
percentage is never a calculation input.

I compared the reference kernel and session formulas, Candidate A and
the holding classifier with synthetic prices immediately below, at and
above each boundary. The peak is 100. The controller starts full with
recent 20-session return −8.5% and a flat index. The holding is young,
has a positive 21-session return and has no stressed peers.

| Input | Observed drawdown | Next exposure | Holding |
| --- | --- | --- | --- |
| price just below 90 | −0.10000000000000009 | 55% | damaged |
| price 90 | −0.09999999999999998 | 100% | neutral |
| price just above 90 | −0.09999999999999987 | 100% | neutral |
| supplied observation −0.10 | −0.10 | 55% | damaged |
| price just below 92.5 | −0.07500000000000018 | 100% | neutral |
| price 92.5 | −0.07499999999999996 | 100% | green |
| price just above 92.5 | −0.07499999999999984 | 100% | green |
| supplied observation −0.075 | −0.075 | 100% | neutral |

The original functions and rebuild agree in these cases. This comparison
covers the boundaries only. It does not recertify the full historical tape.

Standalone study observations may supply a measured drawdown directly.
When marks are available, formation handover must verify each mark and its
running peak before replay. For existing checkpoints the
documented absolute tolerance of 1e-15 still accommodates study inputs
such as −0.2 for 1000 / 1250 − 1. Both values must also agree on every
controller comparison at −15.5%, −10% and −6%. Reject any disagreement
and require review. Do not round the observation, change the economic
thresholds or rewrite old checkpoints.
