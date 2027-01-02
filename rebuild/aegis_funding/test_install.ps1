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
. "$PSScriptRoot\..\aegis_roth\watch_upgrade.ps1"
. "$PSScriptRoot\custody.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\task.ps1"

function Expect-Funding([bool]$Condition) {
    if (!$Condition) { throw "Funding assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Funding([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}
$clock520=[datetimeoffset]::Parse('2027-01-03T20:00:00Z').ToUnixTimeMilliseconds()
function Get-RothReaderClock { return $clock520 }
function Get-LocalUser { throw 'Unexpected identity access' }
function Get-Credential { throw 'Unexpected prompt' }
function Get-AegisRecoveryScheduler { throw 'Unexpected scheduler access' }
function Start-Sleep { throw 'Unexpected poll' }

$sample520=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;boot=$clock520-800000;ops='3'*64
    pin='4'*64;confirmed=$clock520-15000;started=$clock520-13000;lineage='5'*64;shared_sha256='6'*64
    close='2026-12-31';next='2027-01-04';sessionTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock520-1000).LocalDateTime
    observer=@{};service='simulated';publication='a'*64
    proof568=[pscustomobject]@{watch='7'*64;ops='3'*64;shared_sha256='6'*64;lineage='5'*64
        checkpoint_sha256='8'*64;publication_sha256='9'*64}}

function Test-FundingInput {
    $check=$sample520.Clone()
    $captured=@{}
    function Protect-RothFundingBytes($Bytes,$Run) {
        Expect-Funding ($Run -ceq $sample520.run)
        $captured.bytes=$Bytes
        $captured.data=[Text.Encoding]::ASCII.GetString($Bytes)
        return ,([byte[]]@(11,22,33))
    }
    foreach ($valid in '0.01','12.34','1234567890123456.99') {
        Expect-Funding (Test-RothFundingFields '0000AB' $valid $true $true)
    }
    foreach ($invalid in '0.00','00.01','01.00','-1.00','1','1.0','1.000','1.00 ','1,000.00',
        '12345678901234567.00','+1.01','1e5','NaN','Infinity',("1.23" + [char]10),$null,1.23) {
        Reject-Funding { New-RothFundingEnvelope $check '0000AB' $invalid $true $true }
    }
    foreach ($invalid in 'ABCDE','0000AB ','aaaaa_',('a'*33),$null,123456) {
        Reject-Funding { New-RothFundingEnvelope $check $invalid '12.34' $true $true }
    }
    foreach ($value in $false,1,'true',$null) {
        Reject-Funding { New-RothFundingEnvelope $check '0000AB' '12.34' $value $true }
        Reject-Funding { New-RothFundingEnvelope $check '0000AB' '12.34' $true $value }
    }
    Expect-Funding (!$captured.Count)
    $protected=New-RothFundingEnvelope $check '0000AB' '12.34' $true $true
    Expect-Funding ($protected -is [byte[]] -and ($protected -join ',') -ceq '11,22,33')
    $owner=$captured.data|ConvertFrom-Json
    Assert-FundingOwner $owner '0000AB' $check.boot $clock520
    Expect-Funding ($owner.cash -ceq '12.34' -and $owner.confirmed -eq $clock520 -and
        $owner.close -ceq $check.close -and $owner.next -ceq $check.next -and
        $owner.shared_sha256 -ceq $check.shared_sha256 -and $owner.lineage -ceq $check.lineage -and
        !($captured.bytes | Where-Object { $_ -ne 0 }))
    Expect-Funding (($check|ConvertTo-Json -Compress) -cnotmatch '0000AB|12\.34')
}
Test-FundingInput

