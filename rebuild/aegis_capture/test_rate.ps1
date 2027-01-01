#requires -Version 5.1
# Offline, synthetic files and task substitutes only. No host or provider access.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
& "$PSScriptRoot\test_task.ps1" -Rate
& "$PSScriptRoot\test_task.ps1" -Replay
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

function Expect-Rate([bool]$Condition) {
    if (!$Condition) { throw "Rate check failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Rate([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Unexpected rate acceptance at line $($MyInvocation.ScriptLineNumber)"
}
function Get-AegisRecoveryScheduler { throw 'Scheduler forbidden' }
function Get-Credential { throw 'Credential forbidden' }
function Read-RothReaderMarket { throw 'Market input forbidden' }
function Invoke-CaptureNode { throw 'Capture forbidden' }

$equal='R540|0.10|0.1|USD|2026-12-21|EQUAL|UNKNOWN|NO'
$changed='R540|99999999.999999999999999998|99999999.999999999999999999|XXX|2027-02-20|CHANGED|YES|YES'
$priorCode='R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO'
$success='R548.ONE.63.60'
foreach ($code in $success,'R548.TWO.63.60','C548.10','C548.16','C548.20','C548.29','C548.24.00.99','C548.26.99.00') {
    Expect-Rate ((Confirm-RateCode $code -Replay) -ceq $code)
    Reject-Rate { Confirm-RateCode $code }
}
foreach ($bad in $null,$priorCode,'C540.10','C544.24','R544.OK.63.60','C546.24.41','R546.OK.63.60',
                 'C548.09','C548.17','C548.19','C548.24','C548.26','C548.30','c548.12','R548.ONE.60.63','R548.TWO.63.59',
                 'R548.OK.63.60','R548.THREE.63.60','C548.24.0.00','C548.26.100.00','C548.24.00.9','C548.26.99.100',
                 'C548.25.00.00','C548.20.09.01','C548.24.41','C548.24.00.00x',('C548.24.00.00'+[char]10),
                 ('C548.24.00.0'+[char]0x660),($success+[char]10),($success+' extra')) {
    Reject-Rate { Confirm-RateCode $bad -Replay }
}
foreach ($code in $equal,$changed,'C540.01','C540.99','R540|1|2|USD|2027-01-02|CHANGED|NO|NO') {
    Expect-Rate ((Confirm-RateCode $code) -ceq $code)
}
foreach ($bad in $null,'C540.00','C540.1','C540.100','C540.12 text','c540.11',($equal+[char]10),
        ($equal+'|other'),$equal.Replace('USD','EUR'),$equal.Replace('12-21','12-20'),$equal.Replace('12-21','02-29'),
        $equal.Replace('EQUAL','CHANGED'),$changed.Replace('CHANGED','EQUAL'),$equal.Replace('UNKNOWN','unknown'),
        $equal.Replace('|NO','|UNKNOWN'),$equal.Replace('0.10','0.000'),$equal.Replace('0.10','00.1'),
        $equal.Replace('0.10','+0.1'),$equal.Replace('0.10','1e-1'),$equal.Replace('0.10','.1'),
        $equal.Replace('0.10','0.1000000000000000000'),$changed.Replace('99999999.','100000000.')) {
    Reject-Rate { Confirm-RateCode $bad }
}
$instant=[datetimeoffset]::Parse('2027-01-01T01:40:00Z')
$now540=$instant.ToUnixTimeMilliseconds()
function Get-RothReaderClock { return $now540 }
function Get-RothCaptureClock { return $now540 }
$boot540=$instant.UtcDateTime.AddHours(-10).Ticks
$observed=@{version=1;nonce='e'*32;boot=$instant.AddHours(-10).ToUnixTimeMilliseconds();observed=$now540
    bound=$false;held=$true;trading=$false;close='2026-12-30';due='2026-12-31';source='seed'}
$status540=$observed|ConvertTo-Json -Compress
Assert-RateObservation $status540 $boot540 $now540
Reject-Rate { Assert-RateObservation $status540 $boot540 ($now540+150000) }
Reject-Rate { Assert-RateObservation $status540 $boot540 ($now540-1) }
foreach ($key in $observed.Keys) {
    $bad=$observed.Clone()
    $bad[$key]=if ($bad[$key] -is [bool]) { !$bad[$key] } else { 'bad' }
    Reject-Rate { Assert-RateObservation ($bad|ConvertTo-Json -Compress) $boot540 $now540 }
}
$si=Get-RateStartInfo ($now540+60000)
Expect-Rate ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth540' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth540\review.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_RATE_BEFORE'] -ceq [string]($now540+60000) -and
    $si.CreateNoWindow -and !$si.UseShellExecute -and $si.RedirectStandardInput -and
    $si.RedirectStandardOutput -and $si.RedirectStandardError)
