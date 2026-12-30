#requires -Version 5.1
# Reviewed owner package. This installer has no operation for account binding or activation.
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Install','Verify','AfterReboot')][string]$RothOperation,
      [string]$Revision,[string]$ImageSha,[string]$PinsSha)

. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\rehearsal_task.ps1"
. "$PSScriptRoot\rehearsal_fetch.ps1"
. "$PSScriptRoot\roth_worker.ps1"
. "$PSScriptRoot\roth_jobs.ps1"
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

function Get-AegisRothFolder { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth54' }

function Get-AegisRothProof($Sid,$BuildId,$Image,$Market) {
    foreach ($hash in $Image,$Market) { Assert-AegisTransport ($hash -cmatch '\A[0-9a-f]{64}\z') }
    $dir=Join-Path (Get-AegisLocalRoot) 'AegisMaxRoth54'
    Assert-AegisTransport ($BuildId -cmatch '\A[0-9a-f]{40}\z' -and
        $PSScriptRoot -ceq "$dir\app-$BuildId\rebuild\aegis_backup")
    $path="$dir\staging\inputs\pins.json"
    Assert-AegisRecoveryPath $path $false
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 4096 -and (Get-FileHash -LiteralPath $path).Hash -ieq $Market)
    $pins=[IO.File]::ReadAllText($path)|ConvertFrom-Json
    Assert-AegisSplitKeys $pins @('shared_sha256','lineage','close')
    $data=[ordered]@{sid=$Sid;build=$BuildId;image=$Image;shared_sha256=$pins.shared_sha256;lineage=$pins.lineage;close=$pins.close}
    return ConvertFrom-AegisRothProof ($data|ConvertTo-Json -Compress)
}

function Copy-AegisRothPackage($Proof) {
    $qualificationRoot='C:\ProgramData\AegisMaxRoth54'
    $image=Join-Path (Get-AegisLocalRoot) 'AegisMaxRoth54\roth54.tar'
    Assert-AegisRecoveryPath $image $false
    Assert-AegisTransport ($env:ProgramData -ieq 'C:\ProgramData' -and $env:SystemRoot -ieq 'C:\Windows' -and
        !(Test-Path -LiteralPath $qualificationRoot) -and !(Test-Path -LiteralPath (Get-AegisRothFolder)) -and
        [IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 34GB -and
        (Get-FileHash -LiteralPath $image).Hash -ieq $Proof.image)
    New-AegisQualificationFolder $Proof.sid
    foreach ($leaf in 'roth_worker.ps1','rehearsal_worker.ps1','service_probe.ps1','backup.ps1',
                      'smb.ps1','split_smb.ps1','publish.ps1') {
        $source=Join-Path $PSScriptRoot $leaf
        Assert-AegisRecoveryPath $source $false
        Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes($source))
        Assert-AegisProbeAcl (Get-Acl -LiteralPath "$qualificationRoot\$leaf") $Proof.sid
        Assert-AegisTransport ((Get-FileHash -LiteralPath $source).Hash -ceq
            (Get-FileHash -LiteralPath "$qualificationRoot\$leaf").Hash)
    }
    $tar="$qualificationRoot\base.tar"
    [IO.File]::Copy($image,$tar,$false)
    $acl=Get-Acl -LiteralPath $tar
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    Set-Acl -LiteralPath $tar -AclObject $acl
    Assert-AegisRegular $tar $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $tar) $Proof.sid
    Assert-AegisTransport ((Get-FileHash -LiteralPath $tar).Hash -ieq $Proof.image)
    Write-AegisQualificationFile 'proof.json' ([Text.Encoding]::ASCII.GetBytes(($Proof|ConvertTo-Json -Compress)))
}

function Read-AegisRothServiceRecord($Proof,$Role) {
    $root=Get-AegisRothFolder
    $leaf=if ($Role -ceq 'Initialize') { 'initialized.json' } else { 'engine.json' }
    $path="$root\$leaf"
    Assert-AegisRegular $root $true
    Assert-AegisRegular $path $false
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 4096)
    return ConvertFrom-AegisRothReceipt ([IO.File]::ReadAllText($path)) $Proof $Role
}

function Assert-AegisRothFresh($First,$Current,[datetime]$Boot,[datetime]$RunTime,[datetime]$Now,[bool]$Reboot) {
    $tolerance=[TimeSpan]::FromSeconds(3).Ticks
    Assert-AegisTransport ($First.guid -ceq $Current.guid -and $First.run -cne $Current.run -and
        [long]$First.verified -lt [long]$Current.started -and
        [math]::Abs([long]$Current.boot-$Boot.Ticks) -le $tolerance -and
        [long]$Current.started -ge $RunTime.Ticks-$tolerance -and
        [long]$Current.started -le $RunTime.AddMinutes(2).Ticks -and
        [long]$Current.verified -le $Now.AddSeconds(3).Ticks)
    if ($Reboot) { Assert-AegisTransport ([long]$First.verified -lt $Boot.Ticks-$tolerance) }
}

