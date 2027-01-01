#requires -Version 5.1
# No Windows scheduler, credentials, service, filesystem state or outbound calls.
param([switch]$Rate,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\rehearsal_task.ps1"
. "$PSScriptRoot\task.ps1"
if ($Watch) { $Inventory=$true }
if ($Inventory) { $Duplicate=$true }
if ($Duplicate) { $Spin=$true }
if ($Spin) { $Notices=$true }
if ($Notices) { $Replay=$true }
if ($Replay) { $Rate=$true }
if ($Rate) { . "$PSScriptRoot\rate_task.ps1" -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch }

function Expect-Capture([bool]$Condition) {
    if (!$Condition) { throw "Capture assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Capture([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}
$clock533=[datetimeoffset]::Parse('2026-12-31T22:35:00Z').ToUnixTimeMilliseconds()
$expectedName='Aegis 5.33 Roth Capture'
$expectedRelease='533'
if ($Rate) {
    $clock533=[datetimeoffset]::Parse('2027-01-01T00:35:00Z').ToUnixTimeMilliseconds()
    $expectedName='Aegis 5.40 Roth Rate Review'
    $expectedRelease='540'
    if ($Replay) {
        $expectedName='Aegis 5.48 Roth Paired Replay'
        $expectedRelease='548'
        if ($Notices) {
            $expectedName='Aegis 5.53 Roth Announcement Review'
            $expectedRelease='553'
            if ($Spin) {
                $expectedName='Aegis 5.54 Roth Spin Review'
                $expectedRelease='554'
                if ($Duplicate) {
                    $expectedName='Aegis 5.64 Roth Duplicate Review'
                    $expectedRelease='564'
                    if ($Inventory) {
                        $expectedName='Aegis 5.65 Roth Identity Inventory'
                        $expectedRelease='565'
                    }
                }
            }
        }
    }
}
if ($Watch) {
    $expectedName='Aegis 5.67 Roth Watch Review'
    $expectedRelease='567'
}
function Get-RothCaptureClock { return $clock533 }
function Get-LocalUser { return @{SID=@{Value=$sample533.sid}} }
function Assert-AegisServiceUser($User,$Sid) { Expect-Capture ($Sid -ceq $sample533.sid -and $User.SID.Value -ceq $Sid) }
function Get-RothSupportZone { return 'Pacific Standard Time' }
function Get-Credential { throw 'Unexpected prompt' }
function Get-AegisRecoveryScheduler { throw 'Unexpected scheduler access' }
function Start-Sleep { throw 'Unexpected poll' }

$sample533=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;pin='4'*64}

$machine533=[pscustomobject]@{}
$machine533 | Add-Member ScriptMethod NewTask {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create { $this.Count++; return $this.Entry }
    $actions | Add-Member ScriptMethod Item { Expect-Capture ($args[0] -eq 1); return $this.Entry }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
$definition533=New-RothCaptureDefinition $machine533 $sample533
Assert-RothCaptureDefinition $definition533 $sample533 $false
Expect-Capture ((Get-RothCaptureTaskName) -ceq $expectedName -and
    (Get-RothCaptureProgram) -ceq "C:\ProgramData\AegisMaxRoth$expectedRelease" -and
    (Get-RothCapturePrivateRoot) -ceq "C:\Users\AegisSvc\AppData\Local\AegisMaxRoth$expectedRelease")
Expect-Capture ($definition533.Settings.ExecutionTimeLimit -ceq 'PT22M' -and $definition533.Actions.Entry.Arguments -ceq
    ('-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth'+$expectedRelease+'\worker.ps1" -CapturePin '+$sample533.pin))
foreach ($change533 in @(
    { $definition533.Triggers.Count=1 },{ $definition533.Settings.ExecutionTimeLimit='PT0S' },
    { $definition533.Principal.UserId+='9' },{ $definition533.Principal.LogonType=2 },
    { $definition533.Principal.RunLevel=1 },{ $definition533.Settings.StartWhenAvailable=$true },
    { $definition533.Settings.MultipleInstances=1 },{ $definition533.Actions.Count++ },
    { $definition533.Settings.RestartCount=1 },{ $definition533.Settings.Enabled=$true },
    { $definition533.Actions.Entry.Arguments+=' opening' },{ $definition533.Actions.Entry.Path='other' },
    { $definition533.Actions.Entry.Arguments=$definition533.Actions.Entry.Arguments.Replace("Roth$expectedRelease",'Roth526') },
    { $definition533.Actions.Entry.WorkingDirectory+='x' },{ $definition533.RegistrationInfo.Description+='x' }
)) {
    $definition533=New-RothCaptureDefinition $machine533 $sample533
    & $change533
    Reject-Capture { Assert-RothCaptureDefinition $definition533 $sample533 $false }
}

function New-TestWriter($Role) {
    $last=[datetimeoffset]::Parse('2026-12-31T22:20:00Z').LocalDateTime
    if ($Rate) { $last=$last.AddHours(2) }
    $writer=[pscustomobject]@{Enabled=$true;State=3;LastTaskResult=55386;LastRunTime=$last;Instances=0
        NextRunTime=$last.AddHours(2)}
    if ($Role -ceq 'Backup') {
        $writer.LastTaskResult=0
        $writer.LastRunTime=$last.AddHours(-6)
        $writer.NextRunTime=$last.AddMinutes(170)
    }
    $writer | Add-Member ScriptMethod GetInstances { return @{Count=$this.Instances} }
    return $writer
}

function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Expect-Capture ($Role -cin 'Market','Backup' -and $Sid -ceq $sample533.sid -and
        $Build -ceq '698a09879769dff2d45e26c62bd887c09c031582' -and $Enabled)
    return $writers[$Role]
}

function Test-CaptureSlot {
    $writers=@{Market=New-TestWriter Market;Backup=New-TestWriter Backup}
    Assert-RothCaptureSlot 'fixture'
    foreach ($role in 'Market','Backup') {
        $writer=$writers[$role]
        $writer.State=4
        Reject-Capture { Assert-RothCaptureSlot 'fixture' }
        $writer.State=3
        $writer.Instances=1
        Reject-Capture { Assert-RothCaptureSlot 'fixture' }
        $writer.Instances=0
        $writer.NextRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock533+1500001).LocalDateTime
        $check=$sample533.Clone()
        Assert-RothCaptureSlot 'fixture' $check
        Expect-Capture ($check.latest -is [long] -and $check.latest -eq $clock533+1)
        Assert-RothCaptureSlot 'fixture' $check
        & {
            $clock533=$check.latest+20000
            Reject-Capture {Assert-RothCaptureSlot 'fixture' $check}
            Reject-Capture {Assert-RothCaptureSlot 'fixture' $check -Completed}
            $finished=$check.Clone()
            $finished.started=$check.latest-1
            $finished.retireTime=$finished.stamp=[datetimeoffset]::FromUnixTimeMilliseconds($finished.started).LocalDateTime
            $finished.retireResult=0
            Assert-RothCaptureSlot 'fixture' $finished -Completed
            $clock533=$check.latest+1500000
            Reject-Capture {Assert-RothCaptureSlot 'fixture' $finished -Completed}
        }
        $check.latest++
        Reject-Capture { Assert-RothCaptureSlot 'fixture' $check }
        $writer.NextRunTime=$writer.NextRunTime.AddMilliseconds(-1)
        Reject-Capture { Assert-RothCaptureSlot 'fixture' }
        $writers[$role]=New-TestWriter $role
    }
    $writers.Market.LastRunTime=$writers.Market.LastRunTime.AddSeconds(-1)
    Reject-Capture { Assert-RothCaptureSlot 'fixture' }
    $writers.Market.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock533+1000).LocalDateTime
    Reject-Capture { Assert-RothCaptureSlot 'fixture' }
    $writers.Market=New-TestWriter Market
    foreach ($status in 0,55,55385,55387) {
        $writers.Market.LastTaskResult=$status
        Reject-Capture { Assert-RothCaptureSlot 'fixture' }
    }
    $writers.Market.LastTaskResult=55386
    foreach ($role in 'Market','Backup') { $writers[$role].NextRunTime=$writers[$role].NextRunTime.AddDays(1) }
    $clock533=[datetimeoffset]::Parse('2027-01-01T04:34:59.999Z').ToUnixTimeMilliseconds()
    $check=$sample533.Clone()
    Assert-RothCaptureSlot 'fixture' $check
    if ($Rate) {
        Expect-Capture ($check.latest -gt 1798778100000L)
        $clock533=$check.latest
        Reject-Capture { Assert-RothCaptureSlot 'fixture' }
        return
    }
    Expect-Capture ($check.latest -eq 1798778100000L)
    $clock533++
    Reject-Capture { Assert-RothCaptureSlot 'fixture' }
}
Test-CaptureSlot

