#requires -Version 5.1
# Synthetic data only. No scheduler, credential access, service or market connection.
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
. "$PSScriptRoot\task.ps1"

function Expect-533([bool]$Condition) {
    if (!$Condition) {throw "Capture test failed at line $($MyInvocation.ScriptLineNumber)"}
}
function Reject-533([scriptblock]$Body) {
    try {$null=& $Body} catch {return}
    throw "Capture accepted at line $($MyInvocation.ScriptLineNumber)"
}
function Get-LocalUser {throw 'No identity'}
function Get-Credential {throw 'No credential'}
function Get-AegisRecoveryScheduler {throw 'No scheduler'}
$when=[datetimeoffset]::Parse('2026-12-31T22:45:00Z').ToUnixTimeMilliseconds()
$sample=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;boot=639300000000000000L;ops='3'*64
    engine='4'*32;latest=$when+300000;prior='a'*32}
$seed=@{close='2026-12-30';shared_sha256='5'*64;lineage='6'*64}
$row=$seed.Clone()
$row.next='2026-12-31'
$row.recovery_hold=$true
$row.trading_enabled=$false
$row.status='verified'
$selection=@{source='seed';result=$row}
$published=$seed.Clone()
$published.source='seed'
$published.held=$true
$published.trading=$false
Assert-CaptureState $selection $published $seed
foreach ($key in 'held','trading','close','source','lineage','shared_sha256') {
    $bad=$published.Clone()
    $bad[$key]=if ($key -ceq 'trading') {$true} else {$false}
    Reject-533 {Assert-CaptureState $selection $bad $seed}
}
foreach ($key in 'close','next','recovery_hold','trading_enabled','status','lineage','shared_sha256') {
    $bad=$row.Clone()
    $bad[$key]=if ($key -ceq 'trading_enabled') {'false'} else {$false}
    Reject-533 {Assert-CaptureState @{source='seed';result=$bad} $published $seed}
}
$prefix='Q533.CONFLICT.OK'
$change='|MSFT:cash_dividends:2026-12-21:changed:special,rate'
foreach ($code in 'C533.01','C533.30.01-10.02-12.12-17.21-300','C533.99','Q533.CLEAR.OK',
    'Q533.CONFLICT.FAILED|UNKNOWN',($prefix+$change),($prefix+($change*8)+'|MORE'),
    ($prefix+'|BRK.B:forward_splits:2026-12-30:added:none|A-B:spin_offs:2026-11-11:removed:none')) {
    Expect-533 ((Confirm-CaptureCode $code) -ceq $code)
}
foreach ($bad in $null,9,'c533.00','C533.00','C533.00.01-1','C533.01.02-0','C533.11.01-12345',
    'C533.01.00-1.00-2.00-3.00-4.00-5','C533.31 private',('C533.11'+[char]10),'C532.01',
    'Q533.CLEAR.FAILED','Q533.CLEAR.OK|UNKNOWN',$prefix,($prefix+'|MORE'),($prefix+'|UNKNOWN|MORE'),
    ($prefix+($change*9)),($prefix+$change+',rate'),($prefix+$change+':secret'),($prefix+$change+[char]128),
    ($prefix+($change.Replace('special,rate','rate,special,foreign,process_date,ex_date,payable_date,record_date,effective_date,currency,symbol,cusip,old_rate,new_rate,other')*8))) {
    Reject-533 { Confirm-CaptureCode $bad }
}
foreach ($pair in @(@('MSFT','msft'),@('MSFT','123'),@('MSFT',('A'*16)),@('cash_dividends','dividends'),
    @('12-21','12-31'),@('12-21','02-29'),@('changed','added'),@('changed','other'),
    @('special,rate','none'),@('rate','amount'))) {
    Reject-533 { Confirm-CaptureCode ($prefix+$change.Replace($pair[0],$pair[1])) }
}
$si=Get-CaptureStartInfo $sample.latest
Expect-533 ($si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth533\capture.mjs"' -and
    $si.RedirectStandardInput -and $si.RedirectStandardOutput -and $si.RedirectStandardError -and
    $si.EnvironmentVariables['AEGIS_CAPTURE_BEFORE'] -ceq [string]$sample.latest -and
    $si.CreateNoWindow -and !$si.UseShellExecute)

