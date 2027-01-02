#requires -Version 5.1
# No services, tasks, listeners or installed files. Use the real observation validator.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\repair.ps1"

function Assert-AegisTransport([bool]$Condition) {
    if (!$Condition) { throw 'Rejected projector evidence' }
}
function Expect-Projector([bool]$Condition) {
    if (!$Condition) { throw "Projector regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Projector([scriptblock]$Test) {
    try { $null=& $Test } catch { return }
    throw "Unexpected success at line $($MyInvocation.ScriptLineNumber)"
}

function Test-ProjectorSample([bool]$Ready) {
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    $observed=$now-5000
    $after=if ($Ready) { $observed-1 } else { 0L }
    $ctx=@{boot=$now-600000;close='2026-12-31';proof=@{shared_sha256='a'*64;lineage='b'*64}}
    $status=@{version=1;boot=$ctx.boot;observed=$observed;nonce='c'*32;close=$ctx.close
        held=$true;bound=$false;trading=$false;due=$ctx.close;source='independent';books=63;voters=60}
    $monitor=@{version=1;boot=$ctx.boot;observed=$observed;nonce=$status.nonce;close=$ctx.close
        shared_sha256=$ctx.proof.shared_sha256;lineage=$ctx.proof.lineage;reader='available'
        active=$true;capacity=0;modelRequired=$true;modelReady=$Ready;blocked=(!$Ready);lastModel=$observed}
    $null=Assert-ProjectorSample $ctx $status $monitor $after
    $monitor.reader='unavailable'
    $monitor.capacity=69
    $null=Assert-ProjectorSample $ctx $status $monitor $after
    # Each phase must reject the other's monitor even with matching fresh status.
    $opposite=if ($Ready) { 0L } else { $observed-1 }
    Reject-Projector { Assert-ProjectorSample $ctx $status $monitor $opposite }
    if ($Ready) { Reject-Projector { Assert-ProjectorSample $ctx $status $monitor $observed } }

    $common=@{boot=$ctx.boot+1;observed=$observed-1;nonce='d'*32;close='2026-12-30';version=2}
    $badStatus=$common+@{held=$false;trading=$true;bound=$true;due='2027-01-04'}
    $badMonitor=$common+@{shared_sha256='e'*64;lineage='f'*64;reader='waiting';active=$false
        capacity=70;modelRequired=$false;modelReady=(!$Ready);blocked=$Ready}
    foreach ($key in $badStatus.Keys) {
        $copy=$status.Clone()
        $copy[$key]=$badStatus[$key]
        Reject-Projector { Assert-ProjectorSample $ctx $copy $monitor $after }
    }
    foreach ($key in $badMonitor.Keys) {
        $copy=$monitor.Clone()
        $copy[$key]=$badMonitor[$key]
        Reject-Projector { Assert-ProjectorSample $ctx $status $copy $after }
    }
    foreach ($capacity in -1,'1',$false) {
        $copy=$monitor.Clone()
        $copy.capacity=$capacity
        Reject-Projector { Assert-ProjectorSample $ctx $status $copy $after }
    }
    # PowerShell comparisons can accept a matching element in an array.
    $copy=$status.Clone()
    $copy.due=@($ctx.close,'2027-01-04')
    Reject-Projector { Assert-ProjectorSample $ctx $copy $monitor $after }
    foreach ($key in 'lineage','shared_sha256','reader') {
        $copy=$monitor.Clone()
        $copy[$key]=@($monitor[$key])
        Reject-Projector { Assert-ProjectorSample $ctx $status $copy $after }
    }
    # Matching stale pairs and even identical malformed nonces cannot qualify.
    foreach ($change in @(@{observed=$now-150001},@{observed=$now+60000},@{nonce='C'*32},
                         @{nonce='c'*31},@{close='2026-12-30'})) {
        $s=$status.Clone()
        $m=$monitor.Clone()
        foreach ($key in $change.Keys) { $s[$key]=$m[$key]=$change[$key] }
        $s.due=$s.close
        Reject-Projector { Assert-ProjectorSample $ctx $s $m $after }
    }
    Test-ObserveProof $ctx $status $monitor $Ready
}

function Test-ObserveProof($Fixture,$Sample,$Health,[bool]$Ready) {
    $Fixture.service=Join-Path $TemporaryRoot ('projector-'+[guid]::NewGuid().ToString('N'))
    $Fixture.sid='synthetic'
    $Fixture.folder='test'
    $Fixture.build='f'*40
    $threshold=if ($Ready) { $Sample.observed-100000 } else { 0L }
    $portrait=@{version=1;boot=$Fixture.boot;close=$Fixture.close;shared_sha256=$Fixture.proof.shared_sha256
        lineage=$Fixture.proof.lineage;slots=@(1..20);days=@(1..16);deadline=$Sample.observed+900000}
    $run=@{calls=0;fault='';previous=$null}
    function Read-FundingText($Context,$Path,$Digest,$Limit) {
        Expect-Projector ($Context.sid -ceq $Fixture.sid -and !$Context.worker -and $Digest -ceq '')
        $data=if ($Path -ceq "$($Fixture.service)\status.json") { $Sample }
              elseif ($Path -ceq "$($Fixture.service)\monitor.json") { $Health }
              elseif ($Ready -and $Path -ceq "$($Fixture.service)\portrait.json") { $portrait }
              else { throw 'Unexpected projector path' }
        $text=$data | ConvertTo-Json -Compress
        Expect-Projector ($text.Length -le $Limit)
        return $text
    }
    function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
        Expect-Projector ($Ready -and $Folder -ceq $Fixture.folder -and $Role -ceq 'Observe' -and
            $Sid -ceq $Fixture.sid -and $Build -ceq $Fixture.build -and $Enabled)
        $run.calls++
        $when=$Sample.observed-1000
        $task=[pscustomobject]@{State=3;LastTaskResult=0;LastRunTime=$null;running=0}
        switch ($run.fault) {
            'failed' { $task.LastTaskResult=1 }
            'disabled' { $task.State=1 }
            'running' { $task.running=1 }
            'before' { $when=$threshold }
            'late' { $when=$Sample.observed+2001 }
            'old' { $when=$Sample.observed-90000 }
            'restarted' { if ($run.calls -eq 2) { $when++ } }
            'live-property' {
                # Both queries can return the same live COM object.
                if ($run.calls -eq 2) {
                    $run.previous.LastRunTime=$run.previous.LastRunTime.AddSeconds(1)
                    return $run.previous
                }
            }
            'new-failure' { if ($run.calls -eq 2) { $task.LastTaskResult=1 } }
        }
        $task.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($when).LocalDateTime
        $task | Add-Member ScriptMethod GetInstances { return [pscustomobject]@{Count=$this.running} }
        $run.previous=$task
        return $task
    }
    Assert-ProjectorState $Fixture $threshold
    if (!$Ready) { Expect-Projector ($run.calls -eq 0); return }
    Expect-Projector ($run.calls -eq 2)
    foreach ($fault in 'failed','disabled','running','before','late','old','restarted','live-property','new-failure') {
        $run.calls=0
        $run.fault=$fault
        Reject-Projector { Assert-ProjectorState $Fixture $threshold }
    }
    $run.fault=''
    $invalid=@{boot=$Fixture.boot+1;close='2026-12-30';lineage='d'*64;shared_sha256='e'*64
        slots=@(1..19);days=@(1..15);deadline=$Sample.observed}
    foreach ($key in $invalid.Keys) {
        $save=$portrait[$key]
        $portrait[$key]=$invalid[$key]
        Reject-Projector { Assert-ProjectorState $Fixture $threshold }
        $portrait[$key]=$save
    }
    $Health.lastModel--
    Reject-Projector { Assert-ProjectorState $Fixture $threshold }
}

