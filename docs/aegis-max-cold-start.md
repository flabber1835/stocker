# Aegis Max cold start

For a fresh **offline** replay from the accepted epoch, use the
[portable archive](aegis-shared-archive.md). The original launch and
historical regeneration procedure below still applies to its original scope.

Recreate Aegis Max from preserved market evidence in a new private directory.
The strategy and trading-day contract stay fixed. The existing installation is
an independent comparison target, never a source of positions or current votes.
This release qualifies the uninvested December 29 PAPER launch on the existing
Testudo host. A missing or invested execution journal requires separate review.
For an invested account, use the [invested backup and detached recovery
procedure](aegis-invested-backup.md) before considering any new installation.

1. Re-run the reviewed v7 epoch adapter from January 4, 2016 using the archived
   input manifest and fixed strategy source. Check every retained book's
   membership, quantities, opens and NAV against the frozen portfolio archive.
   Regenerate the price panel, liquidity histories, security identities, action
   and payment evidence and rankings. Bind the result to the reviewed seed hash.
   The historical adapter needs the underlying sources in addition to the
   portfolio archive. Preserve the distinction between reconstructed history
   and provider records.
2. In an empty directory reconstruct the daily journal, status and latest
   checkpoint from the rebuilt seed, the pinned action boundary and the complete
   consecutive sequence of native close records and dated market supplements.
   Never fetch a replacement for an old observation. Replay the controller and
   compare all accepted decisions and the complete resulting state. Keep the
   original daily and PAPER code revisions so the existing integrity checks and
   mandate bind the exact reviewed bytes.
3. Keep infrastructure separate from disposable strategy state. Reuse private
   Testudo credentials, authenticated connections, installed runtime, collector,
   independent market evidence and durable broker journal. Verify the identities,
   empty account, clean unbound journal, no pending orders or activity, exact
   cash and existing dated authority before switching. Fail closed if anything
   differs. A cold start grants no new permission to trade.
4. Stop only isolated Aegis timers, confirm all associated workers are idle and
   take exclusive locks. Retire the old strategy directories to bounded private
   recovery storage. Publish the new directories at the pinned paths. Run the
   original installed checks and compare full holdings, quantities, voters,
   warnings, exposure, order preview and funding with the predecessor before
   re-enabling exactly one set of timers. Preserve a rollback path on failure.
   Never invoke the opening worker during installation. Leave Rebuild, its
   databases, timers, credentials, display and books untouched.

When a close is not yet due, comparison uses the last completed exchange day.
Proposed orders at that boundary are offline rehearsals. The next accepted close
and the supervised account checks determine what can trade.

## Inputs and publication

For migration to the corrected forward-price release, keep the previous
generation offline as evidence. Build daily and PAPER from reviewed Git
objects and check the complete package hashes. Rebind only the code revision
and application digest in the existing single-session mandate. Require an
empty account and journal, unchanged authority, zero prior post-boundary
sessions and complete agreement on controller, portfolios and funding.
Permit only the reviewed nine forward scales to differ at the boundary.
Do not relax the time or exposure limits. During publication keep a durable
interruption file outside the directories being replaced. The service manager
must refuse trading and scheduled publication while it exists, even after a
restart. Keep the interruption file through timer startup and verification
after either publication or rollback. Require loaded units, successful workers
and a waiting timer with a next occurrence or a currently running job. Check
identities, mandate and the operator hold again before clearing the file.
The PAPER runner checks the interruption file at launch and on every
authorization for preflight, opening and recovery. Read-only installation
verification can still check the published package and policy during a switch.

For later recovery, build a detached daily journal from the verified seed,
native observations and a complete set of original dated supplements. Compare
the replay against a separately retained tip digest and every available
original. Never replace the current application, broker authority or order
journal during this procedure. Missing inputs require review. A reconstruction
or a newer vendor response cannot stand in for the original.

The daily worker retains original inputs and linked entries in private
`max-evidence/context` and `max-evidence/history` folders. Preserve these
alongside the Testudo archive, the original broker journal and the separately
approved authority. The local copy alone cannot survive disk loss.
Run the reviewed `deploy/aegis_detached.py` with isolated Python, using
`--epoch` for the newly regenerated directory, `--due` for the last
accepted date and `--lineage` for the independently retained status digest.
The output is a new private `detached-YYYY-MM-DD` directory. The command
fails if a date is unavailable, a retained record conflicts, or its output
already exists. It cannot resume or authorize an invested account.

The default replay requires an exact evidence inventory. An explicit
`--forensic` run may inspect the last accepted date after newer observations or
uncommitted supplements arrived. Its separate `forensic-YYYY-MM-DD` output
carries a mandatory `ATTENTION` marker. It must still verify the complete
prefix, original context bytes, independent lineage and every committed
record. A later committed date always blocks an earlier replay. Leave later
inputs and any private interrupted temporary files untouched, report them
separately and never promote the forensic output as current.

The historical adapter runs in the original research environment with the
archived software and data. Its output is a new book boundary, asset panel and
rank table. Assemble the seed on Linux from these outputs, the original reviewed
benchmark archive and the Testudo cutoff's identifier and corporate action
records. Match the original gzip metadata as well as the uncompressed digest.
Distribute **code only** from Git for the two launch releases. Reconstruct the
seed even when a byte-identical previous installation exists.

The unit files and owner authorization are host policy, outside the disposable
strategy state. Require the exact reviewed schedule and unchanged mandate.
The independent execution database must exist and pass its checks. A brand new
host needs the normal private Testudo infrastructure provisioning and restored
evidence first. Never auto-reset an unidentified or nonempty broker journal.
The application replacement is deliberately narrower than a machine rebuild.
Run it before the December 28 collection window. A stale recovery directory,
unexpected worker, broker activity, stale source or uncertain cutover blocks
publication. Keep the preceding instance offline in a single bounded rollback
directory. Do not enable a second service, create another broker identity,
change Rebuild or start the opening worker for a test.

Capture the independently verified action boundary and identifier associations
once in a private source directory before the Testudo journal advances.
Retain those as market inputs. No prior portfolio, ballot or execution state
is stored there. The pinned seed and action digests independently constrain
their use. Later daily supplements and their original observation database
are required together for post-cutoff journal replay.

## Operator procedure

From the reviewed source tree on Windows run the following with the isolated
research Python (including NumPy), Git and the provisioned Ubuntu distribution.
All input locations and the new staging directory must be accessible on C:.

```powershell
& $python -IB rebuild/tools/aegis_cold_start.py qualify --v5 $original --research $archives --repo $repo --output $newDirectory --pin $mandateSha256
```

The default `qualify` builds a disposable instance and compares it. To publish,
run `replace` with a different, empty staging location (a path that does not
exist yet). This repeats the full replay. For a blank strategy installation,
use `initialize` with `--authority` pointing to the already approved private
Linux mandate. It requires all four application directories to be absent and
the approved timers enabled but stopped. In this mode a successful check of
the freshly installed application against the staged simulation is required
before the first timer start. No component creates its own authority.

On a failed replacement, restart only if every original directory has been
restored with its original filesystem identity and authorization. Preserve a
hold arriving during the switch. If restoration is incomplete, leave timers
stopped for operator inspection. A nonempty or empty recovery location after
an attempted switch must be inspected before retry. After a power loss check
all four paths, the service state and the retired generation before proceeding.
Never rerun the opening service as a recovery probe.
