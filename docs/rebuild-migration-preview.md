# Rehearse a noncash PAPER handover

Use only the current verified warmed formation and an independent
[closing inventory](rebuild-migration-inventory.md). Add that record
under `migration` in the [private account input](rebuild-paper-check.md).
Select `mode` equal to `rehearsal`. This choice is part of the preview
digest. The supervised plan compiler refuses rehearsal records.
For a read-only comparison in the opening window,
[prepare the input from the reviewed statement](rebuild-migration-input.md).

Keep the original account input fields. Include every target symbol,
every existing holding and BIL exactly once in both the asset map and
the raw prior-close price map. Use the close date as `price_session`.
Only existing holdings appear in balances.
Require an exact dated match for every equity. Only an inherited full
exit may use a [separate formation mark](rebuild-migration.md#inherited-stocks-outside-the-ranking-history)
when the history panel lacks that listing. Never infer an
exit from an unrecognized ticker. BIL uses its separate UUID pin.
[Net the confirmed differences](rebuild-migration.md) without seeding
the shadow simulator with broker positions.

For an offline rehearsal supply the expected PAPER UUID in the private
input. Use synthetic prices and balances only with an isolated test
journal. The ordinary command has no write or trading authority.
Show proposed sales in ticker order, as executed and reconciled.
Preserve the strategy's purchase order. Never reorder purchases to
make the display alphabetical. From the verified release directory run

```sh
cd rebuild
../.venv/bin/python -B -m stocker_batch.rc1_paper_check "$CLOSE" "$INPUT"
```

Inspect the proposed full exits, trims, increases,
new positions, cash shortfall and issuer omissions privately. A retained
position needing no trade has no leg. Shortfall is calculated before
any proceeds. The optional observed check also reads the complete prior
activity, checks intervening dates and independently compares the prices
with the verified publication. Never infer that legacy has stopped from this preview.
The automatic opening cannot request a migration.
