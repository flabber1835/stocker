#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$Mode, [string]$Share, [string]$Name, [string]$Digest)

$request = @($Mode, $Share, $Name, $Digest)
. "$PSScriptRoot\smb.ps1"
. "$PSScriptRoot\split_smb.ps1"
. "$PSScriptRoot\publish.ps1"

function New-AegisPrivateDirectory([string]$Path) {
    if (![IO.Directory]::Exists($Path)) {
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl.SetOwner($owner)
        foreach ($sid in @($owner.Value, 'S-1-5-18', 'S-1-5-32-544')) {
            $access = [Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
                'ContainerInherit, ObjectInherit', 'None', 'Allow')
            $acl.AddAccessRule($access)
        }
        $dir = [IO.DirectoryInfo]::new($Path)
        if ($PSVersionTable.PSVersion.Major -eq 5) { $dir.Create($acl) }
        else { [IO.FileSystemAclExtensions]::Create($dir, $acl) }
    }
    Assert-AegisRegular $Path $true
    Assert-AegisPrivate $Path
}

function Get-AegisLocalRoot {
    return [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
}

function Get-AegisStorage {
    $parent = Get-AegisLocalRoot
    Assert-AegisTransport ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Path]::GetFullPath($parent) -ceq $parent)
    $cursor = $parent.Substring(0,3)
    Assert-AegisTransport ([IO.DriveInfo]::new($cursor).DriveType -eq 'Fixed')
    foreach ($part in $parent.Substring(3).Split([char]92)) {
        Assert-AegisComponent $part
        $cursor = [IO.Path]::Combine($cursor,$part)
        Assert-AegisRegular $cursor $true
    }
    $base = [IO.Path]::Combine($parent,'AegisMaxBackup')
    foreach ($dir in @($base, "$base\stage", "$base\receipts")) { New-AegisPrivateDirectory $dir }
    return $base
}

