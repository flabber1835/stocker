#requires -Version 5.1
# Synthetic local files. No credentials, production paths, accounts or scheduled tasks.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\service_account.ps1"
. "$PSScriptRoot\install_guards.ps1"
. "$PSScriptRoot\install_epoch.ps1"

function Expect-Epoch([bool]$Condition) {
    if (!$Condition) { throw "Disarmed staging regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Epoch([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$build519='b'*40
$sid519='S-1-5-21-11-22-33-1001'
$priorBuild='d65ad37f7072f6930d70a7cf7786870baaedd6e8'
$leaves=@(Get-RothEpochFiles)
Expect-Epoch (($leaves -join ',') -ceq ('broker.py,capital.py,checkpoint.py,dispatch.py,execution.py,'+
    'execution_recovery.py,guard.py,guard_journal.py,guard_recovery.py,inventory.py,pacing.py,'+
    'qualification.py,sizing.py,transition.py,vault.py'))
Expect-Epoch ((Get-RothEpochSource) -ceq $PSScriptRoot)
Expect-Epoch ((Get-RothGuardParent) -ceq 'C:\ProgramData')

$base519=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ([IO.Path]::GetRandomFileName())
$source519=Join-Path $base519 'reviewed'
$prior519=Join-Path $base519 'AegisMaxRoth515'
$dest519=Join-Path $base519 'AegisMaxRoth519'
$state519=@{stages=@();writes=0;held=0;fault='';users=0}
function Get-RothGuardParent { return $base519 }
function Get-RothEpochSource { return $source519 }
function Get-LocalUser($Name) {
    Expect-Epoch ($Name -ceq 'AegisSvc')
    $state519.users++
    return 'synthetic'
}
function Assert-AegisServiceUser($Account,$Pinned) {
    Expect-Epoch ($Account -ceq 'synthetic' -and $Pinned -ceq $sid519 -and $state519.fault -ne 'identity')
}
function Get-Acl($LiteralPath) {
    Expect-Epoch ($LiteralPath.StartsWith("$base519\"))
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $admins=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $reader=[Security.Principal.SecurityIdentifier]::new($sid519)
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($id in $admins,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
    }
    $rights='ReadAndExecute'
    if ($LiteralPath.EndsWith('\dispatch.py')) {
        if ($state519.fault -eq 'write') { $rights='Modify' }
        if ($state519.fault -eq 'owner') { $acl.SetOwner($reader) }
        if ($state519.fault -eq 'noexec') { $rights='Read' }
    }
    if ($LiteralPath -ceq "$prior519\HOLD" -and $state519.fault -eq 'prior') { $rights='Modify' }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,$rights,'Allow'))
    return $acl
}
function New-AegisQualificationFolder($Sid) {
    Expect-Epoch ($Sid -ceq $sid519 -and [IO.Path]::GetDirectoryName($qualificationRoot) -ceq $base519 -and
        [IO.Path]::GetFileName($qualificationRoot) -cmatch '\AAegisMaxRoth519\.stage-[a-f0-9]{32}\z')
    $null=New-Item -ItemType Directory -Path $qualificationRoot
    $state519.stages+=$qualificationRoot
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    Expect-Epoch ($qualificationRoot -cin $state519.stages -and $Leaf -cin ($leaves+'HOLD'+'release.json'))
    $state519.writes++
    if ($Leaf -ceq 'dispatch.py') {
        if ($state519.fault -eq 'interrupt') { throw 'Simulated interrupted stage' }
        if ($state519.fault -eq 'corrupt') { $Bytes=[byte[]]::new($Bytes.Length) }
    }
    if ($Leaf -ceq 'release.json') {
        # Prove the old hold cannot be written between verification and publication.
        try {
            $probe=[IO.File]::Open("$prior519\HOLD",'Open','Write','ReadWrite')
            $probe.Dispose()
            throw 'Previous hold unlocked'
        } catch [IO.IOException] { $state519.held++ }
    }
    [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
}

$null=New-Item -ItemType Directory -Path $base519
try {
    foreach ($dir in $source519,$prior519) { $null=New-Item -ItemType Directory -Path $dir }
    foreach ($leaf in $leaves) { [IO.File]::WriteAllText("$source519\$leaf",$leaf) }
    $pin519=Get-RothEpochPin $build519 $sid519
    Expect-Epoch ($pin519 -cmatch '\A[a-f0-9]{64}\z' -and $state519.users -eq 0)
    foreach ($bad in ($build519+' '),('0'*40),$priorBuild,$build519.ToUpperInvariant()) {
        Reject-Epoch { Get-RothEpochPin $bad $sid519 }
    }
    Reject-Epoch { Get-RothEpochPin $build519 'S-1-5-18' }
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    [IO.File]::WriteAllText("$prior519\HOLD",'OPEN')
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    [IO.File]::WriteAllText("$prior519\HOLD",'HELD')
    $writer=[IO.File]::Open("$prior519\HOLD",'Open','Write','ReadWrite')
    try { Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 } }
    finally { $writer.Dispose() }
    foreach ($fault in 'prior','identity') {
        $state519.fault=$fault
        Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    }
    $state519.fault=''
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 -VerifyOnly }
    Reject-Epoch { Publish-RothEpochPackage ('a'*40) $sid519 $pin519 }
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 ($pin519+' ') }
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 ('f'*64) }
    foreach ($changed in '','alternate.py') {
        [IO.File]::WriteAllText("$source519\inventory.py",$changed)
        Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    }
    [IO.File]::WriteAllText("$source519\inventory.py",'inventory.py')
    Expect-Epoch (!$state519.writes -and !$state519.stages.Count)
    foreach ($fault in 'interrupt','corrupt','owner','write','noexec') {
        $state519.fault=$fault
        Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
        Expect-Epoch (!(Test-Path -LiteralPath $dest519))
    }
    $state519.fault=''
    $result=Publish-RothEpochPackage $build519 $sid519 $pin519
    Expect-Epoch ($result.pin -ceq $pin519 -and $result.held -and !$result.trading -and !$result.bound)
    Expect-Epoch ($state519.held -eq 5 -and $state519.stages.Count -eq 6)
    $manifest=[IO.File]::ReadAllText("$dest519\release.json")|ConvertFrom-Json
    Expect-Epoch ($manifest.version -eq 1 -and $manifest.release -ceq '5.19' -and $manifest.sid -ceq $sid519 -and
        $manifest.mandate -ceq 'offline-qualification' -and $manifest.held -and !$manifest.trading -and
        !$manifest.bound -and $manifest.build -ceq $build519 -and $manifest.predecessor -ceq $priorBuild)
    Expect-Epoch ((Get-FileHash -LiteralPath "$dest519\release.json").Hash.ToLowerInvariant() -ceq $pin519)
    Expect-Epoch ([IO.File]::ReadAllText("$dest519\HOLD") -ceq 'HELD')
    foreach ($leaf in $leaves+'HOLD') {
        Expect-Epoch ((Get-FileHash -LiteralPath "$dest519\$leaf").Hash.ToLowerInvariant() -ceq $manifest.files.$leaf)
    }
    $writes519=$state519.writes
    $null=Publish-RothEpochPackage $build519 $sid519 $pin519 -VerifyOnly
    $null=Publish-RothEpochPackage $build519 $sid519 $pin519
    $otherPin=Get-RothEpochPin ('d'*40) $sid519
    Reject-Epoch { Publish-RothEpochPackage ('d'*40) $sid519 $otherPin }
    [IO.File]::WriteAllText("$dest519\unknown.txt",'preserve')
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    Expect-Epoch ([IO.File]::ReadAllText("$dest519\unknown.txt") -ceq 'preserve')
    [IO.File]::Delete("$dest519\unknown.txt")
    [IO.File]::WriteAllText("$dest519\dispatch.py",'modified.py')
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    # Falsifier. A length-only check accepts this equal-length replacement.
    Reject-Epoch {
        function Assert-AegisReadback {}
        Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    }
    Expect-Epoch ([IO.File]::ReadAllText("$dest519\dispatch.py") -ceq 'modified.py')
    [IO.File]::WriteAllText("$dest519\dispatch.py",'dispatch.py')
    [IO.File]::Delete("$dest519\HOLD")
    Reject-Epoch { Publish-RothEpochPackage $build519 $sid519 $pin519 }
    Expect-Epoch ($state519.writes -eq $writes519 -and !(Test-Path -LiteralPath "$dest519\HOLD") -and
        [IO.File]::ReadAllText("$prior519\HOLD") -ceq 'HELD')
} finally {
    foreach ($dir in @($state519.stages)+@($dest519,$prior519,$source519)) {
        if (![IO.Directory]::Exists($dir)) { continue }
        Expect-Epoch ([IO.Path]::GetDirectoryName($dir) -ceq $base519)
        Assert-AegisRegular $dir $true
        foreach ($leaf in $leaves+'HOLD'+'release.json'+'unknown.txt') {
            $path=Join-Path $dir $leaf
            if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
        }
        [IO.Directory]::Delete($dir,$false)
    }
    [IO.Directory]::Delete($base519,$false)
}
'PASS disarmed 5.19 stage, 5.15 hold lock, offline pins, ACLs and immutable readback'
