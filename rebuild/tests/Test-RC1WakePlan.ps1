$ErrorActionPreference = 'Stop'
$deploy = Join-Path $PSScriptRoot '..\deploy'
$checks = @(
    @('2026-03-06T11:09:59-05:00',0),
    @('2026-03-06T11:10:00-05:00',58800),
    @('2026-03-09T12:10:00-04:00',58800),
    @('2026-10-30T17:05:00-04:00',41100),
    @('2026-11-02T17:05:00-05:00',37500),
    @('2026-10-30T23:40:00-04:00',17400),
    @('2026-11-06T23:40:00-05:00',13800),
    @('2026-11-07T00:00:00Z',30600),
    @('2026-11-07T08:05:00Z',1500),
    @('2026-11-07T08:29:59Z',1),
    @('2026-11-07T08:30:00Z',0),
    @('2026-11-08T00:00:00Z',0),
    @('2026-11-09T04:00:00Z',0),
    @('2026-11-07T16:10:00Z',0),
    @('2026-11-08T16:10:00Z',0))
foreach ($instant in $checks) {
    $seconds = & (Join-Path $deploy 'Hold-RC1Window.ps1') -InspectAt ([datetimeoffset]::Parse($instant[0]))
    if ($seconds -ne $instant[1]) { throw "Simulated wake interval incorrect $seconds at $($instant[0])" }
}
Write-Output "$($checks.Count) simulated time checks passed"
$task = & (Join-Path $deploy 'New-RC1WakeTask.ps1')
if (!$task.Settings.WakeToRun -or $task.Settings.Enabled -or !$task.Settings.StartWhenAvailable -or
    [System.Xml.XmlConvert]::ToTimeSpan($task.Settings.ExecutionTimeLimit) -ne [TimeSpan]::FromHours(17) -or
    !$task.Settings.DisallowStartIfOnBatteries -or !$task.Settings.StopIfGoingOnBatteries -or
    $task.Principal.LogonType -ne 'S4U' -or $task.Principal.RunLevel -ne 'Limited' -or
    $task.Triggers[0].StartBoundary -ne '2026-01-05T16:10:00Z' -or $task.Triggers[0].DaysOfWeek -ne 62 -or
    $task.Actions[0].Arguments -notlike '*Hold-RC1Window.ps1"') {throw 'Unexpected disabled task settings'}
Write-Output 'Validated unregistered task, disabled, UTC, weekdays, limited, S4U, AC power only'

$opening = & (Join-Path $deploy 'New-RC1WakeTask.ps1') -Opening
if (!$opening.Settings.WakeToRun -or $opening.Settings.Enabled -or !$opening.Settings.DisallowStartIfOnBatteries -or
    $opening.Triggers[0].StartBoundary -ne '2026-01-05T13:00:00Z' -or $opening.Triggers[0].DaysOfWeek -ne 62 -or
    $opening.Actions[0].Arguments -notlike '*Hold-RC1Window.ps1" -Opening') {throw 'Unexpected opening wake task'}
foreach ($instant in @(
    @('2026-03-06T12:59:59Z',0),
    @('2026-03-06T13:00:00Z',7200),
    @('2026-03-06T09:32:00-05:00',1680),
    @('2026-03-09T09:32:00-04:00',5280),
    @('2026-11-02T09:48:00-05:00',720),
    @('2026-11-02T15:00:00Z',0),
    @('2026-11-07T14:00:00Z',0))) {
    $seconds = & (Join-Path $deploy 'Hold-RC1Window.ps1') -Opening -InspectAt ([datetimeoffset]::Parse($instant[0]))
    if ($seconds -ne $instant[1]) {throw "Simulated opening wake interval incorrect at $($instant[0])"}
}