function Write-AegisLocal([string]$Path, $Record, [bool]$Replace=$false) {
    $name = [guid]::NewGuid().ToString('N') + '.tmp'
    $temp = [IO.Path]::Combine([IO.Path]::GetDirectoryName($Path),$name)
    $raw = [Text.Encoding]::UTF8.GetBytes(($Record | ConvertTo-Json -Compress))
    $stream = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
    try {
        $stream.Write($raw,0,$raw.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    Assert-AegisPrivate $temp
    if ($Replace -and [IO.File]::Exists($Path)) {
        Assert-AegisRegular $Path $false
        Assert-AegisPrivate $Path
        [IO.File]::Replace($temp,$Path,[NullString]::Value)
    } else {
        [IO.File]::Move($temp,$Path)
    }
    Assert-AegisPrivate $Path
}

function ConvertTo-AegisLinuxPath([string]$Path) {
    Assert-AegisTransport ($Path -cmatch '\A[A-Za-z]:\\[A-Za-z0-9_. \\-]+\z' -and
        [IO.Path]::GetFullPath($Path) -ceq $Path)
    return '/mnt/' + $Path.Substring(0,1).ToLowerInvariant() + $Path.Substring(2).Replace('\','/')
}

function Invoke-AegisWorker([string]$Script, [string[]]$Parameters) {
    Assert-AegisTransport ($Script -cin @('run.py','publish.py'))
    $runner = ConvertTo-AegisLinuxPath "$PSScriptRoot\$Script"
    $arguments = @('-d','Ubuntu','-u','stocker-testudo','--exec','/usr/bin/env','-i',
        'HOME=/home/stocker-testudo','PATH=/usr/bin:/bin','LANG=C.UTF-8','OPENBLAS_NUM_THREADS=1',
        'OMP_NUM_THREADS=1','/home/stocker-testudo/testudo/release-0a1c5525d/.venv/bin/python',
        '-IB',$runner) + $Parameters
    $wsl = "$env:SystemRoot\System32\wsl.exe"
    # PowerShell 5.1 can turn a benign libpq warning on stderr into a terminating error.
    $ErrorActionPreference = 'Continue'
    $output = @(& $wsl @arguments 2>$null)
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Assert-AegisTransport ($output.Count -eq 1 -and $output[0] -is [string] -and
        $output[0].Length -lt 8MB -and $output[0].Trim().StartsWith('{'))
    $result = $output[0] | ConvertFrom-Json
    if ($Script -ceq 'publish.py') {
        Assert-AegisTransport ($result.trading_enabled -is [bool] -and !$result.trading_enabled -and
            (($code -eq 0 -and $result.status -ceq 'verified') -or
             ($code -eq 2 -and $result.status -cin @('market','attention'))))
    } else { Assert-AegisTransport ($code -eq 0 -and $output[0].Length -lt 16384) }
    return $result
}

function Invoke-AegisLinux([string]$Action, [string]$Archive, [string]$Sha) {
    $arguments = @($Action)
    if ($Archive) { $arguments += ConvertTo-AegisLinuxPath $Archive }
    if ($Sha) { $arguments += $Sha }
    return Invoke-AegisWorker 'run.py' $arguments
}

function Assert-AegisDate($Date) {
    Assert-AegisTransport ($Date -is [string] -and $Date -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
    $null = [datetime]::ParseExact($Date, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
}

function Assert-AegisLocalArchive([string]$Path, [string]$Sha) {
    Assert-AegisStage $Path $true
    $length = [IO.FileInfo]::new($Path).Length
    Assert-AegisReadback $Path $length $Sha
    return $length
}

function Get-AegisMapping([string]$Root) {
    try { return SmbShare\Get-SmbMapping -RemotePath $Root -ErrorAction Stop }
    catch {
        if ($_.FullyQualifiedErrorId -ne 'CmdletizationQuery_NotFound_RemotePath,Get-SmbMapping') { throw }
    }
}

function New-AegisMapping([string]$Root) {
    $null = SmbShare\New-SmbMapping -RemotePath $Root -Persistent $false -RequirePrivacy $true -RequireIntegrity $true -ErrorAction Stop
}

function Connect-AegisDestination($Site) {
    $root = '\\' + $Site.Server + '\' + $Site.Tree
    $entries = @(Get-AegisMapping $root)
    if ($entries.Count -eq 0) { New-AegisMapping $root }
    else { Assert-AegisTransport ($entries.Count -eq 1 -and $entries[0].RemotePath -ieq $root) }
    $null = Resolve-AegisEndpoint $Site
    return (Get-AegisSession $Site).Principal
}

function Invoke-AegisBackup([string]$Action, [string]$Unc, [string]$Generation, [string]$Sha) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    $record = [ordered]@{status='running'; phase='setup'; utc=[datetime]::UtcNow.ToString('o')}
    $lock = $null
    try {
        Assert-AegisTransport ($Action -cin @('Probe','Backup','Drill','Compare'))
        $record.mode = $Action
        if ($Action -cin @('Drill','Compare')) {
            Assert-AegisTransport ($Generation -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16,64}\.aegis\z' -and
                $Sha -cmatch '\A[0-9a-f]{64}\z')
        } else { Assert-AegisTransport (!$Generation -and !$Sha) }
        $site = Get-AegisEndpoint $Unc
        $base = Get-AegisStorage
        $state = "$base\status.json"
        $config = "$base\destination.json"
        $lock = [IO.File]::Open("$base\operation.lock",'OpenOrCreate','ReadWrite','None')
        Assert-AegisRegular "$base\operation.lock" $false
        Assert-AegisPrivate "$base\operation.lock"
        Write-AegisLocal $state $record $true
        $bound = [IO.File]::Exists($config)
        $expected = ''
        if ($bound) {
            Assert-AegisRegular $config $false
            Assert-AegisPrivate $config
            $pin = [IO.File]::ReadAllText($config) | ConvertFrom-Json
            Assert-AegisTransport ($pin.share -is [string] -and $pin.share -ceq $Unc)
            if ($pin.PSObject.Properties['principal']) {
                Assert-AegisTransport ($pin.principal -is [string] -and $pin.principal -cmatch '\A[a-f0-9]{64}\z')
                $expected = $pin.principal
            }
        } else { Assert-AegisTransport ($Action -ceq 'Probe') }
        Assert-AegisTransport ($expected -or $Action -ceq 'Probe')
        $record.phase = 'connection'
        $principal = Connect-AegisDestination $site
        Assert-AegisTransport ($principal -is [string] -and $principal -cmatch '\A[a-f0-9]{64}\z' -and
            (!$expected -or $principal -ceq $expected))

        if ($Action -ceq 'Probe') {
            $record.phase = 'probe'
            $probe = Invoke-AegisTransport 'Probe' $Unc '' '' '' $principal
            Assert-AegisTransport ($probe.mode -ceq 'Probe' -and $probe.bytes -eq 0)
            if (!$expected) { Write-AegisLocal $config @{share=$Unc; principal=$principal} $bound }
            $record.status = 'probed'
        } else {
            $scratch = @()
            if ($Action -ceq 'Backup') {
                $record.phase = 'seal'
                $stamp = [datetime]::UtcNow.ToString('yyyyMMddTHHmmssZ',[Globalization.CultureInfo]::InvariantCulture)
                $Generation = "aegis-$stamp-" + [guid]::NewGuid().ToString('N').Substring(0,16) + '.aegis'
                $sealed = "$base\stage\$Generation"
                Assert-AegisStage $sealed $false
                Assert-AegisTransport (!(Test-Path -LiteralPath $sealed))
                $seal = Invoke-AegisLinux 'seal' $sealed
                Assert-AegisTransport ($seal.status -ceq 'sealed' -and $seal.held -is [bool] -and
                    $seal.lineage -is [string] -and $seal.lineage -cmatch '\A[0-9a-f]{64}\z' -and
                    $seal.sha256 -is [string] -and $seal.sha256 -cmatch '\A[0-9a-f]{64}\z')
                Assert-AegisDate $seal.close
                $Sha = $seal.sha256
                $bytes = Assert-AegisLocalArchive $sealed $Sha
                $scratch += $sealed
                $record.name = $Generation
                $record.sha256 = $Sha
                $record.lineage = $seal.lineage
                $record.close = $seal.close
                $record.held = $seal.held
                $record.bytes = $bytes
                $record.phase = 'publish'
                Write-AegisLocal "$base\receipts\$Generation.json" ([ordered]@{
                    status='sealed'; name=$Generation; sha256=$Sha; bytes=$bytes
                    utc=$record.utc; close=$record.close; held=$record.held; lineage=$record.lineage
                })
                Write-AegisLocal $state $record $true
                $sent = Invoke-AegisTransport 'Publish' $Unc $sealed $Generation $Sha $principal
                Assert-AegisTransport ($sent.mode -ceq 'Publish' -and $sent.sha256 -ceq $Sha -and
                    $sent.name -ceq $Generation -and $sent.bytes -eq $bytes)
            }
            $record.name = $Generation
            $record.sha256 = $Sha
            $record.phase = 'fetch'
            Write-AegisLocal $state $record $true
            $copy = "$base\stage\fetch-" + [guid]::NewGuid().ToString('N') + '.aegis'
            Assert-AegisTransport (!(Test-Path -LiteralPath $copy))
            $got = Invoke-AegisTransport 'Fetch' $Unc $copy $Generation $Sha $principal
            Assert-AegisTransport ($got.mode -ceq 'Fetch' -and $got.name -ceq $Generation -and
                $got.sha256 -ceq $Sha -and $got.bytes -eq (Assert-AegisLocalArchive $copy $Sha))
            $scratch += $copy
            $record.phase = 'drill'
            $expected = 'offline'
            if ($Action -ceq 'Compare') { $record.phase = 'compare'; $expected = 'matched' }
            Write-AegisLocal $state $record $true
            try { $result = Invoke-AegisLinux $record.phase $copy $Sha }
            catch {
                if ($Action -ceq 'Backup') {
                    $record.phase = 'blocked-drill'
                    $null = Invoke-AegisDailySplit $base $Unc $principal $copy $record -MarketOnly
                }
                throw
            }
            Assert-AegisTransport ($result.status -ceq 'verified' -and $result.comparison -ceq $expected -and
                $result.lineage -is [string] -and $result.lineage -cmatch '\A[0-9a-f]{64}\z' -and
                $result.trading_enabled -is [bool] -and !$result.trading_enabled)
            Assert-AegisDate $result.close
            Assert-AegisDate $result.opening
            Assert-AegisDate $result.shadow
            if ($Action -ceq 'Backup') {
                Assert-AegisTransport ($result.lineage -ceq $record.lineage)
                Assert-AegisTransport ($result.close -ceq $record.close -and $result.held -eq $record.held)
            }
            $record.status = 'verified'
            foreach ($key in @('held','stale','newer_evidence')) {
                Assert-AegisTransport ($result.$key -is [bool])
                $record[$key] = $result.$key
                if ($Action -ceq 'Backup' -and $record[$key]) { $record.status = 'attention' }
            }
            $record.close = $result.close
            $record.lineage = $result.lineage
            $record.opening = $result.opening
            $record.shadow = $result.shadow
            $record.comparison = $expected
            $record.trading_enabled = $false
            $record.verified_utc = [datetime]::UtcNow.ToString('o')
            if ($Action -ceq 'Backup') {
                Write-AegisLocal "$base\receipts\$Generation.verified.json" $record
                # Uncommitted inputs stay in the full attention backup. The
                # portable stream accepts only a complete committed prefix.
                if (!$record.newer_evidence) {
                    $record.phase = 'split'
                    $record.split = Invoke-AegisDailySplit $base $Unc $principal $copy $record
                    Assert-AegisTransport ($record.split.status -ceq $record.status)
                }
            }
            $record.phase = 'cleanup'
            foreach ($path in $scratch) { $null = Assert-AegisLocalArchive $path $Sha }
            foreach ($path in $scratch) { [IO.File]::Delete($path) }
        }
        $record.phase = 'complete'
        Write-AegisLocal $state $record $true
        return $record
    } catch {
        $record.status = 'failed'
        if ($null -ne $lock) {
            try { Write-AegisLocal $state $record $true } catch { }
        }
        return $record
    } finally {
        if ($null -ne $lock) { $lock.Dispose() }
    }
}

function Get-AegisExit([string]$Status) {
    if ($Status -cin @('probed','verified')) { return 0 }
    if ($Status -ceq 'attention') { return 2 }
    return 1
}

if ($MyInvocation.InvocationName -ne '.') {
    $result = Invoke-AegisBackup @request
    $result | ConvertTo-Json -Compress
    exit (Get-AegisExit $result.status)
}
