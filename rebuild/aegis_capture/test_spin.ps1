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
. "$PSScriptRoot\inventory_protocol.ps1"
. "$PSScriptRoot\watch_protocol.ps1"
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

$report565='R565|27|00000010010001000000000000000000'
foreach ($ok in $report565,('R565|21|'+'1'*32),('R565|29|'+'0'*8+'1'+'0'*23),'C565.10','C565.49') {
    Expect-Spin ((Confirm-InventoryCode $ok).Equals($ok,[StringComparison]::Ordinal))
    Reject-Spin { Confirm-DuplicateCode $ok }
}
foreach ($bad in @($null,@($report565),$witness,$refusal,'C564.32','R564|OTHER','C565.09','C565.50','C565.2a',
    ('R565|21|'+'0'*32),('R565|20|'+'1'*32),('R565|30|'+'0'*9+'1'+'0'*22),
    ($report565+'0'),($report565+[char]10),([string][char]0xFEFF+$report565),$report565.Substring(0,39),
    $report565.Replace('27','26'),$report565.Replace('27','28'),$report565.Replace('27','24'),
    $report565.Replace('R565','r565'),$report565.Replace('00','02'))) {
    Reject-Spin { Confirm-InventoryCode $bad }
}
$fixed565=Get-RothInventoryPins
Expect-Spin ($fixed565.duplicate -ceq '81cb8bb402be2ffab9179610084c75dae3483d6d9c38a3f0023bdb2fae023e87' -and
    $fixed565.spin -ceq '3b05153dcfba583b90b4b5b2fe8ceb63ecb8f85d34c65a900fe720d4a41e9f87')
$fixed567=Get-RothWatchPins
$verified565='R565|23|00100000011000000001000000000000'
Expect-Spin ($fixed567.inventory -ceq '8fc85cdf3cdba749da954a03dff5956d0cf56ab387dd3e2299dd29cf73354889' -and
    $fixed567.completion -ceq (Get-RateDigest ('{"held":true,"trading":false,"bound":false,"code":"'+$verified565+'"}')))
$watchEvidence=$witness.Replace('R564|DUPLICATE|63|60','R567|WATCH|63|60')
foreach ($ok in $watchEvidence,'C567.10','C567.49') {
    Expect-Spin ((Confirm-WatchCode $ok).Equals($ok,[StringComparison]::Ordinal))
    Reject-Spin { Confirm-DuplicateCode $ok }
    Reject-Spin { Confirm-InventoryCode $ok }
}
foreach ($bad in @($null,@($watchEvidence),$verified565,$witness,$refusal,'R567|WATCH|63|60','R567|OTHER',
    'C567.09','C567.50','C567.1a','C565.20',('a'*1025),($watchEvidence+[char]0),($watchEvidence+[char]10),
    ([string][char]0xFEFF+$watchEvidence),$watchEvidence.Replace('":','": '),$watchEvidence.Replace('63,','64,'),
    $watchEvidence.Replace('60}','61}'),$watchEvidence.Replace('12-31','12-30'),$watchEvidence.Replace('review/1','review/2'),
    $watchEvidence.Replace('held":true','held":false'),$watchEvidence.Replace('trading":false','trading":true'),
    $watchEvidence.Replace('admitted":false','admitted":true'),$watchEvidence.Replace('a'*64,'2'*64),
    $watchEvidence.Replace('b'*64,'4'*64),$watchEvidence.Replace('}',',"extra":false}'))) {
    Reject-Spin { Confirm-WatchCode $bad }
}
foreach ($digit in '1','2','3','4','5','6','7','a','b') {
    Reject-Spin { Confirm-WatchCode ($watchEvidence.Replace($digit*64,'0'*64)) }
}

