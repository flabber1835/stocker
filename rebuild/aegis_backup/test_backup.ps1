#requires -Version 5.1
# Offline only. Fake both boundaries, use real ACLs, file handling and SHA-256 on temporary local data.
[CmdletBinding()]
param([string]$TemporaryRoot = [IO.Path]::GetTempPath())

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\backup.ps1"

function Expect([bool]$Condition) {
    if (!$Condition) { throw "Backup regression at line $($MyInvocation.ScriptLineNumber)" }
}

$root = [IO.Path]::GetFullPath($TemporaryRoot)
Expect ($root -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($root))
$token = 'Aegis-Test-' + [guid]::NewGuid().ToString('N')
$script:temp = [IO.Path]::Combine($root,$token)
$store = "$script:temp\AegisMaxBackup"
$unc = '\\test.invalid\recovery'
$script:inputBytes = [Text.Encoding]::ASCII.GetBytes("AEGIS-BACKUP/1" + [char]10 + 'synthetic archive')
$script:sha = Get-AegisHash ([IO.MemoryStream]::new($script:inputBytes))
$script:lineage = 'a'*64
$script:fault = ''
$script:events = @()

function Get-AegisLocalRoot { return $script:temp }
function Test-AegisMapping {
    $site = Get-AegisEndpoint $unc
    $entry = [pscustomobject]@{RemotePath=$unc}
    $fake = @{created=0; existing=@()}
    $protocol = @{Version=2; Size=116; Protocol=0x20000; Major=3; Minor=1; Revision=1; Flags=8}
    function Get-AegisMapping($Root) {
        Expect ($Root -ceq $unc)
        return $fake.existing
    }
    function New-AegisMapping($Root) {
        Expect ($Root -ceq $unc)
        $fake.created++
    }
    function Resolve-AegisEndpoint($Site) { return $Site.Path }
    function Get-AegisSession($Site) { return Get-AegisProtection $protocol 'test\owner' }
    $identity = (Get-AegisSession $site).Principal
    Expect ((Connect-AegisDestination $site) -ceq $identity -and $fake.created -eq 1)
    $fake.existing = @($entry)
    Expect ((Connect-AegisDestination $site) -ceq $identity -and $fake.created -eq 1)
    $protocol.Flags = 0x10
    $blocked = $false
    try { $null = Connect-AegisDestination $site } catch { $blocked = $true }
    Expect ($blocked -and $fake.created -eq 1)
    $protocol.Flags = 8
    $fake.existing = @($entry,$entry)
    $blocked = $false
    try { $null = Connect-AegisDestination $site } catch { $blocked = $true }
    Expect ($blocked -and $fake.created -eq 1)
}