$machine520=[pscustomobject]@{}
$machine520 | Add-Member ScriptMethod NewTask {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create { $this.Count++; return $this.Entry }
    $actions | Add-Member ScriptMethod Item { Expect-Funding ($args[0] -eq 1); return $this.Entry }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
$definition520=New-RothFundingDefinition $machine520 $sample520
Assert-RothFundingDefinition $definition520 $sample520 $false
Expect-Funding ($definition520.Actions.Entry.Arguments -ceq
    ('-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth520\worker.ps1" -FundingPin '+$sample520.pin))
foreach ($change520 in @(
    { $definition520.Triggers.Count=1 },{ $definition520.Settings.ExecutionTimeLimit='PT0S' },
    { $definition520.Principal.UserId+='9' },{ $definition520.Principal.LogonType=2 },
    { $definition520.Principal.RunLevel=1 },{ $definition520.Settings.StartWhenAvailable=$true },
    { $definition520.Settings.MultipleInstances=1 },{ $definition520.Actions.Count++ },
    { $definition520.Settings.RestartCount=1 },{ $definition520.Settings.Enabled=$true },
    { $definition520.Actions.Entry.Arguments+=' opening' },{ $definition520.Actions.Entry.Path='other' },
    { $definition520.Actions.Entry.WorkingDirectory+='x' },{ $definition520.RegistrationInfo.Description+='x' }
)) {
    $definition520=New-RothFundingDefinition $machine520 $sample520
    & $change520
    Reject-Funding { Assert-RothFundingDefinition $definition520 $sample520 $false }
}

function New-SyntheticSession($Milliseconds) {
    $session=[pscustomobject]@{Enabled=$true;State=3;LastTaskResult=0;LastRunTime=$sample520.sessionTime
        NextRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock520+$Milliseconds).LocalDateTime}
    $session | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    return $session
}

function Test-FundingSlotEdges {
    $job520=New-SyntheticSession 255000
    function Get-RothOpsJob { return $job520 }
    Expect-Funding (Test-FundingFormSlot $null $sample520 0)
    $job520.NextRunTime=$job520.NextRunTime.AddMilliseconds(-1)
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 1))
    $job520=New-SyntheticSession 299000
    $job520.State=4
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 48))
    $job520.State=3
    Expect-Funding (Test-FundingFormSlot $null $sample520 359)
    Reject-Funding { Test-FundingFormSlot $null $sample520 360 }
    $job520.LastTaskResult=1
    Reject-Funding { Test-FundingFormSlot $null $sample520 60 }
}
Test-FundingSlotEdges

function Test-SessionTurnover {
    # The upcoming time has rolled forward, but the previous successful run is still visible.
    $job520=New-SyntheticSession 295000
    $job520.LastRunTime=$job520.NextRunTime.AddSeconds(-600)
    function Get-RothOpsJob { return $job520 }
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 1))
    Expect-Funding (!(Test-RothFundingInterval $job520 $clock520 225000))
    $job520.LastRunTime=$job520.NextRunTime.AddMilliseconds(-300001)
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 2))
    $job520.LastRunTime=$job520.NextRunTime.AddMilliseconds(-294999)
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 3))
    $job520.LastRunTime=$job520.NextRunTime.AddSeconds(-600)
    $steps=@{count=0}
    function Start-Sleep {
        $steps.count++
        if ($steps.count -eq 1) {
            $job520.State=4
            $job520.LastRunTime=$job520.NextRunTime.AddSeconds(-300)
        } elseif ($steps.count -eq 2) {
            $job520.State=3
        } else { throw 'Unexpected additional wait' }
    }
    Wait-RothFundingSlot $null $sample520
    Expect-Funding ($steps.count -eq 2)
    Expect-Funding (Test-FundingFormSlot $null $sample520 5)
    $job520 | Add-Member ScriptMethod GetInstances {
        $this.LastRunTime=$this.LastRunTime.AddSeconds(1)
        return @{Count=0}
    } -Force
    Expect-Funding (!(Test-FundingFormSlot $null $sample520 6))
}
Test-SessionTurnover

