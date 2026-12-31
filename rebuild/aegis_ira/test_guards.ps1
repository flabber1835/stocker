#requires -Version 5.1
# Disposable synthetic bytes and ACLs. No accounts, installed paths or jobs.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\service_account.ps1"
. "$PSScriptRoot\install_guards.ps1"

function Expect-Guard([bool]$Condition) {
    if (!$Condition) { throw "Held package regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Guard([scriptblock]$Test) {
    try { $null=& $Test } catch { return }
    throw "Invalid package accepted at line $($MyInvocation.ScriptLineNumber)"
}

$sid57='S-1-5-21-11-22-33-1001'
$build='a'*40
Assert-RothGuardPins $build $sid57
Reject-Guard { Assert-RothGuardPins ($build+' ') $sid57 }
Reject-Guard { Assert-RothGuardPins $build.ToUpperInvariant() $sid57 }
Reject-Guard { Assert-RothGuardPins $build 'S-1-5-18' }
Reject-Guard { Assert-RothGuardPins $build ($sid57+[char]10) }
Expect-Guard ((Get-RothGuardParent) -ceq 'C:\ProgramData')
$list57=Get-RothGuardFiles
Expect-Guard (($list57.Keys -join ',') -ceq 'guard.py,guard_journal.py,guard_exercise.py,guard_recovery.py')
foreach ($key in $list57.Keys) { Expect-Guard ($list57[$key] -ceq (Join-Path $PSScriptRoot $key)) }

$base57=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ([IO.Path]::GetRandomFileName())
$dest57=Join-Path $base57 'AegisMaxRoth57v2'
$test57=@{folders=@();writes=0;fault='';files=[ordered]@{}}
function Get-RothGuardParent { return $base57 }
function Get-RothGuardFiles { return $test57.files }
function New-AegisQualificationFolder($Sid) {
    Expect-Guard ($Sid -ceq $sid57 -and [IO.Path]::GetDirectoryName($qualificationRoot) -ceq $base57 -and
        [IO.Path]::GetFileName($qualificationRoot) -cmatch '\AAegisMaxRoth57\.stage-[a-f0-9]{32}\z')
    $null=New-Item -ItemType Directory -Path $qualificationRoot
    $test57.folders+=$qualificationRoot
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    Expect-Guard ($qualificationRoot -cin $test57.folders)
    $test57.writes++
    if ($leaf -eq 'guard_journal.py') {
        if ($test57.fault -eq 'interrupt') { throw 'Simulated write interruption' }
        if ($test57.fault -eq 'corrupt') { $Bytes=[Text.Encoding]::ASCII.GetBytes('bad') }
    }
    [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
}
function Get-Acl($LiteralPath) {
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $admin=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $reader=[Security.Principal.SecurityIdentifier]::new($sid57)
    $acl.SetOwner($admin)
    $acl.SetAccessRuleProtection(($test57.fault -ne 'inherited'),$false)
    foreach ($id in $admin,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
    }
    $rights='ReadAndExecute'
    if ($LiteralPath.EndsWith('guard.py')) {
        if ($test57.fault -eq 'owner') { $acl.SetOwner($reader) }
        if ($test57.fault -eq 'write') { $rights='Modify' }
        if ($test57.fault -eq 'noexec') { $rights='Read' }
    }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,$rights,'Allow'))
    return $acl
}

$null=New-Item -ItemType Directory -Path $base57
try {
    foreach ($leaf in $list57.Keys) {
        $test57.files[$leaf]=Join-Path $base57 $leaf
        [IO.File]::WriteAllText($test57.files[$leaf],$leaf)
    }
    foreach ($failure in 'interrupt','corrupt','owner','write','noexec','inherited') {
        $test57.fault=$failure
        Reject-Guard { Publish-RothGuardPackage $build $sid57 }
        Expect-Guard (!(Test-Path -LiteralPath $dest57))
    }
    $test57.fault=''
    Publish-RothGuardPackage $build $sid57
    Expect-Guard ($test57.folders.Count -eq 7 -and !(Test-Path -LiteralPath $test57.folders[-1]))
    Expect-Guard ([IO.File]::ReadAllText("$dest57\revision.txt").Equals($build))
    foreach ($leaf in $list57.Keys) { Expect-Guard ([IO.File]::ReadAllText("$dest57\$leaf") -ceq $leaf) }
    $writes=$test57.writes
    Publish-RothGuardPackage $build $sid57
    Reject-Guard { Publish-RothGuardPackage ('b'*40) $sid57 }
    $test57.fault='write'
    Reject-Guard { Publish-RothGuardPackage $build $sid57 }
    $test57.fault=''
    [IO.File]::WriteAllText("$dest57\added.txt",'preserve')
    Reject-Guard { Publish-RothGuardPackage $build $sid57 }
    Expect-Guard ([IO.File]::ReadAllText("$dest57\added.txt") -ceq 'preserve')
    [IO.File]::Delete("$dest57\added.txt")
    [IO.File]::WriteAllText("$dest57\guard.py",'other.py')
    Reject-Guard { Publish-RothGuardPackage $build $sid57 }
    # Falsifier. Removing byte verification admits the same-length substitution.
    Reject-Guard {
        function Assert-AegisReadback {}
        Reject-Guard { Publish-RothGuardPackage $build $sid57 }
    }
    Expect-Guard ([IO.File]::ReadAllText("$dest57\guard.py") -ceq 'other.py' -and $test57.writes -eq $writes)
    [IO.File]::WriteAllText("$dest57\guard.py",'guard.py')
    [IO.File]::Delete("$dest57\guard_journal.py")
    Reject-Guard { Publish-RothGuardPackage $build $sid57 }
    Expect-Guard (!(Test-Path -LiteralPath "$dest57\guard_journal.py") -and $test57.writes -eq $writes)
} finally {
    foreach ($dir in @($test57.folders)+@($dest57,$base57)) {
        if (![IO.Directory]::Exists($dir)) { continue }
        Assert-AegisRegular $dir $true
        foreach ($leaf in @($list57.Keys)+'revision.txt'+'added.txt') {
            $path=Join-Path $dir $leaf
            if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
        }
        [IO.Directory]::Delete($dir,$false)
    }
}
'PASS held guard staging, ACL, immutable retry and readback falsifier'
