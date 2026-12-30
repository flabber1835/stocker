#requires -Version 5.1
# One immutable archive, using the Windows task owner's authenticated SMB session.
[CmdletBinding(PositionalBinding=$false)]
param([string]$Mode, [string]$Share, [string]$File, [string]$Name, [string]$Digest)

function Assert-AegisTransport([bool]$Condition) {
    if (!$Condition) { throw 'Aegis backup transport check failed' }
}

function Assert-AegisComponent([string]$Part) {
    Assert-AegisTransport ($Part -cmatch '\A[A-Za-z0-9_-](?:[A-Za-z0-9 _.-]{0,126}[A-Za-z0-9_-])?\z' -and
        $Part -notmatch '\A(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]) *(?:\.|\z)')
}

function Get-AegisEndpoint([string]$Path) {
    Assert-AegisTransport ($Path.StartsWith('\\') -and $Path.Length -le 198)
    $parts=$Path.Substring(2).Split([char]92)
    Assert-AegisTransport ($parts.Count -ge 2)
    $server=$parts[0]
    foreach ($label in $server.Split([char]46)) {
        Assert-AegisTransport ($label -cmatch '\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\z')
    }
    Assert-AegisTransport ($server -notin @('localhost','wsl$','wsl.localhost',$env:COMPUTERNAME))
    if ($server -match '\A[0-9.]+\z') {
        $ip=[Net.IPAddress]::Parse($server)
        Assert-AegisTransport ($ip.ToString() -ceq $server -and ![Net.IPAddress]::IsLoopback($ip) -and $server -notmatch '^0\.')
    }
    foreach ($part in $parts[1..($parts.Count-1)]) { Assert-AegisComponent $part }
    return [pscustomobject]@{Server=$server; Tree=$parts[1]; Path=$Path}
}

