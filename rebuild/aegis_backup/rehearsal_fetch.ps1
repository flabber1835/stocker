#requires -Version 5.1
# Dot-source service_account.ps1 first. The signed-in owner holds the backup
# lock. Only the independent pin file and local receipts select the generation.

function Assert-AegisRecoveryPath([string]$Path, [bool]$NewFolder) {
    Assert-AegisTransport ($Path -cmatch '\A[A-Za-z]:\\.+\\[^\\]+\z' -and
        [IO.Path]::GetFullPath($Path) -ceq $Path)
    $cursor = $Path.Substring(0,3)
    Assert-AegisTransport ([IO.DriveInfo]::new($cursor).DriveType -eq 'Fixed')
    foreach ($part in $Path.Substring(3).Split([char]92)) {
        Assert-AegisComponent $part
        $cursor = [IO.Path]::Combine($cursor,$part)
        if ($cursor -cne $Path) { Assert-AegisRegular $cursor $true }
    }
    Assert-AegisPrivate ([IO.Path]::GetDirectoryName($Path))
    if ($NewFolder) {
        Assert-AegisTransport ($Path.Length -le 160 -and !(Test-Path -LiteralPath $Path))
    } else {
        Assert-AegisRegular $Path $false
        Assert-AegisPrivate $Path
    }
}

function Read-AegisRehearsalPins([string]$Path) {
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 64KB)
    $wanted = @('RELEASE','KIT','KIT_BYTES','KIT_SHA256','GUIDE','GUIDE_SHA256','SNAPSHOT',
        'SOURCE_BYTES','SOURCE_SHA256','SHARED_SHA256','ACCOUNT_SHA256','LINEAGE','CLOSE','OPENING')
    $pins = @{}
    foreach ($line in [IO.File]::ReadAllLines($Path)) {
        if ($line -match '\A\s*([A-Z_0-9]+)(?:\s|\z)' -and $Matches[1] -in $wanted) {
            Assert-AegisTransport ($line -cmatch '\A([A-Z_0-9]+) +([A-Za-z0-9_.-]+)\z')
            $pins.Add($Matches[1],$Matches[2])
        }
    }
    Assert-AegisTransport ($pins.Count -eq $wanted.Count -and $pins.RELEASE -cmatch '\A[a-f0-9]{40}\z')
    $rev = $pins.RELEASE.Substring(0,9)
    Assert-AegisTransport ($pins.KIT -ceq "recovery-$rev-linux-x86_64.tar.gz" -and
        $pins.GUIDE -ceq "RECOVER-$rev.txt" -and
        $pins.SNAPSHOT -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\.aegis\z')
    foreach ($key in 'KIT_SHA256','GUIDE_SHA256','SOURCE_SHA256','SHARED_SHA256','ACCOUNT_SHA256','LINEAGE') {
        Assert-AegisTransport ($pins[$key] -match '\A[a-f0-9]{64}\z')
        $pins[$key] = $pins[$key].ToLowerInvariant()
    }
    foreach ($key in 'SOURCE_BYTES','KIT_BYTES') {
        Assert-AegisTransport ($pins[$key] -cmatch '\A[1-9][0-9]{0,10}\z')
        $pins[$key] = [long]$pins[$key]
    }
    Assert-AegisTransport ($pins.SOURCE_BYTES -ge 25 -and $pins.SOURCE_BYTES -le 512MB -and
        $pins.KIT_BYTES -le 128MB)
    Assert-AegisDate $pins.CLOSE
    Assert-AegisDate $pins.OPENING
    return $pins
}

function Get-AegisRehearsalDestination($Pins,$Plan) {
    # A newer scheduled capture may have replaced status.json. Use the original
    # per-generation receipts and never select a replacement generation.
    $base = Join-Path (Get-AegisLocalRoot) 'AegisMaxBackup'
    Assert-AegisRecoveryPath "$base\destination.json" $false
    $config = Get-AegisPrivateRecord "$base\destination.json"
    Assert-AegisTransport ($config.share -is [string] -and $config.share -match '\A\\\\[a-z0-9.-]+\\home\\AegisMaxBackup\z' -and
        $config.principal -is [string] -and $config.principal -cmatch '\A[a-f0-9]{64}\z')
    Assert-AegisRegular "$base\receipts" $true
    Assert-AegisPrivate "$base\receipts"
    $prefix = "$base\receipts\$($Pins.SNAPSHOT)"
    $seal = Get-AegisPrivateRecord "$prefix.json"
    $full = Get-AegisPrivateRecord "$prefix.verified.json"
    $split = Get-AegisPrivateRecord "$prefix.split.json"
    Assert-AegisTransport ($seal.status -ceq 'sealed' -and $full.status -ceq 'verified' -and
        $full.mode -ceq 'Backup' -and $full.phase -ceq 'drill' -and $full.comparison -ceq 'offline' -and
        $Pins.OPENING -ceq $full.opening -and $split.status -ceq 'verified' -and
        $Pins.SNAPSHOT -ceq $split.name -and $split.recovery_hold -is [bool] -and $split.recovery_hold -and
        $split.trading_enabled -is [bool] -and !$split.trading_enabled)
    foreach ($row in $seal,$full) {
        Assert-AegisTransport ($Pins.SNAPSHOT -ceq $row.name -and $Pins.SOURCE_SHA256 -ceq $row.sha256 -and
            ($row.bytes -is [int] -or $row.bytes -is [long]) -and $Pins.SOURCE_BYTES -eq $row.bytes -and
            $Pins.CLOSE -ceq $row.close -and $Pins.LINEAGE -ceq $row.lineage -and
            $row.held -is [bool] -and !$row.held)
    }
    foreach ($flag in 'stale','newer_evidence','trading_enabled') {
        Assert-AegisTransport ($full.$flag -is [bool] -and !$full.$flag)
    }
    $dirs = @(Get-AegisSplitDirectories $Plan)
    Assert-AegisTransport ($dirs.Count -eq 3 -and $Plan.status -ceq 'verified')
    foreach ($key in 'source_sha256','shared_sha256','account_sha256','lineage','close') {
        Assert-AegisTransport ($Pins[$key] -ceq $split.$key -and $Pins[$key] -ceq $Plan.$key)
    }
    return $config
}

