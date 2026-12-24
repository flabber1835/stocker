# Record a missed quiet RC1 PAPER opening

An operator can check and then record today's missed opening when the
published decision and the dedicated account both prove that no order was
due. Use the installed release with its existing host pin and unexpired
[continuation policy](rebuild-automatic-paper.md).

```bash
python -IB rebuild/deploy/paper_host.py quiet-check REVISION STATE PIN
python -IB rebuild/deploy/paper_host.py quiet REVISION STATE PIN
```

Neither command runs on a timer. Both take the normal exclusive account
lock without waiting, use only PAPER reads and require the same release,
database, account, shadow and BIL checks as the scheduled opener. Both
host and broker clocks must be past the opening window and before today's
regular close, including short sessions. Reject a closed market, a clock
discrepancy or a change in authority. The submission window stays unchanged.

Require the previous trading day's verified opening and matching shadow
publication. Reconcile the original activity, holdings and cash, allowing
only proven fee postings. Reject disputes, existing work for today,
unresolved orders, formation, a change of exposure, entries, exits or
fractional carry. Build the ordinary unpriced proposal from fresh account
evidence. Recheck the published decision, assets and exact balances and
require an empty list of legs before recording anything.

`quiet-check` performs the proof in a read-only journal transaction and
reports `quiet`. It grants no authority for a later call. `quiet` repeats
the proof and records the supervised approval, the standard `no_trade`
receipt and verification of the unchanged account in one synchronous
transaction. Complete the quiet receipt inside approval's existing planning
and PAPER dispute locks, in that order. Recheck authority at commit.
A failed final check rolls back all three. Successful
verification reports zero fills. Neither action calls the order executor
or writes a submission claim. A failed or interrupted check never proves
an opening. Inspect any existing approval or unresolved result through
the [supervised recovery procedure](rebuild-paper-check.md).
