#requires -Version 5.1
# Synthetic, no scheduler, WSL, account, credential, network or installed files.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_reader\install.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_funding\install.ps1"
. "$PSScriptRoot\..\aegis_timing\install.ps1"
. "$PSScriptRoot\..\aegis_timing\worker.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\rate_install.ps1"
. "$PSScriptRoot\rate_worker.ps1"
. "$PSScriptRoot\paired_proof.ps1"
. "$PSScriptRoot\notices_proof.ps1"
. "$PSScriptRoot\spin_proof.ps1"
. "$PSScriptRoot\spin_protocol.ps1"
. "$PSScriptRoot\spin_transfer.ps1"
. "$PSScriptRoot\duplicate_protocol.ps1"
function Get-RateAdvanceSource { return "$PSScriptRoot\..\aegis_roth\advance.py" }
function Get-Credential { throw 'No prompts' }
function Expect-Spin([bool]$OK) {
    if (!$OK) { throw "Spin assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Spin([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Accepted unexpected spin outcome at line $($MyInvocation.ScriptLineNumber)"
}
function Millis-Spin([string]$Stamp) { return [datetimeoffset]::Parse($Stamp).ToUnixTimeMilliseconds() }

$pass='R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000'
foreach ($good in $pass,'C554.10','C554.39',$pass.Replace('MATCH','HELD'),
    $pass.Replace('MATCH','STEP20'),$pass.Replace('MATCH','STEP29'),
    'R554|HELD|MNEOMNEOMNE|VYFY11DDDDD|000000000001') {
    Expect-Spin ((Confirm-SpinCode $good) -ceq $good)
}
foreach ($bad in @($null,@($pass),'C553.10','C554.09','C554.40','C554.3a',($pass+[char]0),
    ($pass+[char]10),($pass+'|other'),($pass+'0'),
    $pass.Replace('FYWY','FYMM'),$pass.Replace('FYAY','FYFY'),$pass.Replace('001','101'),
    $pass.Replace('11DD','1ODD'),$pass.Replace('MATCH','STEP22').Replace('FYWY','FYVY'),
    $pass.Replace('MATCH','STEP19'),$pass.Replace('MATCH','STEP30'),$pass.Replace('MATCH','match'),
    $pass.Replace('FYWY','YYWY'),$pass.Replace('FYAY','FFAY'),$pass.Replace('11','1D'),
    $pass.Replace('DDDDM','DDDD'),$pass.Replace('DDDDM','DDDD1'),$pass.Replace('001','000'),
    $pass.Replace('001','002'))) { Reject-Spin { Confirm-SpinCode $bad } }

$refusal='R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000'
$witness=([ordered]@{
    admitted=$false;books=63;close='2026-12-31';format='aegis-held-review/1';frame='1'*64;held=$true
    lineage='a'*64;observation='3'*64;previous='2'*64;prior_shared='4'*64;receipt='5'*64
    result='R564|DUPLICATE|63|60';reviews='6'*64;shared_sha256='b'*64;supplement='7'*64;trading=$false;voters=60
}|ConvertTo-Json -Compress)
foreach ($ok in $witness,'R564|OTHER','C564.10','C564.49') {
    Expect-Spin ((Confirm-DuplicateCode $ok).Equals($ok,[StringComparison]::Ordinal))
    Reject-Spin { Confirm-SpinCode $ok }
}
foreach ($bad in @($null,@($witness),$pass,$refusal,'R564|DUPLICATE|63|60','R564|other','R564|OTHER ',
    'C564.09','C564.50','C554.20',('a'*1025),($witness+[char]0),($witness+[char]10),([string][char]0xFEFF+$witness),
    $witness.Replace('":','": '),$witness.Replace('{"admitted":false,','{"books":63,'),
    $witness.Replace('63,','64,'),$witness.Replace('60}','61}'),$witness.Replace('12-31','12-30'),
    $witness.Replace('review/1','review/2'),$witness.Replace('held":true','held":false'),
    $witness.Replace('trading":false','trading":true'),$witness.Replace('admitted":false','admitted":true'),
    $witness.Replace('R564|DUPLICATE|63|60',$refusal),$witness.Replace('a'*64,'2'*64),
    $witness.Replace('b'*64,'4'*64),$witness.Replace('a'*64,'A'*64),$witness.Replace('b'*64,'b'*63),
    $witness.Replace('}',',"extra":false}'))) { Reject-Spin { Confirm-DuplicateCode $bad } }
foreach ($digit in '1','2','3','4','5','6','7','a','b') {
    Reject-Spin { Confirm-DuplicateCode ($witness.Replace($digit*64,'0'*64)) }
}

$pairedPin='638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc'
$sidTest='S-1-5-21-11-22-33-1001'
$held='R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other'
$time554=Millis-Spin '2027-01-01T17:00:00Z'
$latest554=Millis-Spin '2027-01-01T18:22:00Z'
$si=Get-RateStartInfo $latest554 -Replay -Notices -Spin -Duplicate
Expect-Spin ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth564' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth564\duplicate.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_DUPLICATE_BEFORE'] -ceq [string]$latest554)
Reject-Spin { Get-RateStartInfo $latest554 -Replay -Notices -Duplicate }
Reject-Spin { Get-RateFiles -Replay -Spin -Duplicate }
Reject-Spin { . "$PSScriptRoot\rate_task.ps1" -Replay -Notices -Duplicate }
$si=Get-RateStartInfo $latest554 -Replay -Notices -Spin
Expect-Spin ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth554' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth554\spin.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_SPIN_BEFORE'] -ceq [string]$latest554)
& {
    # Alias takes precedence over the real scheduler helper reloaded by the installer.
    function Get-SpinTestScheduler { return 'offline' }
    Set-Alias -Name Get-AegisRecoveryScheduler -Value Get-SpinTestScheduler -Scope Local
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        Expect-Spin ($Scheduler -ceq 'offline' -and $CheckOnly -and $Check.completedManifest -ceq $pairedPin -and
            $Check.noticeManifest -ceq ('a'*64) -and $Check.noticeProgram -ceq 'C:\ProgramData\AegisMaxRoth553' -and
            $Check.pairedProgram -ceq 'C:\ProgramData\AegisMaxRoth548' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.54 Roth Spin Review' -and
            (Get-RothCaptureProgram) -ceq 'C:\ProgramData\AegisMaxRoth554')
        return 'checked'
    }
    Reject-Spin { Invoke-RothSpinInstall ('b'*40) $sidTest ('e'*64) ('e'*64) ('a'*64) -CheckOnly }
    Reject-Spin { Invoke-RothSpinInstall ('b'*40) $sidTest ('e'*64) $pairedPin ('a'*63) -CheckOnly }
    $result=Invoke-RothSpinInstall ('b'*40) $sidTest ('e'*64) $pairedPin ('a'*64) -CheckOnly
    Expect-Spin ($result -ceq 'checked')
    $noticePin='9ba3b2edbdd244b88e6e5b84dd13518b7a005428cab94aa8ec41f04a75ef1a41'
    $entries564=@{calls=0}
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        $entries564.calls++
        Expect-Spin ($Scheduler -ceq 'offline' -and $CheckOnly -and $Check.completedManifest -ceq $pairedPin -and
            $Check.noticeManifest -ceq $noticePin -and $Check.spinManifest -ceq ('d'*64) -and
            $Check.spinProgram -ceq 'C:\ProgramData\AegisMaxRoth554' -and
            $Check.spinPrivate -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth554' -and
            $Check.private -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth564' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.64 Roth Duplicate Review' -and
            (Get-RothCaptureProgram) -ceq 'C:\ProgramData\AegisMaxRoth564')
        return 'checked'
    }
    Reject-Spin { Invoke-RothDuplicateInstall ('b'*40) $sidTest ('e'*64) ('c'*64) $noticePin ('d'*64) -CheckOnly }
    Reject-Spin { Invoke-RothDuplicateInstall ('b'*40) $sidTest ('e'*64) $pairedPin ('c'*64) ('d'*64) -CheckOnly }
    Reject-Spin { Invoke-RothDuplicateInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin ('d'*63) -CheckOnly }
    $result=Invoke-RothDuplicateInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin ('d'*64) -CheckOnly
    Expect-Spin ($result -ceq 'checked' -and $entries564.calls -eq 1)
}
# Independent compact map digest of the LF Git blobs in 5.53 package order.
Expect-Spin ((Get-RateDigest ((Get-RothNoticePins)|ConvertTo-Json -Compress)) -ceq
    'dba9154f09a79ab2aba2f6e6b81170f4ffc30f692db4d4c8050dcdc081538020')
