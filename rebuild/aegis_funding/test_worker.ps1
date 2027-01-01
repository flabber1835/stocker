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

function Expect-FundingBlock([scriptblock]$Action) {
    $failed=$false
    try { $null=& $Action } catch { $failed=$true }
    if (!$failed) { throw 'Unexpected rehearsal success' }
}

$script:clock520=1799071234567L
$script:reviewed520=[ordered]@{account_number='00001234';cash='1367.80';settled=$true;clear=$true
    confirmed=$clock520;close='2026-12-31';next='2027-01-04';shared_sha256='a'*64;lineage='b'*64}
$bootFixture=$clock520-1000000
$good520='{"version":1,"held":true,"trading":false,"bound":false,"matched":true,"missing":6,"window":"preopen","equities":20,"sleeve":true}'
$sample520=[pscustomobject]$reviewed520
Assert-FundingOwner $sample520 '00001234' $bootFixture ($clock520+299999)
Expect-FundingBlock { Assert-FundingOwner $sample520 '1234' $bootFixture $clock520 }
Expect-FundingBlock { Assert-FundingOwner $sample520 '00001234' $bootFixture ($clock520+300000) }
Expect-FundingBlock { Assert-FundingOwner $sample520 '00001234' ($clock520+1) $clock520 }
foreach ($change in @(@{cash='0.00'},@{cash='007.00'},@{cash='-1.00'},@{cash=12},@{clear=$false},
        @{settled='true'},@{clear=$null},@{confirmed=3},@{lineage='no'},@{date='wrong'})) {
    $badOwner=$reviewed520|ConvertTo-Json -Compress|ConvertFrom-Json
    foreach ($field in $change.Keys) {
        $badOwner|Add-Member -MemberType NoteProperty -Name $field -Value $change[$field] -Force
    }
    Expect-FundingBlock { Assert-FundingOwner $badOwner '00001234' $bootFixture $clock520 }
}
$ok520=ConvertFrom-FundingOutput $good520
Assert-AegisTransport ($ok520.held -and $ok520.missing -eq 6)
foreach ($bad in ($good520.Replace('true','false')),($good520.Replace('false','true')),
        ($good520.Replace('20','21')),($good520.Replace('6','1')),($good520.Replace('preopen','expired')),
        ($good520+' '),($good520.Replace('}',',"cash":"1367.80"}'))) {
    Expect-FundingBlock { ConvertFrom-FundingOutput $bad }
}
$info520=Get-FundingStartInfo
Assert-AegisTransport ($info520.CreateNoWindow -and !$info520.UseShellExecute -and
    $info520.RedirectStandardInput -and $info520.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth520\funding.mjs"' -and
    $info520.EnvironmentVariables.Count -eq 2)