function Assert-AegisRothEngine($Folder,$Proof,[bool]$Reboot) {
    $init=Get-AegisRothJob $Folder Initialize $Proof $false
    $job=Get-AegisRothJob $Folder Engine $Proof $true
    Assert-AegisTransport ($init.State -eq 1 -and $init.LastTaskResult -eq 0 -and $init.GetInstances(0).Count -eq 0 -and
        $job.State -eq 4 -and $job.GetInstances(0).Count -eq 1)
    $first=Read-AegisRothServiceRecord $Proof Initialize
    $current=Read-AegisRothServiceRecord $Proof Engine
    $boot=(Get-CimInstance -ClassName Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
    # A skipped retry trigger can change scheduler history. Bind the actual
    # service process start to the fresh receipt, independently of LastRunTime.
    $process=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$($current.pid)"
    Assert-AegisRothFresh $first $current $boot $process.CreationDate.ToUniversalTime() ([datetime]::UtcNow) $Reboot
    $exec=$job.Definition.Actions.Item(1)
    Assert-AegisTransport ($process.SessionId -eq 0 -and $process.ExecutablePath -ieq $exec.Path -and
        $process.CommandLine.EndsWith($exec.Arguments,[StringComparison]::Ordinal) -and
        $job.LastRunTime.ToUniversalTime() -ge $process.CreationDate.ToUniversalTime().AddSeconds(-3) -and
        $process.CreationDate.ToUniversalTime().Ticks -le [long]$current.started -and
        (Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid).Sid -ceq $Proof.sid -and
        $job.State -eq 4 -and $job.GetInstances(0).Count -eq 1)
    return $current | Select-Object status,step,close,books,voters,recovery_hold,trading_enabled,account_bound,
        @{Name='bootUtc';Expression={$boot.ToString('o')}},
        @{Name='verifiedUtc';Expression={[datetime]::new([long]$_.verified,[DateTimeKind]::Utc).ToString('o')}}
}

function Start-AegisRothEngineJob($Folder,$Proof) {
    $first=Read-AegisRothServiceRecord $Proof Initialize
    $init=Get-AegisRothJob $Folder Initialize $Proof $false
    $job=Get-AegisRothJob $Folder Engine $Proof $false
    $path=Join-Path (Get-AegisRothFolder) 'engine.json'
    Assert-AegisTransport ($init.State -eq 1 -and $init.LastTaskResult -eq 0 -and $init.GetInstances(0).Count -eq 0 -and
        [long]$first.started -ge $init.LastRunTime.ToUniversalTime().AddSeconds(-3).Ticks -and
        [long]$first.verified -le [datetime]::UtcNow.AddSeconds(3).Ticks -and
        $job.GetInstances(0).Count -eq 0 -and !(Test-Path -LiteralPath $path))
    $start=[datetime]::Now.AddSeconds(-2)
    try {
        $job.Enabled=$true
        if (!$job.GetInstances(0).Count) { $null=$job.Run($null) }
        $elapsed=[Diagnostics.Stopwatch]::StartNew()
        do {
            Start-Sleep -Seconds 2
            Assert-AegisTransport ($elapsed.Elapsed.TotalSeconds -lt 300)
            if ($job.State -eq 3 -and $job.LastRunTime -ge $start) {
                throw "Roth startup code $($job.LastTaskResult)"
            }
        } while (!(Test-Path -LiteralPath $path))
        Assert-AegisTransport ($job.LastRunTime -ge $start)
        return Assert-AegisRothEngine $Folder $Proof $false
    } catch {
        # Disable future retries on an uncertain first launch. Leave the
        # held guest and diagnostics intact. Do not repeat the import.
        $job.Enabled=$false
        throw
    }
}

function Invoke-AegisRothInstall($OperationName,$BuildId,$Image,$Market) {
    Assert-AegisTransport ($OperationName -cin 'Install','Verify','AfterReboot')
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $probe=Get-AegisQualificationJob $folder
    Assert-AegisTransport ($probe.LastTaskResult -eq 0 -and $probe.State -eq 1 -and $probe.GetInstances(0).Count -eq 0)
    $sid=(Get-LocalUser -Name AegisSvc).SID.Value
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $sid
    $proof=Get-AegisRothProof $sid $BuildId $Image $Market
    if ($OperationName -cne 'Install') {
        return Assert-AegisRothEngine $folder $proof ($OperationName -ceq 'AfterReboot')
    }
    $collisions=@($folder.GetTasks(1) | Where-Object { $_.Name -in 'Aegis 5.4 Roth Initialize','Aegis 5.4 Roth Engine' })
    Assert-AegisTransport ($collisions.Count -eq 0)
    foreach ($role in 'Initialize','Engine') {
        $def=New-AegisRothDefinition $scheduler $role $proof
        Assert-AegisRothDefinition $def $role $proof $false
    }
    Copy-AegisRothPackage $proof
    Register-AegisRothJobs $scheduler $folder $proof
    Start-AegisRothInitialization $folder $proof
    return Start-AegisRothEngineJob $folder $proof
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-AegisRothInstall $RothOperation $Revision $ImageSha $PinsSha | ConvertTo-Json -Compress
}
