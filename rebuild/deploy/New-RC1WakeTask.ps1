# Construct an inert definition for inspection. The startup task owns the guest.
param([switch] $Opening)
$ErrorActionPreference = 'Stop'
$launcher = (Get-Item -LiteralPath (Join-Path $PSScriptRoot 'Hold-RC1Window.ps1')).FullName
$arguments = '-NoLogo -NoProfile -NonInteractive -File "{0}"' -f $launcher
$boundary = '2026-01-05T16:10:00Z'
$limit = New-TimeSpan -Hours 17
$description = 'Keep the RC1 simulation host awake during weekday checks on AC power'
if ($Opening) {
    $arguments += ' -Opening'
    $boundary = '2026-01-05T13:00:00Z'
    $limit = New-TimeSpan -Hours 3
    $description = 'Keep the RC1 host awake for the optional weekday opening on AC power'
}
$action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
    -Argument $arguments
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Disable -WakeToRun -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit $limit -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday `
    -At ([datetimeoffset]::Parse($boundary).LocalDateTime)
# Use a UTC boundary to keep the same window regardless of the Windows display zone.
$trigger.StartBoundary = $boundary
New-ScheduledTask -Description $description `
    -Action $action -Principal $principal -Settings $settings -Trigger $trigger
