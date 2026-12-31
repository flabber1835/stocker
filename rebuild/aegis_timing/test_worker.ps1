#requires -Version 5.1
param([Parameter(Mandatory)][string]$TemporaryRoot)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\split_smb.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_ops\worker.ps1"
. "$PSScriptRoot\..\aegis_ops\alerts.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-TimingBlock([scriptblock]$Action) {
    $failed=$false
    try { $null=& $Action } catch { $failed=$true }
    if (!$failed) { throw 'Unexpected rehearsal success' }
}

$script:clock524=1798743600000L
$bootFixture=$clock524-1000000
$good524='{"version":1,"held":true,"trading":false,"bound":false,"calls":13,"assets":20,"rows1":10000,"rows2":10000,"first_ms":800,"second_ms":900,"clock_ms":300,"total_ms":2000,"passed":true}'
$slow524=$good524.Replace('2000','2001').Replace('300','301').Replace('"passed":true','"passed":false')
Assert-AegisTransport ((ConvertFrom-TimingOutput $good524).passed -and !(ConvertFrom-TimingOutput $slow524).passed)
foreach ($bad in ($good524.Replace('true','false')),($good524.Replace('false','true')),
        ($good524.Replace('300','299')),($good524.Replace('"rows1":10000','"rows1":9999')),
        ($good524.Replace('300','301').Replace('2000','2001')),
        ($good524.Replace('2000','1997')),($good524.Replace('2000','2001')),($good524.Replace('13','12')),
        ($good524.Replace('10000','19')),($good524.Replace('10000','100001')),($good524.Replace('300','0')),
        ($good524.Replace('20,','22,')),($good524+' '),($good524.Replace('}',',"cash":4}'))) {
    Expect-TimingBlock { ConvertFrom-TimingOutput $bad }
}
Assert-TimingWindow 1798727400000L
Assert-TimingWindow 1798750679999L
Expect-TimingBlock { Assert-TimingWindow 1798727399999L }
Expect-TimingBlock { Assert-TimingWindow 1798750680000L }
$info524=Get-TimingStartInfo
Assert-AegisTransport ($info524.CreateNoWindow -and !$info524.UseShellExecute -and
    $info524.RedirectStandardInput -and $info524.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth524\timing.mjs"' -and
    $info524.EnvironmentVariables.Count -eq 2)

