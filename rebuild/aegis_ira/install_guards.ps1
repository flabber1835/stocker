#requires -Version 5.1
# Dot-source from the reviewed release. No task registration or worker execution.
function Assert-RothGuardPins($Build57,$PinnedSid) {
    if ($Build57 -isnot [string] -or $Build57 -cnotmatch '\A[a-f0-9]{40}\z' -or
        $PinnedSid -isnot [string] -or $PinnedSid -cnotmatch '\AS-1-5-21-(?:\d{1,10}-){3}\d{1,10}\z') {
        throw 'Invalid held release pins'
    }
}

function Get-RothGuardFiles {
    $sources=[ordered]@{}
    foreach ($leaf in 'guard.py','guard_journal.py','guard_exercise.py','guard_recovery.py') {
        $sources[$leaf]=Join-Path $PSScriptRoot $leaf
    }
    return $sources
}

function Assert-RothGuardAccess($Path,[bool]$Directory,$PinnedSid) {
    Assert-AegisRegular $Path $Directory
    $acl=Get-Acl -LiteralPath $Path
    Assert-AegisProbeAcl $acl $PinnedSid
    Assert-AegisTransport (!$Directory -or $acl.AreAccessRulesProtected)
    # The shared check rejects extra rights. Require usable access as well.
    $rx=[Security.AccessControl.FileSystemRights]::ReadAndExecute
    $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    Assert-AegisTransport (@($rules | Where-Object {
        $_.IdentityReference.Value -ceq $PinnedSid -and
        !($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
        ($_.FileSystemRights -band $rx) -eq $rx
    }).Count -eq 1)
}

function Assert-RothGuardPackage($Root,$Payload,$PinnedSid) {
    Assert-RothGuardAccess $Root $true $PinnedSid
    $items=@(Get-ChildItem -LiteralPath $Root -Force)
    Assert-AegisTransport ($items.Count -eq $Payload.Count)
    foreach ($item in $items) {
        Assert-AegisTransport ($item.Name -cin $Payload.Keys)
        Assert-RothGuardAccess $item.FullName $false $PinnedSid
        $bytes=$Payload[$item.Name]
        $stream=[IO.MemoryStream]::new($bytes)
        try { Assert-AegisReadback $item.FullName $bytes.Length (Get-AegisHash $stream) }
        finally { $stream.Dispose() }
    }
}

function Get-RothGuardParent { return 'C:\ProgramData' }

function Publish-RothGuardPackage($Build57,$PinnedSid) {
    Assert-RothGuardPins $Build57 $PinnedSid
    $parent57=Get-RothGuardParent
    Assert-AegisRegular $parent57 $true
    $target57=Join-Path $parent57 'AegisMaxRoth57v2'
    $sources=Get-RothGuardFiles
    $payload=[ordered]@{}
    foreach ($leaf in $sources.Keys) {
        Assert-AegisRegular $sources[$leaf] $false
        $payload[$leaf]=[IO.File]::ReadAllBytes($sources[$leaf])
        Assert-AegisTransport ($payload[$leaf].Length -gt 0)
    }
    $payload['revision.txt']=[Text.Encoding]::ASCII.GetBytes($Build57)
    if (!(Test-Path -LiteralPath $target57)) {
        # Dynamic binding used by the shared ACL and create-new file helpers.
        $qualificationRoot=Join-Path $parent57 ('AegisMaxRoth57.stage-'+[guid]::NewGuid().ToString('N'))
        New-AegisQualificationFolder $PinnedSid
        foreach ($leaf in $payload.Keys) { Write-AegisQualificationFile $leaf $payload[$leaf] }
        Assert-RothGuardPackage $qualificationRoot $payload $PinnedSid
        foreach ($path in $qualificationRoot,$target57) {
            Assert-AegisTransport ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($path)) -ceq $parent57)
        }
        # A competing install fails without replacement. Never delete failed staging.
        [IO.Directory]::Move($qualificationRoot,$target57)
    }
    Assert-RothGuardPackage $target57 $payload $PinnedSid
}

function Invoke-RothGuardInstall($Build57,$PinnedSid) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    Assert-RothGuardPins $Build57 $PinnedSid
    . "$PSScriptRoot\..\aegis_backup\service_account.ps1"
    $actor=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    Assert-AegisTransport ($PSVersionTable.PSVersion.Major -eq 5 -and
        $actor.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $PinnedSid
    Publish-RothGuardPackage $Build57 $PinnedSid
}
