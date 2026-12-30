#requires -Version 5.1
# Local, synthetic files and real ACLs. No network access, scheduler or WSL.
[CmdletBinding()]
param([string]$TemporaryRoot = [IO.Path]::GetTempPath())
. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\rehearsal_fetch.ps1"

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Rehearsal fetch regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Expect-Blocked([scriptblock]$Body) {
    try { $null = & $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$parent = [IO.Path]::GetFullPath($TemporaryRoot)
Expect ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($parent))
$token = 'fetch-' + [guid]::NewGuid().ToString('N')
$script:work = [IO.Path]::Combine($parent,$token)
$script:remote = "$work\remote"
$script:sharePath = '\\test.invalid\home\AegisMaxBackup'
$script:network = @{principal='c'*64; opened=0; handles=0; fault=''; space=50GB}
function Get-AegisLocalRoot { return $script:work }
function Get-AegisRehearsalFreeSpace { return $script:network.space }
function Connect-AegisDestination($Site) {
    Expect ($Site.Path -ceq $script:sharePath)
    $script:connected = $true
    return $script:network.principal
}
function Resolve-AegisEndpoint($Site) {
    Expect $script:connected
    Expect ($Site.Path -ceq $script:sharePath)
    $script:network.opened++
    return $script:remote
}
function Get-AegisSession($Site,$Handle=$null) {
    Expect ($Site.Path -ceq $script:sharePath -or $Site.Path.StartsWith("$script:remote\"))
    $id = $script:network.principal
    if ($null -ne $Handle) {
        Expect (!$Handle.IsInvalid -and !$Handle.IsClosed)
        $script:network.handles++
        if ($script:network.fault -eq 'handle') { $id = 'd'*64 }
    }
    return [pscustomobject]@{Principal=$id; Dialect='3.1.1'; Encrypted=$true; Signed=$true}
}
function Add-SyntheticObject($Area,$Label,$Text) {
    $bytes = [Text.Encoding]::ASCII.GetBytes($Text)
    $stream = [IO.MemoryStream]::new($bytes)
    try { $hash = Get-AegisHash $stream } finally { $stream.Dispose() }
    if (!$Label) { $Label = "$hash.aegis" }
    $dir = if ($Area) { "$script:remote\$($Area.Replace('/','\'))" } else { $script:remote }
    [IO.File]::WriteAllBytes("$dir\$Label",$bytes)
    return @{area=$Area; name=$Label; sha256=$hash; bytes=$bytes.Length}
}

Expect (!(Test-Path -LiteralPath $work))
New-AegisPrivateDirectory $work
try {
    $base = "$work\AegisMaxBackup"
    foreach ($dir in $base,"$base\receipts",$remote,"$remote\RecoveryKit","$remote\Shared",
            "$remote\Accounts","$remote\Accounts\PAPER") { New-AegisPrivateDirectory $dir }
    $kit = Add-SyntheticObject RecoveryKit 'recovery-aaaaaaaaa-linux-x86_64.tar.gz' ('x'*(1MB+1))
    $guide = Add-SyntheticObject RecoveryKit 'RECOVER-aaaaaaaaa.txt' 'synthetic'
    $header = 'AEGIS-BACKUP/1'+[char]10+'synthetic frame '
    $snap = Add-SyntheticObject '' 'aegis-20261230T174748Z-2a1412d38a464b02.aegis' ($header+'full')
    $manifest = Add-SyntheticObject Shared '' ($header+'manifest')
    $account = Add-SyntheticObject 'Accounts/PAPER' '' ($header+'account')
    $entries = @(
        Add-SyntheticObject Shared 'aegis-archive.role' ("aegis-archive/1 shared"+[char]10)
        Add-SyntheticObject Shared '' ($header+'epoch')
        $manifest
        Add-SyntheticObject Shared "$($manifest.sha256).verified.json" '{}'
        Add-SyntheticObject 'Accounts/PAPER' 'aegis-archive.role' ("aegis-archive/1 private"+[char]10)
        $account
        Add-SyntheticObject 'Accounts/PAPER' "$($snap.sha256).verified.json" '{}'
    )
    $pins = [ordered]@{source_sha256=$snap.sha256; shared_sha256=$manifest.sha256
        account_sha256=$account.sha256; lineage='b'*64; close='2026-12-29'; opening='2026-12-30'}
    $pinText = @("Trusted synthetic proof","RELEASE $('a'*40)","SNAPSHOT $($snap.name)",
        "SOURCE_BYTES $($snap.bytes)","KIT $($kit.name)","KIT_BYTES $($kit.bytes)","KIT_SHA256 $($kit.sha256)",
        "GUIDE $($guide.name)","GUIDE_SHA256 $($guide.sha256)","BOOKS 63")
    foreach ($key in $pins.Keys) { $pinText += "$($key.ToUpperInvariant()) $($pins[$key])" }
    $proofPath = "$work\proof.txt"
    $planPath = "$work\plan.json"
    $selection = @{status='verified'; trading_enabled=$false; files=$entries; attention=$false
        stale_at_capture=$false; held_at_capture=$false; source_sha256=$snap.sha256; shared_sha256=$manifest.sha256
        account_sha256=$account.sha256; lineage=$pins.lineage; close=$pins.close}
    $prefix = "$base\receipts\$($snap.name)"
    Write-AegisLocal "$base\destination.json" @{share=$sharePath; principal=$network.principal}
    $common = @{name=$snap.name; sha256=$snap.sha256; bytes=$snap.bytes; close=$pins.close; held=$false; lineage=$pins.lineage}
    Write-AegisLocal "$prefix.json" ($common + @{status='sealed'})
    Write-AegisLocal "$prefix.verified.json" ($common + @{status='verified'; phase='drill'; mode='Backup'
        opening=$pins.opening; comparison='offline'; trading_enabled=$false; stale=$false; newer_evidence=$false})
    $split = @{name=$snap.name; status='verified'; recovery_hold=$true; trading_enabled=$false; close=$pins.close
        lineage=$pins.lineage; source_sha256=$snap.sha256; shared_sha256=$manifest.sha256; account_sha256=$account.sha256}
    Write-AegisLocal "$prefix.split.json" $split
    Write-AegisLocal $planPath $selection
    $stage = "$work\staged"
    foreach ($bad in @('KIT ../unsafe','SOURCE_BYTES 12','OPENING 2026-12-29')) {
        [IO.File]::WriteAllLines($proofPath,[string[]]($pinText + $bad))
        Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath $stage }
    }
    [IO.File]::WriteAllLines($proofPath,[string[]]$pinText)
    $split.account_sha256 = 'f'*64
    Write-AegisLocal "$prefix.split.json" $split $true
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath $stage }
    $split.account_sha256 = $account.sha256
    Write-AegisLocal "$prefix.split.json" $split $true
    $selection.lineage = 'e'*64
    Write-AegisLocal $planPath $selection $true
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath $stage }
    $selection.lineage = $pins.lineage
    Write-AegisLocal $planPath $selection $true
    $network.space = 29GB
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath $stage }
    Expect ($network.opened -eq 0 -and !(Test-Path -LiteralPath $stage))
    $network.space = 50GB
    Save-AegisRecoveryInputs $proofPath $planPath $stage
    Expect ($network.handles -eq ($entries.Count + 3))
    Expect ([IO.File]::ReadAllText("$stage\pins.json") -ceq ($pins | ConvertTo-Json -Compress))
    Expect ([IO.File]::ReadAllBytes("$stage\pins.json")[0] -eq 123)
    Assert-AegisReadback "$stage\full.aegis" $snap.bytes $snap.sha256
    Assert-AegisReadback "$stage\guide.txt" $guide.bytes $guide.sha256
    Assert-AegisReadback "$stage\kit.tar.gz" $kit.bytes $kit.sha256
    foreach ($item in $entries) {
        $dir = if ($item.area -ceq 'Shared') { 'shared' } else { 'private' }
        Assert-AegisReadback "$stage\$dir\$($item.name)" $item.bytes $item.sha256
    }
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath $stage }
    $network.fault = 'handle'
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath "$work\wrong-owner" }
    Expect (!(Test-Path -LiteralPath "$work\wrong-owner\pins.json"))
    $network.fault = ''
    [IO.File]::WriteAllBytes("$remote\RecoveryKit\$($kit.name)",[byte[]]::new($kit.bytes))
    Expect-Blocked { Save-AegisRecoveryInputs $proofPath $planPath "$work\bad-kit" }
    Expect (!(Test-Path -LiteralPath "$work\bad-kit\pins.json"))
    # Falsify the independent kit hash guard with a same-length corrupt file.
    & {
        function Assert-AegisReadback {}
        Save-AegisRecoveryInputs $proofPath $planPath "$work\mutant"
        Expect (Test-Path -LiteralPath "$work\mutant\pins.json")
    }
} finally {
    $actual = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $work).ProviderPath)
    Expect ($actual -ceq [IO.Path]::Combine($parent,$token) -and $token -cmatch '\Afetch-[a-f0-9]{32}\z')
    Assert-AegisRegular $actual $true
    Remove-Item -LiteralPath $actual -Recurse -Force
}
Write-Output 'PASS Aegis rehearsal retrieval, receipt matching and hash falsifier'