# Exercise the actual one-use claim and the entire private dispatch using fixture directories.
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function Assert-RothReaderAccess {}
function Read-RothProtectedInput($Path) {
    if ($Path.EndsWith('owner.bin')) { return [pscustomobject]$script:reviewed520 }
    return [pscustomobject]@{account_number='00001234';run=$run520;sid='fixture';market='c'*64}
}
function Read-RothReaderMarket { return @{key='dummy-key';secret='dummy-secret'} }
function Get-RothReaderClock { return $script:clock520 }
function Get-RothOpsStop { return $script:stopped520 }
function Assert-RothReaderText {}
function Test-RothSupportEngine { return @{boot=[DateTimeOffset]::FromUnixTimeMilliseconds($bootFixture).UtcTicks} }
function Assert-RothReaderSelection($Service,$Frame,$Kind) {
    Assert-AegisTransport ($Frame.source -ceq 'independent' -and $Frame.next -ceq '2027-01-04' -and $Kind -ceq 'opening')
    return $script:selected520
}
function Read-RothReaderRelease {}
function Read-RothOpsPin {}
function Assert-RothOpsAccess {}
function Invoke-FundingNode($Payload) {
    $script:reads520++
    Assert-AegisTransport ($Payload.expected -ceq '00001234' -and $Payload.owner.cash -ceq '1367.80' -and
        !$Payload.owner.Contains('account_number') -and $Payload.mode -ceq 'funding' -and
        $Payload.provider.key -ceq 'dummy-key' -and $Payload.boot -eq $bootFixture)
    if ($case -ceq 'interrupted') { throw 'Simulated lost completion' }
    if ($case -ceq 'late') { $script:clock520+=300000 }
    if ($case -ceq 'bell') { $script:clock520+=1000 }
    if ($case -ceq 'changed') { $script:selected520='replaced' }
    if ($case -ceq 'halted') { $script:stopped520=$true }
    return ConvertFrom-FundingOutput $good520
}
$parent520=(Get-Item -LiteralPath $TemporaryRoot).FullName
$rootTest=Join-Path $parent520 ('funding-test-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $rootTest
$run520='5'*32
try {
    $hashes520=[ordered]@{}
    foreach ($item in 'HOLD','owner.bin','worker.ps1','funding.py','funding.mjs','funding_entry.py','sizing.py') {
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
        $hashes520[$item]=(Get-FileHash -LiteralPath "$rootTest\$item").Hash.ToLowerInvariant()
    }
    $manifest520=[ordered]@{version=2;build='b'*40;sid='fixture';run=$run520;boot=$bootFixture;ops='d'*64;files=$hashes520}
    # A valid manifest hash alone cannot authorize the old format or an incomplete module list.
    foreach ($fault in 'old','omitted','extra') {
        $bad=$manifest520|ConvertTo-Json -Compress -Depth 4|ConvertFrom-Json
        if ($fault -ceq 'old') { $bad.version=1 }
        if ($fault -ceq 'omitted') { $bad.files.PSObject.Properties.Remove('sizing.py') }
        if ($fault -ceq 'extra') { $bad.files|Add-Member -NotePropertyName 'other.py' -NotePropertyValue ('e'*64) }
        [IO.File]::WriteAllText("$rootTest\release.json",($bad|ConvertTo-Json -Compress -Depth 4))
        $badPin=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
        Expect-FundingBlock { Read-FundingPackage $rootTest $badPin }
    }
    [IO.File]::WriteAllText("$rootTest\release.json",($manifest520|ConvertTo-Json -Compress -Depth 4))
    $pin520=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
    $package520=Read-FundingPackage $rootTest $pin520
    Expect-FundingBlock { Read-FundingPackage $rootTest ('e'*64) }
    [IO.File]::Delete("$rootTest\sizing.py")
    Expect-FundingBlock { Read-FundingPackage $rootTest $pin520 }
    [IO.File]::WriteAllText("$rootTest\sizing.py",'substituted')
    Expect-FundingBlock { Read-FundingPackage $rootTest $pin520 }
    [IO.File]::WriteAllText("$rootTest\sizing.py",'fixture')
    [IO.File]::WriteAllText("$rootTest\extra.py",'fixture')
    try { Expect-FundingBlock { Read-FundingPackage $rootTest $pin520 } }
    finally { [IO.File]::Delete("$rootTest\extra.py") }
    [IO.File]::WriteAllText("$rootTest\funding.py",'changed')
    Expect-FundingBlock { Read-FundingPackage $rootTest $pin520 }
    [IO.File]::WriteAllText("$rootTest\funding.py",'fixture')
    foreach ($case in 'success','late','interrupted','changed','halted','stopped','bell') {
        $privateTest=Join-Path $parent520 ('review-test-'+[guid]::NewGuid().ToString('N'))
        $null=New-Item -ItemType Directory -Path $privateTest
        try {
            if ($case -ceq 'bell') { $reviewed520.confirmed=(Get-RothAlertStart $reviewed520.next)-121000 }
            $script:clock520=$reviewed520.confirmed
            $script:stopped520=$case -ceq 'stopped'
            $script:selected520='fixed'
            $script:reads520=0
            $contextTest=@{root=$rootTest;digest=$pin520;package=$package520;private=$privateTest;config=@{}
                bases=@{reader=$rootTest;support=$rootTest;ops=$rootTest;prior=$rootTest};service=$privateTest
                readerDir=$privateTest;reader=@{run=$run520;sid='fixture';market='c'*64;support='a'*40}}
            if ($case -ceq 'success') {
                Invoke-FundingReview $contextTest
                $wire520=[IO.File]::ReadAllText("$privateTest\result.json")
                Assert-AegisTransport ($wire520 -cnotmatch '00001234|1367|dummy' -and $wire520.Contains($good520))
            } else {
                Expect-FundingBlock { Invoke-FundingReview $contextTest }
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\result.json"))
            }
            Expect-FundingBlock { Invoke-FundingReview $contextTest }
            Assert-AegisTransport ([IO.File]::ReadAllText("$privateTest\funding.claim") -ceq $run520 -and
                $script:reads520 -eq [int]($case -cne 'stopped'))
        } finally {
            foreach ($leaf in 'funding.claim','result.json') { [IO.File]::Delete("$privateTest\$leaf") }
            [IO.Directory]::Delete($privateTest)
        }
    }
} finally {
    foreach ($leaf in @($hashes520.Keys)+'release.json') { [IO.File]::Delete("$rootTest\$leaf") }
    [IO.Directory]::Delete($rootTest)
}
Write-Output 'PASS funding package, exact cash, expiry, interruption, non-replay, stop and redaction'