$pairedPin='638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc'
$sidTest='S-1-5-21-11-22-33-1001'
$held='R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other'
$time554=Millis-Spin '2027-01-01T17:00:00Z'
$latest554=Millis-Spin '2027-01-01T18:22:00Z'
$si=Get-RateStartInfo $latest554 -Replay -Notices -Spin -Duplicate -Inventory -Watch
Expect-Spin ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth567' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth567\watch.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_WATCH_BEFORE'] -ceq [string]$latest554)
foreach ($field in 'Replay','Notices','Spin','Duplicate','Inventory') {
    $mode567=@{Watch=$true;Inventory=$true;Duplicate=$true;Spin=$true;Notices=$true;Replay=$true}
    $mode567.Remove($field)
    Reject-Spin { Get-RateStartInfo $latest554 @mode567 }
    Reject-Spin { Get-RateFiles @mode567 }
    Reject-Spin { . "$PSScriptRoot\rate_task.ps1" @mode567 }
}
$si=Get-RateStartInfo $latest554 -Replay -Notices -Spin -Duplicate -Inventory
Expect-Spin ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth565' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth565\inventory.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_INVENTORY_BEFORE'] -ceq [string]$latest554)
Reject-Spin { Get-RateStartInfo $latest554 -Replay -Notices -Spin -Inventory }
Reject-Spin { Get-RateFiles -Replay -Notices -Spin -Inventory }
Reject-Spin { . "$PSScriptRoot\rate_task.ps1" -Replay -Notices -Spin -Inventory }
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
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        $entries564.calls++
        Expect-Spin ($Scheduler -ceq 'offline' -and $CheckOnly -and $Check.completedManifest -ceq $pairedPin -and
            $Check.noticeManifest -ceq $noticePin -and $Check.spinManifest -ceq $fixed565.spin -and
            $Check.duplicateProgram -ceq 'C:\ProgramData\AegisMaxRoth564' -and
            $Check.duplicatePrivate -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth564' -and
            $Check.private -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth565' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.65 Roth Identity Inventory' -and
            (Get-RothCaptureProgram) -ceq 'C:\ProgramData\AegisMaxRoth565')
        return 'checked'
    }
    Reject-Spin { Invoke-RothInventoryInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin ('d'*64) -CheckOnly }
    $result=Invoke-RothInventoryInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin $fixed565.spin -CheckOnly
    Expect-Spin ($result -ceq 'checked' -and $entries564.calls -eq 2)
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        $entries564.calls++
        Expect-Spin ($Scheduler -ceq 'offline' -and $CheckOnly -and $Check.completedManifest -ceq $pairedPin -and
            $Check.noticeManifest -ceq $noticePin -and $Check.spinManifest -ceq $fixed565.spin -and
            $Check.inventoryProgram -ceq 'C:\ProgramData\AegisMaxRoth565' -and
            $Check.inventoryPrivate -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth565' -and
            $Check.private -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth567' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.67 Roth Watch Review' -and
            (Get-RothCaptureProgram) -ceq 'C:\ProgramData\AegisMaxRoth567')
        return 'checked'
    }
    Reject-Spin { Invoke-RothWatchInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin ('d'*64) -CheckOnly }
    Reject-Spin { Invoke-RothWatchInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin $fixed565.spin -PrepareMarketLab }
    $result=Invoke-RothWatchInstall ('b'*40) $sidTest ('e'*64) $pairedPin $noticePin $fixed565.spin -CheckOnly
    Expect-Spin ($result -ceq 'checked' -and $entries564.calls -eq 3)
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

    function Set-SpinEveningReceipt {
        $slot.slot='evening'
        $slot.started='2027-01-02T01:10:00.0000000Z'
        $slot.verified='2027-01-02T01:11:00.0000000Z'
        $evening=$slot|ConvertTo-Json -Compress
        [IO.File]::WriteAllText("$sandbox554\published.json",$evening)
        [IO.File]::WriteAllText("$sandbox554\evening-$('e'*32).json",$evening)
        return Get-RateDigest "$current|$evening"
    }
    # Only the exact historical HELD result qualifies for the new operation.
    # It never qualifies for the earlier MATCH-only transfer, even when hashed.
    & {
        $candidate=$fresh.Clone()
        $candidate.spinManifest=$plan.pin
        $candidate.build='6bf53aa9c051fb2705ecb562a8edf4ca5fdf69c6'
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
        # 5.65 accepts only the pinned job's identity refusal. Exercise the
        # complete preceding chain with the disposable 5.64 package above.
        $time554=Millis-Spin '2027-01-01T19:00:00Z'
        $job565=$fresh.Clone()
        $job565.build='f5d457ef105ea9ec30be1e938ca2352e09c287c7'
        $job565.spinManifest=$plan.pin
        $job565.run='e'*32
        $job565.latest=Millis-Spin '2027-01-01T21:00:00Z'
        $job565.duplicateProgram=$root564
        $job565.duplicatePrivate="$sandbox554\prior564"
        $null=New-Item -ItemType Directory -Path $job565.duplicatePrivate
        $claim564="$($job565.duplicatePrivate)\duplicate.claim"
        $code564="$($job565.duplicatePrivate)\duplicate.code"
        [IO.File]::WriteAllText($claim564,$candidate.run)
        [IO.File]::WriteAllText($code564,'C564.32')
        function Test-InventoryProof($Context,[switch]$Worker) {
            return Confirm-RothInventoryProof $Context $pairedPin $previous.pin $plan.pin -Worker:$Worker
        }
        Reject-Spin { Test-InventoryProof $job565 }
        $anchors565=@{spin=$plan.pin;duplicate=$candidate.pin}
        function Get-RothInventoryPins { return $anchors565 }
        Reject-Spin { Test-InventoryProof $job565 -Worker }
        foreach ($bad in 'C564.31','C564.33','R564|OTHER',$witness,('C564.32'+[char]10)) {
            [IO.File]::WriteAllText($code564,$bad)
            Reject-Spin { Test-InventoryProof $job565 }
        }
        [IO.File]::WriteAllText($code564,'C564.32')
        Expect-Spin (!$job565.ContainsKey('spin') -and (Test-InventoryProof $job565).result -ceq $refusal -and
            $job565.spin -ceq $plan.pin -and (Test-InventoryProof $job565 -Worker).spinRun -ceq $plan.run)
        foreach ($path in $claim564,$statusPath,"$root564\release.json","$root564\duplicate.mjs") {
            $saved=[IO.File]::ReadAllBytes($path)
            [IO.File]::AppendAllText($path,'x')
            Reject-Spin { Test-InventoryProof $job565 -Worker }
            [IO.File]::WriteAllBytes($path,$saved)
        }
        $fault=$job565.Clone()
        $fault.run=$candidate.run
        Reject-Spin { Test-InventoryProof $fault }
        # Even a freshly authenticated prior manifest must bind the same
        # receipt window, unique chain, engine, owner, files and boot.
        foreach ($name in 'build','boot','sid','engine','latest','early','selection','receipt','modules','spinRun') {
            $bad=$candidate.Clone()
            switch ($name) {
                'build' { $bad.build='f'*40 }
                'boot' { $bad.boot++ }
                'sid' { $bad.sid+='1' }
                'engine' { $bad.engine='f'*32 }
                'latest' { $bad.latest=$job565.latest+1 }
                'early' { $bad.latest=$plan.latest-1 }
                'selection' { $bad.selection=$oldSelection }
                'receipt' { $bad.receipt='e'*64 }
                'modules' { $bad.modules=[ordered]@{'pipe.mjs'='A'*64} }
                'spinRun' { $bad.spinRun='f'*32 }
            }
            $changed=New-RothRatePackage $bad
            $anchors565.duplicate=$bad.pin
            [IO.File]::WriteAllBytes("$root564\release.json",$changed['release.json'])
            Reject-Spin { Test-InventoryProof $job565 -Worker }
        }
        $anchors565.duplicate=$candidate.pin
        [IO.File]::WriteAllBytes("$root564\release.json",$payload564['release.json'])
        $root565="$sandbox554\release565"
        $payload565=New-RothRatePackage $job565
        Stage-SpinFixture $root565 $payload565
        $pkg565=Read-RatePackage $root565 $job565.pin -Replay -Notices -Spin -Duplicate -Inventory
        Expect-Spin ($payload565.Count -eq 28 -and $pkg565.result -ceq $refusal -and
            ($pkg565.PSObject.Properties.Name -join ',') -ceq ($pkg564.PSObject.Properties.Name -join ',') -and
            ($pkg565.files.PSObject.Properties.Name[-2..-1] -join ',') -ceq 'inventory.mjs,inventory_protocol.ps1')
        Reject-Spin { Read-RatePackage $root565 $job565.pin -Replay -Notices -Spin -Duplicate }
        Reject-Spin { Read-RatePackage $root564 $candidate.pin -Replay -Notices -Spin -Duplicate -Inventory }
        function Invoke-RateNode($Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory) {
            $tracker.calls++
            $claim="$($ctx.private)\inventory.claim"
            Expect-Spin ($Replay -and $Notices -and $Spin -and $Duplicate -and $Inventory -and $Latest -eq $job565.latest -and
                [IO.File]::ReadAllText($claim) -ceq $job565.run -and
                @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 1)
            switch ($tracker.mode) {
                'interrupt' { throw 'Unconfirmed' }
                'changed' { [IO.File]::WriteAllText($code564,'C564.31') }
                'claim' { [IO.File]::WriteAllText($claim,'f'*32) }
                'wrong' { return $witness }
                'error' { return 'C565.32' }
            }
            return $report565
        }
        foreach ($mode in 'ok','error','interrupt','wrong','claim','changed','expired') {
            $tracker.mode=$mode
            $tracker.calls=0
            $tracker.captures=0
            $ctx=$job565.Clone()
            $ctx.root=$root565
            $ctx.package=$pkg565
            $ctx.digest=$job565.pin
            $ctx.config=@{seed=$seed}
            $ctx.bases=@{ops='ops'}
            $ctx.private="$sandbox554\inventory-$mode"
            $null=New-Item -ItemType Directory -Path $ctx.private
            if ($mode -ceq 'expired') { $time554=$job565.latest }
            if ($mode -in 'ok','error') {
                Invoke-RateReview $ctx
                $expected=if ($mode -ceq 'ok') { $report565 } else { 'C565.32' }
                Expect-Spin ((Read-RateResult $ctx) -ceq $expected -and $tracker.captures -eq 2)
            } else {
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin (!(Test-Path -LiteralPath "$($ctx.private)\inventory.code"))
            }
            [IO.File]::WriteAllText($code564,'C564.32')
            if ($mode -ceq 'expired') {
                Expect-Spin ($tracker.calls -eq 0 -and @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 0)
            } else {
                Expect-Spin (Test-Path -LiteralPath "$($ctx.private)\inventory.claim")
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin ($tracker.calls -eq 1)
            }
        }
        # Only the exact 5.65 refusal and its independent completion qualify.
        # The prior packages stay immutable. Substitute disposable pins here.
        $time554=Millis-Spin '2027-01-01T19:00:00Z'
        $job567=$fresh.Clone()
        $job567.spinManifest=$plan.pin
        $job567.run='f'*32
        $job567.latest=Millis-Spin '2027-01-01T22:00:00Z'
        $job567.duplicateProgram=$root564
        $job567.duplicatePrivate=$job565.duplicatePrivate
        $job567.inventoryProgram=$root565
        $job567.inventoryPrivate="$sandbox554\prior565"
        $null=New-Item -ItemType Directory -Path $job567.inventoryPrivate
        $claim565="$($job567.inventoryPrivate)\inventory.claim"
        $code565="$($job567.inventoryPrivate)\inventory.code"
        [IO.File]::WriteAllText($claim565,$job565.run)
        [IO.File]::WriteAllText($code565,$verified565)
        function Test-WatchProof($Context,[switch]$Worker) {
            return Confirm-RothWatchProof $Context $pairedPin $previous.pin $plan.pin -Worker:$Worker
        }
        Reject-Spin { Test-WatchProof $job567 }
        $anchors567=$fixed567.Clone()
        $anchors567.inventory=$job565.pin
        function Get-RothWatchPins { return $anchors567 }
        Reject-Spin { Test-WatchProof $job567 -Worker }
        foreach ($bad in $report565,'C565.21',($verified565+[char]10)) {
            [IO.File]::WriteAllText($code565,$bad)
            Reject-Spin { Test-WatchProof $job567 }
        }
        [IO.File]::WriteAllText($code565,$verified565)
        $anchors567.completion='f'*64
        Reject-Spin { Test-WatchProof $job567 }
        $anchors567.completion=$fixed567.completion
        Expect-Spin (!$job567.ContainsKey('spin') -and (Test-WatchProof $job567).result -ceq $refusal -and
            (Test-WatchProof $job567 -Worker).spinRun -ceq $plan.run)
        foreach ($path in $claim565,$code564,$statusPath,"$root565\release.json","$root565\inventory.mjs") {
            $saved=[IO.File]::ReadAllBytes($path)
            [IO.File]::AppendAllText($path,'x')
            Reject-Spin { Test-WatchProof $job567 -Worker }
            [IO.File]::WriteAllBytes($path,$saved)
        }
        $fault=$job567.Clone()
        $fault.run=$job565.run
        Reject-Spin { Test-WatchProof $fault }
        foreach ($name in 'build','boot','latest','early','selection','receipt','spinRun') {
            $bad=$job565.Clone()
            switch ($name) {
                'build' { $bad.build='f'*40 }
                'boot' { $bad.boot++ }
                'latest' { $bad.latest=$job567.latest+1 }
                'early' { $bad.latest=$candidate.latest-1 }
                'selection' { $bad.selection=$oldSelection }
                'receipt' { $bad.receipt='e'*64 }
                'spinRun' { $bad.spinRun='f'*32 }
            }
            $changed=New-RothRatePackage $bad
            $anchors567.inventory=$bad.pin
            [IO.File]::WriteAllBytes("$root565\release.json",$changed['release.json'])
            Reject-Spin { Test-WatchProof $job567 -Worker }
        }
        $anchors567.inventory=$job565.pin
        [IO.File]::WriteAllBytes("$root565\release.json",$payload565['release.json'])
        $root567="$sandbox554\release567"
        $payload567=New-RothRatePackage $job567
        Stage-SpinFixture $root567 $payload567
        $pkg567=Read-RatePackage $root567 $job567.pin -Replay -Notices -Spin -Duplicate -Inventory -Watch
        Expect-Spin ($payload567.Count -eq 31 -and $pkg567.result -ceq $refusal -and
            ($pkg567.PSObject.Properties.Name -join ',') -ceq ($pkg565.PSObject.Properties.Name -join ',') -and
            ($pkg567.files.PSObject.Properties.Name[-3..-1] -join ',') -ceq 'watch.mjs,watch_protocol.ps1,watch.py')
        Reject-Spin { Read-RatePackage $root567 $job567.pin -Replay -Notices -Spin -Duplicate -Inventory }
        Reject-Spin { Read-RatePackage $root565 $job565.pin -Replay -Notices -Spin -Duplicate -Inventory -Watch }
        foreach ($leaf in 'watch.mjs','watch_protocol.ps1','watch.py') {
            [IO.File]::AppendAllText("$root567\$leaf",'x')
            Reject-Spin { Read-RatePackage $root567 $job567.pin -Replay -Notices -Spin -Duplicate -Inventory -Watch }
            [IO.File]::WriteAllBytes("$root567\$leaf",$payload567[$leaf])
        }
        function Invoke-RateNode($Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
            $tracker.calls++
            $claim="$($ctx.private)\watch.claim"
            Expect-Spin ($Replay -and $Notices -and $Spin -and $Duplicate -and $Inventory -and $Watch -and
                $Latest -eq $job567.latest -and [IO.File]::ReadAllText($claim) -ceq $job567.run -and
                @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 1)
            switch ($tracker.mode) {
                'interrupt' { throw 'Unconfirmed' }
                'changed' { [IO.File]::WriteAllText($code565,$report565) }
                'claim' { [IO.File]::WriteAllText($claim,'e'*32) }
                'wrong' { return $witness }
                'error' { return 'C567.31' }
            }
            return $watchEvidence
        }
        foreach ($mode in 'ok','error','interrupt','wrong','claim','changed','expired') {
            $tracker.mode=$mode
            $tracker.calls=0
            $tracker.captures=0
            $ctx=$job567.Clone()
            $ctx.root=$root567
            $ctx.package=$pkg567
            $ctx.digest=$job567.pin
            $ctx.config=@{seed=$seed}
            $ctx.bases=@{ops='ops'}
            $ctx.private="$sandbox554\watch-$mode"
            $null=New-Item -ItemType Directory -Path $ctx.private
            if ($mode -ceq 'expired') { $time554=$job567.latest }
            if ($mode -in 'ok','error') {
                Invoke-RateReview $ctx
                $expected=if ($mode -ceq 'ok') { $watchEvidence } else { 'C567.31' }
                Expect-Spin ((Read-RateResult $ctx) -ceq $expected -and $tracker.captures -eq 2)
            } else {
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin (!(Test-Path -LiteralPath "$($ctx.private)\watch.code"))
            }
            [IO.File]::WriteAllText($code565,$verified565)
            if ($mode -ceq 'expired') {
                Expect-Spin ($tracker.calls -eq 0 -and @(Get-ChildItem -LiteralPath $ctx.private -Force).Count -eq 0)
            } else {
                Expect-Spin (Test-Path -LiteralPath "$($ctx.private)\watch.claim")
                Reject-Spin { Invoke-RateReview $ctx }
                Expect-Spin ($tracker.calls -eq 1)
            }
        }
        # Later active receipts cannot silently move the 5.65 selection.
        $time554=Millis-Spin '2027-01-02T01:40:00Z'
        $later567=$job567.Clone()
        $later567.latest=Millis-Spin '2027-01-02T02:00:00Z'
        $later567.selection=Set-SpinEveningReceipt
        Reject-Spin { Test-WatchProof $job567 -Worker }
        Expect-Spin ((Test-WatchProof $later567).spinSelection -ceq $newSelection -and
            (Test-WatchProof $later567 -Worker).result -ceq $refusal)
        [IO.File]::WriteAllText($statusPath,$pass)
    }

    # A later active receipt does not move either comparison to a new slot.
    $time554=Millis-Spin '2027-01-02T01:40:00Z'
    Reject-Spin { Test-Transfer $transfer -Worker }
    $later=$fresh.Clone()
    $later.latest=Millis-Spin '2027-01-02T02:00:00Z'
    $later.selection=Get-RateDigest ($current+'|'+[IO.File]::ReadAllText("$sandbox554\published.json"))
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
'PASS 554 private evidence, custody refresh, one-use job and response checks, 560 transfer proof, 564 duplicate review, 565 inventory, 567 watch'
