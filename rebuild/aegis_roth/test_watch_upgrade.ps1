#requires -Version 5.1
# Synthetic files and in-memory scheduler only. No owner or service access.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\split_smb.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_reader\task.ps1"
. "$PSScriptRoot\..\aegis_ops\worker.ps1"
. "$PSScriptRoot\..\aegis_ops\task.ps1"
. "$PSScriptRoot\..\aegis_capture\worker.ps1"
. "$PSScriptRoot\watch_upgrade.ps1"

function Expect-Refusal($Label,[scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Watch guard did not refuse $Label"
}
function Assert-TestPath($Path) {
    Assert-AegisTransport ([IO.Path]::GetFullPath($Path).StartsWith($sandbox+'\',[StringComparison]::Ordinal))
}
function Assert-AegisRegular($Path,$Directory) {
    Assert-TestPath $Path
    $file=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    Assert-AegisTransport ($file.PSIsContainer -eq $Directory -and !$file.LinkType)
}
function Assert-RothReaderAccess($Path,$Directory,$Sid) {
    Assert-AegisTransport ($Sid -ceq $testSid)
    Assert-AegisRegular $Path $Directory
}
function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
function New-AegisQualificationFolder($Sid) {
    Assert-TestPath $qualificationRoot
    Assert-AegisTransport ($Sid -ceq $testSid -and !(Test-Path -LiteralPath $qualificationRoot))
    $null=[IO.Directory]::CreateDirectory($qualificationRoot)
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    $path="$qualificationRoot\$Leaf"
    Assert-TestPath $path
    $file=[IO.File]::Open($path,'CreateNew','Write','None')
    try { $file.Write($Bytes,0,$Bytes.Length) } finally { $file.Dispose() }
}
function Get-RothOpsBases([switch]$Upgrade) { Assert-AegisTransport $Upgrade; return $layout }
function Get-WatchStorage { return $fixture.storage }
function Get-AegisRecoveryScheduler { return $fixture }
function Get-LocalUser($Name) { return $Name }
function Assert-AegisServiceUser($Name,$Sid) { Assert-AegisTransport ($Name -ceq 'AegisSvc' -and $Sid -ceq $testSid) }
function Get-RothSupportZone { return 'Pacific Standard Time' }
function ConvertFrom-AegisRothProof($Text) { return $Text | ConvertFrom-Json }
function Assert-AegisRothEngine($Folder,$Proof,$Reboot) {
    Assert-AegisTransport ($Reboot -and $Proof.sid -ceq $testSid)
}
function Read-AegisRothServiceRecord($Proof,$Role) { return @{run='same';boot=1234;guid='a';pid=42;started=9876} }
function Assert-RothReaderAbsent($Folder,$Kind) { Assert-AegisTransport ($Kind -ceq 'opening') }
function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Assert-AegisTransport ($Sid -ceq $testSid -and $Build -ceq $supportBuild -and $Enabled -eq ($Role -cne 'Drill'))
    $writer=[pscustomobject]@{State=3;NextRunTime=[datetime]::Now.AddMinutes($fixture.window)}
    Add-Member -InputObject $writer ScriptMethod GetInstances { return ,@() }
    return $writer
}

# Exercise the actual Session definition check, task argument generation,
# disable, enable and registration. Simulate COM persistence in one object.
function New-TestScheduler($Check) {
    $shell=[pscustomobject]@{Type=0;WorkingDirectory=Get-RothOpsProgram $Check;Arguments=Get-RothOpsArgs $Check
        Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'}
    $items=[pscustomobject]@{Count=1;action=$shell}
    Add-Member -InputObject $items ScriptMethod Item { param($n) return $this.action }
    $repeat=@{Duration='';StopAtDurationEnd=$false;Interval=''}
    $boot=@{Type=8;Enabled=$true;EndBoundary='';StartBoundary='';Delay='';ExecutionTimeLimit='';Repetition=$repeat}
    $timer=@{Type=1;Enabled=$true;EndBoundary='';StartBoundary='2026-12-29T00:00:00';RandomDelay=''
        ExecutionTimeLimit='';Repetition=$repeat.Clone()}
    $timer.Repetition.Interval='PT5M'
    $triggers=[pscustomobject]@{Count=2;values=@($boot,$timer)}
    Add-Member -InputObject $triggers ScriptMethod Item { param($n) return $this.values[$n-1] }
    $def=@{RegistrationInfo=@{Description="Held Roth observations $($Check.build511) $($Check.run)"}
        Principal=@{UserId=$testSid;LogonType=1;GroupId='';RunLevel=0};Actions=$items;Triggers=$triggers
        Settings=@{Enabled=$true;AllowDemandStart=$true;MultipleInstances=2;StartWhenAvailable=$false
            RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DisallowStartIfOnBatteries=$false
            StopIfGoingOnBatteries=$false;RestartCount=0;DeleteExpiredTaskAfter='';ExecutionTimeLimit='PT4M'}}
    $job=[pscustomobject]@{Path='\Aegis 5.9 Roth Session';Definition=$def;State=3;Xml='synthetic';LastRunTime=[datetime]::Now}
    Add-Member -InputObject $job ScriptProperty Enabled { $this.Definition.Settings.Enabled } {
        $this.Definition.Settings.Enabled=$args[0]
        $this.State=if ($args[0]) { 3 } else { 1 }
    }
    Add-Member -InputObject $job ScriptMethod GetInstances { return ,@() }
    $mock=[pscustomobject]@{job=$job;storage="$sandbox\storage";window=30;fault=$false;registrations=0}
    Add-Member -InputObject $mock ScriptMethod GetFolder { param($name) Assert-AegisTransport ($name -ceq '\'); return $this }
    Add-Member -InputObject $mock ScriptMethod GetTask {
        param($name)
        Assert-AegisTransport ($name -ceq 'Aegis 5.9 Roth Session')
        return $this.job
    }
    Add-Member -InputObject $mock ScriptMethod RegisterTaskDefinition {
        param($name,$def,$flags,$account,$password,$logon,$acl)
        Assert-AegisTransport ($name -ceq 'Aegis 5.9 Roth Session' -and !$this.job.Enabled -and
            $account -ceq "$env:COMPUTERNAME\AegisSvc" -and $password -ceq 'synthetic' -and $flags -eq 52 -and
            $logon -eq 1 -and $acl -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)' -and !$def.Settings.Enabled)
        $this.registrations++
        if ($this.fault) { $this.fault=$false; throw 'Interruption after task update' }
    }
    return $mock
}

function Write-TestFile($Path,$Bytes) {
    Assert-TestPath $Path
    if ($Bytes -is [string]) { $Bytes=[Text.Encoding]::ASCII.GetBytes($Bytes) }
    [IO.File]::WriteAllBytes($Path,$Bytes)
    return Get-WatchBytesHash $Bytes
}
function Remove-TestLeaf($Path) {
    Assert-AegisRegular $Path $false
    Remove-Item -LiteralPath $Path
}
function Invoke-TestPhase($Phase,$Expected=$null) {
    $params=@{Step=$Phase;SignedBuild=('a'*40);Sid=$testSid;OpsPin=$originalPin;Stage=$source
        PriorPins=$oldPins;SourcePins=$newPins;ExpectedRelease=$Expected}
    if ($Phase -cin 'Install','Recover') { $params.Credential=$dummy }
    Invoke-RothWatchUpgrade @params
}

$parent=[IO.Path]::GetFullPath($TemporaryRoot).TrimEnd('\')
$tag='watch568-'+[guid]::NewGuid().ToString('N')
$sandbox=Join-Path $parent $tag
Assert-AegisTransport (!(Test-Path -LiteralPath $sandbox))
$null=[IO.Directory]::CreateDirectory($sandbox)
try {
    $testSid='S-1-5-21-11-22-33-567'
    $supportBuild='698a09879769dff2d45e26c62bd887c09c031582'
    $source="$sandbox\stage"
    $layout=@{engine="$sandbox\54";support="$sandbox\55";reader="$sandbox\59";prior="$sandbox\511";ops="$sandbox\515"}
    foreach ($dir in @($layout.Values)+$source+"$sandbox\storage\shared") { $null=[IO.Directory]::CreateDirectory($dir) }
    $oldPins=@{}
    foreach ($file in Get-WatchOriginals) {
        $directory=if ($file -ceq 'ops.mjs') { $layout.ops } else { $layout.support }
        $oldPins[$file]=Write-TestFile "$directory\$file" "prior-$file"
    }
    $newPins=@{}
    foreach ($file in @(Get-WatchModules)+'service.mjs'+'ops.mjs') {
        $newPins[$file]=Write-TestFile "$source\$file" "candidate-$file"
    }
    $seed=@{close='2026-12-30';lineage='2'*64;shared_sha256='3'*64}
    $null=Write-TestFile "$sandbox\55\settings.json" (Get-WatchJson @{seed=$seed})
    $proof=$seed.Clone()
    $proof.sid=$testSid
    $engine=Write-TestFile "$sandbox\54\proof.json" (Get-WatchJson $proof)
    $result=$seed+@{next='2026-12-31';status='verified';trading_enabled=$false;recovery_hold=$true}
    $current=Write-TestFile "$sandbox\storage\current.json" (Get-WatchJson @{source='seed';result=$result})
    $published=Write-TestFile "$sandbox\storage\published.json" (Get-WatchJson ($seed+@{source='seed';trading=$false;held=$true}))
    $null=Write-TestFile "$sandbox\storage\writer.lock" 'unused'
    $hashes=[ordered]@{}
    foreach ($leaf in @(Get-RothReaderFiles)+'binding.bin') {
        $hashes[$leaf]=(Write-TestFile "$sandbox\59\$leaf" "reader-$leaf").ToUpperInvariant()
    }
    $reader=[ordered]@{run='7'*32;sid=$testSid;build='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a'
        support=$supportBuild;engine=$engine;market='4'*64;issued=1234567890123;hashes=$hashes}
    $null=Write-TestFile "$sandbox\59\release.json" (Get-WatchJson $reader)
    $null=Write-TestFile "$sandbox\59\session-only.txt" $reader.run
    $null=Write-TestFile "$sandbox\59\HOLD" 'HELD'
    $imports=Get-RothOpsImports
    foreach ($area in 'prior','ops') {
        $pins=[ordered]@{}
        foreach ($kind in $imports.Keys) {
            $dir=if ($kind -ceq 'ops') { $layout[$area] } else { $layout[$kind] }
            foreach ($leaf in $imports[$kind]) {
                $path="$dir\$leaf"
                if (!(Test-Path -LiteralPath $path)) { $null=Write-TestFile $path "$area-$leaf" }
                $pins["$kind-$leaf"]=(Get-FileHash -LiteralPath $path).Hash
            }
        }
        $ops=[ordered]@{version=1;build='b'*40;sid=$testSid;run=$reader.run;reader=$reader.build
            support=$supportBuild;engine=$engine;files=$pins}
        if ($area -ceq 'ops') {
            $ops.version=2
            $ops.build='d65ad37f7072f6930d70a7cf7786870baaedd6e8'
            $ops.previous=$originalPin
            $ops.checkpoint='9'*64
        }
        $null=Write-TestFile "$($layout[$area])\HOLD" 'HELD'
        $null=Write-TestFile "$($layout[$area])\install.lock" 'unused'
        $originalPin=Write-TestFile "$($layout[$area])\release.json" (Get-WatchJson $ops)
    }
    $fixture=New-TestScheduler (Get-WatchTaskSpec $ops $originalPin)
    $dummy=[pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password='synthetic'}
    Add-Member -InputObject $dummy ScriptMethod GetNetworkCredential { return $this }
    $bundle="$sandbox\55\watch568"
    $pre=Invoke-TestPhase Check
    Assert-AegisTransport ($pre.held -and !$pre.bound -and !$pre.trading -and $pre.ops -cne $originalPin -and
        $pre.selection -ceq (Get-WatchBytesHash ([Text.Encoding]::ASCII.GetBytes("$current|$published"))))
    $fixture.window=1
    Expect-Refusal imminent { Invoke-TestPhase Install }
    $fixture.window=30
    $handle=[IO.File]::Open("$sandbox\storage\writer.lock",'Open','ReadWrite','None')
    try { Expect-Refusal writer { Invoke-TestPhase Install } } finally { $handle.Dispose() }
    $null=Write-TestFile "$sandbox\storage\day.pending" 'unknown'
    Expect-Refusal pending { Invoke-TestPhase Check }
    Remove-TestLeaf "$sandbox\storage\day.pending"
    $null=Write-TestFile "$sandbox\511\STOP" 'STOP'
    Expect-Refusal stopped { Invoke-TestPhase Install }
    Remove-TestLeaf "$sandbox\511\STOP"
    $null=Write-TestFile "$source\watch568.bin" 'damaged'
    Expect-Refusal candidate { Invoke-TestPhase Install }
    $null=Write-TestFile "$source\watch568.bin" 'candidate-watch568.bin'
    Expect-Refusal wrongRelease { Invoke-TestPhase Install ('1'*64) }
    Assert-AegisTransport (!(Test-Path -LiteralPath $bundle) -and $fixture.registrations -eq 0 -and $fixture.job.Enabled)

    $fixture.fault=$true
    Expect-Refusal interruption { Invoke-TestPhase Install $pre.release }
    Assert-AegisTransport ($fixture.job.Enabled -and $fixture.registrations -eq 2 -and
        (Invoke-TestPhase Check).release -ceq $pre.release)
    $out=Invoke-TestPhase Install $pre.release
    Assert-AegisTransport ($out.ops -ceq $pre.ops -and (Invoke-TestPhase Verify $pre.release).ops -ceq $pre.ops -and
        $fixture.job.Enabled -and $fixture.registrations -eq 3)
    foreach ($file in @((Get-WatchModules | ForEach-Object { "$bundle\$_" }))+
        "$bundle\prior-ops.mjs"+"$bundle\prior-service.mjs"+"$bundle\prior-release.json"+"$sandbox\55\display.mjs"+
        "$sandbox\55\service.mjs"+"$sandbox\515\ops.mjs"+"$sandbox\515\release.json"+"$sandbox\511\worker.ps1") {
        $snapshot=[IO.File]::ReadAllBytes($file)
        $null=Write-TestFile $file 'altered'
        Expect-Refusal runtime { Assert-RothWatchRuntime $testSid $out.release }
        $null=Write-TestFile $file $snapshot
    }
    $null=Assert-RothWatchRuntime $testSid $out.release
    $fixture.job.Definition.Triggers.values[1].Repetition.Interval='PT1M'
    Expect-Refusal timer { Invoke-TestPhase Verify $pre.release }
    $fixture.job.Definition.Triggers.values[1].Repetition.Interval='PT5M'
    foreach ($name in 'current','published') {
        $path="$sandbox\storage\$name.json"
        $snapshot=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,' ')
        Expect-Refusal advanced { Invoke-TestPhase Recover }
        Assert-AegisTransport ((Invoke-TestPhase Verify $pre.release).selection -ceq $pre.selection)
        $null=Write-TestFile $path $snapshot
    }
    Assert-AegisTransport ($fixture.registrations -eq 3 -and $fixture.job.Enabled)
    # A power loss may leave just one file restored and Session disabled.
    $fixture.job.Enabled=$false
    $null=Write-TestFile "$sandbox\55\service.mjs" 'unknown'
    Expect-Refusal foreign { Invoke-TestPhase Recover }
    $null=Write-TestFile "$sandbox\55\service.mjs" 'prior-service.mjs'
    $back=Invoke-TestPhase Recover $out.release
    Assert-AegisTransport ($back.ops -ceq $originalPin -and $fixture.registrations -eq 4 -and
        $fixture.job.Enabled -and (Invoke-TestPhase Check).release -ceq $pre.release)
    'Held watch upgrade checks passed'
} finally {
    $full=(Get-Item -LiteralPath $sandbox -Force).FullName
    Assert-AegisTransport ($full -ceq $sandbox -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        $tag -cmatch '\Awatch568-[0-9a-f]{32}\z' -and [IO.Path]::GetFileName($full) -ceq $tag -and
        !([IO.File]::GetAttributes($full) -band [IO.FileAttributes]::ReparsePoint))
    Remove-Item -LiteralPath $full -Recurse -Force
}