Test-AegisMapping
function Connect-AegisDestination($Site) {
    if ($script:fault -ceq 'differentUser') { return 'e'*64 }
    return 'a'*64
}
function Invoke-AegisLinux([string]$Operation, [string]$Path, [string]$Pin) {
    $script:events += $Operation
    if ($Operation -ceq 'seal') {
        [IO.File]::WriteAllBytes($Path,$script:inputBytes)
        $hash = if ($script:fault -ceq 'wrongDigest') { '1'*64 } else { $script:sha }
        $tip = if ($script:fault -ceq 'badLineage') { 'A'*64 } else { $script:lineage }
        return [pscustomobject]@{
            status='sealed'; close='2026-12-29'; held=($script:fault -ceq 'held'); sha256=$hash; lineage=$tip
        }
    }
    Expect ($Operation -cin @('drill','compare') -and $Path -cmatch '\\stage\\fetch-[a-f0-9]{32}\.aegis\z')
    Expect ($Pin -ceq $script:sha -and (Test-Path -LiteralPath $Path))
    if ($script:fault -ceq 'drill') { throw 'synthetic private diagnostic' }
    $result = [ordered]@{
        status='verified'; close='2026-12-29'; opening='2026-12-30'; shadow='2026-12-28'
        held=($script:fault -ceq 'held'); stale=($script:fault -ceq 'stale')
        newer_evidence=($script:fault -ceq 'newer_evidence'); trading_enabled=($script:fault -ceq 'enabled')
        comparison='offline'; lineage=$script:lineage
    }
    if ($Operation -ceq 'compare' -and $script:fault -cne 'notMatched') { $result.comparison = 'matched' }
    if ($script:fault -ceq 'close') { $result.close = '2026-12-28' }
    if ($script:fault -ceq 'wrongTip') { $result.lineage = 'b'*64 }
    if ($script:fault -ceq 'shortTip') { $result.lineage = 'a'*63 }
    if ($script:fault -ceq 'badFlag') { $result.stale = 'false' }
    if ($script:fault -ceq 'changed') { [IO.File]::AppendAllText($Path,'!') }
    return [pscustomobject]$result
}
function Invoke-AegisTransport($Operation,$Location,$Local,$Remote,$Pin,$ExpectedPrincipal) {
    $script:events += $Operation
    Expect ($ExpectedPrincipal -ceq ('a'*64))
    Expect ($Location -ceq $unc)
    if ($Operation -ceq 'Probe') { return [pscustomobject]@{mode='Probe'; bytes=0} }
    if ($Operation -ceq 'Publish') {
        $receipt = [IO.File]::ReadAllText("$store\receipts\$Remote.json") | ConvertFrom-Json
        Expect ($receipt.status -ceq 'sealed' -and $receipt.sha256 -ceq $Pin -and
            $receipt.lineage -ceq $script:lineage -and
            $receipt.name -ceq $Remote -and $receipt.held -is [bool])
        Expect ($Local -ceq "$store\stage\$Remote")
        if ($script:fault -ceq 'publish') { throw 'simulated private details' }
    } elseif ($Operation -ceq 'Fetch') {
        [IO.File]::WriteAllBytes($Local,$script:inputBytes)
        if ($script:fault -ceq 'fetch') { [IO.File]::AppendAllText($Local,'!') }
    } else { throw 'Unexpected operation' }
    return [pscustomobject]@{mode=$Operation; sha256=$Pin; name=$Remote; bytes=$script:inputBytes.Length}
}

function Invoke-AegisWorker($ScriptName,$Parameters) {
    $action = $Parameters[0]
    $script:events += $action
    Expect ($ScriptName -ceq 'publish.py')
    $held = $script:fault -ceq 'held'
    $stale = $script:fault -ceq 'stale'
    $result = [ordered]@{status='verified'; trading_enabled=$false; shared_sha256='c'*64
        account_sha256='d'*64; source_sha256=$script:sha; close='2026-12-29'
        lineage=$script:lineage; attention=($held -or $stale); recovery_hold=$true}
    if ($action -ceq 'verify') {
        Expect ($Parameters[2] -ceq $script:sha -and $Parameters[3] -ceq $script:lineage -and
            $Parameters[4] -ceq $result.shared_sha256 -and $Parameters[5] -ceq $result.account_sha256)
        if ($script:fault -ceq 'splitReplay') { $result.account_sha256 = 'f'*64 }
        if ($script:fault -ceq 'splitHold') { $result.recovery_hold = $false }
    } else {
        Expect ($action -cin @('prepare','prepare-market') -and $Parameters[3] -ceq $script:sha -and
            $Parameters[4] -ceq $script:lineage -and $Parameters[2] -cmatch '/stage/fetch-[0-9a-f]{32}\.aegis\z')
        $result.held_at_capture = $held
        $result.stale_at_capture = $stale
        if ($result.attention) { $result.status = 'attention' }
        if ($script:fault -ceq 'splitSource') { $result.source_sha256 = 'b'*64 }
        if ($action -ceq 'prepare-market' -or $script:fault -ceq 'market') {
            $result.status = 'market'
            $result.attention = $true
            $result.account_sha256 = $null
        }
    }
    return [pscustomobject]$result
}