$si=Get-RateStartInfo ($now540+60000) -Replay
Expect-Rate ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth548' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth548\review.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_RATE_BEFORE'] -ceq [string]($now540+60000))

$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$root=Join-Path $parent ('rate540-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $root
try {
    $check=@{sid='S-1-5-21-11-22-33-1001';run='a'*32;prior='b'*32;ops='c'*64;engine='d'*32
        boot=$boot540;latest=$now540+600000;build='e913d4ecca4fee7857482ed07f78764a6780339b'
        program="$root\original";evidence="$root\evidence"
        service="$root\service";private="$root\private";previous="$root\diagnosis"
        seed=@{close='2026-12-30';lineage='1'*64;shared_sha256='2'*64}}
    $target="$root\package"
    foreach ($dir in $target,$check.program,$check.evidence,$check.private,$check.previous,$check.service,"$root\service\shared") {
        $null=New-Item -ItemType Directory -Path $dir
    }
    $fault=@{acl='';calls=0;mode=''}
    function Assert-AegisPrivate($Path) { Expect-Rate ($Path -cne $fault.acl) }
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Rate ($Sid -ceq $check.sid -and $Path -cne $fault.acl)
        Assert-AegisRegular $Path $Directory
    }
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
    $legacy=$check.Clone()
    $legacy.build='b63d0121713115bc9d426ab047fdf103a01d120a'
    $legacy.run='3'*32
    $legacy.latest=1798778100000L
    $original=New-RothCapturePackage $legacy
    foreach ($leaf in $original.Keys) { [IO.File]::WriteAllBytes("$root\original\$leaf",$original[$leaf]) }
    # CI has only the current vault. Require explicit original-source selection.
    $maker=(Get-Command New-RothCapturePackage).ScriptBlock
    function New-RothCapturePackage($Check,[switch]$OriginalVault) {
        Expect-Rate $OriginalVault.IsPresent
        return & $maker $Check
    }
    $report='Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate'
    $blob=[Text.Encoding]::ASCII.GetBytes('sealed fixture')
    $receipt=[ordered]@{sha256=Get-RothFundingDigest $blob;claim=$legacy.run;report=$report;held=$true
        trading=$false;admitted=$false;selected=$check.seed;captured='2026-12-31';digest='4'*64}
    $raw=$receipt|ConvertTo-Json -Depth 4 -Compress
    Write-TimingOnce "$root\evidence\capture.claim" $legacy.run
    Write-TimingOnce "$root\evidence\capture.code" $report
    Write-TimingOnce "$root\evidence\review.json" $raw
    [IO.File]::WriteAllBytes("$root\evidence\review.bin",$blob)
    Write-TimingOnce "$root\diagnosis\capture.claim" $check.prior
    Write-TimingOnce "$root\diagnosis\capture.code" 'C532.30.02-328.22-134.25-255.25-89'
    Write-TimingOnce "$root\service\status.json" $status540
    Write-TimingOnce "$root\service\writer.lock" 'lock'
    $row=$check.seed.Clone()
    $row.status='verified'
    $row.next='2026-12-31'
    $row.recovery_hold=$true
    $row.trading_enabled=$false
    $current=@{result=$row;source='seed'}|ConvertTo-Json -Depth 3 -Compress
    $row.held=$true
    $row.trading=$false
    $row.source='seed'
    $published=$row|ConvertTo-Json -Compress
    Write-TimingOnce "$root\service\current.json" $current
    Write-TimingOnce "$root\service\published.json" $published
    $check.anchor="$current|$published|reader"
    function Confirm-RothCaptureHost { }
    function Assert-RateEngine { }
    Confirm-RothRateHost 'synthetic' $check
    Expect-Rate ($check.capture -ceq $legacy.pin -and $check.claim -ceq $legacy.run -and
        $check.receipt -ceq (Get-RateDigest $raw) -and $check.selection -ceq (Get-RateDigest "$current|$published"))
    $payload=New-RothRatePackage $check
    foreach ($leaf in $payload.Keys) { [IO.File]::WriteAllBytes("$target\$leaf",$payload[$leaf]) }
    $pkg=Read-RatePackage $target $check.pin
    Expect-Rate ($pkg.run -ceq $check.run -and $pkg.claim -ceq $legacy.run -and $pkg.latest -eq $check.latest)
    foreach ($leaf in $payload.Keys) {
        [IO.File]::AppendAllText("$target\$leaf",'x')
        Reject-Rate { Read-RatePackage $target $check.pin }
        [IO.File]::WriteAllBytes("$target\$leaf",$payload[$leaf])
    }
    $ctx=@{package=$pkg;root=$target;digest=$check.pin;program=$check.program;evidence=$check.evidence
        service=$check.service;previous=$check.previous;private=$check.private;readerDir=$root
        bases=@{ops='ops';prior='prior';support="$PSScriptRoot\..\aegis_roth"};config=@{seed=$check.seed}}
    function Get-RothOpsStop { return $fault.mode -ceq 'stop' }
    function Read-RothOpsPin { return @{} }
    function Assert-RothOpsAccess { }
    function Test-RothSupportEngine { return @{run=$check.engine;boot=$check.boot} }
    Confirm-RateInputs $ctx
    foreach ($path in "$root\original\worker.ps1","$root\original\release.json","$root\evidence\review.json",
        "$root\evidence\capture.code","$root\evidence\capture.claim","$root\evidence\review.bin") {
        $fault.acl=$path
        Reject-Rate { Confirm-RateInputs $ctx }
        Reject-Rate { Confirm-RothRateHost 'synthetic' $check }
        $fault.acl=''
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,'x')
        Reject-Rate { Confirm-RateInputs $ctx }
        Reject-Rate { Confirm-RothRateHost 'synthetic' $check }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    $fault.mode='stop'
    Reject-Rate { Confirm-RateInputs $ctx }
    $fault.mode=''
    foreach ($leaf in 'file.pending','file.ahead','shared\2026-12-31.sha256') {
        Write-TimingOnce "$root\service\$leaf" 'partial'
        Reject-Rate { Confirm-RateInputs $ctx }
        [IO.File]::Delete("$root\service\$leaf")
    }
    function Invoke-RateNode($Latest) {
        Expect-Rate ($Latest -eq $check.latest -and
            [IO.File]::ReadAllText("$($ctx.private)\rate.claim") -ceq $check.run)
        $fault.calls++
        if ($fault.mode -ceq 'change') { [IO.File]::AppendAllText("$root\service\published.json",' ') }
        if ($fault.mode -ceq 'receipt') { [IO.File]::WriteAllText("$root\evidence\review.json",$raw.Replace('4'*64,'7'*64)) }
        if ($fault.mode -ceq 'interrupt') { throw 'Interrupted' }
        return $equal
    }
    $busy=[IO.File]::Open("$root\service\writer.lock",'Open','Read','None')
    try { Reject-Rate { Invoke-RateReview $ctx } } finally { $busy.Dispose() }
    Reject-Rate { Invoke-RateReview $ctx }
    Expect-Rate (!$fault.calls)
    foreach ($mode in 'change','receipt','interrupt') {
        $ctx.private="$root\$mode"
        $null=New-Item -ItemType Directory -Path $ctx.private
        $fault.mode=$mode
        Reject-Rate { Invoke-RateReview $ctx }
        Reject-Rate { Invoke-RateReview $ctx }
        Expect-Rate (!(Test-Path -LiteralPath "$root\$mode\rate.code"))
        [IO.File]::WriteAllText("$root\service\published.json",$published)
        [IO.File]::WriteAllText("$root\evidence\review.json",$raw)
    }
    $fault.mode=''
    $ctx.private=$check.private="$root\valid"
    $null=New-Item -ItemType Directory -Path $ctx.private
    Invoke-RateReview $ctx
    Reject-Rate { Invoke-RateReview $ctx }
    Expect-Rate ($fault.calls -eq 4 -and (Read-RateResult $check) -ceq $equal)
    Confirm-RothRateHost 'synthetic' $check
    & {
        # The synthetic prior package uses today's sources. Substitute only
        # the two historical blob pins after checking their exact key set.
        $priorPins544=Get-RateHistoricalPins
        Expect-Rate ($priorPins544.Count -eq 2 -and $priorPins544['worker.ps1'] -cmatch '\A[a-f0-9]{64}\z' -and
            $priorPins544['review.mjs'] -cmatch '\A[a-f0-9]{64}\z')
        function Get-RateHistoricalPins { return $priorPins544 }
        function Get-RateAdvanceSource { return "$PSScriptRoot\..\aegis_roth\advance.py" }
        $rehearsal=$check.Clone()
        $rehearsal.run='6'*32
        $rehearsal.build='7'*40
        $rehearsal.reviewProgram=$target
        $rehearsal.reviewPrivate=$check.private
        $rehearsal.replayProgram="$root\package544"
        $rehearsal.replayPrivate="$root\private544"
        $rehearsal.diagnosticProgram="$root\package546"
        $rehearsal.diagnosticPrivate="$root\private546"
        $rehearsal.private="$root\replay"
        $priorPath="$($check.private)\rate.code"
        [IO.File]::WriteAllText($priorPath,$priorCode)
        Reject-Rate { Confirm-RothPriorReview $rehearsal }
        foreach ($leaf in 'worker.ps1','review.mjs') { $priorPins544[$leaf]=$pkg.files.$leaf }
        foreach ($wrong in $equal,'C540.20',$priorCode.Replace('0.832','0.8320'),$priorCode.Replace('XXX','USD'),
                 $priorCode.Replace('NO|NO','YES|NO'),$priorCode.Replace('NO|NO','NO|YES')) {
            [IO.File]::WriteAllText($priorPath,$wrong)
            Reject-Rate { Confirm-RothPriorReview $rehearsal }
        }
        [IO.File]::WriteAllText($priorPath,$priorCode)
        $duplicate=$rehearsal.Clone()
        $duplicate.run=$check.run
        Reject-Rate { Confirm-RothPriorReview $duplicate }
        Confirm-RothPriorReview $rehearsal
        Expect-Rate ($rehearsal.review -ceq $check.pin -and $rehearsal.reviewRun -ceq $check.run)

        # Recreate the earlier schema with synthetic worker bytes, in a separate root.
        $pins544=Get-RateReplayPins
        Expect-Rate ($pins544.Count -eq 4)
        $old=$rehearsal.Clone()
        $old.build='b1bac6a3dd5de87559a7c39cc4551e084a9bb3ab'
        $old.run='5'*32
        $old.replay='8'*64
        $old.replayRun='9'*32
        $old.diagnostic='8'*64
        $old.diagnosticRun='7'*32
        $oldBytes=New-RothRatePackage $old
        $oldRecord=[Text.Encoding]::ASCII.GetString($oldBytes['release.json'])|ConvertFrom-Json
        $oldRecord.PSObject.Properties.Remove('replay')
        $oldRecord.PSObject.Properties.Remove('replayRun')
        $oldRecord.PSObject.Properties.Remove('diagnostic')
        $oldRecord.PSObject.Properties.Remove('diagnosticRun')
        $oldBytes['release.json']=[Text.Encoding]::ASCII.GetBytes(($oldRecord|ConvertTo-Json -Depth 4 -Compress))
        $oldPin=Get-RothFundingDigest $oldBytes['release.json']
        $null=New-Item -ItemType Directory -Path $rehearsal.replayProgram,$rehearsal.replayPrivate
        foreach ($leaf in $oldBytes.Keys) {
            [IO.File]::WriteAllBytes("$root\package544\$leaf",$oldBytes[$leaf])
        }
        $replayPath="$root\private544\rate.code"
        Write-TimingOnce "$root\private544\rate.claim" $old.run
        Write-TimingOnce $replayPath 'C544.24'
        Reject-Rate { Confirm-RothPriorReview $rehearsal -PriorReplay }
        function Get-RateReplayPins { return $pins544 }
        foreach ($leaf in 'worker.ps1','review.mjs','rate_rule.py','replay.py') {
            Expect-Rate ($pins544[$leaf] -cmatch '\A[a-f0-9]{64}\z')
            $pins544[$leaf]=$oldRecord.files.$leaf
        }
        Reject-Rate { Read-RatePackage $rehearsal.replayProgram $oldPin -Replay }
        foreach ($wrong in 'R544.OK.63.60','C544.25','C546.24','C544.24.00',('C544.24'+[char]10)) {
            [IO.File]::WriteAllText($replayPath,$wrong)
            Reject-Rate { Confirm-RothPriorReview $rehearsal -PriorReplay }
        }
        [IO.File]::WriteAllText($replayPath,'C544.24')
        foreach ($field in 'review','reviewRun','selection','receipt','ops','run') {
            $badCheck=$rehearsal.Clone()
            $badCheck[$field]=if ($field -eq 'run') { $old.run } else { '0'*$rehearsal[$field].Length }
            Reject-Rate { Confirm-RothPriorReview $badCheck -PriorReplay }
        }
        Confirm-RothPriorReview $rehearsal -PriorReplay
        Expect-Rate ($rehearsal.replay -ceq $oldPin -and $rehearsal.replayRun -ceq $old.run)
        Reject-Rate { Confirm-RothRateHost 'synthetic' $rehearsal }

        # Diagnostic manifest binds both earlier pins, without a self-reference.
        $pins546=Get-RateDiagnosticPins
        Expect-Rate ($pins546.Count -eq 4)
        $diag=$rehearsal.Clone()
        $diag.build='889c7b0fe0f7ed7a24b7e0257cd7d02ad1c36915'
        $diag.run='7'*32
        $diag.diagnostic='8'*64
        $diag.diagnosticRun='9'*32
        $diagBytes=New-RothRatePackage $diag
        $diagRecord=[Text.Encoding]::ASCII.GetString($diagBytes['release.json'])|ConvertFrom-Json
        $diagRecord.PSObject.Properties.Remove('diagnostic')
        $diagRecord.PSObject.Properties.Remove('diagnosticRun')
        $diagBytes['release.json']=[Text.Encoding]::ASCII.GetBytes(($diagRecord|ConvertTo-Json -Depth 4 -Compress))
        $diagPin=Get-RothFundingDigest $diagBytes['release.json']
        $null=New-Item -ItemType Directory -Path $rehearsal.diagnosticProgram,$rehearsal.diagnosticPrivate
        foreach ($leaf in $diagBytes.Keys) {
            [IO.File]::WriteAllBytes("$root\package546\$leaf",$diagBytes[$leaf])
        }
        $diagPath="$root\private546\rate.code"
        Write-TimingOnce "$root\private546\rate.claim" $diag.run
        Write-TimingOnce $diagPath 'C546.24.41'
        Reject-Rate { Confirm-RothPriorReview $rehearsal -PriorDiagnostic }
        function Get-RateDiagnosticPins { return $pins546 }
        foreach ($leaf in 'worker.ps1','review.mjs','rate_rule.py','replay.py') {
            Expect-Rate ($pins546[$leaf] -cmatch '\A[a-f0-9]{64}\z')
            $pins546[$leaf]=$diagRecord.files.$leaf
        }
        Reject-Rate { Read-RatePackage $rehearsal.diagnosticProgram $diagPin -Replay }
        Reject-Rate { Read-RatePackage $rehearsal.diagnosticProgram $diagPin -Replay -PriorReplay -PriorDiagnostic }
        foreach ($wrong in 'R546.OK.63.60','C546.24','C546.24.42','C546.26.41','C544.24',('C546.24.41'+[char]10)) {
            [IO.File]::WriteAllText($diagPath,$wrong)
            Reject-Rate { Confirm-RothPriorReview $rehearsal -PriorDiagnostic }
        }
        [IO.File]::WriteAllText($diagPath,'C546.24.41')
        foreach ($field in 'review','reviewRun','replay','replayRun','selection','receipt','ops','run') {
            $badCheck=$rehearsal.Clone()
            $badCheck[$field]=if ($field -eq 'run') { $diag.run } else { '0'*$rehearsal[$field].Length }
            Reject-Rate { Confirm-RothPriorReview $badCheck -PriorDiagnostic }
        }
        Confirm-RothRateHost 'synthetic' $rehearsal
        Expect-Rate ($rehearsal.diagnostic -ceq $diagPin -and $rehearsal.diagnosticRun -ceq $diag.run)
        $next=New-RothRatePackage $rehearsal
        $job=$ctx.Clone()
        $job.root="$root\package548"
        $job.digest=$rehearsal.pin
        $job.reviewProgram=$target
        $job.reviewPrivate=$check.private
        $job.replayProgram=$rehearsal.replayProgram
        $job.replayPrivate=$rehearsal.replayPrivate
        $job.diagnosticProgram=$rehearsal.diagnosticProgram
        $job.diagnosticPrivate=$rehearsal.diagnosticPrivate
        $null=New-Item -ItemType Directory -Path $job.root
        foreach ($leaf in $next.Keys) { [IO.File]::WriteAllBytes("$($job.root)\$leaf",$next[$leaf]) }
        $job.package=Read-RatePackage $job.root $job.digest -Replay
        Expect-Rate ($job.package.diagnostic -ceq $diagPin -and $job.package.diagnosticRun -ceq $diag.run)
        Reject-Rate { Read-RatePackage $job.root $job.digest }
        Reject-Rate { Read-RatePackage $target $check.pin -Replay }
        Confirm-RateInputs $job
        foreach ($leaf in 'advance.py','rate_rule.py','replay.py') {
            $path="$($job.root)\$leaf"
            [IO.File]::AppendAllText($path,'x')
            Reject-Rate { Confirm-RateInputs $job }
            [IO.File]::WriteAllBytes($path,$next[$leaf])
        }
        foreach ($path in "$target\release.json","$target\review.mjs","$($check.private)\rate.claim",$priorPath,
            "$root\package544\release.json","$root\package544\worker.ps1","$root\package544\review.mjs",
            "$root\package544\rate_rule.py","$root\package544\replay.py","$root\private544\rate.claim",$replayPath,
            "$root\package546\release.json","$root\package546\worker.ps1","$root\package546\review.mjs",
            "$root\package546\rate_rule.py","$root\package546\replay.py","$root\private546\rate.claim",$diagPath) {
            $fault.acl=$path
            Reject-Rate { Confirm-RateInputs $job }
            Reject-Rate { Confirm-RothRateHost 'synthetic' $rehearsal }
            $fault.acl=''
            $saved=[IO.File]::ReadAllBytes($path)
            [IO.File]::AppendAllText($path,'x')
            Reject-Rate { Confirm-RateInputs $job }
            Reject-Rate { Confirm-RothRateHost 'synthetic' $rehearsal }
            [IO.File]::WriteAllBytes($path,$saved)
        }
        function Invoke-RateNode($Latest,[switch]$Replay) {
            Expect-Rate ($Replay -and $Latest -eq $rehearsal.latest)
            $fault.calls++
            if ($fault.mode -ceq 'prior') { [IO.File]::WriteAllText($priorPath,$equal) }
            if ($fault.mode -ceq 'replaced544') { [IO.File]::WriteAllText($replayPath,'C544.25') }
            if ($fault.mode -ceq 'replaced546') { [IO.File]::WriteAllText($diagPath,'C546.24.42') }
            if ($fault.mode -ceq 'subcode') { return 'C548.24.12.01' }
            if ($fault.mode -ceq 'wrong') { return $priorCode }
            return $success
        }
        $fault.calls=0
        foreach ($faultMode in 'prior','wrong','replaced544','replaced546','subcode','replay') {
            $fault.mode=$faultMode
            $job.private="$root\$faultMode"
            $null=New-Item -ItemType Directory -Path $job.private
            if ($faultMode -in 'replay','subcode') {
                Invoke-RateReview $job
                $resultCheck=$rehearsal.Clone()
                $resultCheck.private=$job.private
                $expected=if ($faultMode -ceq 'replay') { $success } else { 'C548.24.12.01' }
                Expect-Rate ((Read-RateResult $resultCheck) -ceq $expected)
            } else {
                Reject-Rate { Invoke-RateReview $job }
                Expect-Rate (!(Test-Path -LiteralPath "$($job.private)\rate.code"))
                [IO.File]::WriteAllText($priorPath,$priorCode)
                [IO.File]::WriteAllText($replayPath,'C544.24')
                [IO.File]::WriteAllText($diagPath,'C546.24.41')
            }
            Reject-Rate { Invoke-RateReview $job }
        }
        Expect-Rate ($fault.calls -eq 6 -and (Read-RateResult $check) -ceq $priorCode)
        Confirm-RothRateHost 'synthetic' $rehearsal

        # The separate proof consumes the chain just verified and the original
        # fixture job. No new installer, registration or invocation of Node.
        & {
            . "$PSScriptRoot\paired_proof.ps1"
            $original548=$rehearsal.Clone()
            $original548.build='2b99cf621e3b5470918117c94202f169de60c571'
            $fixture=New-RothRatePackage $original548
            $manifest="$($job.root)\release.json"
            $codePath="$($job.private)\rate.code"
            $claimPath="$($job.private)\rate.claim"
            [IO.File]::WriteAllBytes($manifest,$fixture['release.json'])
            $later=$rehearsal.Clone()
            $later.run='8'*32
            $later.latest+=600000L
            $pins548=Get-RothPairedPins
            # Independently hashed compact ordered file map from #1252 LF blobs.
            Expect-Rate (($pins548.Keys -join '|') -ceq ((@('HOLD')+@(Get-RateFiles -Replay)) -join '|') -and
                (Get-RateDigest ($pins548|ConvertTo-Json -Compress)) -ceq 'a92f841ccbb0d988f028c453bf0f7c4019cbf1b0961c750312616e352b27cc9b')
            function Test-PairedProof($Chain,$Completion=$success,$ExpectedPin=$original548.pin) {
                return Confirm-RothPairedProof $job.root $job.private $Chain $Completion $ExpectedPin
            }
            # Today's sources cannot masquerade as that original build.
            Reject-Rate { Test-PairedProof $later }
            Expect-Rate (!$later.ContainsKey('paired'))
            # Substitute only the synthetic files' digests. Use the ordinary
            # packager's output as the independent manifest oracle.
            foreach ($leaf in @($pins548.Keys)) {
                Expect-Rate ($pins548[$leaf] -cmatch '\A[a-f0-9]{64}\z')
                $pins548[$leaf]=Get-RothFundingDigest $fixture[$leaf]
            }
            function Get-RothPairedPins { return $pins548 }
            foreach ($wrong in $null,'R548.TWO.63.60','C548.24.41.00',($success+[char]10),@($success)) {
                Reject-Rate { Test-PairedProof $later $wrong }
            }
            [IO.File]::WriteAllText($codePath,'C548.10')
            Reject-Rate { Test-PairedProof $later 'C548.10' }
            [IO.File]::WriteAllText($codePath,$success)
            Expect-Rate (!$later.ContainsKey('paired'))
            $bound=$later.Clone()
            Reject-Rate { Test-PairedProof $later $success $null }
            Reject-Rate { Test-PairedProof $later $success ('a'*64) }
            Reject-Rate { Test-PairedProof $later $success @($original548.pin) }
            Reject-Rate { Test-PairedProof $later $success ($original548.pin+[char]0) }
            $proof=Test-PairedProof $bound
            Expect-Rate (($proof.Keys -join '|') -ceq 'paired|pairedRun|result' -and
                $proof.paired -ceq $original548.pin -and $proof.pairedRun -ceq $original548.run -and
                $proof.result -ceq $success -and (Test-PairedProof $bound).paired -ceq $proof.paired)
            foreach ($key in $proof.Keys) {
                $bad=$bound.Clone()
                $bad[$key]='0'*$proof[$key].Length
                Reject-Rate { Test-PairedProof $bad }
                $bad[$key]=$proof[$key]+[char]0
                Reject-Rate { Test-PairedProof $bad }
                $bad.Remove($key)
                Reject-Rate { Test-PairedProof $bad }
            }
            $two='R548.TWO.63.60'
            [IO.File]::WriteAllText($codePath,$two)
            Reject-Rate { Test-PairedProof $later }
            Reject-Rate { Test-PairedProof $bound $two }
            Expect-Rate ((Test-PairedProof ($later.Clone()) $two).result -ceq $two)
            [IO.File]::WriteAllText($codePath,$success)
            foreach ($file in $manifest,"$($job.root)\review.mjs",$claimPath,$codePath,$diagPath) {
                $fault.acl=$file
                Reject-Rate { Test-PairedProof $later }
                $fault.acl=''
                $saved=[IO.File]::ReadAllBytes($file)
                [IO.File]::AppendAllText($file,'x')
                Reject-Rate { Test-PairedProof $later }
                [IO.File]::WriteAllBytes($file,$saved)
            }
            # Even coordinated changes to a file and its local hash fail.
            $substitute=[Text.Encoding]::ASCII.GetBytes('substitute')
            $altered=[IO.File]::ReadAllText($manifest).Replace($pins548['review.mjs'],(Get-RothFundingDigest $substitute))
            [IO.File]::WriteAllBytes("$($job.root)\review.mjs",$substitute)
            [IO.File]::WriteAllText($manifest,$altered)
            Reject-Rate { Test-PairedProof $later }
            [IO.File]::WriteAllBytes("$($job.root)\review.mjs",$fixture['review.mjs'])
            foreach ($field in 'build','sid','prior','ops','capture','claim','receipt','selection',
                                'review','reviewRun','replay','replayRun','diagnostic','diagnosticRun',
                                'modules','engine','boot','latest') {
                $bad=$original548.Clone()
                $bad[$field]=switch ($field) {
                    'modules' { @{other='0'*64} }
                    'boot' { $later.boot+1L }
                    'latest' { $later.latest+1L }
                    default { '0'*$bad[$field].Length }
                }
                $bytes=New-RothRatePackage $bad
                [IO.File]::WriteAllBytes($manifest,$bytes['release.json'])
                Reject-Rate { Test-PairedProof $later }
            }
            # A chain and package that both misidentify the diagnostic run.
            $bad=$original548.Clone()
            $bad.diagnosticRun='9'*32
            $bytes=New-RothRatePackage $bad
            [IO.File]::WriteAllBytes($manifest,$bytes['release.json'])
            $wrongRun=$later.Clone()
            $wrongRun.diagnosticRun=$bad.diagnosticRun
            Reject-Rate { Test-PairedProof $wrongRun }
            # An otherwise valid window that precedes the comparisons it cites.
            $bad=$original548.Clone()
            $bad.latest=$diag.latest-1L
            $bytes=New-RothRatePackage $bad
            [IO.File]::WriteAllBytes($manifest,$bytes['release.json'])
            Reject-Rate { Test-PairedProof $later }
            $bad=$original548.Clone()
            $bad.boot=[datetimeoffset]::FromUnixTimeMilliseconds($bad.latest).UtcDateTime.Ticks
            $future=$later.Clone()
            $future.boot=$bad.boot
            $bytes=New-RothRatePackage $bad
            [IO.File]::WriteAllBytes($manifest,$bytes['release.json'])
            Reject-Rate { Test-PairedProof $future }
            $bad=$original548.Clone()
            $bad.run='9'*32
            $bytes=New-RothRatePackage $bad
            [IO.File]::WriteAllBytes($manifest,$bytes['release.json'])
            [IO.File]::WriteAllText($claimPath,$bad.run)
            Reject-Rate { Test-PairedProof $later }
            Reject-Rate { Test-PairedProof $bound $success $bad.pin }
            [IO.File]::WriteAllText($claimPath,$original548.run)
            [IO.File]::WriteAllBytes($manifest,$fixture['release.json'])
            foreach ($reuse in $original548.run,$original548.diagnosticRun) {
                $bad=$later.Clone()
                $bad.run=$reuse
                Reject-Rate { Test-PairedProof $bad }
            }
            Expect-Rate (!$later.ContainsKey('paired') -and (Test-PairedProof $bound).paired -ceq $original548.pin)
        }
    }
    [IO.File]::WriteAllText("$root\valid\rate.claim",$legacy.run)
    Reject-Rate { Read-RateResult $check }
} finally {
    $full=(Resolve-Path -LiteralPath $root).ProviderPath
    if ($full -ceq $root -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        [IO.Path]::GetFileName($full) -cmatch '\Arate540-[a-f0-9]{32}\z' -and
        !((Get-Item -LiteralPath $full).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}
function Test-RateFlow($Failure,[switch]$WithDuplicate,[switch]$WithInventory) {
    $trace=@{prompts=0;checks=0;starts=0;removed=0;inspected=0}
    $scheduler=[pscustomobject]@{}
    $scheduler|Add-Member ScriptMethod GetFolder { return 'synthetic' }
    $plan=@{sid='test';pin='1'*64}
    if ($WithDuplicate) {
        foreach ($field in 'reviewProgram','completedManifest','noticeManifest','spinManifest') { $plan[$field]='synthetic' }
        if ($WithInventory) { $plan.duplicateProgram='synthetic' }
    }
    function Assert-CaptureUnused { }
    function Confirm-RothRateHost($Folder,$Check,[switch]$Completed) {
        $trace.checks++
        Expect-Rate ($Folder -ceq 'synthetic' -and ($Completed.IsPresent -eq ($trace.checks -eq 3)))
        if ($trace.checks -eq 2 -and $Failure -ceq 'recovered') { throw 'New close' }
        if ($Completed) {
            Expect-Rate ($trace.removed -eq 1)
            if ($Failure -ceq 'changed') { throw 'Other writer' }
        }
    }
    function Get-Credential($UserName,$Message) {
        Expect-Rate ($Message.Contains('FLEX duplicate review') -eq ($WithDuplicate -and !$WithInventory))
        Expect-Rate ($Message.Contains('FLEX identity inventory') -eq $WithInventory.IsPresent)
        $trace.prompts++
        $fake=[Security.SecureString]::new()
        $fake.AppendChar('X')
        return [pscustomobject]@{UserName=$UserName;Password=$fake}
    }
    function New-RothRatePackage { return @{HOLD=$true} }
    function Publish-RothCapturePackage { }
    function Get-RothCaptureProgram { return 'synthetic' }
    function Read-RatePackage($Path,$Pin,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory) {
        foreach ($mode in $Replay,$Notices,$Spin,$Duplicate) { Expect-Rate ($mode.IsPresent -eq $WithDuplicate.IsPresent) }
        Expect-Rate ($Inventory.IsPresent -eq $WithInventory.IsPresent)
    }
    function Register-RothCaptureJob($Scheduler,$Folder,$Check,$Credential) {
        $Check.registered=$true
        $Check.retireTime=0
    }
    function Start-RothCaptureJob($Folder,$Check) {
        $trace.starts++
        $Check.Remove('retireTime')
        if ($Failure -ceq 'uncertain') { throw 'Unknown' }
        $Check.retireTime=1
        if ($Failure -ceq 'failed') { throw 'Worker error' }
    }
    function Remove-RothCaptureJob {
        $trace.removed++
        if ($Failure -ceq 'retire') { throw 'Substitution' }
    }
    function Assert-RothCaptureAbsent { Expect-Rate ($trace.removed -eq 1) }
    function Assert-RothFundingPackage { }
    function Read-RateResult { $trace.inspected++; return $equal }
    $result=Invoke-RothRateStep $scheduler $plan -CheckOnly
    Expect-Rate ($result.held -and !$result.trading -and !$result.bound -and !$result.installed -and
        !$trace.prompts -and !$trace.starts -and !$trace.removed -and $trace.checks -eq 1)
    $trace.checks=0
    if ($Failure) { Reject-Rate { Invoke-RothRateStep $scheduler $plan } }
    else {
        $result=Invoke-RothRateStep $scheduler $plan
        Expect-Rate ($result.held -and !$result.trading -and !$result.bound -and $result.code -ceq $equal)
    }
    Expect-Rate ($trace.prompts -eq 1 -and $trace.starts -eq [int]($Failure -cne 'recovered') -and
        $trace.removed -eq [int]($Failure -cnotin 'recovered','uncertain') -and $trace.inspected -eq [int](!$Failure))
}
foreach ($problem in '','recovered','uncertain','failed','retire','changed') {
    Test-RateFlow $problem
    Test-RateFlow $problem -WithDuplicate
    Test-RateFlow $problem -WithDuplicate -WithInventory
}
Write-Output 'Offline rate evidence, privacy, interruption and readback checks passed.'