function Test-RepairSequence {
    $trace=@{calls='';fault='';stamp=0L}
    function Set-ProjectorVersion($C,$Target) {
        $trace.calls+=$Target+'/'
        if ($Target -ceq 'updated') {
            if ($trace.fault -ceq 'switch') { throw 'Switch refused' }
            $trace.stamp=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
        }
    }
    function Wait-ProjectorProof($C,[long]$After) {
        $trace.calls+='proof/'
        Expect-Projector ($After -ge $trace.stamp -and $trace.stamp -gt 0)
        if ($trace.fault -ceq 'proof') { throw 'Post-switch verification failed' }
        return $trace.fault -cne 'false'
    }
    Invoke-ProjectorRepair @{}
    Expect-Projector ($trace.calls -ceq 'updated/proof/')
    foreach ($fault in 'switch','proof','false') {
        $trace.fault=$fault
        $trace.calls=''
        Reject-Projector { Invoke-ProjectorRepair @{} }
        $expected=if ($fault -ceq 'switch') { 'updated/' } else { 'updated/proof/old/' }
        Expect-Projector ($trace.calls -ceq $expected)
    }
}
Test-ProjectorSample $false
Test-ProjectorSample $true
Test-RepairSequence
Write-Output 'Held projector repair regressions passed'
