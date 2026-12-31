#requires -Version 5.1
# Synthetic inputs only. No Windows dialog, scheduler, installed path, broker or credentials.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_reader\install.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_reader\task.ps1"
. "$PSScriptRoot\..\aegis_ops\worker.ps1"
. "$PSScriptRoot\..\aegis_ops\task.ps1"
. "$PSScriptRoot\..\aegis_ops\alerts.ps1"
. "$PSScriptRoot\..\aegis_funding\install.ps1"
. "$PSScriptRoot\..\aegis_funding\task.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\task.ps1"

function Expect-Timing([bool]$Condition) {
    if (!$Condition) { throw "Timing assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Timing([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}
$clock526=[datetimeoffset]::Parse('2026-12-31T20:00:00Z').ToUnixTimeMilliseconds()
function Get-RothReaderClock { return $clock526 }
function Get-LocalUser { throw 'Unexpected identity access' }
function Get-Credential { throw 'Unexpected prompt' }
function Get-AegisRecoveryScheduler { throw 'Unexpected scheduler access' }
function Start-Sleep { throw 'Unexpected poll' }

$sample526=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;boot=$clock526-800000;ops='3'*64
    pin='4'*64;started=$clock526-13000;lineage='5'*64;shared_sha256='6'*64
    close='2026-12-30';next='2026-12-31';sessionTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock526-32000).LocalDateTime
    observer=@{}}

