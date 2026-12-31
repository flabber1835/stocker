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
$clock529=[datetimeoffset]::Parse('2026-12-31T22:15:00Z').ToUnixTimeMilliseconds()
function Get-RothReaderClock { return $clock529 }
function Get-LocalUser { throw 'Unexpected identity access' }
function Get-Credential { throw 'Unexpected prompt' }
function Get-AegisRecoveryScheduler { throw 'Unexpected scheduler access' }
function Start-Sleep { throw 'Unexpected poll' }

$sample529=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;boot=$clock529-800000;ops='3'*64
    pin='4'*64;started=$clock529-13000;lineage='5'*64;shared_sha256='6'*64
    close='2026-12-31';next='2027-01-04';sessionTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock529-32000).LocalDateTime
    observer=@{}}

$machine529=[pscustomobject]@{}
$machine529 | Add-Member ScriptMethod NewTask {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create { $this.Count++; return $this.Entry }
    $actions | Add-Member ScriptMethod Item { Expect-Timing ($args[0] -eq 1); return $this.Entry }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
$definition529=New-RothTimingDefinition $machine529 $sample529
Assert-RothTimingDefinition $definition529 $sample529 $false
Expect-Timing ((Get-RothTimingTaskName) -ceq 'Aegis 5.29 Roth Directory' -and
    (Get-RothTimingProgram) -ceq 'C:\ProgramData\AegisMaxRoth529' -and
    (Get-RothTimingPrivateRoot) -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth529')
Expect-Timing ($definition529.Settings.ExecutionTimeLimit -ceq 'PT1M40S' -and $definition529.Actions.Entry.Arguments -ceq
    ('-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth529\worker.ps1" -TimingPin '+$sample529.pin))
foreach ($change529 in @(
    { $definition529.Triggers.Count=1 },{ $definition529.Settings.ExecutionTimeLimit='PT0S' },
    { $definition529.Principal.UserId+='9' },{ $definition529.Principal.LogonType=2 },
    { $definition529.Principal.RunLevel=1 },{ $definition529.Settings.StartWhenAvailable=$true },
    { $definition529.Settings.MultipleInstances=1 },{ $definition529.Actions.Count++ },
    { $definition529.Settings.RestartCount=1 },{ $definition529.Settings.Enabled=$true },
    { $definition529.Actions.Entry.Arguments+=' opening' },{ $definition529.Actions.Entry.Path='other' },
    { $definition529.Actions.Entry.Arguments=$definition529.Actions.Entry.Arguments.Replace('Roth529','Roth526') },
    { $definition529.Actions.Entry.WorkingDirectory+='x' },{ $definition529.RegistrationInfo.Description+='x' }
)) {
    $definition529=New-RothTimingDefinition $machine529 $sample529
    & $change529
    Reject-Timing { Assert-RothTimingDefinition $definition529 $sample529 $false }
}

function New-SyntheticSession($Milliseconds) {
    $session=[pscustomobject]@{Enabled=$true;State=3;LastTaskResult=0;LastRunTime=$sample529.sessionTime
        NextRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock529+$Milliseconds).LocalDateTime}
    $session | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    return $session
}

function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Expect-Timing ($Role -cin 'Market','Backup' -and $Sid -ceq $sample529.sid -and
        $Build -ceq '698a09879769dff2d45e26c62bd887c09c031582' -and $Enabled)
    return New-SyntheticSession 500000
}

