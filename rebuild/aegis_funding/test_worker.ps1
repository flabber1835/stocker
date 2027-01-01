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
    if (!$failed) { throw "Unexpected rehearsal success at $($MyInvocation.ScriptLineNumber)" }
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
function New-AegisPrivateDirectory($Path) {
    Assert-AegisTransport ($Path -ceq $privateTest)
    $null=[IO.Directory]::CreateDirectory($Path)
}
function Assert-FundingProof($Proof) {
    Assert-AegisSplitKeys $Proof @('watch','ops','shared_sha256','lineage','checkpoint_sha256','publication_sha256')
    $script:proofChecks520++
    if ($case -ceq 'invalid-proof') { throw 'Invalid independent proof' }
}
function Assert-FundingCustody($Service,$Sid,$Proof,[switch]$Worker) {
    $script:checks520++
    Assert-AegisTransport ($Worker -and $Service -ceq $privateTest -and $Sid -ceq $fixtureSid -and
        $script:checks520 -eq $script:proofChecks520 -and $Proof.watch -ceq ('1'*64) -and
        $Proof.ops -ceq ('d'*64) -and $Proof.publication_sha256 -ceq ('3'*64) -and
        (Test-Path -LiteralPath "$privateTest\funding.claim") -eq ($script:checks520 -gt 1))
    if ($case -ceq 'initial' -or ($case -ceq 'before-read' -and $script:checks520 -eq 2) -or
        ($case -ceq 'after-read' -and $script:checks520 -eq 3)) {
        return $Proof.publication_sha256
    }
    return '4'*64
}
function Read-RothProtectedInput($Path) {
    Assert-AegisTransport ($script:checks520 -eq 1 -and
        [IO.File]::ReadAllText("$privateTest\funding.claim") -ceq $run520)
    $script:opens520++
    if ($Path.EndsWith('owner.bin')) {
        $answer=$script:reviewed520|ConvertTo-Json -Compress|ConvertFrom-Json
        if ($case -ceq 'owner-lineage') { $answer.lineage='8'*64 }
        if ($case -ceq 'owner-archive') { $answer.shared_sha256='9'*64 }
        if ($case -ceq 'owner-session') { $answer.next='2027-01-05' }
        return $answer
    }
    return [pscustomobject]@{account_number='00001234';run=$run520;sid=$fixtureSid;market='c'*64}
}
function Read-RothReaderMarket {
    Assert-AegisTransport ($script:checks520 -eq 2)
    $script:providerReads520++
    return @{key='dummy-key';secret='dummy-secret'}
}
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
$fixtureSid='S-1-5-21-11-22-33-1102'
try {
    $hashes520=[ordered]@{}
    foreach ($item in 'HOLD','owner.bin','worker.ps1','funding.py','funding.mjs','funding_entry.py','sizing.py',
        'watch_upgrade.ps1','custody.ps1') {
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
        $hashes520[$item]=(Get-FileHash -LiteralPath "$rootTest\$item").Hash.ToLowerInvariant()
    }
    foreach ($build in 'b002864067a10759e00ad21753698ceb9fede5d3','d65ad37f7072f6930d70a7cf7786870baaedd6e8') {
        $observer=[ordered]@{version=2;build=$build;sid=$fixtureSid
            files=@{'ops-worker.ps1'=$hashes520['worker.ps1'].ToUpperInvariant()}}
        [IO.File]::WriteAllText("$rootTest\release.json",($observer|ConvertTo-Json -Compress -Depth 4))
        $observerPin=(Get-FileHash -LiteralPath "$rootTest\release.json").Hash.ToLowerInvariant()
        $bootstrap=@{sid=$fixtureSid;ops=$observerPin}
        if ($build.StartsWith('b002')) { Assert-FundingObserver $rootTest $bootstrap }
        else { Expect-FundingBlock { Assert-FundingObserver $rootTest $bootstrap } }
    }
    $proof=[ordered]@{watch='1'*64;ops='d'*64;shared_sha256='a'*64;lineage='b'*64
        checkpoint_sha256='2'*64;publication_sha256='3'*64}
    $manifest520=[ordered]@{version=3;build='b'*40;sid=$fixtureSid;run=$run520;boot=$bootFixture;ops='d'*64
        proof=$proof;publication='4'*64;files=$hashes520}
    # A valid manifest hash alone cannot authorize the old format or an incomplete module list.
    foreach ($fault in 'old','omitted','extra','ops','publication','watch','custody') {
        $bad=$manifest520|ConvertTo-Json -Compress -Depth 4|ConvertFrom-Json
        if ($fault -ceq 'old') { $bad.version=2 }
        if ($fault -ceq 'omitted') { $bad.files.PSObject.Properties.Remove('sizing.py') }
        if ($fault -ceq 'extra') { $bad.files|Add-Member -NotePropertyName 'other.py' -NotePropertyValue ('e'*64) }
        if ($fault -ceq 'ops') { $bad.proof.ops='c'*64 }
        if ($fault -ceq 'publication') { $bad.publication='invalid' }
        if ($fault -ceq 'watch') { $bad.files.PSObject.Properties.Remove('watch_upgrade.ps1') }
        if ($fault -ceq 'custody') { $bad.files.PSObject.Properties.Remove('custody.ps1') }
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
    foreach ($item in 'funding.py','watch_upgrade.ps1','custody.ps1') {
        [IO.File]::WriteAllText("$rootTest\$item",'changed')
        Expect-FundingBlock { Read-FundingPackage $rootTest $pin520 }
        [IO.File]::WriteAllText("$rootTest\$item",'fixture')
    }
    foreach ($case in 'success','late','interrupted','changed','halted','stopped','owner-lineage','owner-archive',
        'owner-session','invalid-proof','initial','before-read','after-read','bell') {
        $privateTest=Join-Path $parent520 ('review-test-'+[guid]::NewGuid().ToString('N'))
        New-FundingPrivateRun $privateTest
        try {
            Expect-FundingBlock { New-FundingPrivateRun $privateTest }
            if ($case -ceq 'bell') { $reviewed520.confirmed=(Get-RothAlertStart $reviewed520.next)-121000 }
            $script:clock520=$reviewed520.confirmed
            $script:stopped520=$case -ceq 'stopped'
            $script:selected520='fixed'
            $script:reads520=0
            $script:checks520=0
            $script:proofChecks520=0
            $script:opens520=0
            $script:providerReads520=0
            $contextTest=@{root=$rootTest;digest=$pin520;package=$package520;private=$privateTest;config=@{}
                bases=@{reader=$rootTest;support=$rootTest;ops=$rootTest;prior=$rootTest};service=$privateTest
                readerDir=$privateTest;reader=@{run=$run520;sid=$fixtureSid;market='c'*64;support='a'*40}}
            if ($case -ceq 'success') {
                Invoke-FundingReview $contextTest
                $wire520=[IO.File]::ReadAllText("$privateTest\result.json")
                Assert-AegisTransport ($wire520 -cnotmatch '00001234|1367|dummy' -and $wire520.Contains($good520) -and
                    $script:checks520 -eq 3 -and $script:proofChecks520 -eq 3)
            } else {
                Expect-FundingBlock { Invoke-FundingReview $contextTest }
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\result.json"))
            }
            if ($case -in 'initial','invalid-proof') {
                Assert-AegisTransport (!(Test-Path -LiteralPath "$privateTest\funding.claim") -and
                    !$script:reads520 -and !$script:opens520 -and !$script:providerReads520)
                continue
            }
            $expectedReads=[int]($case -notin 'stopped','owner-lineage','owner-archive','owner-session','before-read')
            Expect-FundingBlock { Invoke-FundingReview $contextTest }
            Assert-AegisTransport ([IO.File]::ReadAllText("$privateTest\funding.claim") -ceq $run520 -and
                $script:reads520 -eq $expectedReads -and $script:providerReads520 -eq $expectedReads -and
                $script:opens520 -eq 2)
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
