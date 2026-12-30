#requires -Version 5.1
# Qualification only. No arguments, writes, production jobs or success pings.
param()

function Assert-AegisProbeAcl($Acl, [string]$Sid) {
    $type = [Security.Principal.SecurityIdentifier]
    $admins = 'S-1-5-32-544'
    if ($Acl.GetOwner($type).Value -ne $admins) { throw 'Unexpected owner' }
    $seen = @{}
    foreach ($entry in $Acl.GetAccessRules($true,$true,$type)) {
        $id = $entry.IdentityReference.Value
        if ($entry.AccessControlType -ne 'Allow' -or $id -notin @($admins,'S-1-5-18',$Sid)) {
            throw 'Unexpected access'
        }
        if ($id -eq $Sid) {
            $allowed = [Security.AccessControl.FileSystemRights]'ReadAndExecute, Synchronize'
            if (($entry.FileSystemRights -band $allowed) -ne $entry.FileSystemRights) { throw 'Writable' }
        }
        if (!($entry.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) {
            $seen[$id] = $true
        }
    }
    if ($seen.Count -ne 3) { throw 'Missing access' }
}

function Get-AegisProbeText {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    foreach ($item in $PSScriptRoot,"$PSScriptRoot\service_probe.ps1","$PSScriptRoot\smb.ps1","$PSScriptRoot\proof.json") {
        $file = Get-Item -LiteralPath $item -Force
        if ($file.PSIsContainer -ne ($item -eq $PSScriptRoot) -or $file.LinkType -or
                ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Invalid item' }
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $item) $sid
    }
    if ($file.Length -gt 4096) { throw 'Unexpected size' }
    return [IO.File]::ReadAllText($file.FullName)
}

function ConvertFrom-AegisProbeText([string]$Text) {
    # The installer writes a single compact object. Reject duplicate keys and type coercion.
    $proof = $Text | ConvertFrom-Json
    Assert-AegisTransport ($Text.Trim().Equals(($proof | ConvertTo-Json -Compress)) -and
        @($proof.PSObject.Properties).Count -eq 6 -and $proof.sid -is [string] -and
        $proof.sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $proof.share -is [string] -and $proof.share -match '\A\\\\[^\\]+\\home\\AegisMaxBackup\z' -and
        $proof.principal -is [string] -and $proof.principal -cmatch '\A[a-f0-9]{64}\z' -and
        $proof.sha256 -is [string] -and $proof.sha256 -cmatch '\A[a-f0-9]{64}\z' -and
        $proof.name -is [string] -and $proof.name -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\.aegis\z' -and
        $proof.share.Length + $proof.name.Length -lt 248 -and
        ($proof.bytes -is [int] -or $proof.bytes -is [long]) -and $proof.bytes -ge 25 -and
        $proof.bytes -le (16GB+32MB+23))
    $null = [datetime]::ParseExact($proof.name.Substring(6,16),'yyyyMMddTHHmmssZ',[Globalization.CultureInfo]::InvariantCulture)
    return $proof
}

function Get-AegisProbeIdentity {
    $account = [Security.Principal.NTAccount]::new([Environment]::MachineName,'AegisSvc')
    $user = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($user)
    $admins = @(Microsoft.PowerShell.LocalAccounts\Get-LocalGroupMember -SID 'S-1-5-32-544')
    $profile = [Environment]::GetFolderPath('UserProfile')
    $local = [Environment]::GetFolderPath('LocalApplicationData')
    return @{
        Sid = $user.User.Value
        LocalSid = $account.Translate([Security.Principal.SecurityIdentifier]).Value
        Name = $user.Name
        Admin = ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -or
            $user.User.Value -in @($admins | ForEach-Object { $_.SID.Value }))
        Batch = ($user.IsAuthenticated -and 'S-1-5-3' -in $user.Groups.Value)
        Session = [Diagnostics.Process]::GetCurrentProcess().SessionId
        Profile = $profile
        Local = $local
    }
}

function Assert-AegisProbeIdentity($Identity, [string]$Sid) {
    Assert-AegisTransport ($Identity.Sid -ceq $Sid -and $Identity.LocalSid -ceq $Sid -and
        $Identity.Name -ieq ([Environment]::MachineName + '\AegisSvc') -and
        $Identity.Batch -and !$Identity.Admin -and $Identity.Session -eq 0 -and
        $Identity.Profile -ieq 'C:\Users\AegisSvc' -and $Identity.Local -ieq 'C:\Users\AegisSvc\AppData\Local')
    foreach ($dir in $Identity.Profile,"$($Identity.Profile)\AppData",$Identity.Local) {
        Assert-AegisRegular $dir $true
    }
}

function Invoke-AegisServiceProbe([string]$Text) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    $code = 31
    try {
        $proof = ConvertFrom-AegisProbeText $Text
        $site = Get-AegisEndpoint $proof.share
        $code = 32
        Assert-AegisProbeIdentity (Get-AegisProbeIdentity) $proof.sid
        $code = 33
        Assert-AegisTransport ((Connect-AegisDestination $site) -ceq $proof.principal)
        $session = Get-AegisSession $site
        Assert-AegisTransport ($session.Encrypted -and $session.Principal -ceq $proof.principal)
        $code = 34
        # Unlike the general transport's Probe operation, this only opens an existing file for reading.
        $archive = [IO.Path]::Combine($site.Path,$proof.name)
        Assert-AegisReadback $archive $proof.bytes $proof.sha256 $site $session
        $code = 33
        Assert-AegisSession $site $session
        return 0
    } catch { return $code }
}

if ($MyInvocation.InvocationName -ne '.') {
    $ErrorActionPreference = 'Stop'
    try {
        if ($args.Count -or $PSScriptRoot -ine 'C:\ProgramData\AegisMaxQualification') { exit 31 }
        $text = Get-AegisProbeText
        . "$PSScriptRoot\smb.ps1"
        exit (Invoke-AegisServiceProbe $text)
    } catch { exit 31 }
}
