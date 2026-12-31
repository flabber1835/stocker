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

function Expect-532([bool]$Condition) {
    if (!$Condition) {throw "Capture test failed at line $($MyInvocation.ScriptLineNumber)"}
}
function Reject-532([scriptblock]$Body) {
    try {$null=& $Body} catch {return}
    throw "Capture accepted at line $($MyInvocation.ScriptLineNumber)"
}
function Get-LocalUser {throw 'No identity'}
function Get-Credential {throw 'No credential'}
function Get-AegisRecoveryScheduler {throw 'No scheduler'}
$when=[datetimeoffset]::Parse('2026-12-31T22:45:00Z').ToUnixTimeMilliseconds()
$sample=@{sid='S-1-5-21-11-22-33-1102';build='1'*40;run='2'*32;boot=639300000000000000L;ops='3'*64
    engine='4'*32;latest=$when+300000}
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
    Reject-532 {Assert-CaptureState $selection $bad $seed}
}
foreach ($key in 'close','next','recovery_hold','trading_enabled','status','lineage','shared_sha256') {
    $bad=$row.Clone()
    $bad[$key]=if ($key -ceq 'trading_enabled') {'false'} else {$false}
    Reject-532 {Assert-CaptureState @{source='seed';result=$bad} $published $seed}
}
foreach ($code in 'C532.00','C532.01','C532.30.01-10.02-12.12-17.21-300','C532.99') {
    Expect-532 ((Confirm-CaptureCode $code) -ceq $code)
}
foreach ($bad in $null,9,'c532.00','C532.00.01-1','C532.01.02-0','C532.11.01-12345','C532.01.00-1.00-2.00-3.00-4.00-5',
    'C532.31 private',('C532.11'+[char]10)) { Reject-532 { Confirm-CaptureCode $bad } }
$si=Get-CaptureStartInfo $sample.latest
Expect-532 ($si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth532\capture.mjs"' -and
    $si.RedirectStandardInput -and $si.RedirectStandardOutput -and $si.RedirectStandardError -and
    $si.EnvironmentVariables['AEGIS_CAPTURE_BEFORE'] -ceq [string]$sample.latest -and
    $si.CreateNoWindow -and !$si.UseShellExecute)

$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$testDir=Join-Path $parent ('capture532-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $testDir -ErrorAction Stop
try {
    $payload=New-RothCapturePackage $sample
    foreach ($leaf in $payload.Keys) { [IO.File]::WriteAllBytes((Join-Path $testDir $leaf),$payload[$leaf]) }
    $package=Read-CapturePackage $testDir $sample.pin
    Expect-532 ($package.boot -eq $sample.boot -and $package.latest -eq $sample.latest -and
        $package.run -ceq $sample.run -and $package.engine -ceq $sample.engine)
    function Assert-RothReaderAccess { }
    Assert-CaptureFiles "$PSScriptRoot\..\aegis_roth" $sample.sid $package.modules
    $package.modules.'guest.py'='F'*64
    Reject-532 {Assert-CaptureFiles "$PSScriptRoot\..\aegis_roth" $sample.sid $package.modules}
    Reject-532 {Read-CapturePackage $testDir ('0'*64)}
    foreach ($leaf in $payload.Keys) {
        $path=Join-Path $testDir $leaf
        [IO.File]::AppendAllText($path,'x')
        Reject-532 {Read-CapturePackage $testDir $sample.pin}
        [IO.File]::WriteAllBytes($path,$payload[$leaf])
    }
    function Assert-AegisPrivate { }
    function Get-RothReaderClock { return $when }
    function Confirm-CaptureSelection { return 'stable' }
    function Assert-RothOpsAccess { }
    function Read-RothOpsPin { }
    $record=@{reads=0;calls=0}
    function Read-RothReaderMarket {
        Expect-532 ([IO.File]::ReadAllText("$work\capture.claim") -ceq $sample.run)
        $record.reads++
        return @{key='synthetic';secret='synthetic'}
    }
    function Invoke-CaptureNode($Provider,$Latest) {
        Expect-532 ($Latest -eq $sample.latest -and $Provider.key -ceq 'synthetic')
        $record.calls++
        return 'C532.30.01-130'
    }
    $work=Join-Path $testDir 'scratch'
    $testProgram=Join-Path $testDir 'program'
    $null=New-Item -ItemType Directory -Path $work,$testProgram
    foreach ($leaf in $payload.Keys) {[IO.File]::WriteAllBytes((Join-Path $testProgram $leaf),$payload[$leaf])}
    $null=New-Item -ItemType File -Path "$testDir\writer.lock"
    $ctx=@{root=$testProgram;private=$work;service=$testDir;package=$package;digest=$sample.pin
        bases=@{support=$testDir};reader=@{market='test'}}
    $package.latest=$when
    Reject-532 {Invoke-CaptureReview $ctx}
    Expect-532 (!$record.reads -and !$record.calls -and !(Test-Path -LiteralPath "$work\capture.claim"))
    $package.latest=$sample.latest
    Invoke-CaptureReview $ctx
    Reject-532 {Invoke-CaptureReview $ctx}
    Expect-532 ($record.reads -eq 1 -and $record.calls -eq 1 -and
        [IO.File]::ReadAllText("$work\capture.code") -ceq 'C532.30.01-130')
} finally {
    $full=(Resolve-Path -LiteralPath $testDir).ProviderPath
    if ($full -ceq $testDir -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        [IO.Path]::GetFileName($full) -cmatch '\Acapture532-[a-f0-9]{32}\z' -and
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
        Expect-532 ($Folder -ceq 'root' -and ($Completed.IsPresent -eq ($calls.hosts -eq 3)))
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
    function Read-CaptureResult {return 'C532.30.02-20'}
    function Remove-RothCaptureJob { $calls.removed++ }
    $check.pin='0'*64
    $result=Invoke-RothCaptureStep $fake $check -CheckOnly
    Expect-532 ($result.held -and !$result.trading -and !$result.installed -and
        !$calls.prompts -and !$calls.starts -and !$calls.removed)
    $calls.hosts=0
    if ($Fault) {Reject-532 { Invoke-RothCaptureStep $fake $check }}
    else {
        $result=Invoke-RothCaptureStep $fake $check
        Expect-532 ($result.code -ceq 'C532.30.02-20' -and $result.held -and !$result.trading -and !$result.bound)
    }
    Expect-532 ($calls.prompts -eq 1 -and $calls.starts -eq [int]($Fault -cne 'recovered') -and
        $calls.removed -eq [int](!$Fault))
}
foreach ($fault532 in '','recovered','unknown') {Test-CaptureFlow $fault532}
Write-Output 'Capture package, held state, code redaction and exclusive one-use checks passed.'
