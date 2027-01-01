#requires -Version 5.1
# Offline. The only files read by the custody checks are synthetic.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_roth\watch_upgrade.ps1"
. "$PSScriptRoot\custody.ps1"

function Expect-Custody([bool]$Ok) {
    if (!$Ok) { throw "Custody assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Custody([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Custody accepted at line $($MyInvocation.ScriptLineNumber)"
}
function Save-Fixture($Path,$Text) {
    if ($Text -isnot [string]) { $Text=$Text|ConvertTo-Json -Depth 6 -Compress }
    [IO.File]::WriteAllText($Path,$Text)
    return (Get-FileHash -LiteralPath $Path).Hash.ToLowerInvariant()
}
function Get-FixtureTime($Text) { return [datetimeoffset]::Parse($Text).UtcDateTime }
function Get-RothReaderClock { return [datetimeoffset]::new($sim.time).ToUnixTimeMilliseconds() }
function Get-RothSupportZone { return 'Pacific Standard Time' }
function Get-RothOpsBases([switch]$Upgrade) { Expect-Custody $Upgrade; return @{engine=$baseDir} }
function Assert-RothWatchRuntime($Sid,$Pin) {
    Expect-Custody ($Sid -ceq $sim.sid -and $Pin -ceq ('1'*64))
    return $runtime
}
function Assert-RothReaderAccess($Path,$Directory,$Sid) {
    Expect-Custody ($Sid -ceq $sim.sid -and $Path.StartsWith("$root\") -and $Path -cne $sim.denied)
    Assert-AegisRegular $Path $Directory
}
function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
    Expect-Custody (!$sim.worker)
    Assert-RothReaderAccess $Path $Directory $Sid
}
function Assert-AegisPrivate($Path) {
    Expect-Custody ($sim.worker -and $Path.StartsWith("$root\") -and $Path -cne $sim.denied)
}
function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Expect-Custody ($Folder -ceq 'fake' -and $Role -cin 'Backup','Market' -and $Sid -ceq $sim.sid -and
        $Enabled -and $Build -ceq '698a09879769dff2d45e26c62bd887c09c031582')
    $seconds=if ($sim.ContainsKey('gap')) { $sim.gap } else { 256 }
    $job=[pscustomobject]@{Enabled=$true;State=3;NextRunTime=$sim.time.AddSeconds($seconds).ToLocalTime()
        LastRunTime=$sim.last.ToLocalTime();LastTaskResult=$sim.rc;Active=0}
    Add-Member -InputObject $job ScriptMethod GetInstances { param($index) return @{Count=$this.Active} }
    if ($Role -ceq $sim.busy) { $job.Active=1 }
    if ($Role -ceq $sim.near) { $job.NextRunTime=$job.NextRunTime.AddSeconds(-1) }
    return $job
}
function Set-Receipt($Slot,$When,$Generation,$Checkpoint) {
    $start=Get-FixtureTime $When
    $row=[ordered]@{slot=$Slot;started=$start.ToString('o');run=$anchor.run;verified=$start.AddMinutes(1).ToString('o')
        close=$Generation.close;source=if ($Slot -ceq 'morning') { 'seed' } else { 'independent' }
        probe=$false;shared_sha256=$Generation.shared_sha256;lineage=$Generation.lineage
        held=$true;trading=$false;checkpoint_sha256=$Checkpoint}
    $file="$service\$Slot-$('9'*32).json"
    $digest=Save-Fixture $file $row
    [IO.File]::SetLastWriteTimeUtc($file,$start.AddMinutes(1).AddSeconds(1))
    [IO.File]::Copy($file,"$service\published.json",$true)
    return $digest
}
function Test-Chain($Hash) {
    foreach ($mode in $false,$true) {
        $sim.worker=$mode
        try { Expect-Custody ((Assert-FundingCustody $service $sim.sid $pins -Worker:$mode) -ceq $Hash) }
        finally { $sim.worker=$false }
    }
    Assert-FundingWriters fake $sim.sid $service $Hash
}
function Test-Refusal {
    foreach ($mode in $false,$true) {
        $sim.worker=$mode
        try { Reject-Custody { Assert-FundingCustody $service $sim.sid $pins -Worker:$mode } }
        finally { $sim.worker=$false }
    }
}

# Use literal JSON so that a serializer cannot silently turn 1.0 into 1.
$numbers='{"one":1.0,"whole":1,"zero":0.0,"part":0.55,"near":0.55000000000000001,"exp":1e-5}'|ConvertFrom-Json
Assert-FundingTargets $numbers.one $numbers.whole
Assert-FundingTargets $numbers.whole $numbers.one
Assert-FundingTargets $numbers.zero 0
Assert-FundingTargets $numbers.exp $numbers.exp
Assert-FundingTargets $numbers.exp ([decimal]0.00001)
Assert-FundingTargets $numbers.part $numbers.part
Reject-Custody { Assert-FundingTargets $numbers.part $numbers.near }
Reject-Custody { Assert-FundingTargets ([double]0.55) $numbers.near }
Reject-Custody { Assert-FundingTargets $numbers.near ([double]0.55) }
Reject-Custody { Assert-FundingTargets $numbers.zero ([double]1e-40) }
Reject-Custody { Assert-FundingTargets $numbers.whole $numbers.part }
foreach ($bad in '1',$true,$null,@(1),-0.01,1.01,[double]::NaN,[double]::PositiveInfinity) {
    Reject-Custody { Assert-FundingTargets $bad $bad }
    Reject-Custody { Assert-FundingTargets 1 $bad }
    Reject-Custody { Assert-FundingTargets $bad 1 }
}

$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$root=Join-Path $parent ('funding-custody-'+[guid]::NewGuid().ToString('N'))
$baseDir="$root\AegisMaxRoth54"
$service="$root\AegisMaxRoth55"
$sim=@{sid='S-1-5-21-111-222-333-1010';denied='';worker=$false;busy='';near='';rc=0
    time=Get-FixtureTime '2027-01-01T22:30:00Z';last=Get-FixtureTime '2027-01-01T16:20:01Z'}
$null=New-Item -ItemType Directory -Path $root
try {
    $null=New-Item -ItemType Directory -Path $baseDir,$service,"$service\shared"
    $seed=[ordered]@{sid=$sim.sid;build='a'*40;image='b'*64;shared_sha256='c'*64;lineage='d'*64;close='2026-12-30'}
    $null=Save-Fixture "$baseDir\proof.json" $seed
    $anchor=$seed+[ordered]@{guid='{00000000-0000-0000-0000-000000000001}';step='Engine';run='f'*32;pid=12
        boot='639000000000000000';started='639000000000000001';verified='639000000000000002';status='verified'
        recovery_hold=$true;trading_enabled=$false;account_bound=$false;books=63;voters=60}
    $null=Save-Fixture "$baseDir\engine.json" $anchor
    $old=$seed.shared_sha256
    $oldSeal=Save-Fixture "$service\$old.selection.json" '{"source":"seed"}'
    $previous=[ordered]@{shared_sha256=$old;lineage=$seed.lineage;close=$seed.close}
    $link=Save-Fixture "$service\$old.checkpoint.json" ($previous+@{held=$true;trading=$false})
    $morning=Set-Receipt morning '2027-01-01T16:20:03Z' $seed $link
    $runtime=@{build='b002864067a10759e00ad21753698ceb9fede5d3';ops='2'*64
        selection=Get-WatchBytesHash ([Text.Encoding]::ASCII.GetBytes("$oldSeal|$morning"))}
    $key=Save-Fixture "$service\shared\archive" 'held archive'
    [IO.File]::Move("$service\shared\archive","$service\shared\$key.aegis")
    $verified=[ordered]@{status='verified';close='2026-12-31';lineage='e'*64;shared_sha256=$key
        recovery_hold=$true;trading_enabled=$false;books=63;voters=60;target=[decimal]0.55}
    $sha=Save-Fixture "$service\shared\$key.verified.json" $verified
    $null=Save-Fixture "$service\shared\2026-12-31.sha256" (('8'*64)+[char]10)
    $null=Save-Fixture "$service\shared\aegis-archive.role" ('aegis-archive/1 shared'+[char]10)
    $objects=foreach ($leaf in "$key.aegis","$key.verified.json",'2026-12-31.sha256','aegis-archive.role') {
        @{name=$leaf;sha=(Get-FileHash -LiteralPath "$service\shared\$leaf").Hash.ToLowerInvariant()
            size=[IO.FileInfo]::new("$service\shared\$leaf").Length}
    }
    $result=$verified+@{next='2027-01-04';deadline=[datetimeoffset]::Parse('2027-01-04T21:45:00Z').ToUnixTimeMilliseconds()}
    # Exercise the same fractional JSON in both the host and worker paths.
    Expect-Custody (((Get-Content -LiteralPath "$service\shared\$key.verified.json" -Raw |
        ConvertFrom-Json).target) -is [decimal])
    function Save-Selected {
        $seal=Save-Fixture "$service\current.json" @{result=$result;previous=$previous;objects=$objects;source='independent'}
        [IO.File]::Copy("$service\current.json","$service\$key.selection.json",$true)
        $null=Save-Fixture "$service\$key.seal" $seal
    }
    Save-Selected
    $cp=[ordered]@{version=1;seed=$old;seed_close=$seed.close;seed_lineage=$seed.lineage;close=$verified.close
        lineage=$verified.lineage;shared_sha256=$key;verification_sha256=$sha;verified='2027-01-01T20:01:00.0000000Z'
        legacy=$false;previous_shared_sha256=$old;previous_checkpoint_sha256=$link;held=$true;trading=$false}
    $pin=Save-Fixture "$service\$key.checkpoint.json" $cp
    $close=Set-Receipt close '2027-01-01T20:00:00Z' $verified $pin
    $pins=[pscustomobject]@{watch='1'*64;ops=$runtime.ops;shared_sha256=$key;lineage=$verified.lineage
        checkpoint_sha256=$pin;publication_sha256=$close}
    Test-Chain $close
    # A new Engine can be healthy without owning these same receipts.
    $originalRun=$anchor.run
    $anchor.run='a'*32
    $null=Save-Fixture "$baseDir\engine.json" $anchor
    Test-Refusal
    $anchor.run=$originalRun
    $null=Save-Fixture "$baseDir\engine.json" $anchor
    Test-Chain $close
    $sim.time=Get-FixtureTime '2027-01-04T14:15:00Z'
    Test-Refusal # No evening receipt. The old pointer still matches exactly.
    $sim.last=Get-FixtureTime '2027-01-02T01:10:00Z'
    $evening=Set-Receipt evening '2027-01-02T01:10:02Z' $verified $pin
    Test-Chain $evening
    foreach ($field in 'watch','ops','lineage','shared_sha256','checkpoint_sha256','publication_sha256') {
        $saved=$pins.$field
        $pins.$field='6'*64
        Test-Refusal
        $pins.$field=$saved
    }
    foreach ($value in ('0'*64),('A'*64),@($close)) {
        $pins.ops=$value
        Reject-Custody { Assert-FundingProof $pins }
    }
    $pins.ops=$runtime.ops
    Add-Member -InputObject $pins NoteProperty untrusted 1
    Reject-Custody { Assert-FundingProof $pins }
    $pins.PSObject.Properties.Remove('untrusted')
    $runtime.build='a'*40
    Test-Refusal
    $runtime.build='b002864067a10759e00ad21753698ceb9fede5d3'
    foreach ($name in "$key.seal","$key.selection.json","$old.checkpoint.json","$key.checkpoint.json",
        "shared\$key.aegis","shared\$key.verified.json",'shared\2026-12-31.sha256',"close-$('9'*32).json","morning-$('9'*32).json") {
        $file="$service\$name"
        $saved=[IO.File]::ReadAllBytes($file)
        $stamp=[IO.File]::GetLastWriteTimeUtc($file)
        [IO.File]::WriteAllText($file,'x'*$saved.Length)
        Test-Refusal
        [IO.File]::WriteAllBytes($file,$saved)
        [IO.File]::SetLastWriteTimeUtc($file,$stamp)
    }
    $sim.denied="$service\current.json"
    Test-Refusal
    $sim.denied=''
    foreach ($name in 'ahead','pending') {
        $null=Save-Fixture "$service\$key.$name" 'held'
        Test-Refusal
        [IO.File]::Delete("$service\$key.$name")
    }
    foreach ($field in 'next','target','trading_enabled','deadline') {
        $saved=$result[$field]
        $result[$field]=switch ($field) {
            next { '2027-01-05' } target { 0.5 } trading_enabled { $true } deadline { $saved+1 }
        }
        Save-Selected
        Test-Refusal
        $result[$field]=$saved
    }
    Save-Selected
    $pointer="$service\published.json"
    [IO.File]::Copy("$service\close-$('9'*32).json",$pointer,$true)
    Test-Refusal
    $file="$service\evening-$('9'*32).json"
    $duplicate="$service\evening-$('8'*32).json"
    [IO.File]::Copy($file,$pointer,$true)
    [IO.File]::Copy($file,$duplicate)
    Test-Refusal
    [IO.File]::Delete($duplicate)
    $null=Set-Receipt evening '2027-01-02T01:15:00Z' $verified $pin
    Test-Refusal
    $null=Set-Receipt evening '2027-01-02T01:10:02Z' $verified ('7'*64)
    Test-Refusal
    $null=Set-Receipt evening '2027-01-02T01:10:02Z' $verified $pin
    [IO.File]::SetLastWriteTimeUtc($file,(Get-FixtureTime '2027-01-02T01:35:00Z'))
    Test-Refusal
    [IO.File]::Copy($pointer,$file,$true)
    function Reject-Writer { Reject-Custody { Assert-FundingWriters fake $sim.sid $service $evening } }
    Reject-Custody { Assert-FundingWriters fake $sim.sid $service $close }
    $sim.gap=510
    Assert-FundingWriters fake $sim.sid $service $evening
    Reject-Custody { Assert-FundingWriters fake $sim.sid $service $evening -ReserveRun }
    $sim.gap=511
    Assert-FundingWriters fake $sim.sid $service $evening -ReserveRun
    $sim.Remove('gap')
    foreach ($role in 'Market','Backup') {
        $sim.busy=$role
        Reject-Writer
        $sim.busy=''
        $sim.near=$role
        Reject-Writer
        $sim.near=''
    }
    $sim.rc=55386
    Reject-Writer
    $sim.rc=0
    $sim.last=$sim.last.AddSeconds(-1)
    Reject-Writer
    $sim.last=$sim.last.AddSeconds(1)
    Test-Chain $evening
    $sim.time=Get-FixtureTime '2027-01-04T14:45:00Z'
    Test-Refusal
    'PASS: held funding custody on both identities, scheduled rollover and writer guards'
} finally {
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($root)) -ceq $parent.TrimEnd('\') -and
        [IO.Path]::GetFileName($root) -cmatch '\Afunding-custody-[a-f0-9]{32}\z') {
        Remove-Item -LiteralPath $root -Recurse -Force
    }
}