function Test-TimingTask($Fault) {
    $check=$sample529.Clone()
    $check.Remove('started')
    $observer529=New-SyntheticSession 120000
    function Get-RothOpsJob { return $observer529 }
    function Get-LocalUser { return 'synthetic' }
    function Assert-AegisServiceUser {}
    function Start-Sleep {}
    $tracker=@{calls=0;registered=0;removed=0;item=$null}
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        # An older, retained job must never be reused, started or deleted.
        [pscustomobject]@{Name='Aegis 5.24 Roth Timing'}
        [pscustomobject]@{Name='Aegis 5.26 Roth Timing'}
        if ($Fault -eq 'collision') { return @{Name='Aegis 5.29 Roth Directory'} }
        if ($Fault -eq 'funding') { return @{Name='Aegis 5.20 Roth Funding'} }
        if ($tracker.item) { return $tracker.item }
    }
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Timing ($args[0] -ceq 'Aegis 5.29 Roth Directory')
        return $tracker.item
    }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Timing ($args[0] -ceq 'Aegis 5.29 Roth Directory' -and $args[2] -eq 50 -and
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
            $this.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock529).LocalDateTime
            if ($Fault -eq 'stale') { $this.LastRunTime=$this.LastRunTime.AddSeconds(-10) }
            $this.LastTaskResult=if ($Fault -eq 'failed') { 529 } elseif ($Fault -eq 'ambiguous') { 267011 } else { 0 }
        }
        $tracker.registered++
        $tracker.item=$item
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        Expect-Timing (!$tracker.item.Enabled -and $args[0] -ceq 'Aegis 5.29 Roth Directory' -and $args[1] -eq 0)
        $tracker.removed++
        $tracker.item=$null
    }
    $cred=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='synthetic'}
    $cred | Add-Member ScriptMethod GetNetworkCredential { return $this }
    if ($Fault -eq 'collision') {
        Reject-Timing { Register-RothTimingJob $machine529 $folder $check $cred }
        Expect-Timing (!$tracker.registered)
        return
    }
    Register-RothTimingJob $machine529 $folder $check $cred
    Expect-Timing ($tracker.registered -eq 1 -and !$tracker.item.Enabled)
    if ($Fault -eq 'busy') { $observer529.State=4 }
    if ($Fault -eq 'changed') { $observer529.LastRunTime=$observer529.LastRunTime.AddSeconds(1) }
    if ($Fault -eq 'near') { $observer529.NextRunTime=$observer529.NextRunTime.AddMilliseconds(-1) }
    if ($Fault -eq 'bad-session') { $observer529.LastTaskResult=5 }
    if ($Fault -in 'market','backup') {
        function Get-RothSupportJob($Folder,$Role) {
            $support=New-SyntheticSession 500000
            if ($Fault -eq $Role) {
                if ($Role -eq 'Market') { $support.State=4 }
                else { $support.NextRunTime=$observer529.NextRunTime.AddMilliseconds(-1) }
            }
            return $support
        }
    }
    if ($Fault -in 'busy','near','changed','bad-session','lost','stale','failed','ambiguous','market','backup','funding') {
        Reject-Timing { Start-RothTimingJob $folder $check }
        Expect-Timing (!$tracker.item.Enabled -and !$tracker.removed -and
            $tracker.calls -eq [int]($Fault -in 'lost','stale','failed','ambiguous'))
        if ($Fault -in 'lost','stale','ambiguous') {
            Reject-Timing { Remove-RothTimingJob $folder $check }
            Expect-Timing (!$tracker.removed)
        } else {
            Remove-RothTimingJob $folder $check
            Expect-Timing ($tracker.removed -eq 1)
        }
        return
    }
    Start-RothTimingJob $folder $check
    Reject-Timing { Start-RothTimingJob $folder $check }
    Expect-Timing (!$tracker.item.Enabled -and $tracker.calls -eq 1)
    if ($Fault -in 'replacement','result','rerun') {
        if ($Fault -eq 'replacement') { $tracker.item.Definition.Actions.Entry.Arguments+='x' }
        if ($Fault -eq 'result') { $tracker.item.LastTaskResult=529 }
        if ($Fault -eq 'rerun') { $tracker.item.LastRunTime=$tracker.item.LastRunTime.AddSeconds(1) }
        Reject-Timing { Remove-RothTimingJob $folder $check }
        Expect-Timing (!$tracker.removed)
    } else {
        Remove-RothTimingJob $folder $check
        Expect-Timing ($tracker.removed -eq 1 -and !$tracker.item)
    }
}
foreach ($fault529 in '','collision','busy','near','bad-session','changed','lost','stale','failed','ambiguous','replacement','rerun','result','market','backup','funding') {
    Test-TimingTask $fault529
}

