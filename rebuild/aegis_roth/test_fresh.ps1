#requires -Version 5.1
# Synthetic evidence only. No accounts, logins, scheduled tasks, registrations or remote calls.
param([Parameter(Mandatory)][string]$TemporaryRoot)
. "$PSScriptRoot\fresh.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-Fresh([bool]$Ok) {
    if (!$Ok) { throw "Replacement regression at $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Fresh([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Accepted unsafe recovery at $($MyInvocation.ScriptLineNumber)"
}

$plan=[pscustomobject][ordered]@{
    mode='shared-only-v1';computer='TEST-PC';sid='S-1-5-21-101-202-303-1004'
    build='a'*40;image='b'*64;pins_sha256='c'*64;recovery_checkpoint='d'*64
    share='\\kingdom\home\AegisMaxBackup';principal='e'*64
    login='owner@example.test';origin='https://test-pc.example.ts.net:8444'
    fenced=$true;held=$true;trading=$false
}
Assert-RothFreshPlan $plan 'TEST-PC'
Reject-Fresh { Assert-RothFreshPlan $plan 'OTHER' }
foreach ($field in 'fenced','held','trading','sid','principal','mode','recovery_checkpoint','origin','login') {
    $clone=$plan.PSObject.Copy()
    $clone.$field=if ($plan.$field -is [bool]) { !$plan.$field } else { 'invalid value' }
    Reject-Fresh { Assert-RothFreshPlan $clone 'TEST-PC' }
}
$bad=$plan.PSObject.Copy()
$bad | Add-Member NoteProperty account 'unexpected'
Reject-Fresh { Assert-RothFreshPlan $bad 'TEST-PC' }

$legacy=[ordered]@{sid=$plan.sid;build=$plan.build;image=$plan.image
    shared_sha256='1'*64;lineage='2'*64;close='2026-12-30'}
function Get-AegisRothProof { return ConvertFrom-AegisRothProof ($legacy | ConvertTo-Json -Compress) }
$proof=Get-RothFreshProof $plan ('f'*64)
$guid='{12345678-1234-1234-1234-123456789abc}'
$settings=Get-RothFreshSettings $plan $proof $guid
Expect-Fresh ($proof.fresh -ceq 'shared-only-v1' -and $settings.guid -ceq $guid -and
    $settings.recovery_checkpoint -ceq $plan.recovery_checkpoint -and $settings.login -ceq $plan.login -and
    $settings.origin -ceq $plan.origin -and $settings.seed.shared_sha256 -ceq $proof.shared_sha256)
foreach ($field in 'fresh','plan_sha256','recovery_checkpoint') {
    $bad=$proof.PSObject.Copy()
    $bad.PSObject.Properties.Remove($field)
    Reject-Fresh { ConvertFrom-AegisRothProof ($bad | ConvertTo-Json -Compress) }
}

& {
    function Get-AegisRecoveryDistros { return $distros }
    function Assert-AegisRegular { }
    function Assert-AegisPrivate { }
    function Test-Path { return $interrupted }
    $interrupted=$false
    $ctx=@{proof=(Get-AegisRothProof);base='fixture';disk='fixture\disk';guid=''}
    $distros=@()
    Reject-Fresh { Assert-AegisRothRegistration $ctx -BeforeImport }
    $ctx.proof=$proof
    Assert-AegisRothRegistration $ctx -BeforeImport
    & {
        $events=@{steps=@()}
        function Import-AegisRothGuest { $events.steps+='import' }
        function Get-AegisRecoveryDistros {
            if ($events.steps.Count) {
                return [pscustomobject]@{DistributionName='AegisRoth54';PSChildName=$guid;BasePath=$ctx.disk;Version=2}
            }
        }
        function Assert-AegisRothRunning([bool]$Expected) {
            $events.steps+="running=$Expected"
            throw 'Unexpected running distribution'
        }
        function Confirm-AegisRothGuest { $events.steps+='executed' }
        function Invoke-AegisRecoveryWsl { $events.steps+='WSL' }
        Reject-Fresh { Initialize-AegisRothGuest ($ctx.Clone()) }
        Expect-Fresh (($events.steps -join ',') -ceq 'import,running=False')
    }
    $interrupted=$true
    Reject-Fresh { Assert-AegisRothRegistration $ctx -BeforeImport }
    $interrupted=$false
    $distros=@([pscustomobject]@{DistributionName='AegisRoth54';PSChildName=$guid;BasePath=$ctx.disk;Version=2})
    Reject-Fresh { Assert-AegisRothRegistration $ctx -BeforeImport }
    Assert-AegisRothRegistration $ctx
    Expect-Fresh ($ctx.guid -ceq $guid)
    $ctx.guid='{11111111-1111-1111-1111-111111111111}'
    Reject-Fresh { Assert-AegisRothRegistration $ctx }
    $ctx.guid=$guid
    $distros+=[pscustomobject]@{DistributionName='AegisRecovery52'}
    Reject-Fresh { Assert-AegisRothRegistration $ctx }
}

