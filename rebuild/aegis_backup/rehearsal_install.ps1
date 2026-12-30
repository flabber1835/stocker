#requires -Version 5.1
# Invoke from a verified private package as the elevated desktop owner.
[CmdletBinding(PositionalBinding=$false)]
param([string]$ImageDigest)

. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\rehearsal_task.ps1"
. "$PSScriptRoot\rehearsal_worker.ps1"
. "$PSScriptRoot\rehearsal_fetch.ps1"

function Copy-AegisRecoveryPackage([string]$Sid,[string]$Image,$Proof) {
    # Limit the 5.1 packaging helpers to this new directory in function scope.
    $qualificationRoot='C:\ProgramData\AegisMaxRecovery52'
    Assert-AegisTransport (!(Test-Path -LiteralPath $qualificationRoot))
    New-AegisQualificationFolder $Sid
    foreach ($leaf in 'rehearsal_worker.ps1','service_probe.ps1','smb.ps1','publish.ps1','split_smb.ps1','backup.ps1') {
        $source=Join-Path $PSScriptRoot $leaf
        Assert-AegisRegular $source $false
        Assert-AegisPrivate $source
        Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes($source))
    }
    $tar="$qualificationRoot\recovery52.tar"
    [IO.File]::Copy($Image,$tar,$false)
    $acl=Get-Acl -LiteralPath $tar
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    Set-Acl -LiteralPath $tar -AclObject $acl
    Assert-AegisRegular $tar $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $tar) $Sid
    Assert-AegisTransport ((Get-FileHash -LiteralPath $tar -Algorithm SHA256).Hash -ieq $Proof.digest)
    Write-AegisQualificationFile 'recovery.json' ([Text.Encoding]::ASCII.GetBytes(($Proof | ConvertTo-Json -Compress)))
}

function Install-AegisRecovery([string]$Digest) {
    Assert-AegisTransport ($Digest -cmatch '\A[a-f0-9]{64}\z' -and $env:ProgramData -ieq 'C:\ProgramData' -and
        $env:SystemRoot -ieq 'C:\Windows' -and [IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 34GB)
    $base=Join-Path (Get-AegisLocalRoot) 'AegisMaxRehearsal'
    $image="$base\recovery52.tar"
    Assert-AegisRecoveryPath $image $false
    Assert-AegisTransport ((Get-FileHash -LiteralPath $image -Algorithm SHA256).Hash -ieq $Digest)
    Assert-AegisRecoveryPath "$base\verification.txt" $false
    $pins=Read-AegisRehearsalPins "$base\verification.txt"
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $job=Get-AegisQualificationJob $folder
    Assert-AegisTransport ($job.LastTaskResult -eq 0 -and $job.State -in 1,3 -and
        $job.LastRunTime -ge (Get-CimInstance Win32_OperatingSystem).LastBootUpTime -and
        @($folder.GetTasks(1) | Where-Object Name -eq 'Aegis Max recovery 5.2').Count -eq 0)
    $account=Get-LocalUser -Name AegisSvc
    $sid=$account.SID.Value
    Assert-AegisServiceUser $account $sid
    $candidate='C:\Users\AegisSvc\AppData\Local\AegisMaxRecovery52'
    Assert-AegisTransport (!(Test-Path -LiteralPath $candidate))
    $proof=[ordered]@{sid=$sid;digest=$Digest;close=$pins.CLOSE;opening=$pins.OPENING}
    Copy-AegisRecoveryPackage $sid $image $proof
    Assert-AegisTransport ((Invoke-AegisRecoveryTask $sid) -eq 0)
    Assert-AegisRegular $candidate $true
    $result="$candidate\result.json"
    Assert-AegisRegular $result $false
    Assert-AegisTransport ([IO.FileInfo]::new($result).Length -le 4096)
    $report=[IO.File]::ReadAllText($result) | ConvertFrom-Json
    Assert-AegisTransport ($report.digest -ceq $Digest)
    Assert-AegisRecoveryResult $report $proof
    return $report | Select-Object status,close,opening,books,voters,positions,target,recovery_hold,trading_enabled
}

if ($MyInvocation.InvocationName -ne '.') {
    Install-AegisRecovery $ImageDigest | ConvertTo-Json -Compress
}
