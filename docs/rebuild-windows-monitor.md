# Optional Windows monitor for Caesar’s Palace

The publisher and disabled task definition can be reviewed separately
from the mobile collector. Before preparing a definition or launching
the monitor, check for the installed Windows executables, the separate
`rebuild/deploy/host_view.mjs` collector, the version 2 validator at
`rebuild/mobile/view.mjs` and both capacity scripts. Keep their relative
paths intact. A missing component stops the launcher before it starts
a process or writes a snapshot. Qualify the matching Linux release and
private journal configuration separately.

## Windows file publication

`Start-RC1Monitor.ps1` runs under the Windows owner in Windows
PowerShell 5.1. Use the qualified Node executable at
`%ProgramFiles%\nodejs\node.exe`. Limit each run to one publisher
on the Dell. The launcher terminates a hanging collector after 110
seconds and substitutes a failed version 2 observation with null
plan and fills. Check the version and permitted top-level fields
again before writing. An outdated collector must never republish a
previous account snapshot.
Do not add a retry loop or restart Ubuntu.

Choose an existing dedicated private folder on a fixed Windows disk
outside OneDrive, for example `%LOCALAPPDATA%\StockerRC1\mobile`.
Only the current owner, Administrators and SYSTEM may have access.
Require inherited access for new files by the owner. Reject redirected
paths. Configure the local server to read `view.json` inside that
folder. Publish through a new, exclusive `.view.<unique id>.pending`
file on the same volume, flush and replace atomically. On a handled
failure remove only the staging file successfully created by this run.
Windows can assign the Administrators group as the default file owner
for a scheduled login. Create the pending file with normal inheritance,
then set only its owner to the current user through the exclusive handle
before writing any report bytes. Refuse publication if that fails. Never
change the owner or permissions of an existing file. Keep the owner and
access checks on both the pending file and the published destination.
Leave the existing report in place and let the next scheduled run retry.
Refuse any pre-existing staging file, including the previous
`.view.pending` name. If a crash leaves one behind, preserve it privately for
review with the task stopped before resuming. The previous observation
expires independently if the disk cannot accept a replacement.

## Optional five-minute definition

`New-RC1MonitorTask.ps1` accepts `-Release`, `-Revision`, `-State`,
`-Config` and `-Directory`. Use Linux paths for the first, third and
fourth values and the private Windows folder for the last one. Pass
only the journal configuration to `-Config`, e.g.
`/home/stocker-rc1/private/journals.json`. Keep market credentials
and account lookup configuration out of the task. Pass the same state
directory to the health probe and the mobile publisher. A mismatch
between its socket and the configured journal socket replaces the
entire display with a configuration warning. The
optional `-Opening` switch changes the expected timer status only.
Use the fixed task name `Stocker-RC1-HostMonitor`. Refuse an existing
name or launcher, including disabled definitions under other names.
Never register, enable or run the definition from the generator.

Run as the limited Windows owner without a saved password. Check
every five minutes while Windows is awake, including on battery.
Do not wake the host. Skip overlapping launches and cap runtime at
two minutes. The publisher also takes a machine-wide mutex. A failed
publication or a stopped scheduler eventually leaves the independent
mobile age check without a fresh observation. Operator qualification
must include the chosen account's access to WSL and the private folder
before using this optional definition.