Expect-Spin ((Get-RateDigest ((Get-RothSpinPins)|ConvertTo-Json -Compress)) -ceq
    '20663a8fc9f7f286d6825d64df2ee89a9b3c94d25aaf8b2902b5fa567b3879d5')
$parent554=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath.TrimEnd('\')
$sandbox554=Join-Path $parent554 ('spin554-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $sandbox554
try {
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Spin ($Sid -ceq $sidTest -and ($Path -ceq $sandbox554 -or
            $Path.StartsWith(($sandbox554+'\'),[StringComparison]::Ordinal)))
        Assert-AegisRegular $Path $Directory
    }
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
    function Assert-AegisPrivate($Path) {
        Expect-Spin ($Path -ceq $sandbox554 -or $Path.StartsWith(($sandbox554+'\'),[StringComparison]::Ordinal))
    }
    function Get-RothReaderClock { return $time554 }
    $seed=[ordered]@{close='2026-12-30';shared_sha256='1'*64;lineage='2'*64}
    $current=([ordered]@{source='seed';result=[ordered]@{close=$seed.close;next='2026-12-31'
        shared_sha256=$seed.shared_sha256;lineage=$seed.lineage;status='verified';recovery_hold=$true;trading_enabled=$false}} |
        ConvertTo-Json -Compress)
    $engineTest='d'*32
    $slot=[ordered]@{slot='evening';started='2027-01-01T01:10:01.0000000Z';run=$engineTest
        verified='2027-01-01T01:11:00.0000000Z';close=$seed.close;source='seed';probe=$false
        shared_sha256=$seed.shared_sha256;lineage=$seed.lineage;held=$true;trading=$false
        checkpoint_sha256=Get-RateDigest 'synthetic checkpoint'}
    $priorText=$slot|ConvertTo-Json -Compress
    $slot.slot='morning'
    $slot.started='2027-01-01T16:20:00.0000000Z'
    $slot.verified='2027-01-01T16:21:00.0000000Z'
    $active=$slot|ConvertTo-Json -Compress
    $oldSelection=Get-RateDigest "$current|$priorText"
    $newSelection=Get-RateDigest "$current|$active"
    [IO.File]::WriteAllText("$sandbox554\current.json",$current)
    [IO.File]::WriteAllText("$sandbox554\published.json",$active)
    [IO.File]::WriteAllText("$sandbox554\evening-$('c'*32).json",$priorText)
    [IO.File]::WriteAllText("$sandbox554\morning-$('d'*32).json",$active)
    [IO.File]::WriteAllText("$sandbox554\$($seed.shared_sha256).checkpoint.json",'synthetic checkpoint')
    $evidence=[ordered]@{review='1'*64;reviewRun='4'*32;replay='2'*64;replayRun='5'*32
        diagnostic='4'*64;diagnosticRun='6'*32;paired=$pairedPin;pairedRun='7'*32;historicalSelection=$oldSelection}
    $plan=@{build='a'*40;sid=$sidTest;run='9'*32;prior='b'*32;ops='c'*64;engine=$engineTest
        boot=([datetimeoffset]::Parse('2026-12-31T01:00:00Z')).UtcDateTime.Ticks;latest=$latest554
        modules=[ordered]@{'pipe.mjs'='F'*64};selection=$newSelection;receipt='a'*64;capture='b'*64;claim='3'*32
        reviewProgram='a';replayProgram='b';diagnosticProgram='c';pairedProgram='d';completedManifest=$pairedPin
        reviewPrivate='e';replayPrivate='f';diagnosticPrivate='g';pairedPrivate='h';service=$sandbox554
        noticeProgram="$sandbox554\prior";noticePrivate="$sandbox554\result";seed=$seed}
    foreach ($key in $evidence.Keys) { $plan[$key]=$evidence[$key] }
    # Use a fresh disposable 553 manifest. Earlier releases are independently
    # exercised by test_notices_proof.ps1. Keep real slot and 553 file reads.
    $tracker=@{calls=0;checks=0;mode=''}
    function Confirm-RothNoticesProof($Check,$CompletedManifest,[switch]$Worker,$Notice) {
        Expect-Spin ($CompletedManifest -ceq $pairedPin)
        Assert-NoticesSlots $Check $oldSelection $Notice
        if ($Worker) { $tracker.checks++ }
        return $evidence
    }
    function Stage-SpinFixture($Folder,$Payload) {
        $null=New-Item -ItemType Directory -Path $Folder
        foreach ($name in $Payload.Keys) { [IO.File]::WriteAllBytes("$Folder\$name",$Payload[$name]) }
    }
    $previous=$plan.Clone()
    $previous.run='8'*32
    $previous.latest=Millis-Spin '2027-01-01T15:55:00Z'
    $previous.selection=$oldSelection
    $previous.build='3a0d3b9ba35434953f4d0341bb9ae612ea261ae0'
    $oldBytes=New-RothRatePackage $previous
    Stage-SpinFixture $plan.noticeProgram $oldBytes
    $null=New-Item -ItemType Directory -Path $plan.noticePrivate
    [IO.File]::WriteAllText("$sandbox554\result\notice.claim",$previous.run)
    [IO.File]::WriteAllText("$sandbox554\result\notice.code",$held)
    $plan.noticeManifest=$previous.pin
    Reject-Spin { Confirm-RothSpinProof $plan $pairedPin $previous.pin }
    $fixturePins=(Read-RatePackage $plan.noticeProgram $previous.pin -Replay -Notices).files
    function Get-RothNoticePins {
        $pins=[ordered]@{}
        foreach ($property in $fixturePins.PSObject.Properties) { $pins[$property.Name]=$property.Value }
        return $pins
    }
    Reject-Spin { Confirm-RothSpinProof $plan $pairedPin $previous.pin -Worker }
    Confirm-RothSpinProof $plan $pairedPin $previous.pin
    Expect-Spin ($plan.noticeRun -ceq $previous.run -and $plan.noticeSelection -ceq $oldSelection -and
        $plan.notice -ceq $previous.pin)
    foreach ($field in 'notice','noticeRun','noticeSelection','boot','engine','run','receipt','selection','latest') {
        $fault=$plan.Clone()
        $fault[$field]=switch ($field) {
            'boot' { $plan.boot+1 }
            'latest' { $previous.latest-1 }
            'run' { $previous.run }
            default { $plan[$field]+[char]0 }
        }
        Reject-Spin { Confirm-RothSpinProof $fault $pairedPin $previous.pin }
    }
    foreach ($file in 'result\notice.claim','result\notice.code','prior\release.json','prior\notices.mjs') {
        $path="$sandbox554\$file"
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,'x')
        Reject-Spin { Confirm-RothSpinProof $plan $pairedPin $previous.pin }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    # Even a rehashed prior manifest cannot claim today's newer receipt.
    $wrong=$previous.Clone()
    $wrong.selection=$newSelection
    $other=New-RothRatePackage $wrong
    $unbound=$plan.Clone()
    foreach ($key in 'notice','noticeRun','noticeSelection') { $unbound.Remove($key) }
    [IO.File]::WriteAllBytes("$sandbox554\prior\release.json",$other['release.json'])
    Reject-Spin { Confirm-RothSpinProof $unbound $pairedPin $wrong.pin }
    [IO.File]::WriteAllBytes("$sandbox554\prior\release.json",$oldBytes['release.json'])

    $plan.build='3e45c824bd2cf8fec199d6b5c992ef16a6b965bc'
    $bytes=New-RothRatePackage $plan
    $target="$sandbox554\program"
    Stage-SpinFixture $target $bytes
    $p=Read-RatePackage $target $plan.pin -Replay -Notices -Spin
    Expect-Spin ($bytes.Count -eq 23 -and $p.notice -ceq $previous.pin -and $p.noticeRun -ceq $previous.run -and
        $p.noticeSelection -ceq $oldSelection -and $p.historicalSelection -ceq $oldSelection -and $p.selection -ceq $newSelection)
    Reject-Spin { Read-RatePackage $target $plan.pin -Replay -Notices }
    Reject-Spin { Read-RatePackage $target $plan.pin -Replay -Spin }
    foreach ($leaf in 'spin.mjs','spin.py','spin_protocol.ps1','spin_proof.ps1') {
        [IO.File]::AppendAllText("$target\$leaf",'x')
        Reject-Spin { Read-RatePackage $target $plan.pin -Replay -Notices -Spin }
        [IO.File]::WriteAllBytes("$target\$leaf",$bytes[$leaf])
    }
    function Assert-RateObservation {}
    function Assert-RateCustody {}
    function Read-RothOpsPin {}
    function Assert-RothOpsAccess {}
    function Confirm-CaptureSelection { return "$current|$active" }
    function Invoke-RateNode($Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin) {
        Expect-Spin ($Replay -and $Notices -and $Spin -and $Latest -eq $plan.latest -and
            [IO.File]::ReadAllText("$($ctx.private)\spin.claim") -ceq $plan.run)
        $tracker.calls++
        if ($tracker.mode -ceq 'lost') { throw 'No response' }
        if ($tracker.mode -ceq 'changed') { [IO.File]::WriteAllText("$sandbox554\result\notice.code",'C553.24') }
        if ($tracker.mode -ceq 'wrong') { return $held }
        return $pass
    }
    [IO.File]::WriteAllText("$sandbox554\writer.lock",'lock')
    [IO.File]::WriteAllText("$sandbox554\status.json",'test')
    foreach ($mode in 'lost','wrong','ok','changed') {
        $tracker.mode=$mode
        $tracker.checks=0
        $tracker.calls=0
        $plan.private="$sandbox554\$mode"
        $null=New-Item -ItemType Directory -Path $plan.private
        $ctx=$plan.Clone()
        $ctx.root=$target
        $ctx.package=$p
        $ctx.digest=$plan.pin
        $ctx.config=@{seed=$seed}
        $ctx.bases=@{ops='ops'}
        $ctx.evidence='evidence'
        $ctx.program='capture'
        if ($mode -ceq 'ok') {
            Invoke-RateReview $ctx
            Expect-Spin ((Read-RateResult $plan) -ceq $pass -and $tracker.checks -eq 2)
        } else {
            Reject-Spin { Invoke-RateReview $ctx }
            Expect-Spin (!(Test-Path -LiteralPath "$($ctx.private)\spin.code"))
        }
        Reject-Spin { Invoke-RateReview $ctx }
        Expect-Spin ($tracker.calls -eq 1)
    }

    # Reuse the disposable successful job. Independently supply the compact
    # completion, as the 5.54 release itself contained no result.
    [IO.File]::WriteAllText("$sandbox554\result\notice.code",$held)
    $fresh=$plan.Clone()
    $fresh.run='a'*32
    $fresh.program='capture'
    $fresh.evidence='evidence'
    $fresh.spinProgram=$target
    $fresh.spinPrivate="$sandbox554\ok"
    $fresh.latest=Millis-Spin '2027-01-01T20:00:00Z'
    $done='{"held":true,"trading":false,"bound":false,"code":"'+$pass+'"}'
    $raw=[Text.Encoding]::ASCII.GetBytes($done)
    $digest=Get-RothFundingDigest $raw
    $tracker.captures=0
    function Assert-RateCustody($Program,$Evidence,$Record,$Seed) {
        Expect-Spin ($Program -ceq 'capture' -and $Evidence -ceq 'evidence' -and
            $Record.capture -ceq $plan.capture -and $Seed.close -ceq '2026-12-30')
        $tracker.captures++
    }
    function Test-Transfer($Context,[switch]$Worker) {
        return Confirm-RothSpinTransferProof $Context $pairedPin $previous.pin $plan.pin $raw $digest -Worker:$Worker
    }
    Reject-Spin { Test-Transfer $fresh }
    Expect-Spin (!$fresh.ContainsKey('spin'))
    # This fixture uses the current source files. Historical pin order and
    # values were independently verified above before replacing this map.
    function Get-RothSpinPins { return $p.files }
    Reject-Spin { Test-Transfer $fresh -Worker }
    $transfer=$fresh.Clone()
    $tracker.captures=0
    $proof=Test-Transfer $transfer
    Expect-Spin (($proof.Keys -join ',') -ceq 'spin,spinRun,spinSelection,spinCompletion,result' -and
        $proof.spin -ceq $plan.pin -and $proof.spinRun -ceq $plan.run -and $proof.spinSelection -ceq $newSelection -and
        $proof.spinCompletion -ceq $digest -and $proof.result -ceq $pass)
    Expect-Spin ((Test-Transfer $transfer -Worker).result -ceq $pass -and $tracker.captures -eq 2)
    foreach ($field in $proof.Keys) {
        $fault=$transfer.Clone()
        $fault[$field]+=[char]0
        Reject-Spin { Test-Transfer $fault }
        $fault.Remove($field)
        Reject-Spin { Test-Transfer $fault -Worker }
    }
    foreach ($field in 'notice','noticeRun','noticeSelection','boot','engine','capture','receipt','selection','latest') {
        $fault=$fresh.Clone()
        $fault[$field]=switch ($field) {
            'boot' { $plan.boot+1 }
            'latest' { $plan.latest-1 }
            default { $plan[$field]+[char]0 }
        }
        Reject-Spin { Test-Transfer $fault }
    }
    foreach ($field in 'run','prior','claim','reviewRun','replayRun','diagnosticRun','pairedRun','noticeRun') {
        $fault=$fresh.Clone()
        $fault.run=$plan[$field]
        Reject-Spin { Test-Transfer $fault }
    }
    Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin ('b'*64) $raw $digest }
    Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $plan.pin $raw ('b'*64) }
    Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $plan.pin $done $digest }
    Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $plan.pin $raw $digest 'extra' }
    foreach ($bad in ($done+[char]0),($done+[char]10),$done.Replace('true','false'),$done.Replace('false','true'),
            $done.Replace('"code"','"extra":0,"code"'),$done.Replace('FYWY','FYVY'),$done.Replace('001','101')) {
        $badBytes=[Text.Encoding]::ASCII.GetBytes($bad)
        Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $plan.pin $badBytes (Get-RothFundingDigest $badBytes) }
    }
    foreach ($bad in 'C554.29',$pass.Replace('MATCH','HELD'),$pass.Replace('MATCH','STEP22'),
            $pass.Replace('001','101'),'R548.ONE.63.60') {
        [IO.File]::WriteAllText("$sandbox554\ok\spin.code",$bad)
        $badBytes=[Text.Encoding]::ASCII.GetBytes($done.Replace($pass,$bad))
        Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $plan.pin $badBytes (Get-RothFundingDigest $badBytes) }
    }
    # Even a well-formed alternative cannot replace a witnessed result.
    [IO.File]::WriteAllText("$sandbox554\ok\spin.code",$pass.Replace('DDDDM','DDDDN'))
    Reject-Spin { Test-Transfer $fresh }
    [IO.File]::WriteAllText("$sandbox554\ok\spin.code",$pass)
    foreach ($file in 'ok\spin.claim','ok\spin.code','program\release.json','program\spin.py','result\notice.code') {
        $path="$sandbox554\$file"
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,'x')
        Reject-Spin { Test-Transfer $transfer -Worker }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    # An independently rehashed release cannot choose 5.53's older slot or
    # predate the notice comparison. Keep all other evidence unchanged.
    foreach ($bad in 'slot','deadline','build') {
        $wrong=$plan.Clone()
        switch ($bad) {
            'slot' { $wrong.selection=$oldSelection }
            'deadline' { $wrong.latest=$previous.latest-1; $wrong.selection=$oldSelection }
            'build' { $wrong.build='a'*40 }
        }
        $other=New-RothRatePackage $wrong
        [IO.File]::WriteAllBytes("$target\release.json",$other['release.json'])
        Reject-Spin { Confirm-RothSpinTransferProof $fresh $pairedPin $previous.pin $wrong.pin $raw $digest }
    }
    [IO.File]::WriteAllBytes("$target\release.json",$bytes['release.json'])
    Expect-Spin ((Test-Transfer $transfer).result -ceq $pass)

    # Only the exact historical HELD result qualifies for the new operation.
    # It never qualifies for the earlier MATCH-only transfer, even when hashed.
    & {
        $candidate=$fresh.Clone()
        $candidate.spinManifest=$plan.pin
        $candidate.build='f'*40
        $statusPath="$sandbox554\ok\spin.code"
        function Test-Duplicate($Context,[switch]$Worker) {
            return Confirm-RothDuplicateProof $Context $pairedPin $previous.pin $plan.pin -Worker:$Worker
        }
        foreach ($bad in $pass,'C554.20',$refusal.Replace('FYFO','FYFY'),$refusal.Replace('0011','0010')) {
            [IO.File]::WriteAllText($statusPath,$bad)
            Reject-Spin { Test-Duplicate $candidate }
            Expect-Spin (!$candidate.ContainsKey('spin'))
        }
        [IO.File]::WriteAllText($statusPath,$refusal)
        $postflight=[Text.Encoding]::ASCII.GetBytes($done.Replace($pass,$refusal))
        $postflightPin=Get-RothFundingDigest $postflight
        Reject-Spin { Confirm-RothSpinTransferProof $candidate $pairedPin $previous.pin $plan.pin $postflight $postflightPin }
        Reject-Spin { Test-Duplicate $candidate -Worker }
        $proof564=Test-Duplicate $candidate
        Expect-Spin ($proof564.spinCompletion -ceq $postflightPin -and $proof564.result -ceq $refusal -and
            $proof564.spin -ceq $plan.pin -and $proof564.spinRun -ceq $plan.run -and
            $proof564.spinSelection -ceq $newSelection -and (Test-Duplicate $candidate -Worker).result -ceq $refusal)
        foreach ($name in $proof564.Keys) {
            $fault=$candidate.Clone()
            $fault[$name]+=[char]0
            Reject-Spin { Test-Duplicate $fault -Worker }
        }

        $root564="$sandbox554\release564"
        $payload564=New-RothRatePackage $candidate
        Stage-SpinFixture $root564 $payload564
        $pkg564=Read-RatePackage $root564 $candidate.pin -Replay -Notices -Spin -Duplicate
        Expect-Spin ($payload564.Count -eq 26 -and $pkg564.spinCompletion -ceq $postflightPin -and
            $pkg564.result -ceq $refusal -and $pkg564.spin -ceq $plan.pin)
        Reject-Spin { Read-RatePackage $root564 $candidate.pin -Replay -Notices -Spin }
        Reject-Spin { Read-RatePackage $target $plan.pin -Replay -Notices -Spin -Duplicate }
        foreach ($leaf in 'spin_transfer.ps1','duplicate_protocol.ps1','duplicate.mjs') {
            [IO.File]::AppendAllText("$root564\$leaf",'x')
            Reject-Spin { Read-RatePackage $root564 $candidate.pin -Replay -Notices -Spin -Duplicate }
            [IO.File]::WriteAllBytes("$root564\$leaf",$payload564[$leaf])
        }
        foreach ($name in 'spinRun','spinCompletion','spin','spinSelection','result') {
            $bad=$candidate.Clone()
            $bad[$name]=switch ($name) {
                'spinRun' { $candidate.noticeRun }
                'spinCompletion' { 'a'*64 }
                'result' { $pass }
                default { 'd'*63 }
            }
            $changed=New-RothRatePackage $bad
            [IO.File]::WriteAllBytes("$root564\release.json",$changed['release.json'])
            Reject-Spin { Read-RatePackage $root564 $bad.pin -Replay -Notices -Spin -Duplicate }
        }
        [IO.File]::WriteAllBytes("$root564\release.json",$payload564['release.json'])
        function Invoke-RateNode($Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate) {
            $tracker.calls++
            $claim="$($ctx.private)\duplicate.claim"
            Expect-Spin ($Replay -and $Notices -and $Spin -and $Duplicate -and $Latest -eq $candidate.latest -and
                [IO.File]::ReadAllText($claim) -ceq $candidate.run -and
                @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 1)
            switch ($tracker.mode) {
                'interrupt' { throw 'Unconfirmed' }
                'changed' { [IO.File]::WriteAllText($statusPath,$pass) }
                'claim' { [IO.File]::WriteAllText($claim,'f'*32) }
                'wrong' { return $refusal }
                'other' { return 'R564|OTHER' }
                'error' { return 'C564.29' }
            }
            return $witness
        }
        foreach ($mode in 'ok','other','error','interrupt','wrong','claim','changed','expired') {
            $tracker.mode=$mode
            $tracker.calls=0
            $tracker.captures=0
            $ctx=$candidate.Clone()
            $ctx.root=$root564
            $ctx.package=$pkg564
            $ctx.digest=$candidate.pin
            $ctx.config=@{seed=$seed}
            $ctx.bases=@{ops='ops'}
            $ctx.private="$sandbox554\duplicate-$mode"
            $null=New-Item -ItemType Directory -Path $ctx.private
            if ($mode -ceq 'expired') { $time554=$candidate.latest }
            if ($mode -in 'ok','other','error') {
                Invoke-RateReview $ctx
                $expected=switch ($mode) { 'ok' { $witness } 'other' { 'R564|OTHER' } 'error' { 'C564.29' } }
                Expect-Spin ((Read-RateResult $ctx) -ceq $expected -and $tracker.captures -eq 2)
            } else {
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin (!(Test-Path -LiteralPath "$($ctx.private)\duplicate.code"))
            }
            [IO.File]::WriteAllText($statusPath,$refusal)
            if ($mode -ceq 'expired') {
                Expect-Spin ($tracker.calls -eq 0 -and @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 0)
            } else {
                Expect-Spin (Test-Path -LiteralPath "$($ctx.private)\duplicate.claim")
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin ($tracker.calls -eq 1)
            }
        }
        [IO.File]::WriteAllText($statusPath,$pass)
    }

    # A later active receipt does not move either comparison to a new slot.
    $time554=Millis-Spin '2027-01-02T01:40:00Z'
    $slot.slot='evening'
    $slot.started='2027-01-02T01:10:00.0000000Z'
    $slot.verified='2027-01-02T01:11:00.0000000Z'
    $evening=$slot|ConvertTo-Json -Compress
    [IO.File]::WriteAllText("$sandbox554\published.json",$evening)
    [IO.File]::WriteAllText("$sandbox554\evening-$('e'*32).json",$evening)
    Reject-Spin { Test-Transfer $transfer -Worker }
    $later=$fresh.Clone()
    $later.latest=Millis-Spin '2027-01-02T02:00:00Z'
    $later.selection=Get-RateDigest "$current|$evening"
    $proof=Test-Transfer $later
    Expect-Spin ($proof.spinSelection -ceq $newSelection -and $later.noticeSelection -ceq $oldSelection)
    [IO.File]::AppendAllText("$sandbox554\morning-$('d'*32).json",' ')
    Reject-Spin { Test-Transfer $later -Worker }
} finally {
    $full=(Resolve-Path -LiteralPath $sandbox554).ProviderPath
    if ($full -ceq $sandbox554 -and [IO.Path]::GetDirectoryName($full) -ceq $parent554 -and
        [IO.Path]::GetFileName($full) -cmatch '\Aspin554-[a-f0-9]{32}\z' -and
        !((Get-Item -LiteralPath $full).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}
'PASS 554 private evidence, custody refresh, one-use job and response checks, 560 transfer proof, 564 duplicate review'
