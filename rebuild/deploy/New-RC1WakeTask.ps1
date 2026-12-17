# Construct an inert definition for inspection. The startup task owns the guest.
$ErrorActionPreference = 'Stop'
$launcher = (Get-Item -LiteralPath (Join-Path $PSScriptRoot 'Hold-RC1Window.ps1')).FullName
$action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
    -Argument ('-NoLogo -NoProfile -NonInteractive -File "{0}"' -f $launcher)
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Disable -WakeToRun -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 14) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday `
    -At ([datetime]::Today.AddHours(16).AddMinutes(10))
# Use a UTC boundary to keep the same window regardless of the Windows display zone.
$trigger.StartBoundary = '2026-01-05T16:10:00Z'
New-ScheduledTask -Description 'Keep the RC1 simulation host awake during weekday checks on AC power' `
    -Action $action -Principal $principal -Settings $settings -Trigger $trigger