function Test-TimingWindow {
    $open=[datetimeoffset]::Parse('2026-12-31T21:47:00Z').ToUnixTimeMilliseconds()
    $close=[datetimeoffset]::Parse('2027-01-01T08:00:00Z').ToUnixTimeMilliseconds()
    Assert-RothTimingWindow $open 120000
    Assert-RothTimingWindow ([datetimeoffset]::Parse('2027-01-01T00:00:00Z').ToUnixTimeMilliseconds()) 120000
    Reject-Timing { Assert-RothTimingWindow $close -1 }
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
    Wait-RothTimingSlot $null $sample529
    Expect-Timing ($tracker.waits -eq 1)
    $session.Enabled=$false
    Reject-Timing { Wait-RothTimingSlot $null $sample529 }
}
Test-TimingWindow

function New-TimingSample($Check,[switch]$Identity) {
    $r=[ordered]@{version=1;held=$true;trading=$false;bound=$false;calls=3;assets=20;rows1=12345;rows2=12345
        gzip=$true;setup_ms=400;account_ms=100;headers1_ms=80;body1_ms=901;validate1_ms=19
        headers2_ms=85;body2_ms=130;validate2_ms=35;bytes1=1000000;bytes2=123000;decoded2=1000000;total_ms=1750}
    if ($Identity) { $r.gzip=$false; $r.bytes2=$r.decoded2 }
    $receipt=[ordered]@{run=$Check.run;observed=$clock529-1;report=$r}
    return $receipt|ConvertTo-Json -Compress -Depth 4
}

function Test-TimingReceipt($Base) {
    $check=$sample529.Clone()
    $check.private=$Base
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $check.sid -and ($Path -ceq $Base -or [IO.Path]::GetDirectoryName($Path) -ceq $Base))
        Assert-AegisRegular $Path $Directory
    }
    $text=New-TimingSample $check
    $result=ConvertFrom-RothTimingReceipt $text $check $clock529
    Expect-Timing ($result.setup_ms -eq 400 -and $result.gzip -and $result.calls -eq 3 -and
        $result.total_ms -eq 1750 -and $result.bytes2 -eq 123000 -and !$result.trading)
    $edge=$text.Replace('"total_ms":1750','"total_ms":1743')
    Expect-Timing ((ConvertFrom-RothTimingReceipt $edge $check $clock529).total_ms -eq 1743)
    $legacy=$text.Replace('"gzip":true','"passed":true')
    $array=$text.Replace('"report":{','"report":[{').Replace('}}','}]}')
    foreach ($bad in $array,$legacy,$text.Replace('"held":true,"trading":false','"trading":false,"held":true'),
        $text.Replace($check.run,('a'*32)),$text.Replace('"gzip":true','"gzip":false'),
        $text.Replace('"held":true','"held":false'),$text.Replace('"calls":3','"calls":13'),
        $text.Replace('"setup_ms":400,"account_ms":100','"account_ms":100,"setup_ms":400'),
        $text.Replace('"rows2":12345','"rows2":12344'),$text.Replace('"setup_ms":400','"setup_ms":0'),
        $text.Replace('"total_ms":1750','"total_ms":1751'),$text.Replace('"total_ms":1750','"total_ms":1742'),
        $text.Replace('"bytes1":1000000','"bytes1":10000000'),$text.Replace('"decoded2":1000000','"decoded2":0'),
        $text.Replace('"gzip":true','"gzip":1'),$text.Replace('"assets":20','"assets":0'),
        $text.Replace('"calls":3','"calls":3,"extra":8'),$text.Replace('"calls":3','"calls":3,"calls":3'),
        $text.Replace('"observed":','"extra":0,"observed":'),($text+' ')) {
        Reject-Timing { ConvertFrom-RothTimingReceipt $bad $check $clock529 }
    }
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check ($clock529-2) }
    $check.started=$clock529
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check $clock529 }
    $check.started=$clock529-100001
    Reject-Timing { ConvertFrom-RothTimingReceipt $text $check $clock529 }
    $check.started=$sample529.started
    [IO.File]::WriteAllText("$Base\timing.claim",$check.run)
    [IO.File]::WriteAllText("$Base\timing.json",(New-TimingSample $check -Identity))
    $report=Read-RothTimingReceipt $check
    Expect-Timing (!$report.gzip -and $report.bytes2 -eq $report.decoded2 -and $report.total_ms -eq 1750)
    [IO.File]::WriteAllText("$Base\timing.claim",('c'*32))
    Reject-Timing { Read-RothTimingReceipt $check }
    [IO.File]::Delete("$Base\timing.claim")
    [IO.File]::Delete("$Base\timing.json")
}

