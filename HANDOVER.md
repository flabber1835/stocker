# Stocker rebuild handover

**Checkpoint [#815](https://github.com/flabber1835/stocker/pull/815) · 15 December 2026**

The next operational milestone is to observe a complete Release Candidate 1
(RC1) day on the intended host with real arrival times and **no order
submission**. The unattended PAPER pilot remains off. LIVE requires a
separate owner decision.
The Dell's existing PAPER deployment belongs to `main` and continues separately.

## Start a new workspace

1. Read [AGENTS.md](AGENTS.md) and the [trading-day contract](docs/rebuild-trading-day.md).
   Verify `origin/rebuild` on `flabber1835/stocker` before branching. The
   checkpoint is `be2afdb0826d0893ce10ea2f78582421ebc61b27`. Check later
   changes before relying on this snapshot. A new task may start on `main`.
2. Use [the research record](docs/RESEARCH.md) for the frozen economics and
   [the roadmap](docs/RESEARCH-ROADMAP.md) for proposed experiments. Ordinary
   development and offline CI do not require the private research archive.
3. Keep each change small. Document decisions first, test the affected
   behavior and review the diff and CI before merge. The
   [offline planning workflow](.github/workflows/stocker-offline-planning.yml)
   uses simulated inputs and PostgreSQL. A green run does not check today's
   market data or certify the scheduler.

## What works and what still needs proof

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

| Next check | Evidence to collect |
| --- | --- |
| Observe one shadow cycle | At the actual deadlines, record when bars, listing identities, actions and independent distribution reviews become available. Keep the dated inputs and compare the plan with a replay from those same inputs. Treat missing or conflicting evidence as unresolved. |
| Qualify the host | Verify durable journal storage, exchange time, wake-ups, restarts, missed sessions and retries. The [optional shadow timer](docs/rebuild-trading-day.md#optional-rc1-shadow-evening) is disabled by default. Keep the existing PAPER timers off for RC1. |
| Close the economic gaps | Reconcile the [feed and settlement differences](docs/RESEARCH.md#data-and-settlement-risk) at the first affected decision. Verify on-time corporate actions, actual spendable credits and exact account sizing. Explain or resolve differences before claiming equivalence. |
| Qualify isolated PAPER separately | Check the dedicated account and its own journal. Verify plan identity, opening receipts, positions, cash and activity through interruption and replay. An UNKNOWN submission requires lookup by its original client order ID. Block the next close while the opening is unresolved. |

A shadow run cannot establish broker behavior. The current RC1 PAPER
preview runs against a broker double. The morning timer cannot select it.
Keep pilot activation a separate owner decision after economic equivalence
and operating readiness are demonstrated. The
[PAPER handoff](docs/rebuild-trading-day.md#rc1-paper-rehearsal-handoff)
describes the boundary. Do not use Dell credentials, account state or timers.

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
