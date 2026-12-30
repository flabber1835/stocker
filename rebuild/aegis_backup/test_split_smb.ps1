#requires -Version 5.1
# Offline synthetic files. Fake the UNC boundary and use real Windows ACLs and transfers.
[CmdletBinding()]
param([string]$TemporaryRoot = [IO.Path]::GetTempPath())

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\backup.ps1"

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Split transport regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Expect-Blocked([scriptblock]$Case) {
    try { $null = & $Case } catch {
        Expect ($_.Exception.Message -cin @('Aegis split transfer failed. No acknowledgement.',
            'Aegis split stage cleanup failed.'))
        return
    }
    throw "Unexpected split acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$parent = [IO.Path]::GetFullPath($TemporaryRoot)
Expect ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($parent) -and
    [IO.DriveInfo]::new($parent.Substring(0,3)).DriveType -eq 'Fixed')
$token = 'split-' + [guid]::NewGuid().ToString('N')
$temp = [IO.Path]::Combine($parent,$token)
$script:store = "$temp\local"
$script:remoteRoot = "$temp\remote"
$script:unc = '\\test.invalid\vault\archive'
$script:network = @{handles=0; requests=0; fault=''}
$script:protocol = @{Version=2; Size=116; Protocol=0x20000; Major=3; Minor=1; Revision=1; Flags=8}
$principal = (Get-AegisProtection $script:protocol 'test\owner').Principal