# Exercise the actual one-use claim and the entire private dispatch using fixture directories.
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function Assert-RothReaderAccess {}
function Read-RothProtectedInput($Path) {
    Assert-AegisTransport ($Path.EndsWith('binding.bin') -and
        [IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run524)
    return [pscustomobject]@{account_number='00001234';run=$run524;sid='fixture';market='c'*64}
}
function Read-RothReaderMarket { return @{key='dummy-key';secret='dummy-secret'} }
function Get-RothReaderClock { return $script:clock524 }
function Get-RothOpsStop { return $script:stopped524 }
function Assert-RothReaderText {}
function Test-RothSupportEngine { return @{boot=[DateTimeOffset]::FromUnixTimeMilliseconds($bootFixture).UtcTicks} }
function Read-RothReaderData { return $script:selected524 }
function Assert-RothReaderSelection($Service,$Frame,$Kind) {
    Assert-AegisTransport ($Frame.source -ceq 'seed' -and $Frame.next -ceq '2026-12-31' -and
        $Frame.close -ceq '2026-12-30' -and $Kind -ceq 'opening')
    return $script:selected524
}
function Read-RothReaderRelease {}
function Read-RothOpsPin {}
function Assert-RothOpsAccess {}
function Invoke-TimingNode($Payload) {
    $script:reads524++
    Assert-AegisTransport ($Payload.expected -ceq '00001234' -and $Payload.mode -ceq 'timing' -and
        $Payload.Count -eq 5 -and $Payload.provider.key -ceq 'dummy-key' -and $Payload.boot -eq $bootFixture)
    if ($case -ceq 'interrupted') { throw 'Simulated lost completion' }
    if ($case -ceq 'late') { $script:clock524+=90000 }
    if ($case -ceq 'changed') { $script:selected524+=' ' }
    if ($case -ceq 'halted') { $script:stopped524=$true }
    if ($case -ceq 'slow') { return ConvertFrom-TimingOutput $slow524 }
    return ConvertFrom-TimingOutput $good524
}
$parent524=(Get-Item -LiteralPath $TemporaryRoot).FullName
$rootTest=Join-Path $parent524 ('timing-test-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $rootTest
$run524='5'*32
try {
    $hashes524=[ordered]@{}
    foreach ($item in 'HOLD','worker.ps1','timing.py','timing.mjs','timing_entry.py') {
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
        $hashes524[$item]=(Get-FileHash -LiteralPath "$rootTest\$item").Hash.ToLowerInvariant()
    }
    $manifest524=[ordered]@{version=1;build='b'*40;sid='fixture';run=$run524;boot=$bootFixture;ops='d'*64;files=$hashes524}
    [IO.File]::WriteAllText("$rootTest\release.json",($manifest524|ConvertTo-Json -Compress -Depth 4))
    $pin524=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
    $package524=Read-TimingPackage $rootTest $pin524
    Expect-TimingBlock { Read-TimingPackage $rootTest ('e'*64) }
    [IO.File]::WriteAllText("$rootTest\timing.py",'changed')
    Expect-TimingBlock { Read-TimingPackage $rootTest $pin524 }
    [IO.File]::WriteAllText("$rootTest\timing.py",'fixture')
    foreach ($case in 'success','late','interrupted','changed','halted','stopped','lateStart','slow','armed') {
        $privateTest=Join-Path $parent524 ('review-test-'+[guid]::NewGuid().ToString('N'))
        $null=New-Item -ItemType Directory -Path $privateTest
        try {
            $script:clock524=1798743600000L
            if ($case -ceq 'lateStart') { $script:clock524=1798750680000L }
            $script:stopped524=$case -ceq 'stopped'
            $script:selected524=@{result=@{lineage='a'*64;shared_sha256='b'*64;recovery_hold=$true
                trading_enabled=($case -ceq 'armed')}}|ConvertTo-Json -Compress
            $script:reads524=0
            $contextTest=@{root=$rootTest;digest=$pin524;package=$package524;private=$privateTest;config=@{}
                bases=@{reader=$rootTest;support=$rootTest;ops=$rootTest;prior=$rootTest};service=$privateTest
                readerDir=$privateTest;reader=@{run=$run524;sid='fixture';market='c'*64;support='a'*40}}
            if ($case -cin 'success','slow') {
                Invoke-TimingReview $contextTest
                $wire524=[IO.File]::ReadAllText("$privateTest\timing.json")
                $expectedWire=if ($case -ceq 'slow') { $slow524 } else { $good524 }
                Assert-AegisTransport ($wire524 -cnotmatch '00001234|1367|dummy' -and $wire524.Contains($expectedWire))
            } else {
                Expect-TimingBlock { Invoke-TimingReview $contextTest }
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\timing.json"))
            }
            Expect-TimingBlock { Invoke-TimingReview $contextTest }
            Assert-AegisTransport ([IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run524 -and
                $script:reads524 -eq [int]($case -cnotin 'stopped','lateStart','armed'))
        } finally {
            foreach ($leaf in 'timing.claim','timing.json') { [IO.File]::Delete("$privateTest\$leaf") }
            [IO.Directory]::Delete($privateTest)
        }
    }
} finally {
    foreach ($leaf in @($hashes524.Keys)+'release.json') { [IO.File]::Delete("$rootTest\$leaf") }
    [IO.Directory]::Delete($rootTest)
}
Write-Output 'PASS timing package, slow sample, expiry, interruption, non-replay, stop and redaction'
