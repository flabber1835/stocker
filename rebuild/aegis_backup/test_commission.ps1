#requires -Version 5.1
# Exercise commissioning against disposable private receipts. No SMB, WSL or task access.
[CmdletBinding()]
param([string]$TemporaryRoot = [IO.Path]::GetTempPath())

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\commission.ps1"

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Commission regression at line $($MyInvocation.ScriptLineNumber)" }
}

$parent = [IO.Path]::GetFullPath($TemporaryRoot)
Expect ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($parent) -and
    [IO.DriveInfo]::new($parent.Substring(0,3)).DriveType -eq 'Fixed')
$token = 'commission-' + [guid]::NewGuid().ToString('N')
$script:store = [IO.Path]::Combine($parent,$token)
$script:sourceName = 'aegis-20261229T234501Z-dabc394dd0daca4f.aegis'
$script:payload = [Text.Encoding]::ASCII.GetBytes('AEGIS-BACKUP/1' + [char]10 + 'commission test')
$script:sha = Get-AegisHash ([IO.MemoryStream]::new($payload))
$script:lineage = 'a'*64
$script:owner = 'b'*64
$script:share = '\\test.invalid\recovery'
$verified = "$store\receipts\$sourceName.verified.json"
$sealed = "$store\receipts\$sourceName.json"
$scheduled = "$store\receipts\$sourceName.split.json"
$status = "$store\status.json"

function Get-AegisStorage { return $script:store }
function ConvertTo-AegisLinuxPath($Path) { return $Path }
function Assert-AegisStage($Path,$Publishing) {
    Expect ([IO.Path]::GetDirectoryName($Path) -ceq "$script:store\stage" -and
        $Path -cmatch '\\fetch-[0-9a-f]{32}\.aegis\z')
    if ($Publishing) { Assert-AegisPrivate $Path }
}
function Connect-AegisDestination($Site) {
    $script:events += 'connect'
    Expect ($Site.Path -ceq $script:share)
    if ($script:fault -ceq 'principal') { return 'e'*64 }
    return $script:owner
}
function Invoke-AegisTransport($Operation,$Location,$Local,$Remote,$Hash,$Principal) {
    $script:events += $Operation
    Expect ($Operation -ceq 'Fetch' -and $Location -ceq $script:share -and $Principal -ceq $script:owner -and
        $Remote -ceq $script:sourceName -and $Hash -ceq $script:sha -and ![IO.File]::Exists($Local))
    Assert-AegisStage $Local $false
    [IO.File]::WriteAllBytes($Local,$script:payload)
    $script:lastCopy = $Local
    $got = @{mode=$Operation; name=$Remote; sha256=$Hash; bytes=$script:payload.Length}
    switch ($script:fault) {
        'mode' { $got.mode = 'Publish' }
        'name' { $got.name = 'other.aegis' }
        'digest' { $got.sha256 = 'f'*64 }
        'length' { $got.bytes++ }
        'corrupt' { [IO.File]::AppendAllText($Local,'!') }
    }
    return [pscustomobject]$got
}

function Invoke-AegisWorker($ScriptName,$Parameters) {
    $step = $Parameters[0]
    $script:events += $step
    Expect ($ScriptName -ceq 'publish.py')
    $result = @{status='verified'; trading_enabled=$false; shared_sha256='c'*64; account_sha256='d'*64
        close='2026-12-29'; source_sha256=$script:sha; lineage=$script:lineage; attention=$false
        recovery_hold=$true; held_at_capture=$false; stale_at_capture=$false}
    switch ($step) {
        'prepare' { Expect ($Parameters[2] -ceq $script:lastCopy -and $Parameters[3] -ceq $script:sha) }
        'verify' {
            Expect ($Parameters[2] -ceq $script:sha -and $Parameters[3] -ceq $script:lineage)
            if ($script:fault -ceq 'replay') { $result.recovery_hold = $false }
        }
        'historical' {
            $result.files = @(@{area='Historical'; name="$script:sha.aegis"; sha256=$script:sha; bytes=$script:payload.Length})
        }
        'verify-history' {
            Expect ($Parameters[2] -ceq $script:sha)
            Assert-AegisReadback $Parameters[1] $script:payload.Length $script:sha
            $result.sha256 = if ($script:fault -ceq 'inventory') { 'f'*64 } else { $script:sha }
        }
        default { throw 'Unexpected worker operation' }
    }
    return [pscustomobject]$result
}
function Publish-AegisSplitFiles($Location,$Principal,$Stage,$Plan) {
    $script:events += 'publish'
    Expect ($Location -ceq $script:share -and $Principal -ceq $script:owner)
}
function Get-AegisSplitFiles($Location,$Principal,$Stage,$Plan) {
    $script:events += 'readback'
    Expect ($Location -ceq $script:share -and $Principal -ceq $script:owner)
    if ($script:fault -ceq 'readback') { throw 'synthetic private diagnostic' }
    if ($Plan.PSObject.Properties['files']) {
        New-AegisPrivateDirectory "$Stage\Historical"
        [IO.File]::WriteAllBytes("$Stage\Historical\$script:sha.aegis",$script:payload)
    }
}
function Remove-AegisSplitStage($Stage,$Plan) {
    Expect ($Stage.StartsWith("$script:store\stage\r5-"))
    if ([IO.Directory]::Exists("$Stage\Historical")) {
        $file = "$Stage\Historical\$script:sha.aegis"
        Assert-AegisReadback $file $script:payload.Length $script:sha
        [IO.File]::Delete($file)
        [IO.Directory]::Delete("$Stage\Historical")
    }
    [IO.Directory]::Delete($Stage)
}