function Get-AegisStorage { return $script:store }
function Resolve-AegisEndpoint($Site) {
    Expect ($Site.Path -ceq $script:unc)
    $script:network.requests++
    return $script:remoteRoot
}
function Get-AegisSession($Site,$Handle=$null) {
    Expect ($Site.Path -ceq $script:unc -or $Site.Path.StartsWith("$script:remoteRoot\"))
    $result = Get-AegisProtection $script:protocol 'test\owner'
    if ($null -ne $Handle) {
        Expect (!$Handle.IsInvalid -and !$Handle.IsClosed)
        $script:network.handles++
        if ($script:network.fault -ceq 'identity') { $result.Principal = '0'*64 }
    }
    return $result
}

function New-Entry($Stage,$Area,$Label,$Text) {
    $bytes = [Text.Encoding]::ASCII.GetBytes($Text)
    $reader = [IO.MemoryStream]::new($bytes)
    try { $hash = Get-AegisHash $reader } finally { $reader.Dispose() }
    if (!$Label) { $Label = "$hash.aegis" }
    [IO.File]::WriteAllBytes("$Stage\$($Area.Replace('/','\'))\$Label",$bytes)
    return @{area=$Area; name=$Label; sha256=$hash; bytes=$bytes.Length}
}

function New-Plan($Stage,$Status) {
    $header = 'AEGIS-BACKUP/1' + [char]10 + 'synthetic frame '
    if ($Status -ceq 'historical') {
        New-AegisPrivateDirectory "$Stage\Historical"
        $frame = New-Entry $Stage Historical '' ($header + 'source')
        return @{status='verified'; trading_enabled=$false; files=@($frame)} | ConvertTo-Json -Depth 4 | ConvertFrom-Json
    }
    New-AegisPrivateDirectory "$Stage\Shared"
    $source = 'a'*64
    $manifest = New-Entry $Stage Shared '' ($header + 'manifest')
    $market = New-Entry $Stage Shared '' ($header + 'market')
    $entries = @(
        New-Entry $Stage Shared 'aegis-archive.role' ('aegis-archive/1 shared' + [char]10)
        New-Entry $Stage Shared '' ($header + 'epoch')
        $manifest
        $market
        New-Entry $Stage Shared '2026-12-29.sha256' ($market.sha256 + [char]10)
        New-Entry $Stage Shared "$($manifest.sha256).verified.json" '{"books":60}'
    )
    $result = @{status=$Status; trading_enabled=$false; close='2026-12-29'; lineage='b'*64
        shared_sha256=$manifest.sha256; account_sha256=$null; source_sha256=$source; attention=($Status -cne 'verified')}
    if ($Status -cne 'market') {
        New-AegisPrivateDirectory "$Stage\Accounts"
        New-AegisPrivateDirectory "$Stage\Accounts\PAPER"
        $account = New-Entry $Stage 'Accounts/PAPER' '' ($header + 'private')
        $entries += @(
            New-Entry $Stage 'Accounts/PAPER' 'aegis-archive.role' ('aegis-archive/1 private' + [char]10)
            $account
            New-Entry $Stage 'Accounts/PAPER' "$source.verified.json" '{"held":false}'
        )
        $result.account_sha256 = $account.sha256
        $result.held_at_capture = $result.attention
        $result.stale_at_capture = $false
    }
    $result.files = $entries
    return $result | ConvertTo-Json -Depth 4 | ConvertFrom-Json
}

function Test-InvalidPlans($Stage,$Plan) {
    $before = $script:network.requests
    foreach ($change in @(
        { $bad.trading_enabled = $true }, { $bad.files[0].sha256 = $bad.files[-3].sha256 },
        { $bad.files[1].area = 'Accounts/PAPER' }, { $bad.files[1].name = '..\other.aegis' },
        { $bad.files[1].name = $bad.files[2].name }, { $bad.files[1].bytes = '1' },
        { $bad.files[4].name = '2026-02-31.sha256' }, { $bad.files[4].sha256 = '0'*64 },
        { $bad.files[4],$bad.files[5] = $bad.files[5],$bad.files[4] },
        { $bad.files[-1].name = "$($bad.account_sha256).verified.json" },
        { $bad.files[-2].area = 'Shared' }, { $bad.files[-2] = $bad.files[1] },
        { $bad.files += $bad.files[-1] }, { $bad.account_sha256 = $bad.shared_sha256 },
        { $bad.files[-1].bytes = 1MB+1 }, { $bad.status = 'market' }
    )) {
        $bad = $Plan | ConvertTo-Json -Depth 4 | ConvertFrom-Json
        & $change
        Expect-Blocked { Publish-AegisSplitFiles $unc $principal $Stage $bad }
    }
    Expect ($script:network.requests -eq $before)
}

function Test-Conflict {
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $original $plan }
}

Expect (!(Test-Path -LiteralPath $temp))
$null = New-Item -ItemType Directory -Path $temp
try {
    foreach ($dir in $store,"$store\stage",$remoteRoot) { New-AegisPrivateDirectory $dir }
    $original = New-AegisSplitStage $store
    $plan = New-Plan $original verified
    Test-InvalidPlans $original $plan
    Expect-Blocked { Publish-AegisSplitFiles $unc ('0'*64) $original $plan }
    $script:protocol.Flags = 16
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $original $plan }
    $script:protocol.Flags = 8
    Expect ($network.handles -eq 0)
    $prior = "$remoteRoot\previous.aegis"
    [IO.File]::WriteAllText($prior,'earlier')
    $shared = New-AegisSplitStage $store
    $market = New-Plan $shared market
    New-AegisPrivateDirectory "$remoteRoot\Shared"
    $unmarked = "$remoteRoot\Shared\unrelated"
    [IO.File]::WriteAllText($unmarked,'unmarked')
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $shared $market }
    Expect ([IO.File]::ReadAllText($unmarked) -ceq 'unmarked' -and $network.handles -eq 0)
    [IO.File]::Delete($unmarked)
    $result = Publish-AegisSplitFiles $unc $principal $shared $market
    Expect ($result -is [pscustomobject] -and @($result.PSObject.Properties.Name).Count -eq 3)
    Expect ($result.published -eq 6 -and $result.reused -eq 0 -and $network.handles -eq 18)
    Expect (![IO.Directory]::Exists("$remoteRoot\Accounts"))
    Expect (@(Remove-AegisSplitStage $shared $market).Count -eq 0)

    # A corrupted staged account frame cannot publish the private receipt.
    $private = "$original\Accounts\PAPER\$($plan.files[-2].name)"
    $bytes = [IO.File]::ReadAllBytes($private)
    [IO.File]::WriteAllBytes($private,[byte[]]::new($bytes.Length))
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $original $plan }
    Expect (![IO.File]::Exists("$remoteRoot\Accounts\PAPER\$($plan.files[-1].name)"))
    [IO.File]::WriteAllBytes($private,$bytes)
    $result = Publish-AegisSplitFiles $unc $principal $original $plan
    Expect ($result.published -eq 2 -and $result.reused -eq 7)
    $script:network.fault = 'identity'
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $original $plan }
    $script:network.fault = ''
    $pin = "$remoteRoot\Shared\2026-12-29.sha256"
    $saved = [IO.File]::ReadAllBytes($pin)
    [IO.File]::WriteAllBytes($pin,[byte[]]::new($saved.Length))
    Test-Conflict
    Expect ([IO.File]::ReadAllBytes($pin)[0] -eq 0)
    & {
        function Assert-AegisReadback {}
        $caught = $false
        try { Test-Conflict } catch { $caught = $_.Exception.Message.StartsWith('Unexpected split acceptance') }
        Expect $caught
    }
    [IO.File]::WriteAllBytes($pin,$saved)
    $result = Publish-AegisSplitFiles $unc $principal $original $plan
    Expect ($result.reused -eq 9 -and !$result.published)
    $copy = New-AegisSplitStage $store
    $got = Get-AegisSplitFiles $unc $principal $copy $plan
    Expect ($got -is [pscustomobject] -and @($got.PSObject.Properties.Name).Count -eq 3)
    Expect ($got.fetched -eq 9 -and !$got.published -and !$got.reused)
    Expect-Blocked { Get-AegisSplitFiles $unc $principal $copy $plan }
    Remove-AegisSplitStage $copy $plan
    Expect (![IO.Directory]::Exists($copy))

    $extra = "$original\Shared\other.txt"
    [IO.File]::WriteAllText($extra,'preserve')
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $original $plan }
    Expect-Blocked { Remove-AegisSplitStage $original $plan }
    Expect ([IO.File]::ReadAllText($extra) -ceq 'preserve')
    [IO.File]::Delete($extra)
    [IO.File]::WriteAllBytes($private,[byte[]]::new($bytes.Length))
    Expect-Blocked { Remove-AegisSplitStage $original $plan }
    Expect ([IO.File]::Exists("$original\Shared\aegis-archive.role"))
    [IO.File]::WriteAllBytes($private,$bytes)
    Remove-AegisSplitStage $original $plan
    # Even two byte-identical historical objects with a matching trusted
    # digest must pass the envelope check.
    $legacy = New-AegisSplitStage $store
    New-AegisPrivateDirectory "$legacy\Historical"
    $badFrame = New-Entry $legacy Historical '' ('x'*100)
    $malformed = @{status='verified'; trading_enabled=$false; files=@($badFrame)} |
        ConvertTo-Json -Depth 4 | ConvertFrom-Json
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $legacy $malformed }
    $badPath = "$remoteRoot\Historical\$($badFrame.name)"
    Expect (![IO.File]::Exists($badPath))
    [IO.File]::WriteAllText($badPath,('x'*100))
    Expect-Blocked { Publish-AegisSplitFiles $unc $principal $legacy $malformed }
    [IO.File]::Delete($badPath)
    [IO.File]::Delete("$legacy\Historical\$($badFrame.name)")
    [IO.Directory]::Delete("$legacy\Historical")
    [IO.Directory]::Delete($legacy)
    foreach ($kind in 'attention','historical') {
        $source = New-AegisSplitStage $store
        $selection = New-Plan $source $kind
        $result = Publish-AegisSplitFiles $unc $principal $source $selection
        Expect ($result.reused + $result.published -eq $selection.files.Count)
        $fetch = New-AegisSplitStage $store
        $result = Get-AegisSplitFiles $unc $principal $fetch $selection
        Expect ($result.fetched -eq $selection.files.Count)
        Remove-AegisSplitStage $fetch $selection
        Remove-AegisSplitStage $source $selection
    }
    Expect ([IO.File]::ReadAllText($prior) -ceq 'earlier')
    Expect ([IO.Directory]::GetFileSystemEntries("$store\stage").Length -eq 0)
} finally {
    $actual = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $temp).ProviderPath)
    Expect ($actual -ceq [IO.Path]::Combine($parent,$token) -and $token -cmatch '\Asplit-[a-f0-9]{32}\z')
    Assert-AegisRegular $actual $true
    Remove-Item -LiteralPath $actual -Recurse -Force
}
Write-Output 'PASS Aegis split publication, fetch, cleanup and readback mutation'
