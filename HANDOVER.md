# Stocker rebuild handover

**Tested software [#825](https://github.com/flabber1835/stocker/pull/825) · 15 December 2026**

Continue on the Dell. The Windows and WSL inventory is complete. The first
task is a **manual, empty installation rehearsal** for Release Candidate 1
(RC1). The Dell installation, market data migration, real-time observation
and broker qualification are outstanding. Keep all RC1 timers and order
submission disabled. LIVE is out of scope. Preserve the separate legacy
deployment on `main`.
Sentinel research is paused. Defer rebuild backups and leave the existing
backup process alone.

## Start a new workspace

1. Read [AGENTS.md](AGENTS.md) and the [trading-day contract](docs/rebuild-trading-day.md).
   Verify `origin/rebuild` on `flabber1835/stocker` before branching. The
   installation kit is pinned to `d102a6e5c006b8cd3b8a8ec9e463b8eb20d8ceaa`.
   Check later changes separately. Use a new checkout outside the legacy
   tree. Never switch branches in the running installation.
2. Use [the research record](docs/RESEARCH.md) for the frozen economics and
   [the roadmap](docs/RESEARCH-ROADMAP.md) for proposed experiments. Ordinary
   development and offline CI do not require the private research archive.
3. Keep each change small. Document decisions first, test the affected
   behavior and review the diff and CI before merge. The
   [offline planning workflow](.github/workflows/stocker-offline-planning.yml)
   uses simulated inputs and PostgreSQL. A green run does not check today's
   market data or certify the scheduler.

## First task for Dell Codex

Use the owner's private handover for the installation kit and expected
SHA-256. Keep the kit, host details, private reports and licensed data out
of Git, PRs and CI. Use authorized local access to collect evidence. Do not
ask the owner to relay logs or market data between machines.

1. Read [the host notes](docs/rebuild-dell.md) and
   [the installation contract](docs/rebuild-install.md). Recheck current
   power, memory, disk and workload before starting. The Windows drive
   backs the WSL virtual disk. Count its free space once. Reserve the
   legacy external volume and avoid opening, closing and maintenance work.
2. Check for an existing attempt before creating anything. If the proposed
   login, release or data path already exists, examine its provenance
   without overwriting or reinitializing it. Use a dedicated unprivileged
   login on internal Linux storage. Keep the current users, services,
   power policy, WSL settings and legacy database unchanged.
3. Verify the kit against the owner's digest before extraction. Check
   `REVISION`, the file manifest and the bundled `Dell-setup.md`. Follow
   its offline steps in a clean shell. The packaged Python 3.12.16 and
   PostgreSQL 16.16 replace the system prerequisites in the generic guide.
   Use one installation procedure. Do not start a system database.
4. Prove the private cluster can stop and restart. Verify socket-only
   access, checksums, fsync, separate unprivileged database roles and
   refusals in both directions. Require zero RC1 publications, order
   intents and broker bindings. Stop the private cluster, check data
   checksums offline and verify shutdown. Preserve any failed installation
   for diagnosis. Never issue a global stop or remove an existing cluster.
5. Leave a private local progress record outside the checkout. Report
   versions, measured resource use, checks passed, failures and final
   service state. Omit connection details, identifiers and raw output.
   **End the first rehearsal here.** No feed acquisition, data import,
   account access, order approval or scheduler change belongs to this step.

## What was tested in Cloud

PRs #817–#825 passed CI and merged into `rebuild`. The full suite on
the merged revision passed 593 tests with 27 pandas deprecation warnings.
The Linux kit separately passed 50 targeted tests and two installations
in fresh directories. These counts overlap. Synthetic inputs covered a
300-session start, 20 formation entries, a blocked missing review, repeat
projection and restart. A broker double recovered an interrupted opening
without duplicate orders. None of these checks establishes WSL startup
reliability, complete production data or PAPER fills.

## Subsequent work on the Dell

| Milestone | Evidence and implementation |
| --- | --- |
| Establish a clean origin | Follow [the origin procedure](docs/rebuild-origin.md). Compare independently verified native SIP and action captures with reviewed listing intervals, raw and split price domains, volume, SPY and BIL. Use the legacy rolling data as a read-only comparison source. Never restore its database or trading state into RC1. |
| Check the economics | Start from reviewed simulated cash. Use [the comparison tool](docs/rebuild-compare.md) on separate offline journals. Trace [feed and settlement differences](docs/RESEARCH.md#data-and-settlement-risk) to the first affected decision. Check entitlements, spendable credits and exact sizing. |
| Observe a complete day | Run [the manual observation](docs/rebuild-qualification.md) at the real deadlines. Record when bars, listing identities, actions and independent distribution reviews arrive. Compare the plan with an independent replay of those dated inputs. Treat missing or conflicting evidence as unresolved. |
| Inspect the two dashboards | [Shadow](docs/rebuild-dashboard.md) renders the verified dated planning snapshot. [Operations](docs/rebuild-operations.md) reads the separate PAPER journal, including unresolved outcomes from other days. These are private static reports. |
| Qualify the host | Verify durable storage, exchange time, wake-ups, restarts, missed sessions and retries. Resolve schedule conflicts before considering automation. Keep the [optional shadow timer](docs/rebuild-trading-day.md#optional-rc1-shadow-evening) disabled. |
| Qualify execution separately | The [account preview](docs/rebuild-paper-check.md) sizes proposed legs and cannot dispatch. Its optional observation requires a verified dedicated PAPER binding. A reviewed supervised path, actual receipts and an owner decision remain outstanding. |

Follow the [PAPER handoff](docs/rebuild-trading-day.md#rc1-paper-rehearsal-handoff).
Verify plan identity, opening receipts, positions, cash and activity through
interruption and replay. Look up an UNKNOWN submission by its original client
order ID. Block the next close while the opening is unresolved. The morning
timer cannot select an RC1 preview. Never reuse legacy credentials, account
state or timers. Pilot activation requires a separate owner decision after
economic equivalence and operating readiness are demonstrated.

## Strategy and earlier evidence

Wealth Core V3 selects holdings in an independent shadow book. Sentinel
chooses 0%, 55% or 100% exposure to it. Only execution communicates orders
to a broker. Fills, available balance and outages must never change the
shadow book or Sentinel's decision.

The [completed-session rehearsal](docs/rebuild-trading-day.md#completed-session-rehearsal)
covered 19 October through 11 December 2026. Two simulator passes matched
the economic results at all 39 closes using a 300-session starting window.
The restart run recorded 27 fills, zero duplicate submissions and four
interruptions. A separate test blocked missing or replaced prepared inputs.
After preparation, restore the exact files on a retry. After collection,
reuse the saved panel. After publication, return the saved result.

The clock was accelerated. Listing history was reconstructed, distribution
reviews were prepared and receipts were modeled. These runs produced no
PAPER receipts. See the [rehearsal evidence](#recover-the-research-evidence)
for the decimal formatting difference between research runs.

## Recover the research evidence

The owner reported a verified private copy on the Dell under
`%USERPROFILE%\Stocker-Archive-815`, outside OneDrive and Git. The 30
independent ZIPs contain 21,878 files, totaling 9,802,823,936 compressed
bytes. The offline check passed for every member. Keep `manifest.json.gz`
and `SHA256SUMS.txt` with the ZIPs. The data are licensed and the ZIPs are
unencrypted. Restrict access to the owner.

For the reports, copy only `Stocker-01.zip` (27 MB) and `manifest.json.gz`
to a private working directory outside any checkout. For a new Cloud task
use its own authorized private transfer and verify its current SSH host
key. A saved environment configuration does not transfer the old workspace.
Never publish the data, put them in CI or reuse an old machine's SSH settings.

From that directory in Linux or WSL, with Python 3.10 or newer, verify the
two files before opening them. This creates a fresh `evidence-815` directory
and leaves the originals intact. Stop on a missing file or digest mismatch.

```bash
(
  set -eu
  umask 077
  sha256sum --check - <<'SUMS'
31b4ef5cdd48f613dac42a6cf5354c4837d70217de856d95d15a694514060274  manifest.json.gz
8559a34d9454b664842cb990b70c3482b738a5605b0793b59694f894494ec4a5  Stocker-01.zip
SUMS
  mkdir evidence-815
  python3 -IB -m zipfile -e Stocker-01.zip evidence-815
)
```

Start with `evidence-815/reports/Stocker-RC1-rehearsal-815.pdf` and the
README in the adjacent `Stocker-RC1-rehearsal-815.zip`. The
[research record](docs/RESEARCH.md) explains the nested historical evidence.

For a larger replay, use the manifest's `parts[].members` entries (path,
bytes, SHA-256) to locate just the needed files. The licensed inputs under
`scratch/stocker-private-inputs/` span volumes 02–05. Verify selected ZIPs
against `parts[].sha256` in the pinned manifest. With the complete set,
`sha256sum --check SHA256SUMS.txt` also checks the transfer receipt.
Use a separate private output directory. Review scripts before running any.

This archive preserves selected research and source files. `links.json`
records internal links as text. Credentials, operating databases, the pilot
directory and Git history are excluded. Use GitHub for source history.
Restoring these files cannot restore a working trading account or journal.