function Test-FundingTask($Fault) {
    function Assert-FundingCustody {
        if ($Fault -eq 'republished') { return 'b'*64 }
        return $sample520.publication
    }
    function Assert-FundingWriters($Folder,$Sid,$Service,$Publication,[switch]$ReserveRun) {
        Expect-Funding $ReserveRun.IsPresent
        if ($Fault -eq 'writer') { throw 'Writer busy' }
    }
    $check=$sample520.Clone()
    $check.Remove('started')
    $observer520=New-SyntheticSession 225000
    function Get-RothOpsJob { return $observer520 }
    function Get-LocalUser { return 'synthetic' }
    function Assert-AegisServiceUser {}
    function Start-Sleep {}
    $label=Get-RothFundingTaskName
    $tracker=@{calls=0;registered=0;removed=0;item=$null}
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        if ($Fault -eq 'collision') { return @{Name='Aegis 5.20 Roth Funding'} }
        if ($tracker.item) { return $tracker.item }
    }
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Funding ($args[0] -ceq 'Aegis 5.20 Roth Funding')
        return $tracker.item
    }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Funding ($args[0] -ceq 'Aegis 5.20 Roth Funding' -and $args[2] -eq 50 -and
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
            $this.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($clock520).LocalDateTime
            if ($Fault -eq 'stale') { $this.LastRunTime=$this.LastRunTime.AddSeconds(-10) }
            $this.LastTaskResult=if ($Fault -eq 'failed') { 520 } else { 0 }
        }
        $tracker.registered++
        $tracker.item=$item
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        Expect-Funding (!$tracker.item.Enabled -and $args[0] -ceq 'Aegis 5.20 Roth Funding' -and $args[1] -eq 0)
        $tracker.removed++
        $tracker.item=$null
    }
    $cred=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='synthetic'}
    $cred | Add-Member ScriptMethod GetNetworkCredential { return $this }
    if ($Fault -eq 'collision') {
        Reject-Funding { Register-RothFundingJob $machine520 $folder $check $cred }
        Expect-Funding (!$tracker.registered)
        return
    }
    Register-RothFundingJob $machine520 $folder $check $cred
    Expect-Funding ($tracker.registered -eq 1 -and !$tracker.item.Enabled)
    if ($Fault -eq 'busy') { $observer520.State=4 }
    if ($Fault -eq 'changed') { $observer520.LastRunTime=$observer520.LastRunTime.AddSeconds(1) }
    if ($Fault -eq 'near') { $observer520.NextRunTime=$observer520.NextRunTime.AddMilliseconds(-1) }
    if ($Fault -eq 'expired') { $check.confirmed=$clock520-75000 }
    if ($Fault -eq 'future') { $check.confirmed=$clock520+1 }
    if ($Fault -eq 'bad-session') { $observer520.LastTaskResult=5 }
    if ($Fault -in 'busy','near','expired','changed','bad-session','future','lost','stale','failed','republished','writer') {
        Reject-Funding { Start-RothFundingJob $folder $check }
        Expect-Funding (!$tracker.item.Enabled -and !$tracker.removed -and
            $tracker.calls -eq [int]($Fault -in 'lost','stale','failed'))
        return
    }
    Start-RothFundingJob $folder $check
    Reject-Funding { Start-RothFundingJob $folder $check }
    Expect-Funding (!$tracker.item.Enabled -and $tracker.calls -eq 1)
    if ($Fault -eq 'replacement') {
        $tracker.item.Definition.Actions.Entry.Arguments+='x'
        Reject-Funding { Remove-RothFundingJob $folder $check }
        Expect-Funding (!$tracker.removed)
    } else {
        Remove-RothFundingJob $folder $check
        Expect-Funding ($tracker.removed -eq 1 -and !$tracker.item)
    }
}
foreach ($fault520 in '','collision','busy','near','expired','future','bad-session','changed','lost','stale','failed','replacement','writer','republished') {
    Test-FundingTask $fault520
}

