# Install under the current Windows user's private local profile, without elevation.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Cli,
    [Parameter(Mandatory)][string]$ReaderPython,
    [Parameter(Mandatory)][string]$Socket,
    [string]$Distribution = 'Ubuntu',
    [string]$ReaderUser = 'stocker-rc1'
)
$ErrorActionPreference = 'Stop'
$root = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ShadowSentinelAI'
$program = Join-Path $root 'program'
if (Test-Path -LiteralPath $root) { throw 'Existing journal installation. Refusing to replace it.' }
foreach ($exe in @($Python, $Cli)) {
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Missing local dependency' }
}
if ($ReaderPython -notmatch '^/[a-zA-Z0-9_./-]+/python$' -or $Socket -notmatch '^/[a-zA-Z0-9_./-]+/socket$') {
    throw 'Expected an absolute Linux Python path and planning socket directory'
}
$null = New-Item -ItemType Directory -Path $root
$acl = Get-Acl -LiteralPath $root
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User,
                   [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $sid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
}
Set-Acl -LiteralPath $root -AclObject $acl
$null = New-Item -ItemType Directory -Path $program
foreach ($name in @('forecast.py','reader.py','journal.py','register.ps1')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $program
}
@{
    python = (Resolve-Path -LiteralPath $Python).Path
    cli = (Resolve-Path -LiteralPath $Cli).Path
    reader_python = $ReaderPython
    socket = $Socket
    distribution = $Distribution
    reader_user = $ReaderUser
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $root 'settings.json') -Encoding UTF8
Write-Output $root
