#requires -Version 5.1
# Synthetic tasks, staged program bytes and a disposable held receipt only.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\upgrade.ps1"

function Expect-Upgrade([bool]$Ok) {
    if (!$Ok) { throw "Upgrade regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Upgrade([scriptblock]$Body,[string]$ExpectedError='') {
    try { $null=& $Body } catch {
        if ($ExpectedError -and $_.Exception.Message -cne $ExpectedError) {
            throw "Expected '$ExpectedError', got '$($_.Exception.Message)' at $($_.ScriptStackTrace)"
        }
        return
    }
    throw "Unexpected upgrade acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$root55=Join-Path $PSScriptRoot ('upgrade-'+[guid]::NewGuid().ToString('N'))
$sid55='S-1-5-21-11-22-33-1005'
$context55=@{root="$root55\program";storage="$root55\private";engineRoot="$root55\engine";sid=$sid55;build='2'*40}
$weekday55=[datetime]::new(2026,12,28)
Assert-RothUpgradeWindow $context55 $weekday55.AddMinutes(1000)
foreach ($slot55 in 500,647,680,827,860,980,1030,1100,1220) {
    Reject-Upgrade { Assert-RothUpgradeWindow $context55 $weekday55.AddMinutes($slot55-5) }
}

function Assert-RothUpgradeWindow($C,$Now) {}
function Get-Acl($LiteralPath) {
    # The test folder inherits arbitrary runner ACLs. Model the pinned
    # administrator-owned file and a changed descriptor independently.
    Expect-Upgrade ($LiteralPath -ceq "$root55\engine\roth_worker.ps1")
    return [pscustomobject]@{Sddl=$test55.engineAcl}
}
function Assert-AegisRothEngine($Folder,$Proof,$Reboot) {
    Expect-Upgrade ($Proof.sid -ceq $sid55 -and $Reboot)
}
function Read-AegisRothServiceRecord($Proof,$Role) {
    Expect-Upgrade ($Role -ceq 'Engine')
    return $test55.engine
}
function Assert-CoronaAccess($Path,$Directory,$Sid) {
    Expect-Upgrade ($Sid -ceq $sid55 -and $Path.StartsWith("$root55\"))
    Assert-AegisRegular $Path $Directory
}
function Assert-RothUpgradeAccess($C,$Path,$Directory) { Assert-CoronaAccess $Path $Directory $C.sid }
function Write-AegisQualificationFile($Leaf,$Bytes) {
    $test55.writes++
    if ($test55.writes -eq $test55.interrupt) { throw 'Synthetic interruption' }
    Expect-Upgrade ($qualificationRoot -cin $context55.root,$context55.engineRoot -and $Leaf -cmatch '^support-[a-f0-9]{32}\.tmp$')
    [IO.File]::WriteAllBytes("$qualificationRoot\$Leaf",$Bytes)
}
function Invoke-RothSetup($StepName,$Build,$Expected) {
    Expect-Upgrade ($StepName -ceq 'Verify' -and $Build -ceq $context55.build -and $Expected -ceq $context55.proof)
    $files=Get-RothSupportFiles
    Expect-Upgrade ($files.Count -eq 11 -and 'retention.mjs' -cin $files.Keys -and 'roth_worker.ps1' -cnotin $files.Keys)
    foreach ($leaf in $files.Keys) {
        Expect-Upgrade ((Get-RothUpgradeHash $files[$leaf]) -ceq (Get-RothUpgradeHash "$($context55.root)\$leaf"))
    }
    if ($test55.failObservation -and $files['worker.ps1'] -notlike '*prior-support*') { throw 'No observation' }
    $test55.checks++
}
function Get-RothSupportJob($Folder,$Role,$Sid,$BuildId,[bool]$Enabled) {
    Expect-Upgrade ($Role -cin 'Observe','Backup','Market' -and $Sid -ceq $sid55 -and
        $BuildId -ceq $context55.build -and $Enabled -eq $Folder.jobs[$Role].Enabled)
    return $Folder.jobs[$Role]
}

$test55=@{writes=0;interrupt=0;checks=0;failObservation=$false}
$test55.engineAcl="O:BAG:SYD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;$sid55)"
$test55.engine=@{run='e'*32;pid=4433;started='555';guid='abc'}
$context55.engineRun=$test55.engine.Clone()
$context55.engineProof=@{sid=$sid55}
$folder55=[pscustomobject]@{jobs=@{}}
foreach ($role55 in 'Observe','Backup','Market') {
    $fixture55=[pscustomobject]@{Enabled=$true;State=1;busy=$false;LastTaskResult=0;LastRunTime=[datetime]::Now.AddHours(1)}
    $fixture55 | Add-Member -MemberType ScriptMethod -Name GetInstances -Value {
        return @{Count=[int]$this.busy}
    }
    $folder55.jobs[$role55]=$fixture55
}
$folder55 | Add-Member -MemberType ScriptMethod -Name GetTask -Value { return $this.jobs[$args[0].Split(' ')[-1]] }
$context55.folder=$folder55
$staged55=Get-RothSupportFiles
$staged55['roth_worker.ps1']=[IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_backup\roth_worker.ps1")
$null=New-Item -Path $root55 -ItemType Directory -ErrorAction Stop
try {
    foreach ($part55 in 'program','private','prior-support','engine') { $null=[IO.Directory]::CreateDirectory("$root55\$part55") }
    $pins55=[ordered]@{}
    foreach ($leaf55 in $staged55.Keys) {
        $prior55="$root55\prior-support\$leaf55"
        if ($leaf55 -cin 'worker.ps1','display.mjs','store.mjs','roth_worker.ps1') { [IO.File]::WriteAllText($prior55,"old-$leaf55") }
        else { [IO.File]::Copy($staged55[$leaf55],$prior55) }
        $dest55=if ($leaf55 -ceq 'roth_worker.ps1') { 'engine' } else { 'program' }
        [IO.File]::Copy($prior55,"$root55\$dest55\$leaf55")
        $pins55["prior-support/$leaf55"]=Get-RothUpgradeHash $prior55
        $prefix55=if ($leaf55 -ceq 'network.mjs') { 'aegis_watch' } else { 'aegis_roth' }
        if ($leaf55 -ceq 'roth_worker.ps1') { $prefix55='aegis_backup' }
        $pins55["rebuild/$prefix55/$leaf55"]=Get-RothUpgradeHash $staged55[$leaf55]
    }
    $context55.files=& {
        # Map only the prior package to the disposable fixture.
        $reviewed55=[IO.Path]::GetFullPath("$PSScriptRoot\..\..")
        $read55=(Get-Command Read-CoronaBytes).ScriptBlock
        function Read-CoronaBytes($Reviewed,$Manifest,$Relative) {
            if ($Relative.StartsWith('prior-support/')) { $Reviewed=$root55 }
            return & $read55 $Reviewed $Manifest $Relative
        }
        $manifest55=[pscustomobject]$pins55
        $saved55=$manifest55.'prior-support/worker.ps1'
        $manifest55.'prior-support/worker.ps1'='0'*64
        Reject-Upgrade { Get-RothUpgradeFiles $reviewed55 $manifest55 }
        $manifest55.'prior-support/worker.ps1'=$saved55
        $pairs55=Get-RothUpgradeFiles $reviewed55 $manifest55
        foreach ($key in $pairs55.Keys) { $pairs55[$key].original="$root55\prior-support\$key" }
        return $pairs55
    }
    [IO.File]::WriteAllText("$root55\engine\proof.json",'{"version":1}')
    $context55.proof=Get-RothUpgradeHash "$root55\engine\proof.json"
    $context55.engineAcl=(Get-Acl -LiteralPath "$root55\engine\roth_worker.ps1").Sddl
    [IO.File]::WriteAllText("$root55\program\settings.json",'{"held":true}')
    [IO.File]::WriteAllText("$root55\private\writer.lock",'')
    $key55='e'*64
    $when55=[datetime]::UtcNow.AddMinutes(-2).ToString('o')
    $sample55=[ordered]@{slot='close';started=$when55;run='f'*32;verified=$when55;close='2026-12-30';source='independent'
        probe=$false;shared_sha256=$key55;lineage='a'*64;held=$true;trading=$false}
    $receipt55="$root55\private\published.json"
    [IO.File]::WriteAllText($receipt55,($sample55 | ConvertTo-Json -Compress))
    $row55=@{result=@{shared_sha256=$key55;lineage=$sample55.lineage;close=$sample55.close;recovery_hold=$true;trading_enabled=$false}}
    $selection55="$root55\private\$key55.selection.json"
    [IO.File]::WriteAllText($selection55,($row55 | ConvertTo-Json -Compress))
    [IO.File]::Copy($selection55,"$root55\private\current.json")
    [IO.File]::WriteAllText("$root55\private\$key55.seal",(Get-RothUpgradeHash $selection55))
    $folder55.jobs.Market.busy=$true
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade }
    $folder55.jobs.Market.busy=$false
    $test55.engine.pid++
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade }
    $test55.engine.pid--
    $test55.engineAcl=$context55.engineAcl.Replace('0x1200a9','FA')
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade } 'Aegis backup transport check failed'
    $test55.engineAcl=$context55.engineAcl
    $held55=[IO.File]::Open("$root55\private\writer.lock",'Open','ReadWrite','None')
    try { Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade } } finally { $held55.Dispose() }
    Invoke-RothUpgradeTransition $context55 Check
    Expect-Upgrade (!$test55.writes -and $folder55.jobs.Observe.Enabled)
    $test55.interrupt=4
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade } 'Synthetic interruption'
    Expect-Upgrade ($test55.writes -eq 4 -and !$folder55.jobs.Observe.Enabled -and !$folder55.jobs.Market.Enabled -and
        !$folder55.jobs.Backup.Enabled -and (Get-RothUpgradeImage $context55) -ceq 'partial')
    $pin55=[IO.File]::ReadAllText("$root55\program\publication.json") | ConvertFrom-Json
    Expect-Upgrade ($pin55.receipt -ceq (Get-RothUpgradeHash $receipt55))
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Upgrade }
    [IO.File]::AppendAllText($receipt55,' ')
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Recover }
    [IO.File]::WriteAllText($receipt55,($sample55 | ConvertTo-Json -Compress))
    [IO.File]::WriteAllText("$root55\program\display.mjs",'unknown bytes')
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Recover }
    [IO.File]::Copy("$root55\prior-support\display.mjs","$root55\program\display.mjs",$true)
    $test55.interrupt=7
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Recover } 'Synthetic interruption'
    Expect-Upgrade ($test55.writes -eq 7 -and (Get-RothUpgradeHash "$root55\engine\roth_worker.ps1") -ceq
        $context55.files['roth_worker.ps1'].old -and !$folder55.jobs.Observe.Enabled)
    $test55.failObservation=$true
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Recover } 'No observation'
    Expect-Upgrade ($folder55.jobs.Observe.Enabled -and $folder55.jobs.Market.Enabled -and $folder55.jobs.Backup.Enabled -and
        (Get-RothUpgradeImage $context55) -ceq 'installed')
    Expect-Upgrade ((Get-RothUpgradeHash "$root55\engine\roth_worker.ps1") -ceq $context55.files['roth_worker.ps1'].new -and
        (Get-RothUpgradeHash "$root55\engine\proof.json") -ceq $context55.proof -and
        ![IO.File]::Exists("$root55\program\roth_worker.ps1"))
    $test55.failObservation=$false
    Invoke-RothUpgradeTransition $context55 Recover
    Invoke-RothUpgradeTransition $context55 Verify
    Reject-Upgrade { Invoke-RothUpgradeTransition $context55 Recover }
    Expect-Upgrade ([IO.File]::Exists("$root55\program\support-installed.json") -and
        ![IO.File]::Exists("$root55\program\support-upgrade.json") -and $test55.checks -ge 4)
} finally {
    foreach ($part55 in 'program','private','prior-support','engine') {
        $child55="$root55\$part55"
        if (![IO.Directory]::Exists($child55)) { continue }
        Assert-AegisRegular $child55 $true
        foreach ($file55 in [IO.Directory]::GetFiles($child55)) { [IO.File]::Delete($file55) }
        [IO.Directory]::Delete($child55,$false)
    }
    [IO.Directory]::Delete($root55,$false)
}
'PASS held support upgrade, schedule window, exclusive writer, interrupted deployment and reviewed recovery'