function Test-TimingPackage($Base) {
    $check=$sample529.Clone()
    $testTarget=Join-Path $Base 'package'
    function Get-RothTimingProgram { return $testTarget }
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $sample529.sid)
        Assert-AegisRegular $Path $Directory
    }
    function New-AegisQualificationFolder($Sid) {
        Expect-Timing ($Sid -ceq $sample529.sid -and
            $qualificationRoot -ceq (Join-Path $Base ('AegisMaxRoth529.stage-'+$check.run)))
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
    $check=$sample529.Clone()
    $check.service=$Base
    $proof=[ordered]@{sid=$check.sid;build='7'*40;image='8'*64;shared_sha256='9'*64
        lineage='a'*64;close='2026-12-30'}
    [IO.File]::WriteAllText("$Base\proof.json",($proof|ConvertTo-Json -Compress))
    $check.proof=(Get-FileHash -LiteralPath "$Base\proof.json").Hash.ToLowerInvariant()
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Timing ($Path -ceq "$Base\proof.json" -and !$Directory -and $Sid -ceq $check.sid)
    }
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
        Expect-Timing ($Sid -ceq $sample529.sid -and ($Path -ceq $Base -or [IO.Path]::GetDirectoryName($Path) -ceq $Base))
        Assert-AegisRegular $Path $Directory
    }
    $key=$check.shared_sha256
    $prior=[ordered]@{close=$proof.close;shared_sha256=$proof.shared_sha256;lineage=$proof.lineage}
    $market=[ordered]@{close=$check.close;next=$check.next;shared_sha256=$key;lineage=$check.lineage;status='verified'
        deadline=$clock529+100000;recovery_hold=$true;trading_enabled=$false;target=0.75;voters=60;books=60}
    $row=[ordered]@{source='independent';result=$market;previous=$prior;objects=@(@{name="$key.verified.json";sha='b'*64})}
    $status=[ordered]@{source='independent';observed=$clock529-500;close=$check.close;due=$check.close
        held=$true;trading=$false;bound=$false;target=0.75;voters=60;books=60;boot=$check.boot}
    $published=[ordered]@{close=$check.close;shared_sha256=$key;lineage=$check.lineage
        held=$true;trading=$false;source='independent'}
    $original=[ordered]@{close=$proof.close;shared_sha256=$proof.shared_sha256;lineage=$proof.lineage;held=$true;trading=$false}
    $first="$Base\$($proof.shared_sha256).checkpoint.json"
    [IO.File]::WriteAllText($first,($original|ConvertTo-Json -Compress))
    $record=[ordered]@{version=1;seed=$proof.shared_sha256;seed_close=$proof.close;seed_lineage=$proof.lineage
        close=$check.close;lineage=$check.lineage;shared_sha256=$key;verification_sha256='b'*64;legacy=$false
        previous_shared_sha256=$proof.shared_sha256;previous_checkpoint_sha256=(Get-FileHash -LiteralPath $first).Hash.ToLowerInvariant()
        held=$true;trading=$false}
    function Read-TestGeneration {
        [IO.File]::WriteAllText("$Base\current.json",($row|ConvertTo-Json -Compress -Depth 4))
        [IO.File]::WriteAllText("$Base\$key.seal",(Get-FileHash -LiteralPath "$Base\current.json").Hash.ToLowerInvariant())
        [IO.File]::WriteAllText("$Base\$key.checkpoint.json",($record|ConvertTo-Json -Compress))
        $published.checkpoint_sha256=(Get-FileHash -LiteralPath "$Base\$key.checkpoint.json").Hash.ToLowerInvariant()
        [IO.File]::WriteAllText("$Base\published.json",($published|ConvertTo-Json -Compress))
        [IO.File]::WriteAllText("$Base\status.json",($status|ConvertTo-Json -Compress))
        return Get-RothTimingSelection $check $check.boot $Base
    }
    $frame=Read-TestGeneration
    Expect-Timing ($frame.selection -cmatch '\A[a-f0-9]{64}\z' -and $frame.next -ceq $check.next -and
        $frame.checkpoint -ceq $published.checkpoint_sha256)
    foreach ($name in 'seed','seed_lineage','verification_sha256','previous_checkpoint_sha256','previous_shared_sha256') {
        $saved=$record[$name]
        $record[$name]='d'*64
        Reject-Timing { Read-TestGeneration }
        $record[$name]=$saved
    }
    $record.legacy=$true
    Reject-Timing { Read-TestGeneration }
    $record.legacy=$false
    $prior.close='2026-12-29'
    Reject-Timing { Read-TestGeneration }
    $prior.close=$proof.close
    $row.source=$published.source=$status.source='seed'
    Reject-Timing { Read-TestGeneration }
    $row.source=$published.source=$status.source='independent'
    $status.trading=$true
    Reject-Timing { Read-TestGeneration }
    $status.trading=$false
    $published.lineage='c'*64
    Reject-Timing { Read-TestGeneration }
    $published.lineage=$check.lineage
    $status.boot--
    Reject-Timing { Read-TestGeneration }
    $status.boot++
    $market.next='2027-01-05'
    Reject-Timing { Read-TestGeneration }
    $market.next=$check.next
    $market.close=$published.close=$status.close=$status.due=$record.close='2026-12-30'
    Reject-Timing { Read-TestGeneration }
    $market.close=$published.close=$status.close=$status.due=$record.close=$check.close
    $market.deadline=$clock529
    Reject-Timing { Read-TestGeneration }
    $market.deadline=$clock529+100000
    foreach ($leaf in "$key.seal","$key.checkpoint.json","$($proof.shared_sha256).checkpoint.json",'proof.json') {
        $null=Read-TestGeneration
        $path=Join-Path $Base $leaf
        $raw=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,' ')
        Reject-Timing { Get-RothTimingSelection $check $check.boot $Base }
        [IO.File]::WriteAllBytes($path,$raw)
    }
    $null=Read-TestGeneration
    foreach ($leaf in 'proof.json','current.json','published.json','status.json',"$key.seal","$key.checkpoint.json",
        "$($proof.shared_sha256).checkpoint.json") { [IO.File]::Delete("$Base\$leaf") }
}