function Test-FundingReceipt {
    $r=[ordered]@{version=1;held=$true;trading=$false;bound=$false;matched=$true;missing=6;window='preopen'
        equities=20;sleeve=$false}
    $check=$sample520.Clone()
    $receipt=[ordered]@{run=$check.run;observed=$clock520-1;report=$r}
    $text=$receipt|ConvertTo-Json -Compress -Depth 4
    $result=ConvertFrom-RothFundingReceipt $text $check $clock520
    Expect-Funding ($result.missing -eq 6 -and $result.matched -and !$result.trading)
    $array=$text.Replace('"report":{','"report":[{').Replace('}}','}]}')
    Reject-Funding { ConvertFrom-RothFundingReceipt $array $check $clock520 }
    Reject-Funding { ConvertFrom-RothFundingReceipt ($text.Replace('"held":true,"trading":false','"trading":false,"held":true')) $check $clock520 }
    foreach ($bad in $text.Replace('preopen','opening'),$text.Replace($check.run,('a'*32)),
        $text.Replace('"held":true','"held":false'),$text.Replace('"matched":true','"matched":false'),
        $text.Replace('"missing":6','"missing":7'),$text.Replace('"equities":20','"equities":21'),
        $text.Replace('"missing":6','"missing":6,"cash":"12.34"'),$text.Replace('"missing":6','"missing":6,"missing":6'),
        $text.Replace('"observed":','"extra":0,"observed":')) {
        Reject-Funding { ConvertFrom-RothFundingReceipt $bad $check $clock520 }
    }
    Reject-Funding { ConvertFrom-RothFundingReceipt $text $check ($clock520-2) }
    Reject-Funding { ConvertFrom-RothFundingReceipt $text $check ($check.confirmed+300000) }
    $start=Get-RothAlertStart $check.next
    $check.confirmed=$start
    $check.started=$start+200
    $receipt.observed=$start+400
    $r.window='opening'
    $text=$receipt|ConvertTo-Json -Compress -Depth 4
    $null=ConvertFrom-RothFundingReceipt $text $check ($start+500)
    $check.confirmed=$start-1
    Reject-Funding { ConvertFrom-RothFundingReceipt $text $check ($start+500) }
}
Test-FundingReceipt

function Test-FundingPackage($Base) {
    $check=$sample520.Clone()
    $testTarget=Join-Path $Base 'package'
    function Get-RothFundingProgram { return $testTarget }
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Funding ($Sid -ceq $sample520.sid)
        Assert-AegisRegular $Path $Directory
    }
    function New-AegisQualificationFolder($Sid) {
        Expect-Funding ($Sid -ceq $sample520.sid -and [IO.Path]::GetDirectoryName($qualificationRoot) -ceq $Base)
        $null=[IO.Directory]::CreateDirectory($qualificationRoot)
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
    }
    $payload=New-RothFundingPackage $check ([byte[]]@(123,56,11))
    Expect-Funding ($payload.Count -eq 10 -and $check.pin -cmatch '\A[0-9a-f]{64}\z')
    Publish-RothFundingPackage $check $payload
    $manifest=Read-FundingPackage $testTarget $check.pin
    Expect-Funding ($manifest.version -eq 3 -and $manifest.publication -ceq $check.publication -and
        $manifest.proof.watch -ceq $check.proof568.watch -and $manifest.proof.ops -ceq $check.ops -and
        $manifest.publication -cne $manifest.proof.publication_sha256 -and @($manifest.files.PSObject.Properties).Count -eq 9 -and $manifest.boot -eq $check.boot -and $manifest.ops -ceq $check.ops -and
        $manifest.sid -ceq $check.sid -and $manifest.run -ceq $check.run -and $manifest.build -ceq $check.build)
    $wrong=$check.Clone()
    $wrong.ops='b'*64
    Reject-Funding { New-RothFundingPackage $wrong ([byte[]]@(1,2,3)) }
    $wrong=$check.Clone()
    $wrong.publication='0'*64
    Reject-Funding { New-RothFundingPackage $wrong ([byte[]]@(1,2,3)) }
    foreach ($name in 'funding.py','sizing.py') {
        $source=(Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ira\$name").Hash.ToLowerInvariant()
        Expect-Funding ($manifest.files.$name -ceq $source -and (Get-RothFundingDigest $payload[$name]) -ceq $source)
    }
    Reject-Funding { Publish-RothFundingPackage $check $payload }
    foreach ($name in $payload.Keys) {
        $item=Join-Path $testTarget $name
        [IO.File]::AppendAllText($item,'!')
        Reject-Funding { Assert-RothFundingPackage $testTarget $payload $check.sid }
        Reject-Funding { Read-FundingPackage $testTarget $check.pin }
        [IO.File]::WriteAllBytes($item,$payload[$name])
    }
    Assert-RothFundingPackage $testTarget $payload $check.sid
    foreach ($name in $payload.Keys) { [IO.File]::Delete((Join-Path $testTarget $name)) }
    [IO.Directory]::Delete($testTarget)
}