$folder=[pscustomobject]@{tasks=@()}
$folder | Add-Member ScriptMethod GetTasks { return $this.tasks }
Assert-RothFreshInventory $folder Engine
Reject-Fresh { Assert-RothFreshInventory $folder Stage }
$folder.tasks+=@{Name='Aegis 5.4 Roth Initialize'}
Reject-Fresh { Assert-RothFreshInventory $folder Engine }
Reject-Fresh { Assert-RothFreshInventory $folder Stage }
$folder.tasks+=@{Name='Aegis 5.4 Roth Engine'}
Assert-RothFreshInventory $folder Stage
$folder.tasks+=@{Name='Aegis Max invested backup'}
Reject-Fresh { Assert-RothFreshInventory $folder Stage }

& {
    $logs=@{events=@()}
    function New-AegisRothDefinition {}
    function Assert-AegisRothDefinition {}
    function Copy-AegisRothPackage { $logs.events+='package' }
    function Register-AegisRothJobs { $logs.events+='register' }
    function Start-AegisRothInitialization { $logs.events+='init'; throw 'interrupted' }
    function Start-AegisRothEngineJob { $logs.events+='engine' }
    Reject-Fresh { Install-RothFreshEngine 'synthetic' $folder $proof }
    Expect-Fresh (($logs.events -join ',') -ceq 'package,register,init')
}

$now=[datetimeoffset]::UtcNow
$anchor=[pscustomobject][ordered]@{
    version=1;seed='3'*64;seed_close='2026-12-29';seed_lineage='4'*64
    close=$proof.close;lineage=$proof.lineage;shared_sha256=$proof.shared_sha256
    verification_sha256='5'*64;verified=$now.UtcDateTime.AddMinutes(-20).ToString('o');legacy=$false
    previous_shared_sha256='3'*64;previous_checkpoint_sha256='6'*64;held=$true;trading=$false
}
Assert-RothFreshCheckpoint $anchor $proof
foreach ($field in 'legacy','previous_checkpoint_sha256','lineage','shared_sha256','seed_close','verified','held','trading') {
    $bad=$anchor.PSObject.Copy()
    $bad.$field=if ($anchor.$field -is [bool]) { !$anchor.$field } else { '' }
    Reject-Fresh { Assert-RothFreshCheckpoint $bad $proof }
}
$key=$anchor.shared_sha256
$row=@{source='seed';previous=$null;result=@{
    status='verified';recovery_hold=$true;trading_enabled=$false;voters=60;books=64
    shared_sha256=$key;close=$proof.close;lineage=$proof.lineage
    deadline=$now.AddHours(1).ToUnixTimeMilliseconds();next='2026-12-31'
};objects=@(@{name="$key.verified.json";sha=$anchor.verification_sha256})}
$engine=@{verified=$now.UtcDateTime.AddMinutes(-10).Ticks;run='7'*32;books=64
    shared_sha256=$key;close=$proof.close;lineage=$proof.lineage}
$drill=@{LastTaskResult=0;State=1;LastRunTime=$now.UtcDateTime.AddMinutes(-5)}
$receipt=@{slot='manual';source='seed';probe=$true;run=$engine.run;verified=$now.UtcDateTime.AddMinutes(-1).ToString('o')
    held=$true;trading=$false;checkpoint_sha256=$proof.recovery_checkpoint
    shared_sha256=$key;close=$proof.close;lineage=$proof.lineage}
Assert-RothFreshDrill $engine $anchor $row $receipt $proof $drill $now
foreach ($field in 'probe','held','trading','run','checkpoint_sha256','source','lineage','slot') {
    $bad=$receipt.Clone()
    $bad[$field]=if ($receipt[$field] -is [bool]) { !$receipt[$field] } else { 'wrong' }
    Reject-Fresh { Assert-RothFreshDrill $engine $anchor $row $bad $proof $drill $now }
}
$drill.LastTaskResult=1
Reject-Fresh { Assert-RothFreshDrill $engine $anchor $row $receipt $proof $drill $now }
$drill.LastTaskResult=0
$row.result.deadline=$now.AddMinutes(1).ToUnixTimeMilliseconds()
Reject-Fresh { Assert-RothFreshDrill $engine $anchor $row $receipt $proof $drill $now }
$row.result.deadline=$now.AddHours(1).ToUnixTimeMilliseconds()

$jobs=@(1..4 | ForEach-Object {
    $job=[pscustomobject]@{State=1;active=$false;fault=($_ -eq 3)}
    $job | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    $job | Add-Member ScriptProperty Enabled { $this.active } {
        if ($args[0] -and $this.fault) { throw 'interrupted' }
        $this.active=$args[0]
    }
    $job
})
Reject-Fresh { Enable-RothFreshSupport $jobs }
Expect-Fresh (@($jobs | Where-Object Enabled).Count -eq 0)
$jobs[2].fault=$false
Enable-RothFreshSupport $jobs
Expect-Fresh (@($jobs | Where-Object Enabled).Count -eq 4)