function Test-TimingContinuity($Base) {
    $check=$sample529.Clone()
    $check.Remove('started')
    $check.service=$Base
    $check.proof='8'*64
    $held=[ordered]@{held=$true;trading=$false;bound=$false;stop=$false;scheduled=$true;observed=$clock529-4000
        drill=@{issue='none'};archive='verified';alert=@{basis='prior-close-v1';next=$check.next;generation=$check.shared_sha256}
        evidence=@{issue='window';detail='none'}}
    $initial=[ordered]@{build='d65ad37f7072f6930d70a7cf7786870baaedd6e8';run='d'*32;engine=$check.proof
        reader='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a';support='698a09879769dff2d45e26c62bd887c09c031582'
        files=@{'ops-worker.ps1'=(Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1").Hash}}
    $completion=@{observed=$held.observed;pin=$check.ops;boot=$check.boot}
    $selected=$check.Clone()
    $selected.selection='9'*64
    $selected.checkpoint='7'*64
    $testCurrent=New-SyntheticSession 130000
    $actions=[pscustomobject]@{entry=@{Arguments='worker -OpsPin '+$check.ops}}
    $actions | Add-Member ScriptMethod Item { return $this.entry }
    $testCurrent | Add-Member NoteProperty Definition @{Actions=$actions}
    $testCurrent | Add-Member NoteProperty Xml 'session'
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {}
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
    $check.started=$clock529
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
    $selected.checkpoint='b'*64
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $selected.checkpoint='7'*64
    $held.alert.next='2026-12-31'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $held.alert.next=$check.next
    $held.archive='missing'
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $held.archive='verified'
    $savedHash=$initial.files.'ops-worker.ps1'
    $initial.files.'ops-worker.ps1'='A'*64
    Reject-Timing { Confirm-RothTimingHost $folder $check }
    $initial.files.'ops-worker.ps1'=$savedHash
    Confirm-RothTimingHost $folder $check
}

function Test-TimingFlow($Fault) {
    $check=$sample529.Clone()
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
    function Register-RothTimingJob {
        $tracker.registered++
        $check.registered=$true
        $check.retireTime=[datetime]::MinValue
    }
    function Start-RothTimingJob {
        $tracker.calls++
        $check.started=$sample529.started
        if ($Fault -eq 'uncertain') { $check.Remove('retireTime'); throw 'ambiguous' }
        if ($Fault -eq 'failed') { throw 'failed worker' }
    }
    function Assert-RothFundingPackage {}
    function Read-RothTimingReceipt {
        if ($Fault -ceq 'invalid') { throw 'private diagnostic' }
        $text=New-TimingSample $check -Identity:($Fault -ceq 'identity')
        return ConvertFrom-RothTimingReceipt $text $check $clock529
    }
    function Remove-RothTimingJob {
        $tracker.retired++
        if ($Fault -eq 'retirement') { throw 'unrecognized' }
    }
    if ($Fault -ceq 'check') {
        $result=Invoke-RothTimingStep $scheduler $check -CheckOnly
        Expect-Timing ($result.held -and !$result.installed -and !$result.trading -and !$result.bound -and
            !$tracker.prompts -and !$tracker.registered -and !$tracker.calls -and !$tracker.retired)
        return
    }
    if ($Fault -in 'changed','invalid','failed','uncertain','retirement') {
        $failure=''
        try { $null=Invoke-RothTimingStep $scheduler $check } catch { $failure=$_.Exception.Message }
        Expect-Timing ($tracker.retired -eq [int]($Fault -ne 'uncertain') -and
            $failure -cmatch '\AHeld timing observation blocked during (receipt|continuity|single observation|retirement)\z')
    } else {
        $result=Invoke-RothTimingStep $scheduler $check
        Expect-Timing ($tracker.retired -eq 1 -and $result.gzip -eq ($Fault -cne 'identity'))
    }
    Expect-Timing ($tracker.prompts -eq 1 -and $tracker.disposed -eq 1 -and
        $tracker.checked -eq (3-[int]($Fault -in 'failed','uncertain')) -and
        $tracker.calls -eq 1 -and $tracker.registered -eq 1)
}
foreach ($scenario in 'check','ok','identity','changed','invalid','failed','uncertain','retirement') { Test-TimingFlow $scenario }

$testRoot529=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('timing-529-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $testRoot529
Test-TimingReceipt $testRoot529
Test-TimingPackage $testRoot529
Test-TimingSelection $testRoot529
Test-TimingContinuity $testRoot529
[IO.Directory]::Delete($testRoot529)
Write-Output 'Held timing installer checks passed.'