$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$testDir=Join-Path $parent ('capture533-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $testDir -ErrorAction Stop
try {
    $payload=New-RothCapturePackage $sample
    foreach ($leaf in $payload.Keys) { [IO.File]::WriteAllBytes((Join-Path $testDir $leaf),$payload[$leaf]) }
    $package=Read-CapturePackage $testDir $sample.pin
    Expect-533 ($package.prior -ceq $sample.prior -and $package.boot -eq $sample.boot -and $package.latest -eq $sample.latest -and
        $package.run -ceq $sample.run -and $package.engine -ceq $sample.engine)
    function Assert-RothReaderAccess { }
    Assert-CaptureFiles "$PSScriptRoot\..\aegis_roth" $sample.sid $package.modules
    $package.modules.'guest.py'='F'*64
    Reject-533 {Assert-CaptureFiles "$PSScriptRoot\..\aegis_roth" $sample.sid $package.modules}
    Reject-533 {Read-CapturePackage $testDir ('0'*64)}
    foreach ($leaf in $payload.Keys) {
        $path=Join-Path $testDir $leaf
        [IO.File]::AppendAllText($path,'x')
        Reject-533 {Read-CapturePackage $testDir $sample.pin}
        [IO.File]::WriteAllBytes($path,$payload[$leaf])
    }
    function Assert-AegisPrivate { }
    function Assert-RothReaderPrivate($Path,$Dir,$Sid) {
        Expect-533 ($Sid -ceq $sample.sid)
        Assert-AegisRegular $Path $Dir
    }
    $previous=Join-Path $testDir 'previous'
    $null=New-Item -ItemType Directory -Path $previous
    $diagnosis='C532.30.02-328.22-134.25-255.25-89'
    Write-TimingOnce "$previous\capture.code" $diagnosis
    Reject-533 {Read-CapturePrior $previous}
    Write-TimingOnce "$previous\capture.claim" ('A'*32)
    Reject-533 {Read-CapturePrior $previous $sample.sid}
    [IO.File]::WriteAllText("$previous\capture.claim",$sample.prior)
    Expect-533 ((Read-CapturePrior $previous $sample.sid) -ceq $sample.prior -and
        (Read-CapturePrior $previous) -ceq $sample.prior)
    [IO.File]::WriteAllText("$previous\capture.code",$diagnosis.Replace('-89','-88'))
    Reject-533 {Read-CapturePrior $previous}
    function Get-RothReaderClock { return $when }
    function Confirm-CaptureSelection { return 'stable' }
    function Assert-RothOpsAccess { }
    function Read-RothOpsPin { }
    $record=@{reads=0;calls=0}
    function Read-RothReaderMarket {
        Expect-533 ([IO.File]::ReadAllText("$work\capture.claim") -ceq $sample.run)
        $record.reads++
        return @{key='synthetic';secret='synthetic'}
    }
    function Invoke-CaptureNode($Provider,$Latest) {
        Expect-533 ($Latest -eq $sample.latest -and $Provider.key -ceq 'synthetic')
        $record.calls++
        return 'C533.30.01-130'
    }
    $work=Join-Path $testDir 'scratch'
    $testProgram=Join-Path $testDir 'program'
    $null=New-Item -ItemType Directory -Path $work,$testProgram
    foreach ($leaf in $payload.Keys) {[IO.File]::WriteAllBytes((Join-Path $testProgram $leaf),$payload[$leaf])}
    $null=New-Item -ItemType File -Path "$testDir\writer.lock"
    $ctx=@{root=$testProgram;private=$work;service=$testDir;package=$package;digest=$sample.pin
        bases=@{support=$testDir};reader=@{market='test'};config=@{seed=$seed}}
    $package.latest=$when
    Reject-533 {Invoke-CaptureReview $ctx}
    Expect-533 (!$record.reads -and !$record.calls -and !(Test-Path -LiteralPath "$work\capture.claim"))
    $package.latest=$sample.latest
    Invoke-CaptureReview $ctx
    Reject-533 {Invoke-CaptureReview $ctx}
    Expect-533 ($record.reads -eq 1 -and $record.calls -eq 1 -and
        [IO.File]::ReadAllText("$work\capture.code") -ceq 'C533.30.01-130')
    $check=$sample.Clone()
    $check.private=$work
    $check.seed=$seed
    Expect-533 ((Read-CaptureResult $check) -ceq 'C533.30.01-130')
    Write-TimingOnce "$work\review.bin" 'partial'
    Reject-533 {Read-CaptureResult $check}
    $held=Join-Path $testDir 'held'
    $null=New-Item -ItemType Directory -Path $held
    $check.private=$held
    $report=$prefix+$change
    $bytes=[Text.Encoding]::ASCII.GetBytes('market fixture')
    $receipt=[ordered]@{sha256=Get-RothFundingDigest $bytes;claim=$sample.run;report=$report
        held=$true;trading=$false;admitted=$false;selected=$seed;captured='2026-12-31';digest='d'*64}
    $json=$receipt|ConvertTo-Json -Depth 4 -Compress
    Write-TimingOnce "$held\capture.claim" $sample.run
    Write-TimingOnce "$held\review.json" $json
    Reject-533 {Assert-CaptureEvidence $held $sample.run $report $seed}
    [IO.File]::WriteAllBytes("$held\review.bin",$bytes)
    Assert-CaptureEvidence $held $sample.run $report $seed
    Reject-533 {Read-CaptureResult $check}
    Write-TimingOnce "$held\capture.code" $report
    Expect-533 ((Read-CaptureResult $check) -ceq $report)
    foreach ($pair in @(@('true','false'),@('"trading":false','"trading":true'),@('"admitted":false','"admitted":true'),
        @($sample.run,('0'*32)),@($report,'Q533.CLEAR.OK'),@('2026-12-31','2027-01-01'),
        @($seed.lineage,('a'*64)),@($receipt.digest,'x'),@($receipt.sha256,('1'*64)),@('"held":','"extra":1,"held":'))) {
        [IO.File]::WriteAllText("$held\review.json",$json.Replace($pair[0],$pair[1]))
        Reject-533 {Read-CaptureResult $check}
    }
    [IO.File]::WriteAllText("$held\review.json",$json)
    [IO.File]::AppendAllText("$held\review.bin",'x')
    Reject-533 {Read-CaptureResult $check}
    [IO.File]::WriteAllBytes("$held\review.bin",$bytes)
    Write-TimingOnce "$held\unexpected" 'extra'
    Reject-533 {Read-CaptureResult $check}
} finally {
    $full=(Resolve-Path -LiteralPath $testDir).ProviderPath
    if ($full -ceq $testDir -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        [IO.Path]::GetFileName($full) -cmatch '\Acapture533-[a-f0-9]{32}\z' -and
        !((Get-Item -LiteralPath $full).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}
function Test-CaptureFlow([string]$Fault) {
    $calls=@{hosts=0;starts=0;removed=0;prompts=0}
    $fake=[pscustomobject]@{}
    $fake|Add-Member ScriptMethod GetFolder {return 'root'}
    $check=@{sid=$sample.sid}
    function Assert-CaptureUnused { }
    function Confirm-RothCaptureHost($Folder,$Check,[switch]$Completed) {
        $calls.hosts++
        Expect-533 ($Folder -ceq 'root' -and ($Completed.IsPresent -eq ($calls.hosts -eq 3)))
        if ($Fault -ceq 'recovered' -and $calls.hosts -eq 2) {throw 'Recovered'}
    }
    function Get-Credential($UserName,$Message) {
        $calls.prompts++
        $mock=[Security.SecureString]::new()
        $mock.AppendChar('X')
        return [pscustomobject]@{UserName=$UserName;Password=$mock}
    }
    function New-RothCapturePackage {return @{HOLD=$true}}
    function Get-RothCaptureProgram {return 'fixture'}
    function Publish-RothCapturePackage { }
    function Read-CapturePackage { }
    function Register-RothCaptureJob($Scheduler,$Folder,$Check,$Credential) {
        $Check.registered=$true
        $Check.retireTime=0
    }
    function Start-RothCaptureJob($Folder,$Check) {
        $calls.starts++
        $Check.Remove('retireTime')
        if ($Fault -ceq 'unknown') {throw 'Uncertain'}
        $Check.retireTime=1
    }
    function Assert-RothFundingPackage { }
    function Read-CaptureResult {return 'C533.30.02-20'}
    function Remove-RothCaptureJob { $calls.removed++ }
    $check.pin='0'*64
    $result=Invoke-RothCaptureStep $fake $check -CheckOnly
    Expect-533 ($result.held -and !$result.trading -and !$result.installed -and
        !$calls.prompts -and !$calls.starts -and !$calls.removed)
    $calls.hosts=0
    if ($Fault) {Reject-533 { Invoke-RothCaptureStep $fake $check }}
    else {
        $result=Invoke-RothCaptureStep $fake $check
        Expect-533 ($result.code -ceq 'C533.30.02-20' -and $result.held -and !$result.trading -and !$result.bound)
    }
    Expect-533 ($calls.prompts -eq 1 -and $calls.starts -eq [int]($Fault -cne 'recovered') -and
        $calls.removed -eq [int](!$Fault))
}
foreach ($fault533 in '','recovered','unknown') {Test-CaptureFlow $fault533}
Write-Output 'Capture package, held state, code redaction and exclusive one-use checks passed.'