# Exercise the actual checkpoint encoding and local retry path with a disposable fixture.
$storage=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('fresh-'+[guid]::NewGuid().ToString('N'))
Expect-Fresh (!(Test-Path -LiteralPath $storage))
$null=[IO.Directory]::CreateDirectory($storage)
$local="$storage\$key.checkpoint.json"
try {
    [IO.File]::Copy("$PSScriptRoot\fresh_anchor.ps1","$storage\fresh_anchor.ps1")
    . "$storage\fresh_anchor.ps1"
    $path="$storage\fresh-anchor.json"
    [IO.File]::WriteAllText($path,($anchor | ConvertTo-Json -Compress))
    $sha=(Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
    $settings.recovery_checkpoint=$sha
    Reject-Fresh { Read-RothFreshJson $path ('a'*64) }
    $target=@{site='synthetic';session='session';shared=$storage;proofs=$storage}
    function Assert-AegisPrivate {}
    function Read-RothSelection { return $row }
    $fake=@{match=$false;reads=0}
    function Assert-AegisReadback($Remote,$Size,$Pin,$Site,$Session) {
        $fake.reads++
        Expect-Fresh ($Remote -ceq "$storage\$key.json" -and $Pin -ceq $sha -and
            $Site -ceq 'synthetic' -and $Session -ceq 'session' -and $Size -eq [IO.FileInfo]::new($path).Length)
        if (!$fake.match) { throw 'no matching NAS checkpoint' }
    }
    Reject-Fresh { Confirm-RothFreshAnchor $target $settings $key }
    Expect-Fresh ($fake.reads -eq 1 -and !(Test-Path -LiteralPath $local))
    $fake.match=$true
    $row.objects[0].sha='0'*64
    Reject-Fresh { Confirm-RothFreshAnchor $target $settings $key }
    Expect-Fresh ($fake.reads -eq 1)
    $row.objects[0].sha=$anchor.verification_sha256
    foreach ($attempt in 1,2) {
        $prior=Confirm-RothFreshAnchor $target $settings $key
        Expect-Fresh ($prior.shared_sha256 -ceq $key -and $prior.checkpoint_sha256 -ceq $sha -and
            $fake.reads -eq ($attempt+1) -and !(Test-Path -LiteralPath "$storage\published.json"))
    }
    $proof.recovery_checkpoint=$sha
    $receipt.checkpoint_sha256=$sha
    [IO.File]::WriteAllText("$storage\published.json",($receipt | ConvertTo-Json -Compress))
    [IO.File]::WriteAllText("$storage\current.json",($row | ConvertTo-Json -Compress -Depth 5))
    [IO.File]::Copy("$storage\current.json","$storage\$key.selection.json")
    Reject-Fresh { Confirm-RothFreshReadback $storage $proof $anchor $engine $drill }
    $seal=(Get-FileHash -LiteralPath "$storage\current.json").Hash.ToLowerInvariant()
    [IO.File]::WriteAllText("$storage\$key.seal",$seal)
    Confirm-RothFreshReadback $storage $proof $anchor $engine $drill
    [IO.File]::WriteAllText("$storage\current.json",'partial')
    Reject-Fresh { Confirm-RothFreshReadback $storage $proof $anchor $engine $drill }
    & {
        function Assert-AegisProbeAcl {}
        function Get-Acl { return 'synthetic' }
        function Write-AegisQualificationFile($Name,$Bytes) {
            Expect-Fresh ($Name -ceq 'fresh-ready.json')
            [IO.File]::WriteAllBytes("$storage\$Name",$Bytes)
        }
        [IO.File]::WriteAllText("$storage\market.bin",'one')
        Reject-Fresh { Confirm-RothFreshEnrollment $storage $proof $true }
        [IO.File]::WriteAllText("$storage\checks.bin",'two')
        Reject-Fresh { Confirm-RothFreshEnrollment $storage $proof $false }
        Confirm-RothFreshEnrollment $storage $proof $true
        Confirm-RothFreshEnrollment $storage $proof $false
        [IO.File]::WriteAllText("$storage\checks.bin",'new')
        Reject-Fresh { Confirm-RothFreshEnrollment $storage $proof $false }
    }
    [IO.File]::WriteAllText($local,'partial')
    Reject-Fresh { Confirm-RothFreshAnchor $target $settings $key }
    Expect-Fresh ([IO.File]::ReadAllText($local) -ceq 'partial')
} finally {
    foreach ($leaf in 'fresh_anchor.ps1','fresh-anchor.json',"$key.checkpoint.json",'published.json','current.json',
             "$key.selection.json","$key.seal",'market.bin','checks.bin','fresh-ready.json') {
        [IO.File]::Delete((Join-Path $storage $leaf))
    }
    [IO.Directory]::Delete($storage,$false)
}
Write-Output 'Synthetic held replacement tests passed.'
