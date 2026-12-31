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

$script:clock529=1798758000000L
$bootFixture=$clock529-1000000
$good529='{"version":1,"held":true,"trading":false,"bound":false,"calls":3,"assets":20,"rows1":10000,"rows2":10000,"gzip":true,"setup_ms":411,"account_ms":200,"headers1_ms":80,"body1_ms":800,"validate1_ms":50,"headers2_ms":97,"body2_ms":197,"validate2_ms":61,"bytes1":9540000,"bytes2":1260000,"decoded2":9540001,"total_ms":1896}'
$plain529=$good529.Replace('"gzip":true','"gzip":false').Replace('1260000','9540001')
Assert-AegisTransport ((ConvertFrom-TimingOutput $good529).gzip -and !(ConvertFrom-TimingOutput $plain529).gzip)
Assert-AegisTransport ((ConvertFrom-TimingOutput $good529.Replace('1896','1889')).gzip)
foreach ($bad in ($good529.Replace('"held":true','"held":false')),($good529.Replace('false','true')),
        ($good529.Replace('1896','1897')),($good529.Replace('1896','1888')),
        ($good529.Replace('411','0').Replace('1896','1485')),($good529.Replace('"setup_ms":411,','')),
        ($good529.Replace('800','59000').Replace('1896','60096')),
        ($good529.Replace('"gzip":true','"gzip":false')),($good529.Replace('"gzip":true','"gzip":1')),
        ($good529.Replace('"rows1":10000','"rows1":9999')),($good529.Replace('"calls":3','"calls":13')),
        ($good529.Replace('1260000','0')),($good529.Replace('9540001','10000000')),
        ($good529.Replace('9540000','"9540000"')),($good529.Replace('197','"197"')),
        ($good529.Replace('10000','19')),($good529.Replace('10000','100001')),
        ($good529.Replace('"assets":20','"assets":22')),($good529+' '),($good529.Replace('}',',"cash":4}')),
        ($good529.Replace('"calls":3','"calls":3,"calls":3')),
        ($good529.Replace('"calls":3,"assets":20','"assets":20,"calls":3'))) {
    Expect-TimingBlock { ConvertFrom-TimingOutput $bad }
}
Assert-TimingWindow 1798753620000L
Assert-TimingWindow 1798790399999L
Expect-TimingBlock { Assert-TimingWindow 1798753619999L }
Expect-TimingBlock { Assert-TimingWindow 1798790400000L }
$info529=Get-TimingStartInfo
Assert-AegisTransport ($info529.CreateNoWindow -and !$info529.UseShellExecute -and
    $info529.RedirectStandardInput -and $info529.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth529\timing.mjs"' -and
    $info529.EnvironmentVariables.Count -eq 2)