function Publish-AegisSplitFiles($Location,$Owner,$Stage,$Plan) {
    Expect ($Location -ceq $unc -and $Owner -ceq ('a'*64) -and (Test-Path -LiteralPath $Stage))
    $script:events += 'splitUpload'
    if ($script:fault -ceq 'splitUpload') { throw 'synthetic transfer failure' }
}

function Get-AegisSplitFiles($Location,$Owner,$Stage,$Plan) {
    Expect ($Location -ceq $unc -and $Owner -ceq ('a'*64) -and (Test-Path -LiteralPath $Stage))
    $script:events += 'splitFetch'
    if ($script:fault -ceq 'splitFetch') { throw 'synthetic readback failure' }
}

function Remove-AegisSplitStage($Stage,$Plan) {
    Expect ($Stage.StartsWith("$store\stage\r5-"))
    [IO.Directory]::Delete($Stage)
}

function Run-BackupCase($Operation,$Scenario,$Expected,$Order,[string]$Generation,[string]$Pin) {
    $script:fault = $Scenario
    $script:events = @()
    $receipt = Invoke-AegisBackup $Operation $unc $Generation $Pin
    if ($receipt.status -cne $Expected -or ($script:events -join ',') -cne $Order) {
        throw "Unexpected result for $Operation/$Scenario at $($receipt.phase), $($receipt.status), $script:events"
    }
    Expect (($receipt | ConvertTo-Json -Compress) -notmatch 'private|test.invalid')
    $code = @{failed=1; attention=2; probed=0; verified=0}[$Expected]
    Expect ((Get-AegisExit $receipt.status) -eq $code)
    return $receipt
}