function Copy-AegisRecoveryKit($Site,$Session,$Pins,[string]$Output) {
    # This file is larger than the SMB metadata limit and is not an Aegis frame.
    # Keep both existing transfer checks intact for all other file types.
    $from = "$($Site.Path)\$($Pins.KIT)"
    $to = "$Output\kit.tar.gz"
    Assert-AegisRegular $from $false
    $source = [IO.File]::OpenRead($from)
    try {
        Assert-AegisSession $Site $Session $source.SafeFileHandle
        Assert-AegisTransport ($source.Length -eq $Pins.KIT_BYTES)
        $stream = [IO.File]::Open($to,'CreateNew','Write','None')
        try {
            Copy-AegisBytes $source $stream $Pins.KIT_BYTES
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        Assert-AegisTransport ($source.Length -eq $Pins.KIT_BYTES)
    } finally { $source.Dispose() }
    Assert-AegisPrivate $to
    Assert-AegisReadback $to $Pins.KIT_BYTES $Pins.KIT_SHA256
    $guide = "$($Site.Path)\$($Pins.GUIDE)"
    Assert-AegisRegular $guide $false
    $length = [IO.FileInfo]::new($guide).Length
    Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
    $null = Copy-AegisObject $guide "$Output\guide.txt" $Pins.GUIDE_SHA256 $false $Site $Session $length $true
}

function Get-AegisRehearsalFreeSpace([string]$Path) {
    return [IO.DriveInfo]::new([IO.Path]::GetPathRoot($Path)).AvailableFreeSpace
}

function Save-AegisRecoveryInputs([string]$Verification,[string]$PlanPath,[string]$Output) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    Assert-AegisRecoveryPath $Verification $false
    Assert-AegisRecoveryPath $PlanPath $false
    Assert-AegisRecoveryPath $Output $true
    $pins = Read-AegisRehearsalPins $Verification
    Assert-AegisTransport ([IO.FileInfo]::new($PlanPath).Length -le 8MB)
    $plan = [IO.File]::ReadAllText($PlanPath) | ConvertFrom-Json
    $config = Get-AegisRehearsalDestination $pins $plan
    $installed = Join-Path (Get-AegisLocalRoot) 'AegisMaxBackup\'
    Assert-AegisTransport (!$Output.StartsWith($installed,[StringComparison]::OrdinalIgnoreCase))
    $needed = 30GB + $pins.KIT_BYTES + $pins.SOURCE_BYTES + 2MB
    foreach ($file in $plan.files) {
        Assert-AegisTransport ($file.bytes -le 512MB)
        $needed += $file.bytes
    }
    Assert-AegisTransport ((Get-AegisRehearsalFreeSpace $Output) -ge $needed)
    $site = Get-AegisEndpoint $config.share
    Assert-AegisTransport ((Connect-AegisDestination $site) -ceq $config.principal)
    $root = Resolve-AegisEndpoint $site
    $session = Get-AegisSession $site
    Assert-AegisTransport ($config.principal -ceq $session.Principal)
    $areas = @{}
    foreach ($name in 'RecoveryKit','Shared','Accounts','Accounts\PAPER') {
        $area = [pscustomobject]@{Path="$root\$name"; Server=$site.Server; Tree=$site.Tree}
        Assert-AegisRegular $area.Path $true
        Assert-AegisSession $area $session
        $areas[$name.Replace('\','/')] = $area
    }
    Assert-AegisTransport (!(Test-Path -LiteralPath $Output))
    New-AegisPrivateDirectory $Output
    New-AegisPrivateDirectory "$Output\shared"
    New-AegisPrivateDirectory "$Output\private"
    Copy-AegisRecoveryKit $areas.RecoveryKit $session $pins $Output
    $null = Copy-AegisObject "$root\$($pins.SNAPSHOT)" "$Output\full.aegis" $pins.SOURCE_SHA256 $false $site $session $pins.SOURCE_BYTES
    foreach ($file in $plan.files) {
        $area = $areas[$file.area]
        $dir = if ($file.area -ceq 'Shared') { 'shared' } else { 'private' }
        $null = Copy-AegisObject "$($area.Path)\$($file.name)" "$Output\$dir\$($file.name)" $file.sha256 $false $area $session $file.bytes (!$file.name.EndsWith('.aegis'))
    }
    Assert-AegisSession $site $session
    Assert-AegisTransport ((Get-AegisRehearsalFreeSpace $Output) -ge 30GB)
    # Last write marks a complete stage. Leave interrupted attempts for inspection.
    Write-AegisLocal "$Output\pins.json" ([ordered]@{source_sha256=$pins.SOURCE_SHA256
        shared_sha256=$pins.SHARED_SHA256; account_sha256=$pins.ACCOUNT_SHA256
        lineage=$pins.LINEAGE; close=$pins.CLOSE; opening=$pins.OPENING})
}
