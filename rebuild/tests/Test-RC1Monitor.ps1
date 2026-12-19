# Never launch Node, a Linux guest or a task. Only disposable local JSON fixtures.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\deploy\Start-RC1Monitor.ps1')
function Assert-RC1Refused([scriptblock]$Code) {
    try { & $Code } catch { return }
    throw 'Expected the check to refuse'
}

# Synthetic security descriptors only. Do not change any Windows permissions.
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
$aclFixture = [Security.AccessControl.DirectorySecurity]::new()
$aclFixture.SetOwner($identity)
function Get-Acl { param($LiteralPath) return $aclFixture }
function Test-Path {
    param($LiteralPath,$PathType)
    if ($PathType -eq 'Leaf') { return [IO.Path]::GetFileName($LiteralPath) -ne $omitted }
    return Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath
}
Assert-RC1Refused { Confirm-RC1Access 'missing inheritance' -Folder }
$aclFixture.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $identity,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
Confirm-RC1Access 'owner' -Folder
$public = [Security.Principal.SecurityIdentifier]::new('S-1-1-0')
$share = [Security.AccessControl.FileSystemAccessRule]::new($public,'Read','Allow')
$aclFixture.AddAccessRule($share)
Assert-RC1Refused { Confirm-RC1Access 'shared' }
$aclFixture.RemoveAccessRuleSpecific($share)

$Release = '/home/user/release'
$State = '/home/user/state'
$Revision = 'a' * 40
$Config = '/home/user/reference.json'
$Directory = Join-Path $PSScriptRoot ('monitor-test-' + [guid]::NewGuid().ToString('N'))
$target = Join-Path $Directory 'view.json'
$pendingFile = Join-Path $Directory '.view.pending'
$fixture = '{"version":2,"observed":"2026-10-01T01:00:00Z","plan":null,"fills":[],"health":[{"name":"Dell","ok":true,"detail":"Ready"}]}'
function Get-RC1Observation {
    param($GuestRelease,$Commit,$GuestState,$MobileConfig,$Mode)
    if ($Mode -ne 'disabled' -or $GuestRelease -ne $Release -or $Commit -ne $Revision -or
        $GuestState -ne $State -or $MobileConfig -ne $Config) { throw 'Unsafe invocation' }
    if (!$fixture) { throw 'hidden failure text' }
    return $fixture
}
[void][IO.Directory]::CreateDirectory($Directory)
try {
    Assert-RC1Refused { Confirm-RC1Destination (Join-Path $Directory '..') }
    foreach ($omitted in 'host_view.mjs','view.mjs','node.exe','wsl.exe','Test-RC1Capacity.ps1','rc1_capacity.py') {
        Assert-RC1Refused { Invoke-RC1Monitor }
        if ([IO.File]::Exists($target)) { throw 'Published without all monitor dependencies' }
    }
    $omitted = $null
    Invoke-RC1Monitor
    if ([IO.File]::ReadAllText($target) -cne $fixture -or [IO.File]::Exists($pendingFile)) {
        throw 'Incorrect initial publication'
    }
    $updated = $fixture.Replace('Ready','Changed')
    $reader = [IO.File]::Open($target,'Open','Read','Read')
    try {
        Assert-RC1Refused { Write-RC1Observation $Directory $updated }
    } finally { $reader.Dispose() }
    if ([IO.File]::ReadAllText($target) -cne $fixture -or
        [IO.Directory]::GetFileSystemEntries($Directory,'.view*.pending').Length) {
        throw 'Failed replacement changed the current view or stranded staging'
    }
    Write-RC1Observation $Directory $updated
    if ([IO.File]::ReadAllText($target) -cne $updated) { throw 'Next publication failed' }
    $old = $fixture.Replace('"version":2','"version":1')
    $extra = $fixture.Replace('"plan":null','"account":null,"plan":null')
    foreach ($bad in @($old, $extra, $null)) {
        $fixture = $bad
        Invoke-RC1Monitor
        $json = [IO.File]::ReadAllText($target)
        $view = $json | ConvertFrom-Json
        if ($view.health.Count -ne 1 -or $view.health[0].ok -or $view.health[0].name -ne 'Dell' -or
            $view.version -ne 2 -or 'account' -in $view.PSObject.Properties.Name -or
            $null -ne $view.plan -or $null -ne $view.fills -or
            $json -match 'hidden' -or $json -notmatch 'Z"') { throw 'Invalid failure report' }
    }
    foreach ($name in '.view.pending','.view.interrupted.pending') {
        $pendingFile = Join-Path $Directory $name
        [IO.File]::WriteAllText($pendingFile,'preserve')
        Assert-RC1Refused { Invoke-RC1Monitor }
        if ([IO.File]::ReadAllText($target) -cne $json -or [IO.File]::ReadAllText($pendingFile) -cne 'preserve') {
            throw 'Unrecognized file changed'
        }
        [IO.File]::Delete($pendingFile)
    }
} finally {
    [IO.File]::Delete($target)
    [IO.File]::Delete($pendingFile)
    [IO.Directory]::Delete($Directory,$false)
}
Write-Output 'Dependency checks, private access, atomic replace, missing report and interrupted write checks passed'
