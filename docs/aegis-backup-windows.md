# Aegis Max backup on Windows

For [Release 5](aegis-unattended.md), background tasks replace the
signed-in deployment. Scheduled success requires both the full backup
and a verified portable recovery of the same generation.

Use this manual entry point from an approved immutable release matching the
installed daily and PAPER applications. Its sibling `run.py` runs under the
existing isolated Testudo owner in Ubuntu. The Windows session manages
[SMB protection](aegis-backup-smb.md), private staging and independent
receipts. The [invested recovery contract](aegis-invested-backup.md) governs
the drill. No command activates a trading worker or releases a hold.

Each `.aegis` file is an unencrypted, data-only archive. Anyone who can read
the file can inspect the account evidence. Restrict access to the staging
directory, NAS folder and any snapshots or copies. Creation and recovery
require no archive key. The runner accepts only the new format and never
converts or removes older NAS generations.

## Manual operation

In Windows PowerShell 5.1 or PowerShell 7, start in the trusted release's
`rebuild\aegis_backup` folder. Supply the actual dedicated UNC path.

```powershell
$runner = (Resolve-Path -LiteralPath .\backup.ps1).ProviderPath
$share = '\\nas\Backups\AegisMax'
& $runner -Mode Probe -Share $share
if ($LASTEXITCODE) { throw 'Destination needs review' }
& $runner -Mode Backup -Share $share
if ($LASTEXITCODE) { throw 'Inspect the backup status' }
```

Probe writes a disposable SMB test object. On the first successful test it
pins the exact destination and the SHA-256 of the connected principal.
For a path-only setup, repeat Probe explicitly once to pin the current
principal before sending a generation.
Other modes require the same literal path and principal. This matters for
personal home shares where different accounts see different directories
at the same path. Provision a clean new installation
only after verifying the destination independently. A destination change
requires separate review. Never copy credentials into arguments or logs.

After a sign-in, File Explorer can establish implicit access without a
queryable mapping or transport protection. If the exact share has no
mapping, the Windows runner requests a nonpersistent, encrypted and
integrity-protected [SMB mapping](https://learn.microsoft.com/en-us/powershell/module/smbshare/new-smbmapping)
using the Windows session's saved credentials. No drive letter, connection
removal, credential saving or machine-wide policy change is involved.
The task leaves existing mappings unchanged. For every mapping, the
destination handle must confirm SMB encryption before the task takes a
snapshot. A session with signing alone fails this check. The transport
rechecks encryption and identity on the remote handles before transfer.
These controls apply to data in transit. The stored archive remains
unencrypted.

Use `%LOCALAPPDATA%\AegisMaxBackup` on a fixed local drive. Create private
Windows directories with access only for the current user, SYSTEM and
Administrators. Reject unexpected existing access or links. One local lock
covers a complete operation. Keep local archives only under `stage`.
Write a fresh `receipts\<generation>.json` with the archive SHA-256,
the independent daily tip SHA-256 (`lineage`), local creation timestamp,
close and hold status before upload. Keep copies
of these pins away from both the computer and the destination share.

After publication, fetch that exact generation to a new local file. Require
the same archive digest and a successful detached Linux drill of the
returned bytes. The drill must reproduce the exact daily tip pinned at seal.
Retain a separate `receipts\<generation>.verified.json` with the verified
lineage, opening, Max close, Testudo shadow date, comparison mode and review flags.
The shadow date can lag the Max close. Keep a compact `status.json`
under the private root with the latest phase, result, UTC time and available
generation fields. Inspect the status and the process exit together. A
running status with no completion is inconclusive. A failed task or failed
local setup requires investigation even if the last status looked healthy.

On failure, retain private staging files and existing receipts. Inspect the
original generation before retrying an uncertain publication. After a
verified drill, recheck the digests and remove only this operation's
temporary archive copies. A verified held, stale or newer-evidence archive
remains useful and yields attention with exit 2 for a Backup. A failed
operation returns 1. A successful ordinary run returns 0.

For manual recovery, obtain the exact name and digest independently. Use
`Drill` for isolated verification and check its `lineage` against the
independent receipt. Use `Compare` only when explicitly
authorized to compare with the current PAPER account at the same point
in time. Neither operation can open orders or install recovered state.

```powershell
$name = Read-Host 'Exact .aegis archive name'
$digest = Read-Host 'Independent lowercase SHA-256'
& $runner -Mode Drill -Share $share -Name $name -Digest $digest
# Optional current-account comparison
& $runner -Mode Compare -Share $share -Name $name -Digest $digest
```

## Optional owner registration

No task is registered automatically. First complete a manual Backup and
inspect the returned result. For the designated Pacific-time host, run the
following only on the owner's explicit decision, in the signed-in mbron
session using the same trusted `$runner` and `$share` as above. The Windows
[weekly triggers](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger)
use local clock time, including daylight saving. Use an
[interactive limited principal](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtaskprincipal)
and no saved password. Do not replace an existing registration automatically.

```powershell
$ErrorActionPreference = 'Stop'
if ((Get-TimeZone).Id -ne 'Pacific Standard Time' -or $env:USERNAME -ne 'mbron') { throw 'Wrong host' }
$pin = Get-Content -LiteralPath "$env:LOCALAPPDATA\AegisMaxBackup\destination.json" -Raw | ConvertFrom-Json
if ($share -cne $pin.share -or $share.Contains('"')) { throw 'Wrong destination' }
$argsText = '-NoProfile -NonInteractive -File "' + $runner + '" -Mode Backup -Share "' + $share + '"'
$exe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$action = New-ScheduledTaskAction -Execute $exe -Argument $argsText
$days = 'Monday','Tuesday','Wednesday','Thursday','Friday'
$triggers = foreach ($at in @('08:20','17:10')) {
    New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek $days -At $at
}
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$who = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
$options = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 45)
Register-ScheduledTask -TaskName 'Aegis Max invested backup' -Action $action -Trigger $triggers -Principal $who -Settings $options
Get-ScheduledTaskInfo -TaskName 'Aegis Max invested backup'
```

No catch-up, login, startup or order trigger is configured. On logoff,
sleep, loss of the PC or a missed trigger, the job may never start. Monitor
successful receipts and missed slots independently. Never run a second job
until the previous Windows and Linux operations have both stopped.