Expect (!(Test-Path -LiteralPath $script:temp))
$null = New-Item -ItemType Directory -Path $script:temp
try {
    Expect ((Invoke-AegisBackup 'InitKey' '' '' '').status -ceq 'failed')
    Expect ($script:events.Count -eq 0 -and (Get-AegisExit 'created') -eq 1)
    Expect (!(Test-Path -LiteralPath $store))
    $null = Run-BackupCase Backup '' failed ''
    $null = Run-BackupCase Probe '' probed 'Probe'
    $destination = "$store\destination.json"
    Write-AegisLocal $destination @{share=$unc} $true
    $null = Run-BackupCase Backup '' failed ''
    $null = Run-BackupCase Probe '' probed 'Probe'
    Expect (([IO.File]::ReadAllText($destination) | ConvertFrom-Json).principal -ceq ('a'*64))
    $null = Run-BackupCase Backup differentUser failed ''
    $null = Run-BackupCase Probe differentUser failed ''
    Expect (([IO.File]::ReadAllText($destination) | ConvertFrom-Json).principal -ceq ('a'*64))
    $script:events = @()
    Expect ((Invoke-AegisBackup 'Backup' '\\other.invalid\recovery' '' '').status -ceq 'failed')
    Expect ($script:events.Count -eq 0)
    $null = Run-BackupCase Drill '' failed '' 'not-a-generation' $script:sha
    $null = Run-BackupCase InitKey '' failed ''
    $full = 'seal,Publish,Fetch,drill'
    $order = "$full,prepare,splitUpload,splitFetch,verify"
    $receipt = Run-BackupCase Backup '' verified $order
    Expect ($receipt.shadow -ceq '2026-12-28' -and $receipt.close -ceq '2026-12-29')
    $selected = $receipt.name
    $split = [IO.File]::ReadAllText("$store\receipts\$selected.split.json") | ConvertFrom-Json
    Expect ($split.name -ceq $selected -and $split.source_sha256 -ceq $script:sha -and
        $split.status -ceq 'verified' -and $split.account_sha256 -ceq ('d'*64) -and $split.recovery_hold)
    Expect ($selected -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16}\.aegis\z')
    $legacy = [IO.Path]::ChangeExtension($selected,'.gpg')
    $null = Run-BackupCase Drill '' failed '' $legacy $script:sha
    $null = Run-BackupCase Compare '' failed '' $legacy $script:sha
    Expect ((Test-Path -LiteralPath "$store\receipts\$selected.verified.json"))
    $verified = [IO.File]::ReadAllText("$store\receipts\$selected.verified.json") | ConvertFrom-Json
    Expect ($verified.lineage -ceq $script:lineage -and $receipt.lineage -ceq $script:lineage)
    Expect ((ConvertTo-AegisLinuxPath "C:\Temp\$selected") -ceq "/mnt/c/Temp/$selected")
    $prior = [IO.File]::ReadAllText("$store\receipts\$selected.json")
    $null = Run-BackupCase Drill '' verified 'Fetch,drill' $selected $script:sha
    $null = Run-BackupCase Compare '' verified 'Fetch,compare' $selected $script:sha
    $null = Run-BackupCase Backup newer_evidence attention $full
    foreach ($flag in @('stale','held')) {
        $result = Run-BackupCase Backup $flag attention $order
        Expect ($result[$flag] -eq $true)
    }
    Expect (@(Get-ChildItem -LiteralPath "$store\stage" -Force).Count -eq 0)
    $null = Run-BackupCase Backup wrongDigest failed 'seal'
    $null = Run-BackupCase Backup publish failed 'seal,Publish'
    Expect (@(Get-ChildItem -LiteralPath "$store\stage" -Force).Count -eq 2)
    $null = Run-BackupCase Backup fetch failed 'seal,Publish,Fetch'
    $blocked = Run-BackupCase Backup drill failed "$full,prepare-market,splitUpload"
    Expect (Test-Path -LiteralPath "$store\receipts\$($blocked.name).market.json")
    foreach ($reason in @('badFlag','close','enabled','changed','wrongTip')) {
        $null = Run-BackupCase Backup $reason failed $full
    }
    $null = Run-BackupCase Backup badLineage failed 'seal'
    $null = Run-BackupCase Drill shortTip failed 'Fetch,drill' $selected $script:sha
    $null = Run-BackupCase Compare notMatched failed 'Fetch,compare' $selected $script:sha
    Expect (@(Get-ChildItem -LiteralPath "$store\stage" -File -Force).Count -eq 19)
    Expect ([IO.File]::ReadAllText("$store\receipts\$selected.json") -ceq $prior)
    $last = [IO.File]::ReadAllText("$store\status.json") | ConvertFrom-Json
    Expect ($last.status -ceq 'failed' -and $last.phase -ceq 'compare')
    $busy = [IO.File]::Open("$store\operation.lock",'Open','ReadWrite','None')
    try { $null = Run-BackupCase Backup '' failed '' } finally { $busy.Dispose() }
    foreach ($case in @('splitSource','splitUpload','market','splitFetch','splitReplay','splitHold')) {
        $operations = switch ($case) {
            'splitSource' { "$full,prepare" }
            'splitUpload' { "$full,prepare,splitUpload" }
            'market' { "$full,prepare,splitUpload" }
            'splitFetch' { "$full,prepare,splitUpload,splitFetch" }
            default { $order }
        }
        $blocked = Run-BackupCase Backup $case failed $operations
        Expect ($blocked.phase -ceq 'split')
        Expect (Test-Path -LiteralPath "$store\receipts\$($blocked.name).verified.json")
        Expect (!(Test-Path -LiteralPath "$store\receipts\$($blocked.name).split.json"))
    }
    Write-Output 'Aegis Windows orchestration checks passed on synthetic local files.'
} finally {
    $actual = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $script:temp).ProviderPath)
    Expect ($actual -ceq [IO.Path]::Combine($root,$token) -and $token -cmatch '\AAegis-Test-[a-f0-9]{32}\z')
    Remove-Item -LiteralPath $actual -Recurse -Force
}