$machine526=[pscustomobject]@{}
$machine526 | Add-Member ScriptMethod NewTask {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create { $this.Count++; return $this.Entry }
    $actions | Add-Member ScriptMethod Item { Expect-Timing ($args[0] -eq 1); return $this.Entry }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
$definition526=New-RothTimingDefinition $machine526 $sample526
Assert-RothTimingDefinition $definition526 $sample526 $false
Expect-Timing ((Get-RothTimingTaskName) -ceq 'Aegis 5.26 Roth Timing' -and
    (Get-RothTimingProgram) -ceq 'C:\ProgramData\AegisMaxRoth526' -and
    (Get-RothTimingPrivateRoot) -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth526')
Expect-Timing ($definition526.Settings.ExecutionTimeLimit -ceq 'PT1M40S' -and $definition526.Actions.Entry.Arguments -ceq
    ('-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth526\worker.ps1" -TimingPin '+$sample526.pin))
foreach ($change526 in @(
    { $definition526.Triggers.Count=1 },{ $definition526.Settings.ExecutionTimeLimit='PT0S' },
    { $definition526.Principal.UserId+='9' },{ $definition526.Principal.LogonType=2 },
    { $definition526.Principal.RunLevel=1 },{ $definition526.Settings.StartWhenAvailable=$true },
    { $definition526.Settings.MultipleInstances=1 },{ $definition526.Actions.Count++ },
    { $definition526.Settings.RestartCount=1 },{ $definition526.Settings.Enabled=$true },
    { $definition526.Actions.Entry.Arguments+=' opening' },{ $definition526.Actions.Entry.Path='other' },
    { $definition526.Actions.Entry.Arguments=$definition526.Actions.Entry.Arguments.Replace('Roth526','Roth524') },
    { $definition526.Actions.Entry.WorkingDirectory+='x' },{ $definition526.RegistrationInfo.Description+='x' }
)) {
    $definition526=New-RothTimingDefinition $machine526 $sample526
    & $change526
    Reject-Timing { Assert-RothTimingDefinition $definition526 $sample526 $false }
}

function New-SyntheticSession($Milliseconds) {
    $session=[pscustomobject]@{Enabled=$true;State=3;LastTaskResult=0;LastRunTime=$sample526.sessionTime
        NextRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock526+$Milliseconds).LocalDateTime}
    $session | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    return $session
}

function Test-TimingTask($Fault) {
    $check=$sample526.Clone()
    $check.Remove('started')
    $observer526=New-SyntheticSession 120000
    function Get-RothOpsJob { return $observer526 }
    function Get-LocalUser { return 'synthetic' }
    function Assert-AegisServiceUser {}
    function Start-Sleep {}
    $tracker=@{calls=0;registered=0;removed=0;item=$null}
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        # An older, retained job must never be reused, started or deleted.
        [pscustomobject]@{Name='Aegis 5.24 Roth Timing'}
        if ($Fault -eq 'collision') { return @{Name='Aegis 5.26 Roth Timing'} }
        if ($tracker.item) { return $tracker.item }
    }
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Timing ($args[0] -ceq 'Aegis 5.26 Roth Timing')
        return $tracker.item
    }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Timing ($args[0] -ceq 'Aegis 5.26 Roth Timing' -and $args[2] -eq 50 -and
            $args[3] -ceq "$env:COMPUTERNAME\AegisSvc" -and $args[4] -ceq 'synthetic' -and
            $args[5] -eq 1 -and $args[6] -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
        $item=[pscustomobject]@{Name=$args[0];Path='\'+$args[0];Definition=$args[1];LastTaskResult=267011
            LastRunTime=[datetime]::MinValue}
        $item | Add-Member ScriptProperty Enabled { $this.Definition.Settings.Enabled } { $this.Definition.Settings.Enabled=$args[0] }
        $item | Add-Member ScriptProperty State { if ($this.Enabled) { 3 } else { 1 } }
        $item | Add-Member ScriptMethod GetInstances { return @{Count=0} }
        $item | Add-Member ScriptMethod Run {
            $tracker.calls++
            if ($Fault -eq 'lost') { throw 'No response' }
            $this.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock526).LocalDateTime
            if ($Fault -eq 'stale') { $this.LastRunTime=$this.LastRunTime.AddSeconds(-10) }
            $this.LastTaskResult=if ($Fault -eq 'failed') { 526 } else { 0 }
        }
        $tracker.registered++
        $tracker.item=$item
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        Expect-Timing (!$tracker.item.Enabled -and $args[0] -ceq 'Aegis 5.26 Roth Timing' -and $args[1] -eq 0)
        $tracker.removed++
        $tracker.item=$null
    }
    $cred=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='synthetic'}
    $cred | Add-Member ScriptMethod GetNetworkCredential { return $this }
    if ($Fault -eq 'collision') {
        Reject-Timing { Register-RothTimingJob $machine526 $folder $check $cred }
        Expect-Timing (!$tracker.registered)
        return
    }
    Register-RothTimingJob $machine526 $folder $check $cred
    Expect-Timing ($tracker.registered -eq 1 -and !$tracker.item.Enabled)
    if ($Fault -eq 'busy') { $observer526.State=4 }
    if ($Fault -eq 'changed') { $observer526.LastRunTime=$observer526.LastRunTime.AddSeconds(1) }
    if ($Fault -eq 'near') { $observer526.NextRunTime=$observer526.NextRunTime.AddMilliseconds(-1) }
    if ($Fault -eq 'bad-session') { $observer526.LastTaskResult=5 }
    if ($Fault -in 'busy','near','changed','bad-session','lost','stale','failed') {
        Reject-Timing { Start-RothTimingJob $folder $check }
        Expect-Timing (!$tracker.item.Enabled -and !$tracker.removed -and
            $tracker.calls -eq [int]($Fault -in 'lost','stale','failed'))
        return
    }
    Start-RothTimingJob $folder $check
    Reject-Timing { Start-RothTimingJob $folder $check }
    Expect-Timing (!$tracker.item.Enabled -and $tracker.calls -eq 1)
    if ($Fault -eq 'replacement') {
        $tracker.item.Definition.Actions.Entry.Arguments+='x'
        Reject-Timing { Remove-RothTimingJob $folder $check }
        Expect-Timing (!$tracker.removed)
    } else {
        Remove-RothTimingJob $folder $check
        Expect-Timing ($tracker.removed -eq 1 -and !$tracker.item)
    }
}
foreach ($fault526 in '','collision','busy','near','bad-session','changed','lost','stale','failed','replacement') {
    Test-TimingTask $fault526
}

