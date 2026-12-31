# Held recovery on a dedicated replacement host

Use this separate procedure only after loss of the primary machine. Fence
the old writer and all other authorities first and confirm that the
replacement has no personal or legacy trading installation. Do not use
this route for a migration or an upgrade. The existing handoff still
requires its own old-host evidence. A missing task, old proof, registration,
checkpoint or receipt never selects fresh mode.

## Independent preparation

* Keep the latest independently saved generation checkpoint and digest
  separately from the NAS and PC. Match it to the exact record in
  RothCheckpoints, check the predecessor links and compare the verification
  record and referenced Shared inventory. Investigate any newer or competing
  branch before authorizing a plan. A prior valid generation alone cannot
  establish recency. The script cannot prove a lost host has stopped or an
  offline copy is the latest.
* Prepare a clean Windows host with Pacific time, WSL2 and the reviewed Node
  runtime. Independently commission the standard AegisSvc account, batch
  logon, private NAS credential, encrypted SMB identity and private
  owner-only HTTPS route. Verify the NAS identity on Synology. No other
  distro may be registered under AegisSvc. No personal Ubuntu, earlier
  recovery registration, old backup job, Watch files, PAPER account or
  live account snapshot is required.
* Independently verify the reviewed release and recovery kit. Build the
  ordinary 5.4 image from only the pinned kit and exact Shared generation
  with roth_image.py. Keep the reviewed release in the 5.4 owner staging
  layout under LocalAppData, alongside roth54.tar and staging\inputs\pins.json.
  Place the independent checkpoint at AegisMaxRoth54\fresh-anchor.json
  outside staging. Retain those inputs through verification.
* Review and separately pin the SHA-256 of a compact UTF-8 JSON file named
  AegisMaxRoth54\fresh-plan.json. Use the exact fields below. No passwords,
  API keys or notification UUIDs belong in this file. Supply its lowercase
  digest independently on every invocation. Never compute the expected
  digest from an untrusted copy during installation.

| Field | Required value |
| --- | --- |
| mode | shared-only-v1 |
| computer, sid | Dedicated replacement computer name and AegisSvc SID |
| build | Reviewed 40-character lowercase Git revision for engine and support |
| image, pins_sha256, recovery_checkpoint | Independent lowercase SHA-256 digests of the image, pins file and saved generation checkpoint |
| share, principal | The existing dedicated UNC backup folder and the replacement's independently confirmed SMB principal digest |
| login, origin | Exact permitted mobile login and private https origin on port 8444 |
| fenced, held, trading | JSON booleans true, true, false |

## Explicit stages

Run the reviewed separate aegis_roth\fresh.ps1 entry point as a local
administrator with -FreshStep and -PlanHash. Only the named step runs.

1. Engine requires an empty installation, exact plan and seed agreement.
   The 5.4 proof explicitly records the fresh mode, plan hash and checkpoint
   digest. Require zero service distros before import and exactly AegisRoth54
   with the pinned disk and registration afterwards. Since an empty WSL
   profile can report no installed distributions, require the first empty
   running list after registering the only distro and before executing
   anything inside it. Run the usual isolated restore and cold verification.
   Reboot separately and verify signed-out
   startup before proceeding.
2. Stage rechecks the boot receipt and same pins. Install disabled held
   support jobs under AegisSvc. Enroll requests new local notification
   identifiers and market-only credentials in Windows. Never copy an old
   Watch identity or a broker binding. Interrupted enrollment leaves the
   jobs disabled and requires inspection. Write an administrator-owned
   completion record last, binding the plan and both protected input files.
3. Drill imports the exact seed and probes market access. During first
   publication read the saved checkpoint back under AegisSvc. Require its
   verification digest to match the sealed selection. Treat it as a repeat
   readback, so that missing remote objects cannot be created from local
   data. Independently restore the generation before acknowledging it.
   Keep its checkpoint bytes unchanged. The replacement starts its local
   selection chain at the recovered generation, while the previous seed
   and prior checkpoint hashes remain in the historical record.
4. StartSupport is a separate explicit decision after a successful current
   manual Drill in the same Engine run. Require the exact checkpoint, held
   selection and unexpired model with time to finish. Only Display, Observe,
   Market and Backup may be enabled. Recheck Verify and the display, alert
   and scheduled backup results separately. The optional dashboard and
   read-only account reader need their own subsequent reviews. The fresh
   support route never grants trading or enrolls an account.

Stop on partial initialization, unexpected scheduled tasks, mixed
registrations, missing pins, stale dates, substituted files or ambiguous
publication. Preserve the host and remote evidence. A retry of a failed
Drill may accept only the same checkpoint bytes. Do not repeat an import,
overwrite existing jobs, substitute an older generation or use the migration
installer to recover an interrupted fresh setup. A successful synthetic
test still requires a separately authorized clean-host rehearsal.
