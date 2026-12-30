#requires -Version 5.1
# Loaded by backup.ps1. The caller holds the backup lock and supplies
# the pinned share, principal and the isolated Linux verifier's transfer plan.

function Assert-AegisSplitKeys($Value, [string[]]$Keys) {
    $actual = @($Value.PSObject.Properties.Name)
    Assert-AegisTransport ($Value -is [pscustomobject] -and $actual.Count -eq $Keys.Count)
    foreach ($key in $Keys) { Assert-AegisTransport ($key -cin $actual) }
}

function Get-AegisLineHash([string]$Text) {
    $line = [IO.MemoryStream]::new([Text.Encoding]::ASCII.GetBytes($Text + [char]10))
    try { return Get-AegisHash $line } finally { $line.Dispose() }
}

function Assert-AegisSplitRole($File, [string]$Kind) {
    Assert-AegisTransport ($File.name -cmatch '\Aaegis-archive\.role\z' -and
        $File.sha256 -ceq (Get-AegisLineHash "aegis-archive/1 $Kind"))
}

function Get-AegisSplitDirectories($Plan) {
    # Validate the entire ordered selection before opening a destination.
    $keys = @('status','trading_enabled','files')
    $digest = '\A[0-9a-f]{64}\z'
    Assert-AegisTransport ($Plan.status -is [string] -and $Plan.status -cin @('verified','market','attention') -and
        $Plan.trading_enabled -is [bool] -and !$Plan.trading_enabled -and
        $Plan.files -is [array] -and $Plan.files.Count -gt 0)
    foreach ($file in $Plan.files) {
        Assert-AegisSplitKeys $file @('area','name','sha256','bytes')
        Assert-AegisTransport ($file.area -is [string] -and $file.area -cmatch '\A(Shared|Accounts/PAPER|Historical)\z' -and
            $file.name -is [string] -and $file.name -cmatch '\A[a-z0-9.-]+\z' -and
            $file.sha256 -is [string] -and $file.sha256 -cmatch $digest -and
            ($file.bytes -is [long] -or $file.bytes -is [int]) -and $file.bytes -gt 0)
        if ($file.name.EndsWith('.aegis')) {
            Assert-AegisTransport ($file.name -ceq ($file.sha256 + '.aegis') -and
                $file.bytes -ge 25 -and $file.bytes -le 16GB+32MB+23)
        } else { Assert-AegisTransport ($file.bytes -le 1MB) }
    }
    $first = $Plan.files[0]
    if ($first.area -ceq 'Historical') {
        Assert-AegisSplitKeys $Plan $keys
        Assert-AegisTransport ($Plan.status -ceq 'verified' -and $Plan.files.Count -eq 1 -and
            $first.name -ceq ($first.sha256 + '.aegis'))
        return 'Historical'
    }

    $market = $Plan.status -ceq 'market'
    $keys += @('shared_sha256','account_sha256','source_sha256','lineage','close','attention')
    if (!$market) { $keys += @('held_at_capture','stale_at_capture') }
    Assert-AegisSplitKeys $Plan $keys
    Assert-AegisTransport ($Plan.attention -is [bool] -and $Plan.attention -eq ($Plan.status -cne 'verified'))
    Assert-AegisDate $Plan.close
    foreach ($pin in $Plan.shared_sha256,$Plan.source_sha256,$Plan.lineage) {
        Assert-AegisTransport ($pin -is [string] -and $pin -cmatch $digest)
    }
    $count = $Plan.files.Count
    if ($market) { Assert-AegisTransport ($null -eq $Plan.account_sha256) }
    else {
        $count -= 3
        Assert-AegisTransport ($Plan.held_at_capture -is [bool] -and $Plan.stale_at_capture -is [bool] -and
            $Plan.attention -eq ($Plan.held_at_capture -or $Plan.stale_at_capture))
        Assert-AegisTransport ($Plan.account_sha256 -is [string] -and $Plan.account_sha256 -cmatch $digest)
        foreach ($item in $Plan.files[-3..-1]) { Assert-AegisTransport ($item.area -ceq 'Accounts/PAPER') }
        Assert-AegisSplitRole $Plan.files[-3] 'private'
        Assert-AegisTransport ($Plan.files[-2].name -ceq ($Plan.account_sha256 + '.aegis') -and
            $Plan.files[-1].name -ceq ($Plan.source_sha256 + '.verified.json'))
    }
    Assert-AegisTransport ($count -ge 4 -and $first.area -ceq 'Shared' -and
        $Plan.files[$count-1].area -ceq 'Shared' -and
        $Plan.files[$count-1].name -ceq ($Plan.shared_sha256 + '.verified.json'))
    Assert-AegisSplitRole $first 'shared'
    # One manifest, one epoch and one frame per dated pin. Match each pin's
    # exact bytes to a distinct frame without reading any NAS-supplied index.
    $pins = [Collections.Generic.HashSet[string]]::new()
    $manifest = $false
    $previous = ''
    for ($i=1; $i -lt $count-1; $i++) {
        $file = $Plan.files[$i]
        Assert-AegisTransport ($file.area -ceq 'Shared')
        if ($file.name.EndsWith('.aegis')) {
            Assert-AegisTransport (!$previous -and $file.sha256 -cne $Plan.account_sha256 -and
                $file.sha256 -cne $Plan.source_sha256)
            if ($file.sha256 -ceq $Plan.shared_sha256) {
                Assert-AegisTransport (!$manifest)
                $manifest = $true
            } else { Assert-AegisTransport ($pins.Add((Get-AegisLineHash $file.sha256))) }
        } else {
            Assert-AegisTransport ($file.name -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\.sha256\z' -and
                $file.bytes -eq 65 -and $pins.Remove($file.sha256))
            $day = $file.name.Substring(0,10)
            Assert-AegisDate $day
            Assert-AegisTransport ($day -cgt $previous -and $day -cle $Plan.close)
            $previous = $day
        }
    }
    Assert-AegisTransport ($manifest -and $pins.Count -eq 1)
    if ($market) { return 'Shared' }
    return 'Shared','Accounts','Accounts\PAPER'
}