function Test-TimingWindow {
    $open=[datetimeoffset]::Parse('2026-12-31T14:30:00Z').ToUnixTimeMilliseconds()
    $close=[datetimeoffset]::Parse('2026-12-31T21:00:00Z').ToUnixTimeMilliseconds()
    Assert-RothTimingWindow $open 120000
    Assert-RothTimingWindow ($close-120001) 120000
    Assert-RothTimingWindow ($close-1) 0
    Reject-Timing { Assert-RothTimingWindow ($open-1) 120000 }
    Reject-Timing { Assert-RothTimingWindow ($close-120000) 120000 }
    Reject-Timing { Assert-RothTimingWindow $close 0 }
    Reject-Timing { Assert-RothTimingWindow ($open+86400000) 120000 }
    $session=New-SyntheticSession 144999
    $tracker=@{waits=0}
    function Get-RothOpsJob { return $session }
    function Start-Sleep {
        $tracker.waits++
        Expect-Timing ($tracker.waits -eq 1)
        $session.NextRunTime=$session.NextRunTime.AddSeconds(100)
    }
    Wait-RothTimingSlot $null $sample526
    Expect-Timing ($tracker.waits -eq 1)
    $session.Enabled=$false
    Reject-Timing { Wait-RothTimingSlot $null $sample526 }
}
Test-TimingWindow

function New-TimingSample($Check,[switch]$Slow) {
    $r=[ordered]@{version=1;held=$true;trading=$false;bound=$false;calls=13;assets=20;rows1=12345;rows2=12345
        setup_ms=400;first_ms=800;second_ms=901;clock_ms=200;read_ms=1901;total_ms=2301;passed=$true}
    if ($Slow) { $r.second_ms=1301; $r.read_ms=2301; $r.total_ms=2701; $r.passed=$false }
    $receipt=[ordered]@{run=$Check.run;observed=$clock526-1;report=$r}
    return $receipt|ConvertTo-Json -Compress -Depth 4
}

function Test-TimingReceipt($Base) {
    $check=$sample526.Clone()
    $check.private=$Base
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $check.sid -and ($Path -ceq $Base -or [IO.Path]::GetDirectoryName($Path) -ceq $Base))
        Assert-AegisRegular $Path $Directory
    }
    $text=New-TimingSample $check
    $result=ConvertFrom-RothTimingReceipt $text $check $clock526
    Expect-Timing ($result.setup_ms -eq 400 -and $result.read_ms -eq 1901 -and
        $result.total_ms -eq 2301 -and $result.passed -and !$result.trading)
    # Allow the maximum upward rounding of the three read parts and both intervals.
    $edge=$text.Replace('"first_ms":800','"first_ms":901').Replace('"read_ms":1901','"read_ms":2000').Replace('"total_ms":2301','"total_ms":2399')
    Expect-Timing ((ConvertFrom-RothTimingReceipt $edge $check $clock526).passed)
    $late=$edge.Replace('"read_ms":2000','"read_ms":2001').Replace('"total_ms":2399','"total_ms":2400')
    Expect-Timing (!(ConvertFrom-RothTimingReceipt ($late.Replace('"passed":true','"passed":false')) $check $clock526).passed)
    $legacy=$text.Replace('"setup_ms":400,','').Replace('"read_ms":1901,','').Replace('"total_ms":2301','"total_ms":1901')
    $array=$text.Replace('"report":{','"report":[{').Replace('}}','}]}')
    foreach ($bad in $array,$legacy,$late,$text.Replace('"held":true,"trading":false','"trading":false,"held":true'),
        $text.Replace($check.run,('a'*32)),$text.Replace('"passed":true','"passed":false'),
        $text.Replace('"held":true','"held":false'),$text.Replace('"calls":13','"calls":14'),
        $text.Replace('"setup_ms":400,"first_ms":800','"first_ms":800,"setup_ms":400'),
        $text.Replace('"rows2":12345','"rows2":12344'),$text.Replace('"setup_ms":400','"setup_ms":0'),
        $text.Replace('"total_ms":2301','"total_ms":2302'),$text.Replace('"total_ms":2301','"total_ms":2299'),
        $text.Replace('"first_ms":800','"first_ms":799'),$edge.Replace('"first_ms":901','"first_ms":902'),
        $text.Replace('"total_ms":2301','"total_ms":9999'),$text.Replace('"assets":20','"assets":0'),
        $text.Replace('"calls":13','"calls":13,"extra":8'),$text.Replace('"calls":13','"calls":13,"calls":13'),
        $text.Replace('"observed":','"extra":0,"observed":'),($text+' ')) {
        Reject-Timing { ConvertFrom-RothTimingReceipt $bad $check $clock526 }
    }
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check ($clock526-2) }
    $check.started=$clock526
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check $clock526 }
    $check.started=$clock526-100001
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check $clock526 }
    $check.started=$sample526.started
    [IO.File]::WriteAllText("$Base\timing.claim",$check.run)
    [IO.File]::WriteAllText("$Base\timing.json",(New-TimingSample $check -Slow))
    $report=Read-RothTimingReceipt $check
    Expect-Timing (!$report.passed -and $report.read_ms -eq 2301 -and $report.total_ms -eq 2701)
    [IO.File]::WriteAllText("$Base\timing.claim",('c'*32))
    Reject-Timing { Read-RothTimingReceipt $check }
    [IO.File]::Delete("$Base\timing.claim")
    [IO.File]::Delete("$Base\timing.json")
}

