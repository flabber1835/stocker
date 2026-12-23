# Register only the isolated research job. Run as the installing account.
[CmdletBinding()]
param([ValidateSet('S4U','Interactive')][string]$LogonType = 'S4U')
$ErrorActionPreference = 'Stop'
$name = 'ShadowSentinelAI-Journal'
$root = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ShadowSentinelAI'
$program = Join-Path $root 'program'
if ($program -ne $PSScriptRoot -or (Get-TimeZone).Id -ne 'Pacific Standard Time') {
    throw 'Run the installed registration script on the Pacific-time host.'
}
$settings = Get-Content -LiteralPath (Join-Path $root 'settings.json') -Raw | ConvertFrom-Json
$runner = Join-Path $program 'journal.py'
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) { throw 'Journal not installed' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -RunLevel Limited -LogonType $LogonType
$action = New-ScheduledTaskAction -Execute $settings.python -WorkingDirectory $program -Argument ('-IB "' + $runner + '"')
# The Dell publishes after 13:16 Pacific on both regular and early-close sessions.
$days = 'Monday','Tuesday','Wednesday','Thursday','Friday'
$triggers = foreach ($at in '13:42','14:25','15:30','17:10','19:15','21:45','05:45') {
    $trigger = New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek $days -At $at
    $trigger.StartBoundary = [datetime]::Today.Add([timespan]::Parse($at)).ToString('yyyy-MM-ddTHH:mm:ss')
    $trigger
}
$triggers += New-ScheduledTaskTrigger -AtLogOn -User $user
$options = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 12) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
# No -Force. Do not overwrite an existing job or change power and trading settings.
Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Trigger $triggers -Settings $options -Description 'Independent blind research forecast from a published close. No trading privileges required.' | Select-Object TaskName,State
