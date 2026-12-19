# Paired historical cold start

This is a research comparison, never a source for an operating book,
publication, trading journal or account instruction. Neither implementation
may read the installed book or use a saved controller. Run the existing
legacy and rebuild strategy functions separately. Persist each result in a
separate disposable research database. Never connect to a service database.

## Inputs and time

Acquire a new directory and classifications with the dedicated rebuild
read binding. Check the expected PAPER identity before reading the directory.
Only read-only market and reference operations and OpenFIGI classification
are allowed. Keep all licensed material in an owner-only directory on the
host. Resume only the same research request, verifying saved records.
Never use historical credentials, an archive, or live services to fill a gap.
The operating cold-start date checks remain in force. Use the actual
acquisition date and timestamp. Reject a changed directory at sealing.

Use the 469 XNYS closes from February 6, 2025 through December 17, 2026.
The first 299 supply history. Both independent $50,000 shadow books begin
with the April 17, 2026 close. October 16 is the first operating decision
after 126 warm-up closes. Compare all 170 closes, including the 43 further
closes after October 16. Give each decision only the permitted history.
Measure a close before comparing its following open. Never invent a final fill.

This is a retrospective test of decisions under shared inputs. Today's
directory and vendor corrections may differ from the original data. It
cannot establish past eligibility or reproduce delisted stocks. Preserve
the original formation evidence dates even when adding later bars.
Check stock identities, adjusted and raw price domains and event evidence.
Stop and report incomplete inputs or unsupported events without guessing.

Fix one research universe for both engines. Use the original October
formation cutoffs for identity evidence, then require official exchange
closes from each proved start through December 17. This deliberately
conditions the study on continued coverage. It may omit securities that
would have qualified in October alone. Never interpret the resulting
returns as an unbiased historical backtest. A close can use only its
own historical prices within that universe. Keep raw and split prices
and separate SPY and BIL adjustment series. Pre-fetch independent pages
in directory order while classification proceeds. Validate every page
again and recheck the directory before sealing a single manifest.

For each admitted stock require a raw and split-adjusted bar for every
session from its first verified close onward. A gap shared by both feeds
must stop the comparison. Leave earlier calendar slots empty and ignore
earlier opens. Require positive openings for the paired bars. Use the
native opening-to-closing adjustment check at the final capture date and
on each date when an engine has a holding or a pending order in the stock.
Do not apply that ratio check to unrelated historical opens.

## Engines and comparison

Pin legacy at 1b965da16d7e4b2b40288bfec0593ab741c7b21b and rebuild
at 0fc10ff34c878606029ac0ff3247dce6c27fe6d1. Use original controller
transitions and native warming and sizing rules. Preserve each model's
10 basis point cost per side, legacy whole shares and rebuild fractional
sizing. Compare security identity before quantity. Report
daily holdings, planned entries and exits, controller exposure, cash
and shadow value. Keep rankings and controller observations where available
to diagnose the earliest difference. Distinguish intentional sizing
changes from unexplained changes in selection or exposure.

Require a named engine and the shared input hash for each trace. Require
each close to include that hash and its ordered top decile, even if empty.
Never count a missing comparison as a match. Record both executed shadow
buys and sells separately from pending decisions for the following open.

As a separate diagnostic, feed the rebuild controller a copy of each
recorded legacy observation, in order and without its target. Recompute
the five-session change from the preceding observations. Start without
controller memory and let it develop independently. Compare the resulting
next-open exposures and the two protection flags. This control isolates
controller differences from upstream changes in portfolio history. Never
feed these decisions back into either native run.

This comparison ends before account admission. The legacy rule in
`docs/paper-issuer-admission.md` applies to new account purchases and
preserves the shadow portfolio, including its per-security issuer keys.
Two classes of the same company may therefore appear in either shadow
portfolio. Agreement on such a portfolio cannot establish whether a
proposed account purchase of a second class would be stopped. Verify
issuer evidence, existing holdings and simultaneous buys separately at
the execution boundary. Never infer an issuer from a ticker prefix.

During offline calculation remove account permissions, isolate the network
and keep test outputs separate from both installations. Only aggregate
evidence may leave private research storage. No result enables trading.

Keep native results and the controller diagnostic separately labelled.
Count quantity comparisons only for common positions. Entry, exit, buy
and sell comparisons refer to security names. A quantity match says
nothing about positions with no common name. Record proof of staged
source digests outside the data directory before executing the study.
Reject operating run files in the study directory. Never resume a
different study or repurpose a completed capture.

## Reproduction

Use Linux, Python 3.12, separate locked dependencies for each application
and a private study directory outside both deployments. Validate the
source fingerprints and paths before importing either application. The
rebuild package supplies the compatible data reader to both processes.
The legacy process additionally needs the tag's source and shared modules.
Only research outputs belong beside the sealed inputs, never inside them.

This study has a fixed capture date. For its original collection, an
isolated operator harness supplies the dedicated identity-checked client,
read-only SIP source and mapper in memory to `acquisition.directory`, then
`acquisition.collect`. The two stages can overlap once the request exists.
The issuer of the request can resume the same directory. Do not change
the clock or reuse the evidence to impersonate a new current cold start.
Keep the resulting digest separately from the input directory.

Remove the binding and network access. Run the following in order from
the private parent, with the verified sources on the isolated interpreter's
module path. Use separate empty output paths. The first command uses the
legacy dependencies. The last two use the rebuild dependencies.

```sh
python -IB -m research.paired_cold_start record legacy "$PWD/inputs" "$digest" legacy.sqlite
python -IB -m research.paired_cold_start record rebuild "$PWD/inputs" "$digest" rebuild.sqlite
python -IB -m research.paired_cold_start compare legacy.sqlite rebuild.sqlite "$digest" comparison.json
```

An exit code of zero means calculation succeeded, including when the
engines disagree. Read both statuses. Exit code 2 and an incomplete
controller result preserve the independent daily records for diagnosis.
Run the synthetic suite with both source trees and the legacy dependencies
available. Check that the legacy integration tests ran without skips.

## Separate diagnostic when a corporate action blocks the original study

Keep any original stop and its completed prefix. A blocked run has no
complete result. Never choose, sum or ignore cash payments on a held
security to get through a date. Both normal paths still refuse the action.

As a separate sensitivity test only, a research operator can explicitly
select `--screen-actions` on each record command. Before either strategy
sees data, test **every** security and date in the possible ownership
interval, including securities neither strategy chooses. Retain only
securities with no unsupported non-split history break in that interval
and with all dated action groups passing the unchanged native validator.
Remove entire ineligible histories from both engines from the outset.
Do not alter quotes, classifications, cash flows or the sealed capture.
Refuse unexpected error types. A separate digest covers the parent hash,
screening rule, admitted IDs and exclusion reasons. Compare with that
digest. The counts and digest from the two processes must agree.
Use new output paths. This uses hindsight to form a restricted sample
and cannot certify startup, the full universe, or returns.

Retain the two aggregate record summaries with the comparison. Their
parent digest refers to the original sealed capture. Exclusion reasons
can overlap. Report the unique exclusion count, never the sum of reasons.
The comparison's native status is about the two engines on the requested
digest only. Neither the native nor the control status identifies whether
the diagnostic sample was selected. Never present a restricted match
without its parent, sample size, exclusions and the primary stop.
