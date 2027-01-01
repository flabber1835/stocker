# One-time Windows funding task

For the first independent close after the 5.68 upgrade, follow the
[5.69 market and publication checks](aegis-roth-watch-funding.md).
The version 3 package supersedes the original installer for that check.
Supply the six independently verified release and publication digests
as the fourth argument to `Invoke-RothFundingInstall`, ahead of any switch.

The [held rehearsal](aegis-roth-funding-rehearsal.md) uses a separate
administrator launcher. It must pin the merged build, the AegisSvc SID,
the existing 5.4 proof hash and the complete reviewed staging tree before
loading any helper. Keep the 5.15 operations sources, the 5.11 prior
sources and their 5.9, support and backup dependencies in their original
packaged layout. Include the reviewed 5.20 installer, task and worker
files alongside those sources. Never import an unverified installed helper.
For version 3, use the original ten-file support inventory and the
5.68 replacements for `aegis_roth/service.mjs` and `aegis_ops/ops.mjs`.
Keep the new market modules in the separate installed reader directory.
Stage `aegis_roth/watch_upgrade.ps1` and `aegis_funding/custody.ps1`
in those sibling directories. As in [manifest v2](aegis-roth-replay-continuity.md), stage both
`aegis_ira/funding.py` and `aegis_ira/sizing.py` as siblings of the
`aegis_funding` directory in the authenticated build tree. Preserve the
original 5.9, 5.11 and 5.15 trees including their original sizing files.
Verify projection and restore with the installed kit before consuming the claim.

In Windows PowerShell 5.1 dot-source the reviewed `aegis_funding/install.ps1`.
Call `Invoke-RothFundingInstall $Build520 $PinnedSid $Proof54 $MarketProof -CheckOnly`
to check eligibility without a prompt or installation. Omit `-CheckOnly`
to perform the one-time rehearsal. The checks require a healthy, idle
5.15 Session with the approved action, worker and release pins, independent
selected generation, matching published and held status, unaltered opening
record and no existing task, package or private run. Never start Session.
Allow at least 225 seconds before its next run and before the review expires
when launching the limited 210-second job. Wait for a quiet interval
before presenting the owner form. Reserve another ten seconds for package
validation and job registration before the first durable write. Recheck
after the prompts and just before the single launch. Refuse a session
change during registration or execution and a result crossing the open
or the end of the rehearsal window.

Prompt locally for the existing service password, then show one masked
owner form with the selected close and opening. The owner must check two
separate boxes affirming settlement and absence of pending or planned
transfers and outstanding debits. Default to cancel. Retain the owner's
answers only in a DPAPI-protected request under the restricted package.
Use an unpredictable per-run label and bind the ciphertext digest to the
release. Keep the service password only for create-only task registration.

Use a dedicated disabled task named `Aegis 5.20 Roth Funding`. Revalidate
the principal, description, bounded runtime, absence of triggers and exact
action before running once. Disable that same verified task on exit, even
when completion is uncertain. Require the fresh matching service claim,
closed redacted receipt, unchanged boot, observer and generation, and
healthy original jobs before accepting the result. Delete only the
matching disabled idle one-time job after confirmed success. Keep the
fixed release and private claim to prevent replay. A collision, failure,
lost response or interrupted attempt requires review. No automatic retry.
