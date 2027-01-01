#requires -Version 5.1
# Scheduler, service proofs, ACLs and clock are simulated. Only fixture files
# and the real package and receipt parsers are used.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\rehearsal_task.ps1"
. "$PSScriptRoot\watch_upgrade.ps1"
. "$PSScriptRoot\promotion.ps1"
. "$PSScriptRoot\watch_task.ps1"

function Expect-Rejection($Test,[scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Accepted $Test"
}
function Assert-InFixture($Path) {
    Assert-AegisTransport ([IO.Path]::GetFullPath($Path).StartsWith($sandbox+'\',[StringComparison]::Ordinal))
}
function Assert-AegisRegular($Path,$Directory) {
    Assert-InFixture $Path
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    Assert-AegisTransport ($item.PSIsContainer -eq $Directory -and !$item.LinkType)
}
function Get-Acl($LiteralPath) { Assert-InFixture $LiteralPath; return 'fixture' }
function Assert-AegisProbeAcl($Acl,$Sid) { Assert-AegisTransport ($Acl -ceq 'fixture' -and $Sid -ceq $testSid) }
function Assert-RothReaderAccess($Path,$Directory,$Sid) {
    Assert-AegisTransport ($Sid -ceq $testSid)
    Assert-AegisRegular $Path $Directory
}
function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
function New-AegisQualificationFolder($Sid) {
    Assert-InFixture $qualificationRoot
    Assert-AegisTransport ($Sid -ceq $testSid -and !(Test-Path -LiteralPath $qualificationRoot))
    $null=[IO.Directory]::CreateDirectory($qualificationRoot)
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    Assert-AegisTransport (!(Test-Path -LiteralPath "$qualificationRoot\$Leaf"))
    $null=Write-FixtureFile "$qualificationRoot\$Leaf" $Bytes
}
function Write-FixtureFile($Path,$Bytes) {
    Assert-InFixture $Path
    if ($Bytes -is [string]) { $Bytes=[Text.Encoding]::ASCII.GetBytes($Bytes) }
    [IO.File]::WriteAllBytes($Path,$Bytes)
    return Get-WatchBytesHash $Bytes
}
function Get-WatchPromotionPaths { return $sim.paths }
function Get-PromotionClock { return $sim.clock }
function Get-AegisRecoveryScheduler { return $sim }
function Get-RothOpsBases([switch]$Upgrade) { Assert-AegisTransport $Upgrade; return @{} }
function Assert-RothWatchRuntime($Sid,$Digest) {
    Assert-AegisTransport ($Sid -ceq $testSid -and $Digest -ceq $sim.runtime)
    return $sim.record
}
function Read-RothOpsPin($Bases,$Pin) { Assert-AegisTransport ($Pin -ceq $sim.record.ops); return $sim.ops }
function Get-RothOpsJob($Folder,$Spec,$Upgraded) { return @{Enabled=$true} }
function Assert-WatchHost($C,[switch]$Switching) {
    Assert-AegisTransport ($C.engine -ceq $sim.ops.engine -and $C.seed.close -ceq '2026-12-30')
    $C.anchor=@{run='a'*32;boot=638987543217654321L}
}
function Read-WatchPromotionSeed($C) { return @{shared_sha256='8'*64;lineage='9'*64} }
function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Assert-AegisTransport ($Sid -ceq $testSid -and $Role -cin 'Market','Backup' -and $Enabled)
    return $sim.writer
}
function Start-Sleep { Assert-AegisTransport ($sim.runs -eq 1) }

function Write-SyntheticReceipt {
    $p=$sim.paths
    $pkg=[IO.File]::ReadAllText("$($p.files)\release.json") | ConvertFrom-Json
    $out=$p.output
    $null=[IO.Directory]::CreateDirectory($out)
    $null=Write-FixtureFile "$out\promotion.claim" $pkg.run
    $row=[ordered]@{version=1;run=$pkg.run;held=$true;trading=$false;close='2026-12-31'
        lineage='9'*64;shared_sha256='8'*64
        checkpoint_sha256=Write-FixtureFile "$($p.storage)\$('8'*64).checkpoint.json" 'checkpoint'
        publication_sha256=Write-FixtureFile "$($p.storage)\published.json" 'published'}
    switch ($sim.case) {
        claim { $null=Write-FixtureFile "$out\promotion.claim" ('d'*32) }
        lineage { $row.lineage='b'*64 }
        held { $row.held=$false }
        trading { $row.trading=$true }
        wrongRun { $row.run='c'*32 }
        unexpected { $row.extra='not allowed' }
        publication { $null=Write-FixtureFile "$($p.storage)\published.json" 'overwritten' }
        checkpoint { $row.checkpoint_sha256='e'*64 }
        package { $null=Write-FixtureFile "$($p.files)\promotion.ps1" 'damaged' }
        writers { $sim.writer.LastTaskResult++ }
    }
    $null=Write-FixtureFile "$out\promotion.json" (Get-WatchJson $row)
}

function New-PromotionSimulation($Case) {
    $now=[datetimeoffset]::Parse('2027-01-01T20:21:00Z')
    $dir=Join-Path $sandbox $Case
    $paths=@{files="$dir\568";output="$dir\private";storage="$dir\storage"
        support="$dir\55";base="$dir\54";overlay="$dir\55\watch568"}
    $src="$dir\stage"
    foreach ($path in $paths.storage,$paths.base,$paths.overlay,$src) {
        Assert-InFixture $path
        $null=[IO.Directory]::CreateDirectory($path)
    }
    $files=@{}
    foreach ($file in 'promotion.ps1','promotion.mjs') { $files[$file]=Write-FixtureFile "$src\$file" "test-$file" }
    $hashes=@{}
    foreach ($leaf in 'backup.ps1','smb.ps1','split_smb.ps1','publish.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        $hashes["engine-$leaf"]=(Write-FixtureFile "$($paths.base)\$leaf" "base-$leaf").ToUpperInvariant()
    }
    $hashes['support-worker.ps1']=(Write-FixtureFile "$($paths.support)\worker.ps1" 'prior worker').ToUpperInvariant()
    $pins=@{'service.mjs'=Write-FixtureFile "$($paths.support)\service.mjs" 'updated service'}
    foreach ($leaf in Get-WatchModules) { $pins[$leaf]=Write-FixtureFile "$($paths.overlay)\$leaf" "overlay-$leaf" }
    foreach ($name in 'release.json','prior-release.json','prior-ops.mjs','prior-service.mjs') {
        $null=Write-FixtureFile "$($paths.overlay)\$name" 'already verified'
    }
    $record=@{ops='b'*64;selection='c'*64;build='d'*40;source=$pins
        settings=Write-FixtureFile "$($paths.support)\settings.json" '{"seed":{"close":"2026-12-30"}}'}
    $ops=@{sid=$testSid;run='1'*32;build=$record.build;reader='4'*40;engine='3'*64;files=$hashes}
    $writer=[pscustomobject]@{Enabled=$true;State=3;LastRunTime=$now.AddHours(-1).LocalDateTime
        LastTaskResult=55386;NextRunTime=$now.AddMinutes(60).LocalDateTime}
    Add-Member -InputObject $writer ScriptMethod GetInstances { return ,@() }
    $mock=[pscustomobject]@{paths=$paths;runtime='e'*64;ops=$ops;record=$record;case=$Case;source=$src;files=$files
        clock=$now.ToUnixTimeMilliseconds();job=$null;writer=$writer;runs=0;removed=$false}
    Add-Member -InputObject $mock ScriptMethod GetFolder { Assert-AegisTransport ($args[0] -ceq '\'); return $this }
    Add-Member -InputObject $mock ScriptMethod GetTasks {
        if ($this.job -or $this.case -ceq 'duplicate') { return @{Name='Aegis 5.68 Roth Promotion'} }
    }
    Add-Member -InputObject $mock ScriptMethod GetTask {
        Assert-AegisTransport ($args[0] -ceq 'Aegis 5.68 Roth Promotion')
        return $this.job
    }
    Add-Member -InputObject $mock ScriptMethod NewTask {
        $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
        Add-Member -InputObject $actions ScriptMethod Create { $this.Count++; return $this.Entry }
        Add-Member -InputObject $actions ScriptMethod Item { Assert-AegisTransport ($args[0] -eq 1); return $this.Entry }
        return [pscustomobject]@{Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''};RegistrationInfo=@{}
            Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
    }
    Add-Member -InputObject $mock ScriptMethod RegisterTaskDefinition {
        param($name,$def,$flags,$user,$password,$logon,$acl)
        $pkgPath="$($sim.paths.files)\release.json"
        $pin=(Get-FileHash -LiteralPath $pkgPath).Hash.ToLowerInvariant()
        $expected='-NoLogo -NonInteractive -NoProfile -File "'+$sim.paths.files+'\promotion.ps1" -PromotionPin '+$pin
        Assert-AegisTransport ($name -ceq 'Aegis 5.68 Roth Promotion' -and $flags -eq 50 -and
            $user -ceq "$env:COMPUTERNAME\AegisSvc" -and $password -ceq 'fixture' -and $logon -eq 1 -and
            $acl -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)' -and !$def.Settings.Enabled -and
            $def.Settings.ExecutionTimeLimit -ceq 'PT44M' -and $def.Actions.Entry.Arguments -ceq $expected)
        $this.job=[pscustomobject]@{Definition=$def;Path='\'+$name;LastRunTime=[datetime]::MinValue;LastTaskResult=267011;State=1}
        Add-Member -InputObject $this.job ScriptProperty Enabled { $this.Definition.Settings.Enabled } {
            $this.Definition.Settings.Enabled=$args[0]
            $this.State=if ($args[0]) { 3 } else { 1 }
        }
        Add-Member -InputObject $this.job ScriptMethod GetInstances { return ,@() }
        Add-Member -InputObject $this.job ScriptMethod Run {
            Assert-AegisTransport ($this.Enabled -and !$sim.runs)
            $sim.runs++
            $this.LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($sim.clock).LocalDateTime
            $this.LastTaskResult=0
            if ($sim.case -ceq 'failure') { $this.LastTaskResult=56816 }
            if ($sim.case -ceq 'old') { $this.LastRunTime=$this.LastRunTime.AddMinutes(-3) }
            if ($sim.case -ceq 'late') { $sim.clock+=2700000L }
            if ($sim.case -cne 'missing') { Write-SyntheticReceipt }
        }
        if ($sim.case -ceq 'trigger') { $def.Triggers.Count=1 }
        if ($sim.case -ceq 'arguments') { $def.Actions.Entry.Arguments+=' extra' }
        if ($sim.case -ceq 'elevated') { $def.Principal.RunLevel=1 }
        if ($sim.case -ceq 'retry') { $def.Settings.RestartCount=1 }
        if ($sim.case -ceq 'expired') { $sim.clock+=900000L }
    }
    Add-Member -InputObject $mock ScriptMethod DeleteTask {
        Assert-AegisTransport ($args[0] -ceq 'Aegis 5.68 Roth Promotion' -and !$this.job.Enabled -and !$this.job.LastTaskResult)
        $this.job=$null
        $this.removed=$true
    }
    return $mock
}

function Invoke-SimulatedTask {
    $cutoff=$sim.clock+900000L
    Invoke-RothWatchTask $sim.record.build $testSid $dummy $sim.source $sim.record.selection $cutoff $sim.runtime $sim.files
}

$testSid='S-1-5-21-11-22-33-568'
$dummy=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='fixture'}
Add-Member -InputObject $dummy ScriptMethod GetNetworkCredential { return $this }
$parent=[IO.Path]::GetFullPath($TemporaryRoot).TrimEnd('\')
$tag='promotion568-'+[guid]::NewGuid().ToString('N')
$sandbox=Join-Path $parent $tag
Assert-AegisTransport (!(Test-Path -LiteralPath $sandbox))
$null=[IO.Directory]::CreateDirectory($sandbox)
try {
    $sim=New-PromotionSimulation success
    $result=Invoke-SimulatedTask
    Assert-AegisTransport ($sim.runs -eq 1 -and $sim.removed -and $result.held -and !$result.trading -and
        !$result.bound -and $result.lineage -ceq ('9'*64) -and $result.shared_sha256 -ceq ('8'*64) -and
        $result.publication_sha256 -ceq (Get-PromotionTextHash 'published') -and
        $result.checkpoint_sha256 -ceq (Get-PromotionTextHash 'checkpoint'))
    Expect-Rejection consumed { Invoke-SimulatedTask }
    Assert-AegisTransport ($sim.runs -eq 1)
    foreach ($case in 'duplicate','window','source','trigger','arguments','elevated','retry','expired') {
        $sim=New-PromotionSimulation $case
        if ($case -ceq 'window') { $sim.writer.NextRunTime=$sim.writer.NextRunTime.AddMilliseconds(-1) }
        if ($case -ceq 'source') { $null=Write-FixtureFile "$($sim.source)\promotion.ps1" 'changed' }
        Expect-Rejection $case { Invoke-SimulatedTask }
        Assert-AegisTransport (!$sim.runs -and !$sim.removed -and (!$sim.job -or !$sim.job.Enabled))
    }
    foreach ($case in 'failure','old','late','missing','claim','lineage','held','trading','wrongRun','unexpected',
        'publication','checkpoint','package','writers') {
        $sim=New-PromotionSimulation $case
        Expect-Rejection $case { Invoke-SimulatedTask }
        Assert-AegisTransport ($sim.runs -eq 1 -and !$sim.removed -and $sim.job -and !$sim.job.Enabled)
    }
    'Held watch task checks passed'
} finally {
    $full=(Get-Item -LiteralPath $sandbox -Force).FullName
    Assert-AegisTransport ($full -ceq $sandbox -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        $tag -cmatch '\Apromotion568-[0-9a-f]{32}\z' -and [IO.Path]::GetFileName($full) -ceq $tag -and
        !([IO.File]::GetAttributes($full) -band [IO.FileAttributes]::ReparsePoint))
    Remove-Item -LiteralPath $full -Recurse -Force
}
