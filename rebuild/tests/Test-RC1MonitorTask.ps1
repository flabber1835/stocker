# Build the definition against synthetic scheduler and permissions. Never inspect or register real tasks.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot '..\deploy\New-RC1MonitorTask.ps1'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
$aclFixture = [Security.AccessControl.DirectorySecurity]::new()
$aclFixture.SetOwner($identity)
$aclFixture.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $identity,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
function Get-Acl { param($LiteralPath) return $aclFixture }
function Test-Path {
    param($LiteralPath,$PathType)
    if ($PathType -eq 'Leaf') { return [IO.Path]::GetFileName($LiteralPath) -ne $omitted }
    return Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath
}
function Get-ScheduledTask { $fakeTasks }
function New-ScheduledTaskAction { param($Execute,$Argument) $PSBoundParameters }
function New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) $PSBoundParameters }
function New-ScheduledTaskSettingsSet {
    param([switch]$Disable,[switch]$StartWhenAvailable,$MultipleInstances,$ExecutionTimeLimit,
          [switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries)
    $PSBoundParameters
}
function New-ScheduledTaskTrigger { param([switch]$Once,$At,$RepetitionInterval) $PSBoundParameters }
function New-ScheduledTask { param($Description,$Action,$Principal,$Settings,$Trigger) $PSBoundParameters }

$inputs = @{Release='/home/user/release';Revision=('d'*40);State='/home/user/state';
            Config='/home/user/journals.json';Directory=$PSScriptRoot}
$fakeTasks = @([pscustomobject]@{TaskName='Other'; Actions=@([pscustomobject]@{Arguments='other.ps1'})})
$omitted = 'host_view.mjs'
$refused = $false
try { & $script @inputs | Out-Null } catch {
    if ($_.Exception.Message -ne 'Missing RC1 monitor dependency') { throw }
    $refused = $true
}
if (!$refused) { throw 'Task generated without a collector' }
$omitted = $null
$task = & $script @inputs
if (!$task.Settings.Disable -or $task.Settings.MultipleInstances -ne 'IgnoreNew' -or
    $task.Settings.ExecutionTimeLimit.TotalMinutes -ne 2 -or !$task.Trigger.Once -or
    $task.Trigger.RepetitionInterval.TotalMinutes -ne 5 -or $task.Principal.LogonType -ne 'S4U' -or
    $task.Principal.RunLevel -ne 'Limited' -or $task.Action.Argument -notlike '*Start-RC1Monitor.ps1"*' -or
    $task.Action.Argument -notlike '* -Config /home/user/journals.json -Directory *' -or
    $task.Action.Argument -like '* -Opening*') { throw 'Incorrect definition' }
$active = & $script @inputs -Opening
if ($active.Action.Argument -notlike '* -Opening') { throw 'Opening expectation omitted' }
foreach ($case in 'name','launcher','collector') {
    $fakeTasks[0].TaskName = 'Other'
    switch ($case) {
        'name' { $fakeTasks[0].TaskName = 'Stocker-RC1-HostMonitor' }
        'launcher' { $fakeTasks[0].Actions[0].Arguments = '-File "C:\private\Start-RC1Monitor.ps1"' }
        'collector' { $fakeTasks[0].Actions[0].Arguments = 'C:\private\host_view.mjs' }
    }
    try { & $script @inputs | Out-Null } catch {
        if ($_.Exception.Message -notlike '*already exists*') { throw }
        continue
    }
    throw "Duplicate accepted for $case"
}
Write-Output 'Disabled five-minute definition and synthetic duplicate checks passed'