function Test-CaptureTask($Fault) {
    $check=$sample533.Clone()
    $writers=@{Market=New-TestWriter Market;Backup=New-TestWriter Backup}
    function Start-Sleep {}
    $tracker=@{calls=0;registered=0;removed=0;item=$null}
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        # An older, retained job must never be reused, started or deleted.
        [pscustomobject]@{Name='Aegis 5.5 Roth Market'}
        [pscustomobject]@{Name='Aegis 5.5 Roth Backup'}
        if ($Fault -eq 'old' -or ($Fault -eq 'lateOld' -and $tracker.item -and $tracker.item.Enabled)) {
            [pscustomobject]@{Name='Aegis 5.32 Roth Capture'}
        }
        if ($Fault -eq 'collision') { return @{Name=$expectedName} }
        if ($Fault -eq 'old533') { return @{Name='Aegis 5.33 Roth Capture'} }
        if ($Fault -eq 'old540') { return @{Name='Aegis 5.40 Roth Rate Review'} }
        if ($Fault -eq 'old544') { return @{Name='Aegis 5.44 Roth Rate Replay'} }
        if ($Fault -eq 'old546') { return @{Name='Aegis 5.46 Roth Replay Diagnostic'} }
        if ($Fault -eq 'old548') { return @{Name='Aegis 5.48 Roth Paired Replay'} }
        if ($Fault -eq 'old553') { return @{Name='Aegis 5.53 Roth Announcement Review'} }
        if ($Fault -eq 'old554') { return @{Name='Aegis 5.54 Roth Spin Review'} }
        if ($Fault -eq 'old564') { return @{Name='Aegis 5.64 Roth Duplicate Review'} }
        if ($Fault -eq 'old565') { return @{Name='Aegis 5.65 Roth Identity Inventory'} }
        if ($Fault -eq 'old567') { return @{Name='Aegis 5.67 Roth Watch Review'} }
        [pscustomobject]@{Name='Aegis 5.29 Roth Directory'}
        if ($tracker.item) { return $tracker.item }
    }
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Capture ($args[0] -ceq $expectedName)
        return $tracker.item
    }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Capture ($args[0] -ceq $expectedName -and $args[2] -eq 50 -and
            $args[3] -ceq "$env:COMPUTERNAME\AegisSvc" -and $args[4] -ceq 'synthetic' -and
            $args[5] -eq 1 -and $args[6] -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
        $item=[pscustomobject]@{Name=$args[0];Path='\'+$args[0];Definition=$args[1];LastTaskResult=267011
            LastRunTime=[datetime]::MinValue}
        $item | Add-Member ScriptProperty Enabled { $this.Definition.Settings.Enabled } {
            $this.Definition.Settings.Enabled=$args[0]
            if ($Fault -eq 'race' -and $args[0]) { $writers.Market.State=4 }
        }
        $item | Add-Member ScriptProperty State { if ($this.Enabled) { 3 } else { 1 } }
        $item | Add-Member ScriptMethod GetInstances { return @{Count=0} }
        $item | Add-Member ScriptMethod Run {
            $tracker.calls++
            if ($Fault -eq 'lost') { throw 'No response' }
            $this.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock533).LocalDateTime
            if ($Fault -eq 'stale') { $this.LastRunTime=$this.LastRunTime.AddSeconds(-10) }
            $this.LastTaskResult=if ($Fault -eq 'failed') { [int]$expectedRelease } elseif ($Fault -eq 'ambiguous') { 267011 } else { 0 }
        }
        $tracker.registered++
        $tracker.item=$item
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        Expect-Capture (!$tracker.item.Enabled -and $args[0] -ceq $expectedName -and $args[1] -eq 0)
        $tracker.removed++
        $tracker.item=$null
    }
    $cred=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='synthetic'}
    $cred | Add-Member ScriptMethod GetNetworkCredential { return $this }
    if ($Fault -in 'old','old533','old540','old544','old546','old548','old553','old554','old564','old565','old567','collision','principal','password','pin','writer') {
        if ($Fault -eq 'principal') { $cred.UserName='other' }
        if ($Fault -eq 'password') { $cred.Password='' }
        if ($Fault -eq 'pin') { $check.pin+='x' }
        if ($Fault -eq 'writer') { $writers.Backup.State=4 }
        Reject-Capture { Register-RothCaptureJob $machine533 $folder $check $cred }
        Expect-Capture (!$tracker.registered -and !$tracker.calls -and !$tracker.removed)
        return
    }
    Register-RothCaptureJob $machine533 $folder $check $cred
    Expect-Capture ($tracker.registered -eq 1 -and !$tracker.item.Enabled)
    if ($Fault -eq 'changed') { $writers.Market.LastRunTime=$writers.Market.LastRunTime.AddSeconds(2) }
    if ($Fault -eq 'moved') { $writers.Backup.NextRunTime=$writers.Backup.NextRunTime.AddMinutes(-1) }
    if ($Fault -eq 'prior') { $tracker.item.LastRunTime=$writers.Market.LastRunTime }
    if ($Fault -in 'changed','moved','race','lateOld','prior','lost','stale','failed','ambiguous') {
        Reject-Capture { Start-RothCaptureJob $folder $check }
        Reject-Capture { Start-RothCaptureJob $folder $check }
        Expect-Capture (!$tracker.item.Enabled -and !$tracker.removed -and
            $tracker.calls -eq [int]($Fault -in 'lost','stale','failed','ambiguous'))
        if ($Fault -in 'lost','stale','ambiguous','prior') {
            Reject-Capture { Remove-RothCaptureJob $folder $check }
            Expect-Capture (!$tracker.removed)
        } else {
            Remove-RothCaptureJob $folder $check
            Expect-Capture ($tracker.removed -eq 1)
        }
        return
    }
    Start-RothCaptureJob $folder $check
    Reject-Capture { Start-RothCaptureJob $folder $check }
    Expect-Capture (!$tracker.item.Enabled -and $tracker.calls -eq 1)
    if ($Fault -in 'replacement','result','rerun') {
        if ($Fault -eq 'replacement') { $tracker.item.Definition.Actions.Entry.Arguments+='x' }
        if ($Fault -eq 'result') { $tracker.item.LastTaskResult=533 }
        if ($Fault -eq 'rerun') { $tracker.item.LastRunTime=$tracker.item.LastRunTime.AddSeconds(1) }
        Reject-Capture { Remove-RothCaptureJob $folder $check }
        Expect-Capture (!$tracker.removed)
    } else {
        Remove-RothCaptureJob $folder $check
        Expect-Capture ($tracker.removed -eq 1 -and !$tracker.item)
    }
}
foreach ($fault533 in '','collision','old','principal','password','pin','writer','changed','moved','race','lateOld','prior',
         'lost','stale','failed','ambiguous','replacement','rerun','result') {
    Test-CaptureTask $fault533
}
if ($Rate) { Test-CaptureTask 'old533'; Test-CaptureTask 'old544'; Test-CaptureTask 'old546' }
if ($Notices) { Test-CaptureTask 'old548' }
if ($Spin) { Test-CaptureTask 'old553' } elseif ($Rate) { Test-CaptureTask 'old554' }
if ($Duplicate) { Test-CaptureTask 'old554' } elseif ($Rate) { Test-CaptureTask 'old564' }
if ($Inventory) { Test-CaptureTask 'old564' } elseif ($Rate) { Test-CaptureTask 'old565' }
if ($Watch) { Test-CaptureTask 'old565' } elseif ($Rate) { Test-CaptureTask 'old567' }
if ($Replay) { Test-CaptureTask 'old540' } elseif ($Rate) { Test-CaptureTask 'old548' }
Write-Output "Held $expectedRelease task synthetic guards passed."
