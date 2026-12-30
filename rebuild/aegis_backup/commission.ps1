#requires -Version 5.1
# Independent verification and initial publication. Never change scheduled slot evidence.
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Historical','Split','Check')][string]$Action, [string]$Generation)

. "$PSScriptRoot\backup.ps1"
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-AegisPrivateRecord($Path) {
    Assert-AegisRegular $Path $false
    Assert-AegisPrivate $Path
    Assert-AegisTransport (([IO.FileInfo]::new($Path)).Length -le 4096)
    return ([IO.File]::ReadAllText($Path) | ConvertFrom-Json)
}

function Invoke-AegisCommission([string]$Job,[string]$SourceName) {
    $phase = 'setup'
    $lock = $null
    try {
        Assert-AegisTransport ($Job -cin @('Historical','Split','Check') -and
            (($Job -ceq 'Split' -and $SourceName -cmatch '\Aaegis-\d{8}T\d{6}Z-[a-f0-9]{16,64}\.aegis\z') -or
             ($Job -cne 'Split' -and !$SourceName)))
        $base = Get-AegisStorage
        $lock = [IO.File]::Open("$base\operation.lock",'OpenOrCreate','ReadWrite','None')
        Assert-AegisRegular "$base\operation.lock" $false
        Assert-AegisPrivate "$base\operation.lock"
        $config = Get-AegisPrivateRecord "$base\destination.json"
        $unc = $config.share
        $site = Get-AegisEndpoint $unc
        $phase = 'connection'
        $principal = Connect-AegisDestination $site
        Assert-AegisTransport ($principal -cmatch '\A[a-f0-9]{64}\z' -and $principal -ceq $config.principal)
        if ($Job -ceq 'Historical') {
            $phase = 'historical'
            $null = Invoke-AegisHistory $base $unc $principal
        } elseif ($Job -ceq 'Split') {
            $phase = 'source'
            $full = Get-AegisPrivateRecord "$base\receipts\$SourceName.verified.json"
            $seal = Get-AegisPrivateRecord "$base\receipts\$SourceName.json"
            Assert-AegisTransport ($full.status -ceq 'verified' -and $full.mode -ceq 'Backup' -and
                $full.name -ceq $SourceName -and $full.trading_enabled -is [bool] -and !$full.trading_enabled -and
                $full.held -is [bool] -and !$full.held -and $full.stale -is [bool] -and !$full.stale -and
                $full.newer_evidence -is [bool] -and !$full.newer_evidence -and $full.comparison -ceq 'offline' -and
                $full.sha256 -cmatch '\A[a-f0-9]{64}\z' -and $full.lineage -cmatch '\A[a-f0-9]{64}\z' -and
                $seal.held -is [bool] -and !$seal.held -and
                $seal.status -ceq 'sealed' -and $seal.name -ceq $SourceName -and $seal.sha256 -ceq $full.sha256 -and
                $seal.lineage -ceq $full.lineage -and $seal.close -ceq $full.close -and $seal.bytes -eq $full.bytes)
            Assert-AegisDate $full.close
            $copy = "$base\stage\fetch-" + [guid]::NewGuid().ToString('N') + '.aegis'
            $got = Invoke-AegisTransport 'Fetch' $unc $copy $SourceName $full.sha256 $principal
            Assert-AegisTransport ($got.mode -ceq 'Fetch' -and $got.name -ceq $SourceName -and
                $got.bytes -eq $full.bytes -and $got.sha256 -ceq $full.sha256)
            $phase = 'portable'
            $null = Invoke-AegisDailySplit $base $unc $principal $copy $full -Commission
            Assert-AegisTransport ((Assert-AegisLocalArchive $copy $full.sha256) -eq $full.bytes)
            [IO.File]::Delete($copy)
        }
        return [ordered]@{status='verified'; mode=$Job; trading_enabled=$false}
    } catch {
        return [ordered]@{status='failed'; mode=$Job; phase=$phase; trading_enabled=$false}
    } finally {
        if ($null -ne $lock) { $lock.Dispose() }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    $outcome = Invoke-AegisCommission $Action $Generation
    $outcome | ConvertTo-Json -Compress
    exit (Get-AegisExit $outcome.status)
}