function Test-FundingSelection($Base) {
    $check=$sample520.Clone()
    $check.service=$Base
    $market=[ordered]@{close=$check.close;next=$check.next;shared_sha256=$check.shared_sha256;lineage=$check.lineage
        deadline=$clock520+100000;recovery_hold=$true;trading_enabled=$false;target=0.75;voters=60;books=60}
    $row=[ordered]@{source='independent';result=$market}
    $status=[ordered]@{source='independent';observed=$clock520-500;close=$check.close;due=$check.close
        held=$true;trading=$false;bound=$false;target=0.75;voters=60;books=60;boot=$check.boot}
    $published=[ordered]@{close=$check.close;shared_sha256=$check.shared_sha256;lineage=$check.lineage
        held=$true;trading=$false;source='independent'}
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
        Expect-Funding ($Sid -ceq $sample520.sid -and ($Path -ceq $Base -or [IO.Path]::GetDirectoryName($Path) -ceq $Base))
        Assert-AegisRegular $Path $Directory
    }
    function Read-TestGeneration {
        [IO.File]::WriteAllText("$Base\current.json",($row|ConvertTo-Json -Compress -Depth 4))
        [IO.File]::WriteAllText("$Base\published.json",($published|ConvertTo-Json -Compress))
        [IO.File]::WriteAllText("$Base\status.json",($status|ConvertTo-Json -Compress))
        return Get-RothFundingSelection $check $check.boot
    }
    $frame=Read-TestGeneration
    Expect-Funding ($frame.selection -cmatch '\A[a-f0-9]{64}\z' -and $frame.next -ceq $check.next)
    $row.source='replay'
    Reject-Funding { Read-TestGeneration }
    $row.source='independent'
    $status.trading=$true
    Reject-Funding { Read-TestGeneration }
    $status.trading=$false
    $published.lineage='c'*64
    Reject-Funding { Read-TestGeneration }
    $published.lineage=$check.lineage
    $status.boot--
    Reject-Funding { Read-TestGeneration }
    $status.boot++
    $market.deadline=$clock520
    Reject-Funding { Read-TestGeneration }
    foreach ($leaf in 'current.json','published.json','status.json') { [IO.File]::Delete("$Base\$leaf") }
}
function Test-FundingContinuity($Base) {
    $check=$sample520.Clone()
    $check.Remove('started')
    $check.service=$Base
    $check.proof='8'*64
    $held=[ordered]@{held=$true;trading=$false;bound=$false;stop=$false;scheduled=$true;observed=$clock520-4000
        drill=@{issue='none'};archive='verified';alert=@{basis='prior-close-v1'}}
    $initial=[ordered]@{build='b002864067a10759e00ad21753698ceb9fede5d3';run='d'*32;engine=$check.proof
        reader='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a';support='698a09879769dff2d45e26c62bd887c09c031582'
        files=@{'ops-worker.ps1'=(Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1").Hash}}
    $completion=@{observed=$held.observed;pin=$check.ops;boot=$check.boot}
    $selected=$check.Clone()
    $selected.selection='9'*64
    $observedPublication=$sample520.publication
    function Assert-FundingCustody($Service,$Sid,$Proof) {
        Expect-Funding ($Service -ceq $check.service -and $Sid -ceq $check.sid -and $Proof.watch -ceq $check.proof568.watch)
        return $observedPublication
    }
    function Assert-FundingWriters($Folder,$Sid,$Service,$Publication) {
        Expect-Funding ($Service -ceq $check.service -and $Sid -ceq $check.sid -and $Publication -ceq $observedPublication)
    }
    $testCurrent=New-SyntheticSession 280000
    $actions=[pscustomobject]@{entry=@{Arguments='worker -OpsPin '+$check.ops}}
    $actions | Add-Member ScriptMethod Item { return $this.entry }
    $testCurrent | Add-Member NoteProperty Definition @{Actions=$actions}
    $testCurrent | Add-Member NoteProperty Xml 'session'
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTask {
        Expect-Funding ($args[0] -ceq 'Aegis 5.9 Roth Session')
        return $testCurrent
    }
    function Get-LocalUser { return 'synthetic' }
    function Assert-AegisServiceUser {}
    function Invoke-RothOpsUpgrade($Step,$Rev515,$Rev511,$Rev59,$Rev55,$Proof) {
        Expect-Funding ($Step -ceq 'Verify' -and $Rev515 -ceq $initial.build -and
            $Rev511 -ceq 'b019a571c4c303666bb65fca56a32d6f24f5a3ea' -and
            $Rev59 -ceq $initial.reader -and $Rev55 -ceq $initial.support -and $Proof -ceq $initial.engine)
        return $held
    }
    function Read-RothOpsPin { return $initial }
    function Assert-RothOpsAccess {}
    function Get-RothOpsStop { return $false }
    function Get-RothOpsJob($Folder,$Observer,$Active) {
        Expect-Funding ($Active -and $Observer.sid -ceq $check.sid -and $Observer.pin -ceq $check.ops -and
            $Observer.build511 -ceq $initial.build -and $Observer.run -ceq $initial.run)
        return $testCurrent
    }
    function Read-RothOpsPrivate { return $completion }
    function Get-RothFundingSelection { return $selected }
    function Assert-RothReaderPrivate($Path) { Expect-Funding ($Path -ceq "$($check.service)\opening.json") }

    [IO.File]::WriteAllText("$Base\opening.json",'held')
    Confirm-RothFundingHost $folder $check
    Confirm-RothFundingHost $folder $check
    Assert-RothFundingLaunch $folder $check -BeforeStage
    $testCurrent.NextRunTime=$testCurrent.NextRunTime.AddSeconds(-50)
    Reject-Funding { Assert-RothFundingLaunch $folder $check -BeforeStage }
    Assert-RothFundingLaunch $folder $check
    $check.started=$clock520
    $testCurrent.LastRunTime=$testCurrent.LastRunTime.AddSeconds(1)
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $testCurrent.LastRunTime=$check.sessionTime
    $observedPublication='e'*64
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $observedPublication=$sample520.publication
    $selected.shared_sha256='e'*64
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $selected.shared_sha256=$sample520.shared_sha256
    $selected.next='2027-01-05'
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $selected.next=$sample520.next
    $actions.entry.Arguments='worker -OpsPin '+('7'*64)
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $actions.entry.Arguments='worker -OpsPin '+$check.ops
    $testCurrent.Xml='changed'
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $testCurrent.Xml='session'
    $held.stop=$true
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $held.stop=$false
    $completion.boot++
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $completion.boot--
    $selected.selection='7'*64
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $selected.selection='9'*64
    $savedHash=$initial.files.'ops-worker.ps1'
    $initial.files.'ops-worker.ps1'='A'*64
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    $initial.files.'ops-worker.ps1'=$savedHash
    Confirm-RothFundingHost $folder $check
    [IO.File]::WriteAllText("$Base\opening.json",'changed')
    Reject-Funding { Confirm-RothFundingHost $folder $check }
    [IO.File]::Delete("$Base\opening.json")
}
$testRoot520=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('funding-520-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $testRoot520
Test-FundingPackage $testRoot520
Test-FundingSelection $testRoot520
Test-FundingContinuity $testRoot520
[IO.Directory]::Delete($testRoot520)
Write-Output 'Held funding installer checks passed.'