function Test-TimingPackage($Base) {
    $check=$sample526.Clone()
    $testTarget=Join-Path $Base 'package'
    function Get-RothTimingProgram { return $testTarget }
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $sample526.sid)
        Assert-AegisRegular $Path $Directory
    }
    function New-AegisQualificationFolder($Sid) {
        Expect-Timing ($Sid -ceq $sample526.sid -and
            $qualificationRoot -ceq (Join-Path $Base ('AegisMaxRoth526.stage-'+$check.run)))
        $null=[IO.Directory]::CreateDirectory($qualificationRoot)
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
    }
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {}
    $check.private=Join-Path $Base 'used'
    Assert-RothTimingUnused $folder $check
    $null=[IO.Directory]::CreateDirectory($check.private)
    Reject-Timing { Assert-RothTimingUnused $folder $check }
    [IO.Directory]::Delete($check.private)
    $payload=New-RothTimingPackage $check
    Expect-Timing (($payload.Keys -join ',') -ceq 'HOLD,worker.ps1,timing.mjs,timing_entry.py,timing.py,release.json' -and $check.pin -cmatch '\A[0-9a-f]{64}\z')
    Publish-RothTimingPackage $check $payload
    Reject-Timing { Assert-RothTimingUnused $folder $check }
    $manifest=Read-TimingPackage $testTarget $check.pin
    Expect-Timing ($manifest.boot -eq $check.boot -and $manifest.ops -ceq $check.ops -and
        $manifest.sid -ceq $check.sid -and $manifest.run -ceq $check.run -and $manifest.build -ceq $check.build)
    Reject-Timing { Publish-RothTimingPackage $check $payload }
    foreach ($name in $payload.Keys) {
        $item=Join-Path $testTarget $name
        [IO.File]::AppendAllText($item,'!')
        Reject-Timing { Assert-RothFundingPackage $testTarget $payload $check.sid }
        Reject-Timing { Read-TimingPackage $testTarget $check.pin }
        [IO.File]::WriteAllBytes($item,$payload[$name])
    }
    Assert-RothFundingPackage $testTarget $payload $check.sid
    foreach ($name in $payload.Keys) { [IO.File]::Delete((Join-Path $testTarget $name)) }
    [IO.Directory]::Delete($testTarget)
}

