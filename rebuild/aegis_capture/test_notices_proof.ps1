#requires -Version 5.1
# Offline only: real manifest and receipt readers over a disposable file tree.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_timing\install.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\rate_worker.ps1"
. "$PSScriptRoot\paired_proof.ps1"
. "$PSScriptRoot\notices_proof.ps1"

function Expect-Proof([bool]$Value) {
    if (!$Value) { throw "Unexpected proof at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Proof([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

# Independent compact map hashes from the LF Git blobs of the four releases.
$maps=[ordered]@{
    review='7187f32424c518e6ffa55b08000d2fb21761a15e1f045f4eaafbbecb3588baac'
    replay='ad1e2c60ea47caa8d23649cdbcacb30994d99176f0a17527d33dc9d2c4190a2b'
    diagnostic='960223211ac95d6d2052d0f55d6925c8f3f3c944e15b962a6311051125a2ad49'
    paired='a92f841ccbb0d988f028c453bf0f7c4019cbf1b0961c750312616e352b27cc9b'
}
$pinsByName=@{}
foreach ($name in $maps.Keys) {
    $actual=Get-NoticesReleasePins $name
    Expect-Proof ((Get-RateDigest ($actual|ConvertTo-Json -Compress)) -ceq $maps[$name])
    $pinsByName[$name]=$actual
}
$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$root=Join-Path $parent ('notices-proof-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $root
try {
    $site="$root\store"
    $null=New-Item -ItemType Directory -Path $site
    $seed=[ordered]@{close='2026-12-30';shared_sha256='1'*64;lineage='2'*64}
    $base=@{sid='S-1-5-21-11-22-33-1001';run='a'*32;prior='b'*32;ops='c'*64;engine='d'*32
        boot=([datetimeoffset]::Parse('2026-12-31T01:00:00Z')).UtcDateTime.Ticks
        latest=([datetimeoffset]::Parse('2027-01-01T15:55:00Z')).ToUnixTimeMilliseconds()
        seed=$seed;service=$site;modules=[ordered]@{'pipe.mjs'='F'*64};capture='e'*64;claim='f'*32;receipt='3'*64}
    $denied=''
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Proof ($Sid -ceq $base.sid -and $Path -cne $denied -and
            $Path.StartsWith(($root+'\'),[StringComparison]::Ordinal))
        Assert-AegisRegular $Path $Directory
    }
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
    function Assert-AegisPrivate($Path) { Expect-Proof ($Path -cne $denied) }
    function Get-RothReaderClock { return [datetimeoffset]::Parse($clock).ToUnixTimeMilliseconds() }
    function Test-ServiceProof($Context) {
        function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-CapturePrivate $Path $Directory $null }
        function Read-RothTimingPrivate($Path,$Sid,$Limit) { return Read-RothReaderData $Path $Limit }
        return Confirm-RothNoticesProof $Context $anchor -Worker
    }
    $clock='2027-01-01T07:30:00Z'
    $row=[ordered]@{source='seed';result=[ordered]@{close=$seed.close;next='2026-12-31'
        shared_sha256=$seed.shared_sha256;lineage=$seed.lineage;status='verified';recovery_hold=$true;trading_enabled=$false}}
    $current=$row|ConvertTo-Json -Compress
    [IO.File]::WriteAllText("$site\current.json",$current)
    $checkpointPath="$site\$($seed.shared_sha256).checkpoint.json"
    [IO.File]::WriteAllText($checkpointPath,'synthetic checkpoint')
    $receipt=[ordered]@{slot='evening';started='2027-01-01T01:10:03.1234567Z';run=$base.engine
        verified='2027-01-01T01:11:04.9876543Z';close=$seed.close;source='seed';probe=$false
        shared_sha256=$seed.shared_sha256;lineage=$seed.lineage;held=$true;trading=$false
        checkpoint_sha256=Get-RateDigest 'synthetic checkpoint'}
    $evening=$receipt|ConvertTo-Json -Compress
    $origin="$site\evening-$('1'*32).json"
    $pointer="$site\published.json"
    [IO.File]::WriteAllText($origin,$evening)
    [IO.File]::WriteAllText($pointer,$evening)
    $base.selection=Get-RateDigest "$current|$evening"

    # Synthetic bytes, with independent packaging in the original field order.
    $reports=@{review='R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO';replay='C544.24'
        diagnostic='C546.24.41';paired='C548.24.69.07'}
    $builds=@{review='e913d4ecca4fee7857482ed07f78764a6780339b';replay='b1bac6a3dd5de87559a7c39cc4551e084a9bb3ab'
        diagnostic='889c7b0fe0f7ed7a24b7e0257cd7d02ad1c36915';paired='2b99cf621e3b5470918117c94202f169de60c571'}
    $expected=[ordered]@{}
    foreach ($name in $maps.Keys) {
        $program="$root\$name-program"
        $private="$root\$name-private"
        $null=New-Item -ItemType Directory -Path $program,$private
        $base[$name+'Program']=$program
        $base[$name+'Private']=$private
        $files=$pinsByName[$name]
        foreach ($leaf in @($files.Keys)) {
            $text=if ($leaf -ceq 'HOLD') { 'HELD' } else { "$name fixture $leaf" }
            [IO.File]::WriteAllText("$program\$leaf",$text)
            $files[$leaf]=Get-RateDigest $text
        }
        $run=[guid]::NewGuid().ToString('N')
        $package=[ordered]@{version=1;build=$builds[$name];sid=$base.sid;run=$run;boot=$base.boot
            engine=$base.engine;latest=$base.latest;prior=$base.prior;ops=$base.ops;files=$files
            modules=$base.modules;capture=$base.capture;claim=$base.claim;receipt=$base.receipt;selection=$base.selection}
        foreach ($field in $expected.Keys) { $package[$field]=$expected[$field] }
        $raw=$package|ConvertTo-Json -Compress -Depth 4
        [IO.File]::WriteAllText("$program\release.json",$raw)
        [IO.File]::WriteAllText("$private\rate.claim",$run)
        [IO.File]::WriteAllText("$private\rate.code",$reports[$name])
        $expected[$name]=Get-RateDigest $raw
        $expected[$name+'Run']=$run
    }
    $anchor=$expected.paired
    $expected.historicalSelection=$base.selection
    # Unreviewed helper bytes must fail even with coherent local hashes.
    Reject-Proof { Confirm-RothNoticesProof $base $anchor }
    function Get-NoticesReleasePins($Name) { return $pinsByName[$Name] }
    function Get-RateReplayPins { return $pinsByName.replay }
    function Get-RateDiagnosticPins { return $pinsByName.diagnostic }
    Reject-Proof { Test-ServiceProof $base }
    foreach ($wrong in $null,('a'*64),($anchor+[char]0),@($anchor)) {
        Reject-Proof { Confirm-RothNoticesProof $base $wrong }
    }
    Expect-Proof (!$base.ContainsKey('paired'))
    $bound=$base.Clone()
    $proof=Confirm-RothNoticesProof $bound $anchor
    Expect-Proof ($bound.Count -eq ($base.Count+9) -and
        ($proof|ConvertTo-Json -Compress) -ceq ($expected|ConvertTo-Json -Compress))
    Expect-Proof ((Test-ServiceProof $bound).paired -ceq $anchor)
    foreach ($field in $proof.Keys) {
        $bad=$bound.Clone()
        $bad[$field]+=[char]0
        Reject-Proof { Test-ServiceProof $bad }
    }
    foreach ($name in $maps.Keys) {
        foreach ($leaf in 'rate.claim','rate.code','release.json','review.mjs') {
            $path=if ($leaf -like 'rate.*') { "$root\$name-private\$leaf" } else { "$root\$name-program\$leaf" }
            $saved=[IO.File]::ReadAllBytes($path)
            [IO.File]::AppendAllText($path,'x')
            Reject-Proof { Confirm-RothNoticesProof $base $anchor }
            [IO.File]::WriteAllBytes($path,$saved)
        }
    }
    foreach ($wrong in 'R548.ONE.63.60','C548.24.69.08','C548.24.68.07') {
        [IO.File]::WriteAllText("$root\paired-private\rate.code",$wrong)
        Reject-Proof { Test-ServiceProof $bound }
    }
    [IO.File]::WriteAllText("$root\paired-private\rate.code",$reports.paired)
    foreach ($field in 'run','boot','engine','latest','receipt','capture','modules','ops') {
        $bad=$base.Clone()
        $bad[$field]=switch ($field) {
            'run' { $proof.pairedRun }
            'boot' { $base.boot+1L }
            'latest' { $base.latest-1L }
            'modules' { @{substitute='5'*64} }
            default { '0'*$base[$field].Length }
        }
        Reject-Proof { Confirm-RothNoticesProof $bad $anchor }
    }

    # First scheduled refresh, with a fresh literal pointer digest.
    $clock='2027-01-01T17:00:00Z'
    Reject-Proof { Test-ServiceProof $bound }
    $receipt.slot='morning'
    $receipt.started='2027-01-01T16:20:00.0000000Z'
    $receipt.verified='2027-01-01T16:21:00.0000000Z'
    $morning=$receipt|ConvertTo-Json -Compress
    $second="$site\morning-$('2'*32).json"
    [IO.File]::WriteAllText($second,$morning)
    [IO.File]::WriteAllText($pointer,$morning)
    Reject-Proof { Test-ServiceProof $bound }
    $fresh=$base.Clone()
    $fresh.latest=([datetimeoffset]::Parse('2027-01-01T18:22:00Z')).ToUnixTimeMilliseconds()
    $fresh.selection=Get-RateDigest "$current|$morning"
    $proof=Confirm-RothNoticesProof $fresh $anchor
    Expect-Proof ($proof.historicalSelection -ceq $base.selection -and (Test-ServiceProof $fresh).paired -ceq $anchor)
    # A well-formed evening receipt with a different verification instant is
    # still a different history, even after the live receipt has advanced.
    [IO.File]::WriteAllText($origin,$evening.Replace('04.9876543Z','05.9876543Z'))
    Reject-Proof { Test-ServiceProof $fresh }
    [IO.File]::WriteAllText($origin,$evening)
    foreach ($path in $origin,$second,$checkpointPath,$pointer,"$root\paired-program\release.json","$root\paired-private\rate.claim") {
        $denied=$path
        Reject-Proof { Confirm-RothNoticesProof $fresh $anchor }
        $denied=''
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,' ')
        Reject-Proof { Test-ServiceProof $fresh }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    foreach ($field in $receipt.Keys) {
        $bad=$morning|ConvertFrom-Json
        $bad.$field=switch ($field) {
            'started' { '2027-01-01T16:25:00.0000000Z' }
            'verified' { '2027-01-01T16:45:00.0000000Z' }
            'probe' { $true }
            'held' { $false }
            'trading' { $true }
            default { 'wrong' }
        }
        if ($field -eq 'started') { $bad.verified='2027-01-01T16:26:00.0000000Z' }
        $other=$bad|ConvertTo-Json -Compress
        [IO.File]::WriteAllText($pointer,$other)
        [IO.File]::WriteAllText($second,$other)
        $attempt=$fresh.Clone()
        $attempt.selection=Get-RateDigest "$current|$other"
        Reject-Proof { Test-ServiceProof $attempt }
    }
    [IO.File]::WriteAllText($second,$morning)
    $receipt.slot='evening'
    $receipt.started='2027-01-02T01:10:00.0000000Z'
    $receipt.verified='2027-01-02T01:11:00.0000000Z'
    $final=$receipt|ConvertTo-Json -Compress
    $third="$site\evening-$('3'*32).json"
    [IO.File]::WriteAllText($third,$final)
    [IO.File]::WriteAllText($pointer,$final)
    $later=$base.Clone()
    $later.latest=([datetimeoffset]::Parse('2027-01-02T01:55:00Z')).ToUnixTimeMilliseconds()
    $later.selection=Get-RateDigest "$current|$final"
    Reject-Proof { Confirm-RothNoticesProof $later $anchor }
    $clock='2027-01-02T01:30:00Z'
    Expect-Proof ((Confirm-RothNoticesProof $later $anchor).paired -ceq $anchor)
    [IO.File]::Move($second,"$second.keep")
    Reject-Proof { Test-ServiceProof $later }
    [IO.File]::Move("$second.keep",$second)
    Expect-Proof ((Test-ServiceProof $later).historicalSelection -ceq $base.selection)
    [IO.File]::Copy($origin,"$site\evening-$('4'*32).json")
    Reject-Proof { Test-ServiceProof $later }
} finally {
    $full=(Resolve-Path -LiteralPath $root).ProviderPath
    if ($full -ceq $root -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        [IO.Path]::GetFileName($full) -cmatch '\Anotices-proof-[a-f0-9]{32}\z' -and
        !((Get-Item -LiteralPath $full).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}
Write-Output 'Offline announcement custody and held backup refresh checks passed.'
