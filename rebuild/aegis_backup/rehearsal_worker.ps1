#requires -Version 5.1
# Fixed, one-time batch job. Never use an implicit WSL distribution.
param()

function Assert-AegisRecoveryResult($Result,$Proof) {
    Assert-AegisTransport ($Result.status -ceq 'verified' -and $Result.trading_enabled -is [bool] -and
        !$Result.trading_enabled -and $Result.recovery_hold -is [bool] -and $Result.recovery_hold -and
        $Result.close -ceq $Proof.close -and $Result.opening -ceq $Proof.opening -and
        $Result.books -is [int] -and $Result.books -eq 63 -and $Result.voters -is [int] -and
        $Result.voters -eq 60 -and $Result.positions -is [int] -and $Result.positions -ge 0 -and
        ($Result.target -is [int] -or $Result.target -is [double] -or $Result.target -is [decimal]) -and
        $Result.target -ge 0 -and $Result.target -le 1)
}

function Get-AegisRecoveryDistros {
    $key='HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
    if (Test-Path -LiteralPath $key) {
        foreach ($item in Get-ChildItem -LiteralPath $key) {
            if ($item.PSChildName -match '^\{[a-f0-9-]{36}\}$') {
                Get-ItemProperty -LiteralPath $item.PSPath
            }
        }
    }
}

function Assert-AegisRecoveryDistro([string]$Disk) {
    $parent=[IO.Path]::GetDirectoryName($Disk)
    Assert-AegisRegular $parent $true
    Assert-AegisPrivate $parent
    $current=@(Get-AegisRecoveryDistros)
    Assert-AegisTransport ($current.Count -eq 1 -and $current[0].DistributionName -ceq 'AegisRecovery52' -and
        $current[0].Version -eq 2 -and ($current[0].BasePath -replace '^\\\\\?\\','').TrimEnd('\') -ieq $Disk)
    if ($current[0].PSObject.Properties['VhdFileName']) {
        Assert-AegisTransport ($current[0].VhdFileName -ieq 'ext4.vhdx')
    }
    Assert-AegisRegular $Disk $true
    Assert-AegisRegular "$Disk\ext4.vhdx" $false
}

function Invoke-AegisRecoveryWsl([string[]]$Arguments) {
    # libpq can warn about its intentional /dev/null passfile on stderr.
    $ErrorActionPreference='Continue'
    $result = & 'C:\Windows\System32\wsl.exe' @Arguments 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'WSL failed' }
    return $result
}

function Start-AegisRecoveryGuest([string]$Disk,[string]$Image) {
    Assert-AegisTransport (@(Get-AegisRecoveryDistros).Count -eq 0 -and !(Test-Path -LiteralPath $Disk))
    $null=Invoke-AegisRecoveryWsl @('--import','AegisRecovery52',$Disk,$Image,'--version','2')
    Assert-AegisRecoveryDistro $Disk
    try {
        $lines=Invoke-AegisRecoveryWsl @('-d','AegisRecovery52','--cd','/','-u','root','--exec',
            '/usr/bin/env','-i','PATH=/usr/sbin:/usr/bin:/sbin:/bin','LANG=C.UTF-8',
            '/usr/bin/unshare','--net','--mount','--propagation','private','--pid','--fork','--mount-proc',
            '--','/bin/bash','/opt/aegis52/start.sh')
        return (($lines -join '') -replace '\x00','' | ConvertFrom-Json)
    } finally {
        Assert-AegisRecoveryDistro $Disk
        $null=Invoke-AegisRecoveryWsl @('--terminate','AegisRecovery52')
    }
}

function Invoke-AegisRecoveryWorker {
    $phase=51
    try {
        $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        foreach ($leaf in @('','rehearsal_worker.ps1','service_probe.ps1','backup.ps1','smb.ps1',
                           'publish.ps1','split_smb.ps1','recovery52.tar','recovery.json')) {
            $path=if ($leaf) { Join-Path $PSScriptRoot $leaf } else { $PSScriptRoot }
            Assert-AegisRegular $path (!$leaf)
            Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $sid
        }
        $proof=[IO.File]::ReadAllText("$PSScriptRoot\recovery.json") | ConvertFrom-Json
        $identity=Get-AegisProbeIdentity
        Assert-AegisProbeIdentity $identity $proof.sid
        $phase=52
        $image="$PSScriptRoot\recovery52.tar"
        Assert-AegisTransport ($proof.digest -cmatch '\A[a-f0-9]{64}\z' -and
            (Get-FileHash -LiteralPath $image -Algorithm SHA256).Hash -ieq $proof.digest -and
            [IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 30GB)
        $parent=Join-Path $identity.Local 'AegisMaxRecovery52'
        Assert-AegisTransport (!(Test-Path -LiteralPath $parent))
        New-AegisPrivateDirectory $parent
        $env:WSL_UTF8='1'
        $phase=53
        $report=Start-AegisRecoveryGuest "$parent\disk" $image
        $phase=54
        Assert-AegisRecoveryResult $report $proof
        Write-AegisLocal "$parent\result.json" ([ordered]@{status='verified';recovery_hold=$true;trading_enabled=$false
            digest=$proof.digest;close=$proof.close;opening=$proof.opening;books=$report.books;voters=$report.voters
            positions=$report.positions;target=$report.target})
        return 0
    } catch { return $phase }
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($args.Count -or $PSScriptRoot -ine 'C:\ProgramData\AegisMaxRecovery52') { exit 50 }
    . "$PSScriptRoot\backup.ps1"
    . "$PSScriptRoot\service_probe.ps1"
    exit (Invoke-AegisRecoveryWorker)
}
