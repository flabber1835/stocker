# Historical evidence ledger

An offline research index for a pinned archive and a separate study.
See the [design](../../docs/historical-evidence-ledger.md) and
[time boundaries](../../docs/historical-evidence-inputs.md). Run from the
checkout root with Python 3.12 and the America/New_York time zone available.
Use private directories outside the repository for inputs, caches and output.

## Collect or resume public records

Supply one unpadded numeric SEC issuer number per line. Use a new cache for
a different issuer set, coverage window or collection date. Interrupted
batches reuse hash-checked files. Collection stops on access refusal. A
page is selected when its filing date range intersects the requested dates.
An entire selected page may contain filings outside those dates.

```sh
python -B -m research.history_ledger.submissions "$ISSUERS" "$CACHE" --since 2015-01-01 --through "$END"
python -B -m research.history_ledger.capture --nasdaq-only "$CAPTURES"
```

The second command can run on a private weekday schedule. Its dated receipts
are new leads for review. They never extend an already published generation.
Omit the flag only where access to the SEC directory is available. Keep
the directory creation date and first retrieval time distinct.

## Build and inspect

```sh
python -B -m research.history_ledger.build --archive-root "$ARCHIVE" --repository "$GIT_ROOT" \
  --study-root "$STUDY" --cache "$CACHE" --calendar "$CALENDAR" --pins "$PINS" --output "$NEW"
python -B -m research.history_ledger.query "$NEW" "$SESSION" "$SYMBOL" --security-id "$SECURITY_ID"
python -B -m unittest discover -s research/history_ledger -p 'test_*.py'
```

The calendar is an independently supplied JSON object mapping ISO dates to
actual exchange close timestamps in UTC with the +00:00 suffix. The pins
file is a JSON object. Its SHA-256 fields cover exact bytes, including
compression. Obtain pins from trusted prior receipts. A hash verifies file
consistency and supplies no independent proof of accuracy.

| Pin | Input |
|---|---|
| manifest | archive manifest.json.gz |
| calendar | exchange calendar JSON |
| nasdaq | evidence-nasdaq/as-of.json under the study root |
| wayback | wayback/receipts.json under the study root |
| submissions, pages | index.json and pages/index.json under the cache |
| simulation | reconstruction-corrected/receipt.json |
| review | review-receipt.json under the named study subdirectory |

Also supply the study subdirectory name as `study`, the full verified Git
commit as `revision` and the inclusive `first_quarter` and `last_quarter`
in YYYYQn form. The archive format uses the PIT v2 annual observations,
metadata timeline, classification intervals and corrections. Review
imports the named study's admission screen, late-causality cases and
retrospective quote indexes. A pinned root-only submissions batch can omit
the pages pin if deliberately restricted to recent filings.

Keep the original sources to support rechecking, especially for price
lookups. The output receipt records the exact coverage and output hashes.
Use `sources.sqlite` for observations. `reconstruction.sqlite` contains
corrections, retrospective events and prices, screening candidates and
exposure comparisons. A missing or stale record never proves ineligibility.
Date-only filings require a later session. The as-of query shows no future
interval end. A previously captured issuer match can be stale. Raw tables
span all dates and should never be used as a point-in-time decision feed.
The review data and public captures have no operational authority.
