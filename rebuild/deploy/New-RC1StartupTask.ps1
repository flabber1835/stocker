# Build an inert task for the owner to inspect. Do not register or enable it.
$ErrorActionPreference = 'Stop'
$launcher = (Get-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-RC1Host.ps1')).FullName
$action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
    -Argument ('-NoLogo -NoProfile -NonInteractive -File "{0}"' -f $launcher)
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Disable -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
New-ScheduledTask -Description 'Keep the qualified RC1 simulation guest available' `
    -Action $action -Principal $principal -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtStartup)