function Test-Case($Job,$Selected,$Scenario,$Phase,$Order) {
    $script:fault = $Scenario
    $script:events = @()
    $script:lastCopy = ''
    $result = Invoke-AegisCommission $Job $Selected
    Expect ($result.mode -ceq $Job -and $result.trading_enabled -is [bool] -and !$result.trading_enabled)
    Expect (($result | ConvertTo-Json -Compress) -notmatch 'private|test.invalid|\.aegis')
    if ($Phase) { Expect ($result.status -ceq 'failed' -and $result.phase -ceq $Phase) }
    else { Expect ($result.status -ceq 'verified') }
    Expect (($script:events -join ',') -ceq $Order)
    if ($script:lastCopy) { Expect ([IO.File]::Exists($script:lastCopy) -eq [bool]$Phase) }
    Expect ([IO.File]::ReadAllText($status) -ceq 'scheduled status' -and
        [IO.File]::ReadAllText($scheduled) -ceq 'scheduled receipt')
}

Expect (!(Test-Path -LiteralPath $store))
New-AegisPrivateDirectory $store
try {
    New-AegisPrivateDirectory "$store\stage"
    New-AegisPrivateDirectory "$store\receipts"
    [IO.File]::WriteAllText($status,'scheduled status')
    [IO.File]::WriteAllText($scheduled,'scheduled receipt')
    Test-Case Check '' '' setup ''
    Write-AegisLocal "$store\destination.json" @{share=$share; principal=$owner}
    Test-Case Check '' '' '' connect
    Test-Case Historical '' principal connection connect
    Test-Case Check $sourceName '' setup ''
    Test-Case Split '..\other.aegis' '' setup ''
    $busy = [IO.File]::Open("$store\operation.lock",'Open','ReadWrite','None')
    try { Test-Case Check '' '' setup '' } finally { $busy.Dispose() }

    Test-Case Split $sourceName '' source connect
    $full = @{status='verified'; mode='Backup'; name=$sourceName; close='2026-12-29'; sha256=$sha
        bytes=$payload.Length; lineage=$lineage; trading_enabled=$false; comparison='offline'
        held=$false; newer_evidence=$false; stale=$false}
    $seal = @{status='sealed'; name=$sourceName; close=$full.close; sha256=$sha; bytes=$full.bytes
        lineage=$lineage; held=$false}
    Write-AegisLocal $verified $full
    Test-Case Split $sourceName '' source connect
    foreach ($change in @(
        { $v.trading_enabled = $true }, { $v.mode = 'Drill' }, { $v.comparison = 'matched' },
        { $v.held = 0 }, { $v.stale = $null }, { $v.newer_evidence = 0 }, { $v.stale = $true },
        { $s.held = $true }, { $s.sha256 = 'f'*64 }, { $s.bytes++ }, { $s.lineage = '0'*64 },
        { $s.sha256 = $v.sha256 = '1'*63 }, { $s.lineage = $v.lineage = 'A'*64 },
        { $s.close = $v.close = '2026-02-31' }
    )) {
        $v = $full.Clone()
        $s = $seal.Clone()
        & $change
        Write-AegisLocal $verified $v $true
        Write-AegisLocal $sealed $s $true
        Test-Case Split $sourceName '' source connect
    }
    Write-AegisLocal $verified $full $true
    Write-AegisLocal $sealed $seal $true
    foreach ($fault in 'mode','name','length','digest') {
        Test-Case Split $sourceName $fault source 'connect,Fetch'
    }
    Test-Case Split $sourceName corrupt portable 'connect,Fetch'
    $order = 'connect,Fetch,prepare,publish,readback'
    Test-Case Split $sourceName readback portable $order
    Test-Case Split $sourceName replay portable "$order,verify"
    Expect ([IO.Directory]::GetFiles("$store\receipts",'commission-*.split.json').Length -eq 0)
    Test-Case Split $sourceName '' '' "$order,verify"
    $proof = [IO.Directory]::GetFiles("$store\receipts",'commission-*.split.json')
    Expect ($proof.Length -eq 1)
    $record = Get-AegisPrivateRecord $proof[0]
    Expect ($record.source_sha256 -ceq $sha -and $record.name -ceq $sourceName -and $record.recovery_hold)
    $history = 'connect,historical,publish,readback,verify-history'
    Test-Case Historical '' inventory historical $history
    Expect ([IO.Directory]::GetFiles("$store\receipts",'historical-*.json').Length -eq 0)
    Test-Case Historical '' '' '' $history
    $proof = [IO.Directory]::GetFiles("$store\receipts",'historical-*.json')
    Expect ($proof.Length -eq 1 -and (Get-AegisPrivateRecord $proof[0]).sha256 -ceq $sha)
} finally {
    $actual = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $store).ProviderPath)
    Expect ($actual -ceq [IO.Path]::Combine($parent,$token) -and $token -cmatch '\Acommission-[a-f0-9]{32}\z')
    Assert-AegisRegular $actual $true
    Remove-Item -LiteralPath $actual -Recurse -Force
}
Write-Output 'PASS Aegis offline commissioning and scheduled evidence isolation'
