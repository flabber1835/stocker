$ErrorActionPreference = 'Stop'
$deploy = Join-Path $PSScriptRoot '..\deploy'
foreach($instant in @(
    @('2026-03-06T11:09:59-05:00',0),
    @('2026-03-06T11:10:00-05:00',47100),
    @('2026-03-09T12:10:00-04:00',47100),
    @('2026-10-30T17:05:00-04:00',29400),
    @('2026-11-02T17:05:00-05:00',25800),
    @('2026-11-02T23:40:00-05:00',2100),
    @('2026-11-07T00:00:00Z',18900),
    @('2026-11-07T05:14:59Z',1),
    @('2026-11-07T05:15:00Z',0),
    @('2026-11-08T00:00:00Z',0),
    @('2026-11-09T04:00:00Z',0),
    @('2026-11-07T16:10:00Z',0),
    @('2026-11-08T16:10:00Z',0))) {
    $seconds = & (Join-Path $deploy 'Hold-RC1Window.ps1') -InspectAt ([datetimeoffset]::Parse($instant[0]))
    if ($seconds -ne $instant[1]) { throw "Simulated wake interval incorrect $seconds" }
}
Write-Output '13 simulated time checks passed'
$task = & (Join-Path $deploy 'New-RC1WakeTask.ps1')
if (!$task.Settings.WakeToRun -or $task.Settings.Enabled -or !$task.Settings.StartWhenAvailable -or
    !$task.Settings.DisallowStartIfOnBatteries -or !$task.Settings.StopIfGoingOnBatteries -or
    $task.Principal.LogonType -ne 'S4U' -or $task.Principal.RunLevel -ne 'Limited' -or
    $task.Triggers[0].StartBoundary -ne '2026-01-05T16:10:00Z' -or $task.Triggers[0].DaysOfWeek -ne 62 -or
    $task.Actions[0].Arguments -notlike '*Hold-RC1Window.ps1"') {throw 'Unexpected disabled task settings'}
Write-Output 'Validated unregistered task, disabled, UTC, weekdays, limited, S4U, AC power only'