function Assert-AegisSplitStage([string]$Stage, $Plan, $Directories, [bool]$Empty) {
    $base = Get-AegisStorage
    Assert-AegisTransport ([IO.Path]::GetFileName($Stage) -cmatch '\Ar5-[0-9a-f]{32}\z' -and
        [string]::Equals([IO.Path]::GetDirectoryName($Stage),"$base\stage") -and
        [string]::Equals([IO.Path]::GetFullPath($Stage),$Stage))
    $expected = [Collections.Generic.HashSet[string]]::new()
    $folders = @($Stage)
    if (!$Empty) {
        foreach ($dir in $Directories) {
            $folders += "$Stage\$dir"
            Assert-AegisTransport ($expected.Add("$Stage\$dir"))
        }
        foreach ($file in $Plan.files) {
            $path = "$Stage\$($file.area.Replace('/','\'))\$($file.name)"
            Assert-AegisTransport ($expected.Add($path))
        }
    }
    foreach ($folder in $folders) {
        Assert-AegisRegular $folder $true
        Assert-AegisPrivate $folder
        foreach ($path in [IO.Directory]::EnumerateFileSystemEntries($folder)) {
            Assert-AegisTransport ($expected.Remove($path))
        }
    }
    Assert-AegisTransport ($expected.Count -eq 0)
    if (!$Empty) {
        foreach ($file in $Plan.files) {
            $path = "$Stage\$($file.area.Replace('/','\'))\$($file.name)"
            Assert-AegisRegular $path $false
            Assert-AegisPrivate $path
            Assert-AegisTransport ([IO.FileInfo]::new($path).Length -eq $file.bytes)
        }
    }
}