function Test-TimingSelection($Base) {
    $check=$sample526.Clone()
    $check.service=$Base
    $proof=[ordered]@{sid=$check.sid;build='7'*40;image='8'*64;shared_sha256=$check.shared_sha256
        lineage=$check.lineage;close=$check.close}
    [IO.File]::WriteAllText("$Base\proof.json",($proof|ConvertTo-Json -Compress))
    $check.proof=(Get-FileHash -LiteralPath "$Base\proof.json").Hash.ToLowerInvariant()
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Timing ($Path -ceq "$Base\proof.json" -and !$Directory -and $Sid -ceq $check.sid)
    }
    $market=[ordered]@{close=$check.close;next=$check.next;shared_sha256=$check.shared_sha256;lineage=$check.lineage
        deadline=$clock526+100000;recovery_hold=$true;trading_enabled=$false;target=0.75;voters=60;books=60}
    $row=[ordered]@{source='seed';result=$market}
    $status=[ordered]@{source='seed';observed=$clock526-500;close=$check.close;due=$check.close
        held=$true;trading=$false;bound=$false;target=0.75;voters=60;books=60;boot=$check.boot}
    $published=[ordered]@{close=$check.close;shared_sha256=$check.shared_sha256;lineage=$check.lineage
        held=$true;trading=$false;source='seed'}
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $sample526.sid -and ($Path -ceq $Base -or [IO.Path]::GetDirectoryName($Path) -ceq $Base))
        Assert-AegisRegular $Path $Directory
    }
    function Read-TestGeneration {
        [IO.File]::WriteAllText("$Base\current.json",($row|ConvertTo-Json -Compress -Depth 4))
        [IO.File]::WriteAllText("$Base\published.json",($published|ConvertTo-Json -Compress))
        [IO.File]::WriteAllText("$Base\status.json",($status|ConvertTo-Json -Compress))
        return Get-RothTimingSelection $check $check.boot $Base
    }
    $frame=Read-TestGeneration
    Expect-Timing ($frame.selection -cmatch '\A[a-f0-9]{64}\z' -and $frame.next -ceq $check.next)
    $row.source='replay'
    Reject-Timing { Read-TestGeneration }
    $row.source='seed'
    $status.trading=$true
    Reject-Timing { Read-TestGeneration }
    $status.trading=$false
    $published.lineage='c'*64
    Reject-Timing { Read-TestGeneration }
    $published.lineage=$check.lineage
    $status.boot--
    Reject-Timing { Read-TestGeneration }
    $status.boot++
    $market.next='2027-01-04'
    Reject-Timing { Read-TestGeneration }
    $market.next=$check.next
    $published.lineage=$market.lineage='a'*64
    Reject-Timing { Read-TestGeneration }
    $published.lineage=$market.lineage=$check.lineage
    $market.deadline=$clock526
    Reject-Timing { Read-TestGeneration }
    foreach ($leaf in 'proof.json','current.json','published.json','status.json') { [IO.File]::Delete("$Base\$leaf") }
}
function Test-TimingContinuity($Base) {
    $check=$sample526.Clone()
    $check.Remove('started')
    $check.service=$Base
    $check.proof='8'*64
    $held=[ordered]@{held=$true;trading=$false;bound=$false;stop=$false;scheduled=$true;observed=$clock526-4000
        drill=@{issue='none'};archive='verified';alert=@{basis='prior-close-v1';next=$check.next;generation=$check.shared_sha256}
        evidence=@{issue='window';detail='none'}}
    $initial=[ordered]@{build='d65ad37f7072f6930d70a7cf7786870baaedd6e8';run='d'*32;engine=$check.proof
        reader='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a';support='698a09879769dff2d45e26c62bd887c09c031582'
        files=@{'ops-worker.ps1'=(Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1").Hash}}
    $completion=@{observed=$held.observed;pin=$check.ops;boot=$check.boot}
    $selected=$check.Clone()
    $selected.selection='9'*64
    $testCurrent=New-SyntheticSession 130000
    $actions=[pscustomobject]@{entry=@{Arguments='worker -OpsPin '+$check.ops}}
    $actions | Add-Member ScriptMethod Item { return $this.entry }
    $testCurrent | Add-Member NoteProperty Definition @{Actions=$actions}
    $testCurrent | Add-Member NoteProperty Xml 'session'
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Timing ($args[0] -ceq 'Aegis 5.9 Roth Session')
        return $testCurrent
    }
    function Get-LocalUser { return 'synthetic' }
    function Assert-AegisServiceUser {}
    function Invoke-RothOpsUpgrade($Step,$Rev515,$Rev511,$Rev59,$Rev55,$Proof) {
        Expect-Timing ($Step -ceq 'Verify' -and $Rev515 -ceq $initial.build -and
            $Rev511 -ceq 'b019a571c4c303666bb65fca56a32d6f24f5a3ea' -and
            $Rev59 -ceq $initial.reader -and $Rev55 -ceq $initial.support -and $Proof -ceq $initial.engine)
        return $held
    }
    function Read-RothOpsPin { return $initial }
    function Assert-RothOpsAccess {}
    function Get-RothOpsStop { return $false }
    function Get-RothOpsJob($Folder,$Observer,$Active) {
        Expect-Timing ($Active -and $Observer.sid -ceq $check.sid -and $Observer.pin -ceq $check.ops -and
            $Observer.build511 -ceq $initial.build -and $Observer.run -ceq $initial.run)
        return $testCurrent
    }
    function Read-RothOpsPrivate { return $completion }
    function Get-RothTimingSelection { return $selected }

    Confirm-RothTimingHost $folder $check
    Confirm-RothTimingHost $folder $check
    Assert-RothTimingLaunch $folder $check -BeforeStage
    $testCurrent.NextRunTime=$testCurrent.NextRunTime.AddSeconds(-10)
    Reject-Timing { Assert-RothTimingLaunch $folder $check -BeforeStage }
    Assert-RothTimingLaunch $folder $check
    $check.started=$clock526
    $held.evidence.issue='changed'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $held.evidence.issue='window'
    $held.evidence.detail='identity'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $held.evidence.detail='none'
    $completion.session='different'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $completion.Remove('session')
    $testCurrent.LastRunTime=$testCurrent.LastRunTime.AddSeconds(1)
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $testCurrent.LastRunTime=$check.sessionTime
    $testCurrent.Xml='changed'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $testCurrent.Xml='session'
    $held.stop=$true
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $held.stop=$false
    $completion.boot++
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $completion.boot--
    $selected.selection='7'*64
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $selected.selection='9'*64
    $savedHash=$initial.files.'ops-worker.ps1'
    $initial.files.'ops-worker.ps1'='A'*64
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $initial.files.'ops-worker.ps1'=$savedHash
    Confirm-RothTimingHost $folder $check
}

function Test-TimingFlow($Fault) {
    $check=$sample526.Clone()
    $check.Remove('started')
    $folder=[pscustomobject]@{}
    $scheduler=[pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod GetFolder { Expect-Timing ($args[0] -ceq '\'); return $folder }
    $tracker=@{prompts=0;registered=0;calls=0;retired=0;checked=0;disposed=0}
    function Assert-RothTimingUnused {}
    function Wait-RothTimingSlot {}
    function Confirm-RothTimingHost {
        $tracker.checked++
        if ($tracker.checked -eq 3 -and $Fault -ceq 'changed') { throw 'private diagnostic' }
    }
    function Get-Credential($UserName,$Message) {
        $tracker.prompts++
        Expect-Timing ($UserName -ceq "$env:COMPUTERNAME\AegisSvc")
        $fake=[pscustomobject]@{Length=1}
        $fake | Add-Member ScriptMethod Dispose { $tracker.disposed++ }
        return @{UserName=$UserName;Password=$fake}
    }
    function Assert-RothTimingLaunch {}
    function New-RothTimingPackage { return @{} }
    function Publish-RothTimingPackage {}
    function Read-TimingPackage {}
    function Register-RothTimingJob { $tracker.registered++ }
    function Start-RothTimingJob { $tracker.calls++; $check.started=$sample526.started }
    function Assert-RothFundingPackage {}
    function Read-RothTimingReceipt {
        if ($Fault -ceq 'invalid') { throw 'private diagnostic' }
        $text=New-TimingSample $check -Slow:($Fault -ceq 'slow')
        return ConvertFrom-RothTimingReceipt $text $check $clock526
    }
    function Remove-RothTimingJob { $tracker.retired++ }
    if ($Fault -ceq 'check') {
        $result=Invoke-RothTimingStep $scheduler $check -CheckOnly
        Expect-Timing ($result.held -and !$result.installed -and !$result.trading -and !$result.bound -and
            !$tracker.prompts -and !$tracker.registered -and !$tracker.calls -and !$tracker.retired)
        return
    }
    if ($Fault -in 'changed','invalid') {
        $failure=''
        try { $null=Invoke-RothTimingStep $scheduler $check } catch { $failure=$_.Exception.Message }
        Expect-Timing (!$tracker.retired -and $failure -cmatch '\AHeld timing observation blocked during (receipt|continuity)\z')
    } else {
        $result=Invoke-RothTimingStep $scheduler $check
        Expect-Timing ($tracker.retired -eq 1 -and $result.passed -eq ($Fault -cne 'slow'))
    }
    Expect-Timing ($tracker.prompts -eq 1 -and $tracker.disposed -eq 1 -and $tracker.checked -eq 3 -and
        $tracker.calls -eq 1 -and $tracker.registered -eq 1)
}
foreach ($scenario in 'check','ok','slow','changed','invalid') { Test-TimingFlow $scenario }

$testRoot526=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('timing-526-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $testRoot526
Test-TimingReceipt $testRoot526
Test-TimingPackage $testRoot526
Test-TimingSelection $testRoot526
Test-TimingContinuity $testRoot526
[IO.Directory]::Delete($testRoot526)
Write-Output 'Held timing installer checks passed.'