function Assert-AegisRegular([string]$Path, [bool]$Directory) {
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    Assert-AegisTransport ($item.PSIsContainer -eq $Directory -and
        !($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -and !$item.LinkType)
}

function Resolve-AegisEndpoint($Site) {
    $root='\\'+$Site.Server+'\'+$Site.Tree
    # Establish the ordinary Windows connection before inspecting its negotiated properties.
    Assert-AegisTransport ([IO.Directory]::Exists($root+'\'))
    $cursor=$root
    foreach ($part in $Site.Path.Substring(2).Split([char]92) | Select-Object -Skip 2) {
        $cursor+='\'+$part
        Assert-AegisRegular $cursor $true
    }
    Assert-AegisTransport ($cursor -ceq $Site.Path)
    return $cursor
}

function Initialize-AegisHandle {
    if ('AegisMax.BackupHandleV1' -as [type]) { return }
    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace AegisMax {
    public static class BackupHandleV1 {
        // FILE_REMOTE_PROTOCOL_INFO. The unused protocol union occupies the tail.
        [StructLayout(LayoutKind.Sequential, Size=116)]
        public struct Info {
            public ushort Version, Size;
            public uint Protocol;
            public ushort Major, Minor, Revision, Reserved;
            public uint Flags;
        }

        [DllImport("kernel32.dll", ExactSpelling=true, CharSet=CharSet.Unicode)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern SafeFileHandle CreateFileW(string name, uint access, uint share,
            IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", ExactSpelling=true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern bool GetFileInformationByHandleEx(SafeFileHandle file, int kind,
            out Info info, uint size);

        [DllImport("mpr.dll", ExactSpelling=true, CharSet=CharSet.Unicode)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern uint WNetGetUserW(string root, StringBuilder user, ref uint size);

        public static SafeFileHandle Directory(string path) {
            // FILE_READ_ATTRIBUTES, OPEN_EXISTING, BACKUP_SEMANTICS and OPEN_REPARSE_POINT.
            SafeFileHandle handle = CreateFileW(path, 0x80, 7, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
            if (handle.IsInvalid) {
                handle.Dispose();
                throw new InvalidOperationException("Directory evidence unavailable");
            }
            return handle;
        }

        public static Info? Protocol(SafeFileHandle file) {
            Info info;
            // FileRemoteProtocolInfo is FILE_INFO_BY_HANDLE_CLASS 13.
            if (!GetFileInformationByHandleEx(file, 13, out info, 116)) return null;
            return info;
        }

        public static string Principal(string root) {
            uint size = 1024;
            StringBuilder user = new StringBuilder((int)size);
            if (String.IsNullOrEmpty(root) || WNetGetUserW(root, user, ref size) != 0)
                throw new InvalidOperationException("Connection identity unavailable");
            return user.ToString();
        }
    }
}
'@
}

function Get-AegisProtection($Info, [string]$User) {
    Assert-AegisTransport ($null -ne $Info -and $Info.Version -ge 2 -and $Info.Size -eq 116 -and
        $Info.Protocol -eq 0x20000 -and $Info.Major -ge 3 -and !($Info.Flags -band 3) -and
        ($Info.Flags -band 8) -ne 0)
    $account=($User.Split([char]92)[-1]).Trim()
    Assert-AegisTransport ($account -and $account -notmatch '\A(?:guest|anonymous|anonymous logon|system)(?:@|\z)')
    $dialect=$Info.Major,$Info.Minor,$Info.Revision -join '.'
    $id=[IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($User))
    try { $pin=Get-AegisHash $id } finally { $id.Dispose() }
    return [pscustomobject]@{Dialect=$dialect; Signed=[bool]($Info.Flags -band 0x10)
        Encrypted=[bool]($Info.Flags -band 8); Principal=$pin}
}

function Get-AegisSession($Site, $Handle=$null) {
    Initialize-AegisHandle
    $own=$null -eq $Handle
    if ($own) { $Handle=[AegisMax.BackupHandleV1]::Directory($Site.Path) }
    try {
        $info=[AegisMax.BackupHandleV1]::Protocol($Handle)
        Assert-AegisTransport ($null -ne $info -and $info.Protocol -eq 0x20000)
        $user=[AegisMax.BackupHandleV1]::Principal('\\'+$Site.Server+'\'+$Site.Tree)
        return Get-AegisProtection $info $user
    } finally { if ($own) { $Handle.Dispose() } }
}

function Get-AegisMapping([string]$Root) {
    try { return SmbShare\Get-SmbMapping -RemotePath $Root -ErrorAction Stop }
    catch {
        if ($_.FullyQualifiedErrorId -ne 'CmdletizationQuery_NotFound_RemotePath,Get-SmbMapping') { throw }
    }
}

function New-AegisMapping([string]$Root) {
    $null = SmbShare\New-SmbMapping -RemotePath $Root -Persistent $false -RequirePrivacy $true -RequireIntegrity $true -ErrorAction Stop
}

function Connect-AegisDestination($Site) {
    $root = '\\' + $Site.Server + '\' + $Site.Tree
    $entries = @(Get-AegisMapping $root)
    if ($entries.Count -eq 0) { New-AegisMapping $root }
    else { Assert-AegisTransport ($entries.Count -eq 1 -and $entries[0].RemotePath -ieq $root) }
    $null = Resolve-AegisEndpoint $Site
    return (Get-AegisSession $Site).Principal
}

function Assert-AegisSession($Site, $Prior, $Handle=$null) {
    $now=Get-AegisSession $Site $Handle
    Assert-AegisTransport ($now.Principal -ceq $Prior.Principal -and $now.Dialect -ceq $Prior.Dialect -and
        $now.Signed -eq $Prior.Signed -and $now.Encrypted -eq $Prior.Encrypted)
}

function Assert-AegisPrivate([string]$Path) {
    $sid=[Security.Principal.SecurityIdentifier]
    $owner=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $allowed=@($owner,'S-1-5-18','S-1-5-32-544')
    $acl=Get-Acl -LiteralPath $Path -ErrorAction Stop
    Assert-AegisTransport ($acl.GetOwner($sid).Value -in $allowed)
    $access=$false
    foreach ($rule in $acl.GetAccessRules($true,$true,$sid)) {
        if ($rule.AccessControlType -eq 'Allow') {
            Assert-AegisTransport ($rule.IdentityReference.Value -in $allowed)
            if ($rule.IdentityReference.Value -eq $owner) { $access=$true }
        }
    }
    Assert-AegisTransport $access
}

function Assert-AegisStage([string]$Path, [bool]$Publishing) {
    Assert-AegisTransport ($Path -cmatch '\A[A-Za-z]:\\.+\.aegis\z' -and $Path.Length -le 240)
    $parts=$Path.Substring(3).Split([char]92)
    Assert-AegisTransport ($parts.Count -ge 2)
    foreach ($part in $parts) { Assert-AegisComponent $part }
    $cursor=$Path.Substring(0,3)
    Assert-AegisTransport ([IO.DriveInfo]::new($cursor).DriveType -eq 'Fixed' -and
        [IO.Path]::GetFullPath($Path) -ceq $Path)
    foreach ($part in $parts[0..($parts.Count-2)]) {
        $cursor=[IO.Path]::Combine($cursor,$part)
        Assert-AegisRegular $cursor $true
    }
    Assert-AegisPrivate $cursor
    if ($Publishing) {
        Assert-AegisRegular $Path $false
        Assert-AegisPrivate $Path
    }
}

function Get-AegisHash([IO.Stream]$Stream) {
    $sha=[Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($Stream)).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Assert-AegisReadback([string]$Path, [long]$Length, [string]$Hash, $Site=$null, $Session=$null) {
    Assert-AegisRegular $Path $false
    $stream=[IO.File]::OpenRead($Path)
    try {
        if ($null -ne $Site) { Assert-AegisSession $Site $Session $stream.SafeFileHandle }
        Assert-AegisTransport ($stream.Length -eq $Length)
        # Windows PowerShell hashes in 4 KiB reads. Buffer only this open,
        # verified handle and discard the buffer before the next proof.
        $reader=[IO.BufferedStream]::new($stream,1MB)
        try {
            Assert-AegisTransport ((Get-AegisHash $reader) -ceq $Hash -and
                $reader.Position -eq $Length -and $stream.Length -eq $Length)
        } finally { $reader.Dispose() }
    } finally { $stream.Dispose() }
}

function Assert-AegisEnvelope([IO.Stream]$Stream) {
    # Keep the Linux framing bounds, including the index (at least []) and its length.
    $header=[Text.Encoding]::ASCII.GetBytes("AEGIS-BACKUP/1`n")
    Assert-AegisTransport ($Stream.Length -ge ($header.Length+2+8) -and
        $Stream.Length -le ($header.Length+16GB+32MB+8))
    foreach ($octet in $header) {
        Assert-AegisTransport ($Stream.ReadByte() -eq $octet)
    }
    $Stream.Position=0
}

function Invoke-AegisProbe([string]$Root, $Site, $Session) {
    $stem=[IO.Path]::Combine($Root,'aegis-probe-'+[guid]::NewGuid().ToString('N'))
    $path=$stem+'.tmp'
    $data=[guid]::NewGuid().ToByteArray()
    $source=[IO.MemoryStream]::new($data)
    try { $hash=Get-AegisHash $source } finally { $source.Dispose() }
    $output=[IO.File]::Open($path,'CreateNew','ReadWrite','None')
    try {
        try {
            Assert-AegisSession $Site $Session $output.SafeFileHandle
            $output.Write($data,0,$data.Length)
            $output.Flush($true)
        } finally { $output.Dispose() }
        Assert-AegisReadback $path $data.Length $hash $Site $Session
        [IO.File]::Move($path,$stem+'.check')
        $path=$stem+'.check'
    } finally {
        # Never delete a pre-existing, replaced or unverified object, even on an ambiguous rename.
        Assert-AegisSession $Site $Session
        Assert-AegisReadback $path $data.Length $hash $Site $Session
        [IO.File]::Delete($path)
    }
}

function Copy-AegisBytes([IO.Stream]$Source, [IO.Stream]$Output, [long]$Remaining) {
    $buffer=[byte[]]::new(1MB)
    while ($Remaining -gt 0) {
        $count=$Source.Read($buffer,0,[int][Math]::Min($Remaining,[long]$buffer.Length))
        Assert-AegisTransport ($count -gt 0)
        $Output.Write($buffer,0,$count)
        $Remaining-=$count
    }
    Assert-AegisTransport ($Source.ReadByte() -eq -1)
}

function Copy-AegisArchive([string]$From, [string]$To, [string]$Hash, [bool]$Publishing, $Site, $Session) {
    return Copy-AegisObject $From $To $Hash $Publishing $Site $Session
}

function Copy-AegisObject([string]$From, [string]$To, [string]$Hash, [bool]$Publishing, $Site, $Session,
                          [long]$ExpectedLength=0, [bool]$Metadata=$false) {
    Assert-AegisRegular $From $false
    Assert-AegisTransport (![IO.File]::Exists($To))
    $directory=[IO.Path]::GetDirectoryName($To)
    $partial=[IO.Path]::Combine($directory,'aegis-'+[guid]::NewGuid().ToString('N')+'.partial')
    $source=[IO.File]::OpenRead($From)
    try {
        if (!$Publishing) { Assert-AegisSession $Site $Session $source.SafeFileHandle }
        $length=$source.Length
        if ($ExpectedLength) { Assert-AegisTransport ($length -eq $ExpectedLength) }
        if ($Metadata) {
            # Only the split publisher's independently pinned small records skip archive framing.
            Assert-AegisTransport ($ExpectedLength -gt 0 -and $length -le 1MB -and
                $From -notmatch '\.aegis\z' -and $To -notmatch '\.aegis\z')
        } else { Assert-AegisEnvelope $source }
        if ($Publishing) {
            Assert-AegisTransport ((Get-AegisHash $source) -ceq $Hash)
            $source.Position=0
        } else {
            $drive=[IO.DriveInfo]::new([IO.Path]::GetPathRoot($To))
            Assert-AegisTransport ($drive.AvailableFreeSpace - 1GB -ge $length)
        }
        Assert-AegisSession $Site $Session
        $output=[IO.File]::Open($partial,'CreateNew','ReadWrite','None')
        try {
            if ($Publishing) { Assert-AegisSession $Site $Session $output.SafeFileHandle }
            Copy-AegisBytes $source $output $length
            $output.Flush($true)
        } finally { $output.Dispose() }
        Assert-AegisTransport ($source.Position -eq $length -and $source.Length -eq $length)
    } finally { $source.Dispose() }
    $destination=$null
    if ($Publishing) { $destination=$Site } else { Assert-AegisPrivate $partial }
    Assert-AegisReadback $partial $length $Hash $destination $Session
    Assert-AegisSession $Site $Session
    # File.Move with two arguments fails on an existing destination, even if it appeared during the copy.
    [IO.File]::Move($partial,$To)
    Assert-AegisReadback $To $length $Hash $destination $Session
    return $length
}

function Invoke-AegisTransport([string]$Action, [string]$Unc, [string]$Local, [string]$Remote,
                               [string]$Sha, [string]$ExpectedPrincipal='') {
    $site=Get-AegisEndpoint $Unc
    $publish=$Action -ceq 'Publish'
    if ($Action -ceq 'Probe') {
        Assert-AegisTransport (!$Local -and !$Remote -and !$Sha)
    } else {
        Assert-AegisTransport (($publish -or $Action -ceq 'Fetch') -and $Sha -cmatch '\A[A-Fa-f0-9]{64}\z' -and
            $Remote -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16,64}\.aegis\z' -and
            $Unc.Length+$Remote.Length -lt 248)
        $null=[datetime]::ParseExact($Remote.Substring(6,16),'yyyyMMddTHHmmssZ',[Globalization.CultureInfo]::InvariantCulture)
        $Sha=$Sha.ToLowerInvariant()
        Assert-AegisStage $Local $publish
    }
    $root=Resolve-AegisEndpoint $site
    $session=Get-AegisSession $site
    if ($ExpectedPrincipal) { Assert-AegisTransport ($session.Principal -ceq $ExpectedPrincipal) }
    $length=0
    if ($Action -ceq 'Probe') {
        Invoke-AegisProbe $root $site $session
    } else {
        $archive=[IO.Path]::Combine($root,$Remote)
        if ($publish) { $length=Copy-AegisArchive $Local $archive $Sha $true $site $session }
        else { $length=Copy-AegisArchive $archive $Local $Sha $false $site $session }
    }
    Assert-AegisSession $site $session
    return [pscustomobject]@{mode=$Action; name=$Remote; sha256=$Sha; bytes=$length
        dialect=$session.Dialect; signed=$session.Signed; encrypted=$session.Encrypted}
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    try {
        Invoke-AegisTransport $Mode $Share $File $Name $Digest | ConvertTo-Json -Compress
    } catch { throw 'Aegis backup transport failed. No acknowledgement.' }
}
