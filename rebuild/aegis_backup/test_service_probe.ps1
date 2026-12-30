#requires -Version 5.1
# Synthetic token, ACL and SMB evidence. Never start tasks, connect, or touch user profiles.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\smb.ps1"
. "$PSScriptRoot\service_probe.ps1"

function Assert-Result([bool]$Condition) {
    if (!$Condition) { throw "Service probe regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Assert-Refusal([scriptblock]$Test) {
    try { & $Test } catch { return }
    throw 'Guard did not reject invalid evidence'
}

$sid = 'S-1-5-21-101-202-303-1004'
$proof = @{
    sid=$sid; share='\\nas.invalid\home\AegisMaxBackup'; principal='a'*64
    name='aegis-20261229T214001Z-aaaaaaaaaaaaaaaa.aegis'; sha256='b'*64; bytes=123456
}
$identity = @{
    Sid=$sid; LocalSid=$sid; Name=([Environment]::MachineName+'\AegisSvc'); Admin=$false
    Batch=$true; Session=0; Profile='C:\Users\AegisSvc'; Local='C:\Users\AegisSvc\AppData\Local'
}

function Test-ProbeAcl {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $owner = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $reader = [Security.Principal.SecurityIdentifier]::new($sid)
    $acl.SetOwner($owner)
    foreach ($id in $owner,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
    }
    Assert-Refusal { Assert-AegisProbeAcl $acl $sid }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,'ReadAndExecute','Allow'))
    Assert-AegisProbeAcl $acl $sid
    $acl.SetOwner($reader)
    Assert-Refusal { Assert-AegisProbeAcl $acl $sid }
    $acl.SetOwner($owner)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,'Write','Allow'))
    Assert-Refusal { Assert-AegisProbeAcl $acl $sid }
}

$fixture = $identity
$share = $proof.share
$location = [IO.Path]::Combine($share,$proof.name)
$fail = ''
$calls = @{}
function Get-AegisProbeIdentity { return $fixture }
function Assert-AegisRegular($Path,$Directory) {
    Assert-Result ($Directory -and $Path.StartsWith($identity.Profile))
}
function Get-AegisMapping($Root) {
    $calls.mapping++
    Assert-Result ($Root -ceq '\\nas.invalid\home')
    if ($fail -eq 'connection') { throw 'Synthetic failure' }
}
function New-AegisMapping($Root) { Assert-Result ($Root -ceq '\\nas.invalid\home') }
function Resolve-AegisEndpoint($Site) {
    Assert-Result ($Site.Path -ceq $share)
    return $Site.Path
}
function Get-AegisSession($Site) {
    Assert-Result ($Site.Path -ceq $share)
    $calls.session++
    $pin = $proof.principal
    if ($fail -eq 'wrong' -or ($fail -eq 'changed' -and $calls.session -gt 1) -or
        ($fail -eq 'after' -and $calls.read)) { $pin = 'c'*64 }
    return @{Principal=$pin; Dialect='3.1.1'; Signed=$true; Encrypted=($fail -ne 'plaintext')}
}
function Assert-AegisReadback($Path,$Length,$Hash,$Site,$Session) {
    $calls.read++
    Assert-Result ($Path -ceq $location -and $Length -eq $proof.bytes -and $Hash -ceq $proof.sha256 -and
        $Site.Path -ceq $share -and $Session.Principal -ceq $proof.principal)
    if ($fail -eq 'digest') { throw 'Synthetic digest mismatch' }
}

function Test-Outcome($Expected,$Mappings,$Reads,[string]$Text=($proof | ConvertTo-Json -Compress)) {
    $calls = @{read=0; mapping=0; session=0}
    $actual = @(Invoke-AegisServiceProbe $Text)
    if ($actual.Count -ne 1 -or $actual[0] -ne $Expected -or $calls.mapping -ne $Mappings -or
        $calls.read -ne $Reads) { throw "Unexpected result $actual, expected $Expected" }
}

Test-ProbeAcl
Test-Outcome 0 1 1
foreach ($bad in @(@{sid='invalid'},@{share='\\nas.invalid\home\other'},@{share='\\..\home\AegisMaxBackup'},
        @{name='..\archive.aegis'},@{name=$proof.name.Replace('1229','0231')},@{principal='x'*64},
        @{sha256=''},@{sha256=@('b'*64)},@{bytes='123456'},@{bytes=24},@{bytes=17GB},@{extra='x'})) {
    $inputProof = $proof.Clone()
    foreach ($k in $bad.Keys) { $inputProof[$k] = $bad[$k] }
    Test-Outcome 31 0 0 ($inputProof | ConvertTo-Json -Compress)
}
Test-Outcome 31 0 0 ('{"bytes":123456,' + ($proof | ConvertTo-Json -Compress).Substring(1))
foreach ($wrong in @(@{Sid=$sid+'1'},@{LocalSid=$sid+'1'},@{Name='other\AegisSvc'},@{Admin=$true},
        @{Batch=$false},@{Session=1},@{Profile='C:\Users\TEMP'},@{Local='C:\Users\TEMP\AppData\Local'})) {
    $fixture = $identity.Clone()
    foreach ($k in $wrong.Keys) { $fixture[$k] = $wrong[$k] }
    Test-Outcome 32 0 0
}
$fixture = $identity
foreach ($fail in 'wrong','changed','connection','plaintext') { Test-Outcome 33 1 0 }
$fail = 'after'
Test-Outcome 33 1 1
$fail = 'digest'
Test-Outcome 34 1 1

# Removing either guard must make the corresponding regression fail.
Assert-Refusal {
    function Assert-AegisReadback {}
    Test-Outcome 34 1 1
}
Assert-Refusal {
    function Assert-AegisProbeIdentity {}
    $fixture = $identity.Clone()
    $fixture.Admin = $true
    Test-Outcome 32 0 0
}
Write-Output 'PASS Aegis service probe offline checks and identity/readback mutations'
