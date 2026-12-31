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

$script:clock526=1798743600000L
$bootFixture=$clock526-1000000
$good526='{"version":1,"held":true,"trading":false,"bound":false,"calls":13,"assets":20,"rows1":10000,"rows2":10000,"setup_ms":411,"first_ms":800,"second_ms":900,"clock_ms":300,"read_ms":2000,"total_ms":2411,"passed":true}'
$slow526=$good526.Replace('2000','2001').Replace('300','301').Replace('2411','2412').Replace('"passed":true','"passed":false')
Assert-AegisTransport ((ConvertFrom-TimingOutput $good526).passed -and !(ConvertFrom-TimingOutput $slow526).passed)
$rounded526=$good526.Replace('2411','2410').Replace('300','302')
Assert-AegisTransport ((ConvertFrom-TimingOutput $rounded526).passed)
foreach ($bad in ($good526.Replace('true','false')),($good526.Replace('false','true')),
        ($good526.Replace('2411','2412')),($good526.Replace('2411','2409')),
        ($good526.Replace('"setup_ms":411','"setup_ms":0').Replace('2411','2000')),
        ($good526.Replace('300','303')),($good526.Replace('"setup_ms":411,','')),
        ($good526.Replace('300','299')),($good526.Replace('"rows1":10000','"rows1":9999')),
        ($good526.Replace('300','301').Replace('2411','2412').Replace('2000','2001')),
        ($good526.Replace('2000','1997')),($good526.Replace('2000','2001')),($good526.Replace('13','12')),
        ($good526.Replace('10000','19')),($good526.Replace('10000','100001')),($good526.Replace('300','0')),
        ($good526.Replace('20,','22,')),($good526+' '),($good526.Replace('}',',"cash":4}'))) {
    Expect-TimingBlock { ConvertFrom-TimingOutput $bad }
}
Assert-TimingWindow 1798727400000L
Assert-TimingWindow 1798750679999L
Expect-TimingBlock { Assert-TimingWindow 1798727399999L }
Expect-TimingBlock { Assert-TimingWindow 1798750680000L }
$info526=Get-TimingStartInfo
Assert-AegisTransport ($info526.CreateNoWindow -and !$info526.UseShellExecute -and
    $info526.RedirectStandardInput -and $info526.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth526\timing.mjs"' -and
    $info526.EnvironmentVariables.Count -eq 2)

