# Produce a disabled definition only. Never register, enable or start a task.
param([string]$Release,[string]$Revision,[string]$State,[string]$Config,[string]$Directory,[switch]$Opening)

$ErrorActionPreference = 'Stop'
$launcher = (Get-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-RC1Monitor.ps1')).FullName
. $launcher @PSBoundParameters
Confirm-RC1MonitorInputs
foreach ($existing in Get-ScheduledTask) {
    if ($existing.TaskName -eq 'Stocker-RC1-HostMonitor' -or
        @($existing.Actions | Where-Object { $_.Arguments -match '(Start-RC1Monitor\.ps1|host_view\.mjs)' }).Count) {
        throw 'An RC1 monitor definition already exists. Review it before staging another.'
    }
}

$arguments = '-NoLogo -NoProfile -NonInteractive -File "{0}" -Release {1} -Revision {2} -State {3} -Config {4} -Directory "{5}"' -f
    $launcher,$Release,$Revision,$State,$Config,$Directory
if ($Opening) { $arguments += ' -Opening' }
$action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -Argument $arguments
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Disable -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$trigger = New-ScheduledTaskTrigger -Once -At ([datetime]::Now.AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 5)
New-ScheduledTask -Description 'Observe RC1 without starting the guest or changing trading' `
    -Action $action -Principal $principal -Settings $settings -Trigger $trigger
