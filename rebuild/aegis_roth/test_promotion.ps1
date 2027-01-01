#requires -Version 5.1
# No installed files, identities, scheduler, NAS, Node or guest calls.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\backup.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\promotion.ps1"

function Expect-Promotion([bool]$Ok) {
    if (!$Ok) { throw "Promotion regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Promotion([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}
function Assert-AegisPrivate($Path) { Expect-Promotion ($Path.StartsWith("$sandbox\")) }
function New-AegisPrivateDirectory($Path) {
    Assert-AegisPrivate $Path
    $null=[IO.Directory]::CreateDirectory($Path)
}
function Assert-AegisProbeAcl($Acl,$Sid) { Expect-Promotion ($Sid -ceq $fixture.sid) }
function Test-RothSupportEngine($Config) {
    return @{run=$fixture.engine;boot=[string]$fixture.boot;recovery_hold=$true;trading_enabled=$false;account_bound=$false}
}
function Get-RothPublicationSite($Config) { return $siteFixture }
function Assert-AegisSession($Site,$Session,$Handle) { Expect-Promotion ($Site -ceq 'local' -and $Session -ceq 'fake') }
function Copy-AegisObject($From,$To,$Hash,$Publishing,$Site,$Session,$Length,$Metadata) {
    Assert-AegisPrivate $From
    Assert-AegisPrivate $To
    Assert-AegisReadback $From $Length $Hash
    [IO.File]::Copy($From,$To,$false)
    if ($case -ceq 'badReadback' -and $To.StartsWith("$($siteFixture.proofs)\")) { [IO.File]::AppendAllText($To,'!') }
    return $Length
}
function Read-PromotionEvidence($Folders,$Package) { return $evidence }
function Invoke-PromotionNode($Folder,$Pin) {
    Expect-Promotion ($Folder -ceq $locations.files -and $Pin -ceq $digest)
    $calls.nodes++
    $null=Add-Generation '2026-12-31' '2027-01-04' $seed
    if ($case -ceq 'frame') { [IO.File]::WriteAllText("$storage\shared\2026-12-31.sha256",'b'*64+[char]10) }
    if ($case -ceq 'claim') { [IO.File]::WriteAllText("$($locations.output)\promotion.claim",'0'*32) }
}
function Invoke-RothSupportNode($Action,$Option) {
    $key=$evidence.shared_sha256
    if ($Action -ceq 'Inspect' -and $Option -ceq 'close') { return $key }
    if ($Action -cne 'Restore') { throw 'Unexpected action' }
    Expect-Promotion ($Option -cmatch '\A[0-9a-f]{32}\z' -and (Get-RothPrivateDigest "$storage\$Option\$key.aegis") -ceq $key)
    Expect-Promotion ((Get-RothPrivateDigest "$storage\published.json") -ceq $priorHash)
    $calls.restores++
    if ($case -ceq 'restore') { throw 'Restore failed' }
    if ($case -ceq 'slow') { $workWindow.clock.ElapsedMilliseconds=$workWindow.limit }
}

function Add-Generation($Day,$Next,$Previous) {
    $key=Get-PromotionTextHash $Day
    $source="$storage\shared"
    [IO.File]::WriteAllText("$source\$key.aegis",$Day)
    [IO.File]::WriteAllText("$source\$Day.sha256",'d'*64+[char]10)
    $objects=@()
    foreach ($leaf in "$key.verified.json","$key.aegis",'aegis-archive.role',"$Day.sha256") {
        if (![IO.File]::Exists("$source\$leaf")) { [IO.File]::WriteAllText("$source\$leaf",$leaf) }
        $objects+=@{name=$leaf;sha=Get-RothPrivateDigest "$source\$leaf";size=[IO.FileInfo]::new("$source\$leaf").Length}
    }
    $record=@{result=@{close=$Day;next=$Next;lineage=Get-PromotionTextHash ('line'+$Day);shared_sha256=$key
            deadline=[datetimeoffset]::UtcNow.AddDays(1).ToUnixTimeMilliseconds()
            books=63;voters=60;recovery_hold=$true;trading_enabled=$false}
        source=if ($Previous) { 'independent' } else { 'seed' };previous=$Previous;objects=$objects}
    $path="$storage\$key.selection.json"
    [IO.File]::WriteAllText($path,($record|ConvertTo-Json -Depth 6 -Compress))
    [IO.File]::WriteAllText("$storage\$key.seal",(Get-RothPrivateDigest $path))
    [IO.File]::Copy($path,"$storage\current.json",$true)
    return $record.result
}

function Invoke-PromotionSample($Case) {
    $root="$sandbox\$Case"
    $locations=@{storage="$root\storage";files="$root\job";support="$root\support";overlay="$root\overlay";base="$root\base"
        output="$root\output"}
    $storage=$locations.storage
    $siteFixture=@{site='local';session='fake';shared="$root\RothShared";proofs="$root\RothCheckpoints"}
    foreach ($dir in "$storage\shared",$siteFixture.shared,$siteFixture.proofs,$locations.files,$locations.support,
        $locations.overlay,$locations.base) { New-AegisPrivateDirectory $dir }
    $seed=Add-Generation '2026-12-30' '2026-12-31' $null
    $key=$seed.shared_sha256
    $evidence=@{frame='d'*64;prior_shared=$key;previous=$seed.lineage
        lineage=Get-PromotionTextHash 'line2026-12-31';shared_sha256=Get-PromotionTextHash '2026-12-31'}
    [IO.File]::WriteAllText("$storage\$key.checkpoint.json",'seed')
    [IO.File]::Copy("$storage\$key.checkpoint.json","$($siteFixture.proofs)\$key.json")
    foreach ($item in (Read-RothSelection $key).objects) {
        [IO.File]::Copy("$storage\shared\$($item.name)","$($siteFixture.shared)\$($item.name)")
    }
    Write-AegisLocal "$storage\published.json" @{close=$seed.close;shared_sha256=$key;lineage=$seed.lineage;held=$true
        trading=$false;source='seed';verified=[datetime]::UtcNow.ToString('o')
        checkpoint_sha256=Get-RothPrivateDigest "$storage\$key.checkpoint.json"}
    $priorHash=Get-RothPrivateDigest "$storage\published.json"
    $fixture=[ordered]@{version=1;build='b'*40;sid='S-1-5-21-101-202-303-1004';run='c'*32;boot=[datetime]::UtcNow.Ticks
        engine='e'*32;latest=[datetimeoffset]::UtcNow.AddHours(1).ToUnixTimeMilliseconds()
        selection=Get-PromotionTextHash ((Get-RothPrivateDigest "$storage\current.json")+'|'+$priorHash)
        files=@{};support=@{};overlay=@{};base=@{}}
    $map=@{files='promotion.ps1','promotion.mjs';support='worker.ps1','service.mjs','settings.json'
        overlay='store.mjs','pipe.mjs','guest.py','retention.mjs','advance.py','collect.py','provider.py','watch568.bin'
        base='backup.ps1','smb.ps1','split_smb.ps1','publish.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1'}
    foreach ($role in $map.Keys) {
        foreach ($leaf in $map[$role]) {
            $path="$($locations[$role])\$leaf"
            $body=if ($leaf -ceq 'settings.json') { @{sid=$fixture.sid;seed=$seed}|ConvertTo-Json -Compress } else { $leaf }
            [IO.File]::WriteAllText($path,$body)
            $fixture[$role][$leaf]=Get-RothPrivateDigest $path
        }
    }
    foreach ($leaf in 'release.json','prior-service.mjs','prior-ops.mjs','prior-release.json') {
        [IO.File]::WriteAllText("$($locations.overlay)\$leaf",$leaf)
    }
    $manifest="$($locations.files)\release.json"
    [IO.File]::WriteAllText($manifest,($fixture|ConvertTo-Json -Compress -Depth 4))
    $digest=Get-RothPrivateDigest $manifest
    $job=Read-PromotionPackage $locations $digest
    $calls=@{nodes=0;restores=0}
    $workWindow=@{clock=@{ElapsedMilliseconds=0};limit=2580000L}
    $status=@{stage=56813}
    $receipt="$($locations.output)\promotion.json"
    $action={Invoke-PromotionLocked $locations $job $digest $status ([datetime]::Now)}
    switch ($Case) {
        'tamper' {
            [IO.File]::AppendAllText("$($locations.overlay)\watch568.bin",'!')
            Reject-Promotion { Read-PromotionPackage $locations $digest }
            return
        }
        'expired' { $job.latest=Get-PromotionClock }
        'existing' { New-AegisPrivateDirectory $locations.output }
        'changed' { [IO.File]::AppendAllText("$storage\published.json",' ') }
        'remote' { [IO.File]::AppendAllText("$($siteFixture.proofs)\$key.json",'!') }
        'success' {
            & $action
            $result=[IO.File]::ReadAllText($receipt)|ConvertFrom-Json
            Expect-Promotion ($result.run -ceq $fixture.run -and $result.held -and !$result.trading -and
                $result.shared_sha256 -ceq $evidence.shared_sha256 -and $calls.nodes -eq 1 -and $calls.restores -eq 1 -and
                $result.publication_sha256 -ceq (Get-RothPrivateDigest "$storage\published.json") -and
                $result.checkpoint_sha256 -ceq (Get-RothPrivateDigest "$($siteFixture.proofs)\$($evidence.shared_sha256).json"))
            return
        }
    }
    $old=Get-RothPrivateDigest "$storage\published.json"
    Reject-Promotion $action
    Expect-Promotion (![IO.File]::Exists($receipt) -and (Get-RothPrivateDigest "$storage\published.json") -ceq $old)
    Expect-Promotion ($calls.restores -eq [int]($Case -cin 'restore','slow','badReadback') -and
        $calls.nodes -eq [int]($Case -cin 'restore','slow','badReadback','claim','frame'))
    if ($Case -ceq 'remote') {
        [IO.File]::WriteAllText("$($siteFixture.proofs)\$key.json",'seed')
        Reject-Promotion $action
        Expect-Promotion ($calls.nodes -eq 0)
    }
}

$sandbox=Join-Path $PSScriptRoot ('promotion-test-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -Path $sandbox -ItemType Directory -ErrorAction Stop
try {
    foreach ($trial in 'success','tamper','existing','expired','changed','remote','claim','frame','restore','slow','badReadback') {
        Invoke-PromotionSample $trial
    }
} finally {
    $dir=Get-Item -LiteralPath $sandbox -Force
    if ($dir.FullName -ceq $sandbox -and $dir.Parent.FullName -ceq $PSScriptRoot -and
        $dir.Name -cmatch '\Apromotion-test-[a-f0-9]{32}\z' -and !($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $sandbox -Recurse -Force
    }
}