# Exercise the actual one-use claim and the entire private dispatch using fixture directories.
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function Assert-RothReaderAccess {}
function Read-RothProtectedInput($Path) {
    Assert-AegisTransport ($Path.EndsWith('binding.bin') -and
        [IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run526)
    return [pscustomobject]@{account_number='00001234';run=$run526;sid='fixture';market='c'*64}
}
function Read-RothReaderMarket { return @{key='dummy-key';secret='dummy-secret'} }
function Get-RothReaderClock { return $script:clock526 }
function Get-RothOpsStop { return $script:stopped526 }
function Assert-RothReaderText {}
function Test-RothSupportEngine { return @{boot=[DateTimeOffset]::FromUnixTimeMilliseconds($bootFixture).UtcTicks} }
function Read-RothReaderData { return $script:selected526 }
function Assert-RothReaderSelection($Service,$Frame,$Kind) {
    Assert-AegisTransport ($Frame.source -ceq 'seed' -and $Frame.next -ceq '2026-12-31' -and
        $Frame.close -ceq '2026-12-30' -and $Kind -ceq 'opening')
    return $script:selected526
}
function Read-RothReaderRelease {}
function Read-RothOpsPin {}
function Assert-RothOpsAccess {}
function Invoke-TimingNode($Payload) {
    $script:reads526++
    Assert-AegisTransport ($Payload.expected -ceq '00001234' -and $Payload.mode -ceq 'timing' -and
        $Payload.Count -eq 5 -and $Payload.provider.key -ceq 'dummy-key' -and $Payload.boot -eq $bootFixture)
    if ($case -ceq 'interrupted') { throw 'Simulated lost completion' }
    if ($case -ceq 'late') { $script:clock526+=90000 }
    if ($case -ceq 'changed') { $script:selected526+=' ' }
    if ($case -ceq 'halted') { $script:stopped526=$true }
    if ($case -ceq 'slow') { return ConvertFrom-TimingOutput $slow526 }
    return ConvertFrom-TimingOutput $good526
}
$parent526=(Get-Item -LiteralPath $TemporaryRoot).FullName
$rootTest=Join-Path $parent526 ('timing-test-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $rootTest
$run526='5'*32
try {
    $hashes526=[ordered]@{}
    foreach ($item in 'HOLD','worker.ps1','timing.py','timing.mjs','timing_entry.py') {
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
        $hashes526[$item]=(Get-FileHash -LiteralPath "$rootTest\$item").Hash.ToLowerInvariant()
    }
    $manifest526=[ordered]@{version=1;build='b'*40;sid='fixture';run=$run526;boot=$bootFixture;ops='d'*64;files=$hashes526}
    [IO.File]::WriteAllText("$rootTest\release.json",($manifest526|ConvertTo-Json -Compress -Depth 4))
    $pin526=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
    $package526=Read-TimingPackage $rootTest $pin526
    Expect-TimingBlock { Read-TimingPackage $rootTest ('e'*64) }
    [IO.File]::WriteAllText("$rootTest\timing.py",'changed')
    Expect-TimingBlock { Read-TimingPackage $rootTest $pin526 }
    [IO.File]::WriteAllText("$rootTest\timing.py",'fixture')
    foreach ($case in 'success','late','interrupted','changed','halted','stopped','lateStart','slow','armed') {
        $privateTest=Join-Path $parent526 ('review-test-'+[guid]::NewGuid().ToString('N'))
        $null=New-Item -ItemType Directory -Path $privateTest
        try {
            $script:clock526=1798743600000L
            if ($case -ceq 'lateStart') { $script:clock526=1798750680000L }
            $script:stopped526=$case -ceq 'stopped'
            $script:selected526=@{result=@{lineage='a'*64;shared_sha256='b'*64;recovery_hold=$true
                trading_enabled=($case -ceq 'armed')}}|ConvertTo-Json -Compress
            $script:reads526=0
            $contextTest=@{root=$rootTest;digest=$pin526;package=$package526;private=$privateTest;config=@{}
                bases=@{reader=$rootTest;support=$rootTest;ops=$rootTest;prior=$rootTest};service=$privateTest
                readerDir=$privateTest;reader=@{run=$run526;sid='fixture';market='c'*64;support='a'*40}}
            if ($case -cin 'success','slow') {
                Invoke-TimingReview $contextTest
                $wire526=[IO.File]::ReadAllText("$privateTest\timing.json")
                $expectedWire=if ($case -ceq 'slow') { $slow526 } else { $good526 }
                Assert-AegisTransport ($wire526 -cnotmatch '00001234|1367|dummy' -and $wire526.Contains($expectedWire))
            } else {
                Expect-TimingBlock { Invoke-TimingReview $contextTest }
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\timing.json"))
            }
            Expect-TimingBlock { Invoke-TimingReview $contextTest }
            Assert-AegisTransport ([IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run526 -and
                $script:reads526 -eq [int]($case -cnotin 'stopped','lateStart','armed'))
        } finally {
            foreach ($leaf in 'timing.claim','timing.json') { [IO.File]::Delete("$privateTest\$leaf") }
            [IO.Directory]::Delete($privateTest)
        }
    }
} finally {
    foreach ($leaf in @($hashes526.Keys)+'release.json') { [IO.File]::Delete("$rootTest\$leaf") }
    [IO.Directory]::Delete($rootTest)
}
Write-Output 'PASS prepared timing package, slow sample, expiry, interruption, non-replay, stop and redaction'