function Invoke-AegisSplitTransfer([string]$Unc, [string]$Principal, [string]$Stage, $Plan, [bool]$Publishing) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    try {
        $dirs = @(Get-AegisSplitDirectories $Plan)
        Assert-AegisSplitStage $Stage $Plan $dirs (!$Publishing)
        Assert-AegisTransport ($Principal -cmatch '\A[0-9a-f]{64}\z')
        $site = Get-AegisEndpoint $Unc
        $root = Resolve-AegisEndpoint $site
        $session = Get-AegisSession $site
        Assert-AegisTransport ($session.Principal -ceq $Principal)
        if (!$Publishing) {
            $needed = if ($dirs[0] -ceq 'Historical') { 10GB } else { 1GB }
            foreach ($file in $Plan.files) { $needed += $file.bytes }
            Assert-AegisTransport ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($Stage)).AvailableFreeSpace -ge $needed)
        }
        $counts = [pscustomobject]@{published=0; reused=0; fetched=0}
        foreach ($dir in $dirs) {
            $folder = "$root\$dir"
            $area = [pscustomobject]@{Path=$folder; Server=$site.Server; Tree=$site.Tree}
            Assert-AegisSession $site $session
            if ($Publishing) { $null = [IO.Directory]::CreateDirectory($folder) }
            else { New-AegisPrivateDirectory "$Stage\$dir" }
            Assert-AegisRegular $folder $true
            Assert-AegisSession $area $session
            if ($dir -ceq 'Accounts') { continue }
            $items = @($Plan.files | Where-Object { $_.area -ceq $dir.Replace('\','/') })
            $committed = [IO.File]::Exists("$folder\$($items[-1].name)")
            if ($Publishing -and $dir -cne 'Historical' -and ![IO.File]::Exists("$folder\aegis-archive.role")) {
                $entry = [IO.Directory]::EnumerateFileSystemEntries($folder) | Select-Object -First 1
                Assert-AegisTransport ($null -eq $entry)
            }
            foreach ($file in $items) {
                $local = "$Stage\$dir\$($file.name)"
                $remote = "$folder\$($file.name)"
                $metadata = !$file.name.EndsWith('.aegis')
                if ($Publishing -and ($committed -or [IO.File]::Exists($remote))) {
                    if (!$metadata) {
                        $frame = [IO.File]::OpenRead($local)
                        try { Assert-AegisEnvelope $frame } finally { $frame.Dispose() }
                    }
                    Assert-AegisReadback $local $file.bytes $file.sha256
                    Assert-AegisReadback $remote $file.bytes $file.sha256 $area $session
                    $counts.reused++
                    continue
                }
                if ($Publishing) { $from = $local; $to = $remote }
                else { $from = $remote; $to = $local }
                $length = Copy-AegisObject $from $to $file.sha256 $Publishing $area $session $file.bytes $metadata
                Assert-AegisTransport ($length -eq $file.bytes)
                if ($Publishing) { $counts.published++ } else { $counts.fetched++ }
            }
            Assert-AegisSession $area $session
        }
        Assert-AegisSession $site $session
        if (!$Publishing) { Assert-AegisSplitStage $Stage $Plan $dirs $false }
        return $counts
    } catch { throw 'Aegis split transfer failed. No acknowledgement.' }
}

function Publish-AegisSplitFiles($Unc, $Principal, $Stage, $Plan) {
    return Invoke-AegisSplitTransfer $Unc $Principal $Stage $Plan $true
}

function Get-AegisSplitFiles($Unc, $Principal, $Stage, $Plan) {
    return Invoke-AegisSplitTransfer $Unc $Principal $Stage $Plan $false
}

function Remove-AegisSplitStage([string]$Stage, $Plan) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    try {
        $dirs = @(Get-AegisSplitDirectories $Plan)
        Assert-AegisSplitStage $Stage $Plan $dirs $false
        $paths = foreach ($file in $Plan.files) {
            $path = "$Stage\$($file.area.Replace('/','\'))\$($file.name)"
            Assert-AegisReadback $path $file.bytes $file.sha256
            $path
        }
        foreach ($path in $paths) { [IO.File]::Delete($path) }
        for ($i=$dirs.Count-1; $i -ge 0; $i--) { [IO.Directory]::Delete("$Stage\$($dirs[$i])") }
        [IO.Directory]::Delete($Stage)
    } catch { throw 'Aegis split stage cleanup failed.' }
}