# Exercise the actual one-use claim and the entire private dispatch using fixture directories.
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function Assert-RothReaderAccess {}
function Read-RothProtectedInput($Path) {
    Assert-AegisTransport ($Path.EndsWith('binding.bin') -and
        [IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run529)
    return [pscustomobject]@{account_number='00001234';run=$run529;sid='fixture';market='c'*64}
}
function Read-RothReaderMarket { return @{key='dummy-key';secret='dummy-secret'} }
function Get-RothReaderClock { return $script:clock529 }
function Get-RothOpsStop { return $script:stopped529 }
function Assert-RothReaderText {}
function Test-RothSupportEngine { return @{boot=[DateTimeOffset]::FromUnixTimeMilliseconds($bootFixture).UtcTicks} }
function Read-RothReaderData { return $script:selected529 }
function Assert-RothReaderSelection($Service,$Frame,$Kind) {
    Assert-AegisTransport ($Frame.source -ceq 'independent' -and $Frame.next -ceq '2027-01-04' -and
        $Frame.close -ceq '2026-12-31' -and $Kind -ceq 'opening')
    return $script:selected529
}
function Read-RothReaderRelease {}
function Read-RothOpsPin {}
function Assert-RothOpsAccess {}
function Invoke-TimingNode($Payload) {
    $script:reads529++
    Assert-AegisTransport ($Payload.expected -ceq '00001234' -and $Payload.mode -ceq 'timing' -and
        $Payload.Count -eq 5 -and $Payload.provider.key -ceq 'dummy-key' -and $Payload.boot -eq $bootFixture)
    if ($case -ceq 'interrupted') { throw 'Simulated lost completion' }
    if ($case -ceq 'midnight') { $script:clock529++ }
    if ($case -ceq 'late') { $script:clock529+=90000 }
    if ($case -ceq 'changed') { $script:selected529+=' ' }
    if ($case -ceq 'halted') { $script:stopped529=$true }
    if ($case -ceq 'plain') { return ConvertFrom-TimingOutput $plain529 }
    return ConvertFrom-TimingOutput $good529
}
$parent529=(Get-Item -LiteralPath $TemporaryRoot).FullName
$rootTest=Join-Path $parent529 ('timing-test-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $rootTest
$run529='5'*32
try {
    $hashes529=[ordered]@{}
    foreach ($item in 'HOLD','worker.ps1','timing.py','timing.mjs','timing_entry.py') {
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
        $hashes529[$item]=(Get-FileHash -LiteralPath "$rootTest\$item").Hash.ToLowerInvariant()
    }
    $manifest529=[ordered]@{version=1;build='b'*40;sid='fixture';run=$run529;boot=$bootFixture;ops='d'*64;files=$hashes529}
    [IO.File]::WriteAllText("$rootTest\release.json",($manifest529|ConvertTo-Json -Compress -Depth 4))
    $pin529=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
    $package529=Read-TimingPackage $rootTest $pin529
    Expect-TimingBlock { Read-TimingPackage $rootTest ('e'*64) }
    [IO.File]::WriteAllText("$rootTest\timing.py",'changed')
    Expect-TimingBlock { Read-TimingPackage $rootTest $pin529 }
    [IO.File]::WriteAllText("$rootTest\timing.py",'fixture')
    foreach ($case in 'success','late','interrupted','changed','halted','stopped','lateStart','plain','armed','midnight','tooEarly') {
        $privateTest=Join-Path $parent529 ('review-test-'+[guid]::NewGuid().ToString('N'))
        $null=New-Item -ItemType Directory -Path $privateTest
        try {
            $script:clock529=1798758000000L
            if ($case -ceq 'midnight') { $script:clock529=1798790399999L }
            if ($case -ceq 'tooEarly') { $script:clock529=1798753619999L }
            if ($case -ceq 'lateStart') { $script:clock529=1798790400000L }
            $script:stopped529=$case -ceq 'stopped'
            $script:selected529=@{result=@{lineage='a'*64;shared_sha256='b'*64;recovery_hold=$true
                trading_enabled=($case -ceq 'armed')}}|ConvertTo-Json -Compress
            $script:reads529=0
            $contextTest=@{root=$rootTest;digest=$pin529;package=$package529;private=$privateTest;config=@{}
                bases=@{reader=$rootTest;support=$rootTest;ops=$rootTest;prior=$rootTest};service=$privateTest
                readerDir=$privateTest;reader=@{run=$run529;sid='fixture';market='c'*64;support='a'*40}}
            if ($case -cin 'success','plain') {
                Invoke-TimingReview $contextTest
                $wire529=[IO.File]::ReadAllText("$privateTest\timing.json")
                $expectedWire=if ($case -ceq 'plain') { $plain529 } else { $good529 }
                Assert-AegisTransport ($wire529 -cnotmatch '00001234|1367|dummy' -and $wire529.Contains($expectedWire))
            } else {
                Expect-TimingBlock { Invoke-TimingReview $contextTest }
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\timing.json"))
            }
            Expect-TimingBlock { Invoke-TimingReview $contextTest }
            Assert-AegisTransport ([IO.File]::ReadAllText("$privateTest\timing.claim") -ceq $run529 -and
                $script:reads529 -eq [int]($case -cnotin 'stopped','lateStart','armed','tooEarly'))
        } finally {
            foreach ($leaf in 'timing.claim','timing.json') { [IO.File]::Delete("$privateTest\$leaf") }
            [IO.Directory]::Delete($privateTest)
        }
    }
} finally {
    foreach ($leaf in @($hashes529.Keys)+'release.json') { [IO.File]::Delete("$rootTest\$leaf") }
    [IO.Directory]::Delete($rootTest)
}
Write-Output 'PASS directory package, gzip and identity, expiry, interruption, non-replay, stop and redaction'
