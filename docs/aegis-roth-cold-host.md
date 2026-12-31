# Release 5.4 • A clean Roth IRA host

The owner selected a new account with a completely cold start. Release 5.4
installs a separate, held Roth candidate under AegisSvc. It does not
transfer PAPER authority. The existing Ubuntu deployment and the 5.3
support tasks continue to serve PAPER. The 5.2 recovery registration
stays stopped. Do not reconfigure an existing guest or task. The shared
Windows identity is a host operator, not an account isolation boundary.
Keep the new Linux runtime isolated from the profile and mounted drives.

## Inputs

Use the [portable archive](aegis-shared-archive.md) market-only procedure
with the independently chosen shared digest, accepted close and lineage.
Use only the referenced Shared files. No full snapshot, Accounts tree,
PAPER state, PostgreSQL cluster, positions, cash, execution history,
approval, provider settings, desktop configuration or credentials may
enter the guest. The archived market observations and epoch drive a new
deterministic replay of all books. Never use today’s PAPER holdings to
seed the new account. Do not retrieve replacement historical market data.

Use the pinned clean Ubuntu image and the pinned account-neutral runtime
kit independently of market input. Build a private, digest-verified WSL2
import image from an explicit allowlist. Keep the original signed-in
desktop, installed monitoring, NAS publisher and every existing schedule
unchanged. Neither the owner profile nor the network is a boot dependency.

## Installation and startup

The elevated installer uses only the verified local standard AegisSvc SID.
Register two limited jobs, disabled initially, using its password in the
local Windows credential dialog. The one-time job imports AegisRoth54 on
fresh storage and constructs a new owner-private strategy tree. An existing
registration, unexpected identifier or interrupted initialization requires
inspection. Never replace a guest or retry initialization automatically.

Use an explicit WSL registration and fixed offline entry point. Disable
drive mounts, interop and automatic startup within the guest. Execute as
the unprivileged dedicated Linux user in an isolated network namespace.
Run the shared verifier and replay with disposable PostgreSQL 16 and no
account store. Recheck the retained proof, exact market inputs, strategy
state, permanent HOLD and absence of account binding on subsequent starts.
The account remains unbound and empty. Broker provisioning, an account
database and execution are reserved for a separately reviewed phase.

Require a fresh, matching held result and a successful cold restart of
only this guest before enabling unattended supervision. Start at Windows
boot with an indefinite retry trigger, no overlapping instances and no
trading action. Record fresh startup evidence bound to the registration,
Windows boot and approved image. Never use the PAPER dashboard, watchdog,
backup receipts or an old success file as evidence of Roth availability.
A failed verification must stay held. Disable the new jobs before any
manual recovery. Do not delete the guest, overwrite evidence, start a
second engine or change the existing account.

Bound the Windows WSL listing and verification processes independently
of the inner guest timeout. Allow 20 seconds per listing and 240 seconds
for a cold verification. Limit the startup evidence window to five
minutes. Only the exact client started by the worker may be stopped on a
timeout. Never terminate a distribution on an engine timeout. The
verified foreground anchor may run indefinitely. A missing ready signal
or expired service logon requires operator attention. Keep the task
password rotation procedure in the service account runbook.

For new seeds derive the roster from the replay and strategy date in the
guest. Preserve the fixed 60 voters and carry the verified total book
count into the initialization receipt. Require the same count on the
cold verification and every subsequent boot. Keep existing image, proof
and registration pins intact, including the original 63-book seed.

## Owner acceptance

After CI and package review, stop for the owner at the Dell. Only after
successful installation and a manual cold restart should the owner reboot.
While Windows is signed out, confirm a later boot and a fresh matching
service run, the same isolated registration, market proof and durable hold.
This proves cold startup. It grants no permission to connect to a real
account or send orders. Follow the [IRA gates](aegis-ira-rehearsal.md)
for identity, observation, permissions, capital, recovery, monitoring
and separately reviewed live execution. A frozen market date must be
brought current independently before any funding or trading decision.

## Operator procedure

1. Obtain the pinned recovery kit and clean Ubuntu image as for 5.2.
   Use the independently accepted session and market lineage to select
   exactly one matching verified Shared generation. Use the market-only
   export and read it back. Never copy the archive parent. Set up a
   private owner directory at `%LOCALAPPDATA%\AegisMaxRoth54` containing
   `staging\kit.tar.gz`, `staging\inputs\shared` and
   `staging\inputs\pins.json`. Include exactly the shared_sha256,
   lineage and close properties in the pin file. Keep its independent
   SHA-256 and the verified close separate from the image.
2. Stage the reviewed scripts under `app-<merge>\rebuild\aegis_backup`.
   Use isolated Python with `-IB roth_image.py`, the absolute Ubuntu
   image, staging directory and absent `roth54.tar` in the owner directory.
   Verify the entire release manifest against Git and record the resulting
   image SHA-256. The image contains the exact shared frames and software.
   It is unencrypted and must stay in private storage.
3. On AC power from the same elevated owner, use 64-bit Windows
   PowerShell 5.1 with `roth_install.ps1 -RothOperation Install`,
   `-Revision`, `-ImageSha` and `-PinsSha` using the three independently
   reviewed lowercase pins. Require a verified limited service identity
   and 34 GiB of free disk. Enter only the AegisSvc password locally.
   The initializer registers the new guest, verifies the replay, stops
   the guest, verifies it on cold launch and stops it again. The
   initializer must finish disabled. The Engine task verifies startup
   once and keeps the isolated guest running without a desktop. Its
   two-minute trigger retries a stopped task and skips an active instance.
   It does not update prices, serve a dashboard or send heartbeats.
4. With the same pins use `Verify` for the manual run and `AfterReboot`
   after a later boot. Keep the installer and its pin file for these
   inspections. Use the recorded verification time and independent time
   of first desktop sign-in to establish the order of events. The
   after-reboot check alone only proves execution in a later boot.
   On partial setup preserve evidence. Never re-import over a registered
   disk. To prevent future starts disable only the new Engine task.
   Do not use its receipt as evidence of an IRA balance or trade.
