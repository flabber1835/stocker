#requires -Version 5.1
# Dot-source only after the owner launcher verifies the complete reviewed stage.
# No task, credential, broker, account enrollment or activation entry point.
function Get-RothEpochFiles {
    return 'broker.py','capital.py','checkpoint.py','dispatch.py','execution.py',
        'execution_recovery.py','guard.py','guard_journal.py','guard_recovery.py',
        'inventory.py','pacing.py','qualification.py','sizing.py','transition.py','vault.py'
}

function Get-RothEpochSource { return $PSScriptRoot }

function Get-RothEpochDigest([byte[]]$Bytes) {
    $stream=[IO.MemoryStream]::new($Bytes,$false)
    try { return Get-AegisHash $stream } finally { $stream.Dispose() }
}

function Read-RothEpochPayload($Build519,$PinnedSid) {
    Assert-RothGuardPins $Build519 $PinnedSid
    $prior='d65ad37f7072f6930d70a7cf7786870baaedd6e8'
    Assert-AegisTransport ($Build519 -cne $prior -and $Build519 -cne ('0'*40) -and
        [Security.Principal.SecurityIdentifier]::new($PinnedSid).Value -ceq $PinnedSid)
    $source=Get-RothEpochSource
    Assert-AegisRegular $source $true
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD')}
    $remaining=1MB
    foreach ($leaf in Get-RothEpochFiles) {
        $path=Join-Path $source $leaf
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le $remaining)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
        Assert-AegisTransport ($payload[$leaf].Length -eq $length)
        $remaining-=$length
    }
    $hashes=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $hashes[$leaf]=Get-RothEpochDigest $payload[$leaf] }
    $release=[ordered]@{version=1;release='5.19';build=$Build519;predecessor=$prior;sid=$PinnedSid
        mandate='offline-qualification';held=$true;trading=$false;bound=$false;files=$hashes}
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($release|ConvertTo-Json -Depth 4 -Compress))
    return $payload
}

# Compute independently from reviewed source without accessing the installed host.
function Get-RothEpochPin($Build519,$PinnedSid) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    . "$PSScriptRoot\install_guards.ps1"
    . "$PSScriptRoot\..\aegis_backup\smb.ps1"
    $payload=Read-RothEpochPayload $Build519 $PinnedSid
    return Get-RothEpochDigest $payload['release.json']
}

function Publish-RothEpochPackage($Build519,$PinnedSid,$ExpectedPin,[switch]$VerifyOnly) {
    Assert-AegisTransport ($ExpectedPin -is [string] -and $ExpectedPin -cmatch '\A[a-f0-9]{64}\z')
    $payload=Read-RothEpochPayload $Build519 $PinnedSid
    Assert-AegisTransport ($ExpectedPin -ceq (Get-RothEpochDigest $payload['release.json']))
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $PinnedSid
    $parent519=Get-RothGuardParent
    Assert-AegisRegular $parent519 $true
    $prior=Join-Path $parent519 'AegisMaxRoth515'
    $target=Join-Path $parent519 'AegisMaxRoth519'
    Assert-RothGuardAccess $prior $true $PinnedSid
    Assert-RothGuardAccess "$prior\HOLD" $false $PinnedSid
    # Other readers may continue. Deny a concurrent write or replacement of HOLD.
    $anchor=[IO.File]::Open("$prior\HOLD",'Open','Read','Read')
    try {
        Assert-AegisTransport ($anchor.Length -eq 4 -and
            (Get-AegisHash $anchor) -ceq (Get-RothEpochDigest $payload.HOLD))
        if (!$VerifyOnly -and !(Test-Path -LiteralPath $target -ErrorAction Stop)) {
            # Shared create-new helpers take the destination from this local scope.
            $qualificationRoot=Join-Path $parent519 ('AegisMaxRoth519.stage-'+[guid]::NewGuid().ToString('N'))
            New-AegisQualificationFolder $PinnedSid
            foreach ($leaf in $payload.Keys) { Write-AegisQualificationFile $leaf $payload[$leaf] }
            Assert-RothGuardPackage $qualificationRoot $payload $PinnedSid
            [IO.Directory]::Move($qualificationRoot,$target)
        }
        Assert-RothGuardPackage $target $payload $PinnedSid
        Assert-RothGuardAccess "$prior\HOLD" $false $PinnedSid
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $PinnedSid
        return [ordered]@{release='5.19';pin=$ExpectedPin;held=$true;trading=$false;bound=$false}
    } finally { $anchor.Dispose() }
}

function Invoke-RothEpochInstall($Build519,$PinnedSid,$ExpectedPin,[switch]$VerifyOnly) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $actor=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($PSVersionTable.PSVersion.Major -ne 5 -or
        !$actor.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Windows PowerShell 5.1 administrator required'
    }
    . "$PSScriptRoot\install_guards.ps1"
    . "$PSScriptRoot\..\aegis_backup\service_account.ps1"
    Publish-RothEpochPackage $Build519 $PinnedSid $ExpectedPin -VerifyOnly:$VerifyOnly
}
