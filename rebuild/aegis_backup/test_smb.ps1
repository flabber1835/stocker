#requires -Version 5.1
# Native, offline regression tests. No UNC operations, credentials or Pester.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\smb.ps1"

function Confirm-Test([bool]$Condition) {
    if (!$Condition) { throw 'Incorrect transfer result' }
}

function Confirm-Refusal([scriptblock]$Case) {
    try { $null=& $Case } catch { return }
    throw 'Unexpected transfer acceptance'
}

$unc='\\nas.example\vault\Aegis Max'
$endpoint=Get-AegisEndpoint $unc
$login='nas\writer'
$record=@{Version=3; Size=116; Protocol=0x20000; Major=3; Minor=1; Revision=1; Flags=8}
$generation='aegis-20261229T234501Z-dabc394dd0daca4f.aegis'
$bad='a'*64

function Test-SignedOnly {
    $unsafe=$record.Clone()
    $unsafe.Flags=0x10
    Confirm-Refusal { Get-AegisProtection $unsafe $login }
}

function Test-Endpoint {
    Confirm-Test ($endpoint.Tree -ceq 'vault' -and $endpoint.Path -ceq $unc)
    Confirm-Test ((Get-AegisEndpoint '\\192.0.2.10\Aegis').Server -ceq '192.0.2.10')
    foreach ($value in @('','Z:\vault','C:\stage','\\nas','\\nas\','\\.\vault','\\?\UNC\nas\vault',
            '\\localhost\vault','\\127.0.0.1\vault','\\nas@SSL\vault','\\nas\C$','\\nas\Admin$',
            '\\nas\IPC$','\\nas\HIDDEN$','\\nas\\vault','\\nas\vault\..','\\nas\vault\.',
            '\\nas\vault\COM1.ext','\\nas\vault\A:B','\\nas\vault*','\\nas\vault\dir.',
            '\\nas\vault\abc ','\\nas\vault\','\\nas\vault/x',("\\nas\vault"+[char]10))) {
        Confirm-Refusal { Get-AegisEndpoint $value }
    }
    $protected=Get-AegisProtection $record $login
    Confirm-Test (!$protected.Signed -and $protected.Encrypted -and $protected.Dialect -ceq '3.1.1')
    $both=$record.Clone()
    $both.Flags=0x18
    $session=Get-AegisProtection $both $login
    Confirm-Test ($session.Encrypted -and $session.Signed -and $session.Principal -ceq $protected.Principal)
    Test-SignedOnly
    Confirm-Refusal { Get-AegisProtection $null $login }
    foreach ($principal in 'NAS\guest','guest@example.net','ANONYMOUS LOGON','NAS\',' ','') {
        Confirm-Refusal { Get-AegisProtection $record $principal }
    }
    foreach ($changes in @(@{Version=1},@{Size=16},@{Protocol=0x10000},@{Major=2},@{Flags=0x09},
            @{Flags=0x0a},@{Flags=0},@{Flags=4},@{Flags=0x20})) {
        $wrong=$record.Clone()
        foreach ($key in $changes.Keys) { $wrong[$key]=$changes[$key] }
        Confirm-Refusal { Get-AegisProtection $wrong $login }
    }
}

function Test-LocalHandles {
    Initialize-AegisHandle
    Initialize-AegisHandle
    $info=[type][AegisMax.BackupHandleV1+Info]
    Confirm-Test ([Runtime.InteropServices.Marshal]::SizeOf([type]$info) -eq 116)
    Confirm-Test ([Runtime.InteropServices.Marshal]::OffsetOf($info,'Flags').ToInt32() -eq 16)
    $dir=[AegisMax.BackupHandleV1]::Directory($localFolder)
    try {
        $item=[IO.File]::OpenRead($original)
        try {
            foreach ($fd in $dir,$item.SafeFileHandle) {
                Confirm-Test (!$fd.IsInvalid -and !$fd.IsClosed)
                $actual=[AegisMax.BackupHandleV1]::Protocol($fd)
                Confirm-Refusal { Get-AegisProtection $actual $login }
            }
            $local=[pscustomobject]@{Path=$localFolder}
            Confirm-Refusal { Get-AegisSession $local }
            Confirm-Refusal { Get-AegisSession $local $item.SafeFileHandle }
        } finally { $item.Dispose() }
    } finally { $dir.Dispose() }
}

function Test-Stage {
    # Test the real ACL policy on a synthetic descriptor without changing permissions on disk.
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl.SetOwner($sid)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','Allow'))
    function Get-Acl { return $acl }
    Assert-AegisPrivate 'private'
    $other=[Security.Principal.SecurityIdentifier]::new('S-1-1-0')
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($other,'Read','Allow'))
    Confirm-Refusal { Assert-AegisPrivate 'shared' }
    function Assert-AegisPrivate {}
    foreach ($path in @('\\nas\stage\a.aegis','a.aegis','C:\a.aegis','C:\stage\..\a.aegis','C:\stage\a.txt',
            'C:\stage\CON.aegis','C:\stage\a:copy.aegis','C:\stage\*.aegis','C:\stage\\a.aegis',
            "$env:USERPROFILE\generation.gpg")) {
        Confirm-Refusal { Assert-AegisStage $path $false }
    }
    Assert-AegisStage "$env:USERPROFILE\generation.aegis" $false
}

function Test-Envelope {
    # Synthetic framing only. The independent Linux drill checks the manifest.
    $data=$payload.Clone()
    $sample=[IO.MemoryStream]::new($data)
    try {
        Assert-AegisEnvelope $sample
        Confirm-Test ($sample.Position -eq 0)
        foreach ($offset in 0..14) {
            $sample.Position=0
            $data[$offset]=0
            Confirm-Refusal { Assert-AegisEnvelope $sample }
            $data[$offset]=$payload[$offset]
        }
        $sample.Position=0
        $sample.SetLength(25)
        Assert-AegisEnvelope $sample
        $sample.SetLength(24)
        Confirm-Refusal { Assert-AegisEnvelope $sample }
        # Simulate the upper bound without allocating a 16 GiB buffer.
        Add-Member -InputObject $sample -NotePropertyName Length -NotePropertyValue (16GB+32MB+23) -Force
        Assert-AegisEnvelope $sample
        $sample.Length++
        Confirm-Refusal { Assert-AegisEnvelope $sample }
    } finally { $sample.Dispose() }
}

function Test-Readback {
    Assert-AegisReadback $original $payload.Length $sha
    Confirm-Refusal { Assert-AegisReadback $original $payload.Length $bad }
    Confirm-Refusal { Assert-AegisReadback $original 1 $sha }
}

function Test-BufferedReadback {
    $file = [IO.Path]::Combine($localFolder,'sequential.aegis')
    $data = [byte[]]::new(2MB+19)
    $data[1MB]=93
    $data[-1]=7
    [IO.File]::WriteAllBytes($file,$data)
    $digest = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    $originalHashFunction = (Get-Command Get-AegisHash).ScriptBlock
    function Get-AegisHash($Stream) {
        Confirm-Test ($Stream -is [IO.BufferedStream])
        return & $originalHashFunction $Stream
    }
    Assert-AegisReadback $file $data.Length $digest
    $data[-1]=1
    [IO.File]::WriteAllBytes($file,$data)
    Confirm-Refusal { Assert-AegisReadback $file $data.Length $digest }
}

function Test-Length {
    foreach ($advertised in 255,257) {
        $reader=[IO.MemoryStream]::new($payload)
        $writer=[IO.MemoryStream]::new()
        try {
            Confirm-Refusal { Copy-AegisBytes $reader $writer $advertised }
            Confirm-Test ($writer.Length -eq [Math]::Min($advertised,$payload.Length))
        } finally { $reader.Dispose(); $writer.Dispose() }
    }
}

function Test-Transfer {
    # Only local temporary paths pass through to the filesystem.
    function Resolve-AegisEndpoint($Site) {
        Confirm-Test ($Site.Path -ceq $unc)
        return $remoteFolder
    }
    $handles=@{count=0}
    function Get-AegisSession($Site,$Handle) {
        Confirm-Test ($Site.Path -ceq $unc)
        if ($null -ne $Handle) {
            Confirm-Test (!$Handle.IsClosed -and !$Handle.IsInvalid)
            $handles.count++
        }
        return Get-AegisProtection $record $login
    }
    function Assert-AegisStage($Path) { Confirm-Test ([IO.Path]::GetDirectoryName($Path) -ceq $localFolder) }
    function Assert-AegisPrivate($Path) { Confirm-Test ([IO.Path]::GetDirectoryName($Path) -ceq $localFolder) }
    $before=[IO.Path]::Combine($remoteFolder,'aegis-20261228T000000Z-aaaaaaaaaaaaaaaa.aegis')
    [IO.File]::WriteAllText($before,'earlier')
    & {
        $record=$record.Clone()
        $record.Flags=0x10
        Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $generation $sha }
        Confirm-Test ([IO.Directory]::GetFiles($remoteFolder).Length -eq 1)
    }
    Confirm-Refusal { Invoke-AegisTransport 'Probe' $unc '' '' '' ('0'*64) }
    Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $generation $sha ('0'*64) }
    Confirm-Test ($handles.count -eq 0)
    $checked=Invoke-AegisTransport 'Probe' $unc '' '' ''
    Confirm-Test ($checked.encrypted -and !$checked.signed -and $checked.bytes -eq 0 -and
        !$checked.sha256 -and $handles.count -eq 3)
    Confirm-Test ([IO.Directory]::GetFiles($remoteFolder).Length -eq 1)
    Confirm-Refusal { Invoke-AegisTransport 'Probe' $unc $original $generation $sha }
    Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $generation $bad }
    foreach ($name in @('latest.aegis','..\archive.aegis','C:\a.aegis',$generation.ToUpperInvariant(),
            $generation.Replace('.aegis','.gpg'),
            $generation.Replace('1229','0231'),$generation.Replace('4501','6101'),($generation+'.partial'))) {
        Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $name $sha }
    }
    Confirm-Test ([IO.Directory]::GetFiles($remoteFolder).Length -eq 1)
    $result=Invoke-AegisTransport 'Publish' $unc $original $generation $sha.ToUpperInvariant()
    Confirm-Test ($handles.count -eq 6)
    Confirm-Test ($result.bytes -eq $payload.Length -and $result.name -ceq $generation -and $result.sha256 -ceq $sha)
    Confirm-Test (($result | ConvertTo-Json -Compress) -notmatch 'nas|owner|writer')
    Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $generation $sha }
    $fetched=Join-Path $localFolder 'new.aegis'
    Confirm-Refusal { Invoke-AegisTransport 'Fetch' $unc $fetched $generation $bad }
    Confirm-Test (![IO.File]::Exists($fetched))
    $result=Invoke-AegisTransport 'Fetch' $unc $fetched $generation $sha
    Confirm-Test ($handles.count -eq 8)
    Confirm-Test ($result.sha256 -ceq $sha -and (Get-FileHash -LiteralPath $fetched).Hash -eq $sha)
    Confirm-Refusal { Invoke-AegisTransport 'Fetch' $unc $fetched $generation $sha }
    Confirm-Test ([IO.File]::ReadAllText($before) -ceq 'earlier')
    # A matching digest cannot make a legacy packet into an Aegis archive.
    $old=[byte[]]::new(256)
    ([byte[]](0x8c,0x4d,5,9,2,3,8)).CopyTo($old,0)
    $old[79]=0xd4
    $legacy=Join-Path $localFolder 'renamed.aegis'
    [IO.File]::WriteAllBytes($legacy,$old)
    $digest=(Get-FileHash -LiteralPath $legacy).Hash.ToLowerInvariant()
    $label=$generation.Replace('1229','1227')
    Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $legacy $label $digest }
    $path=Join-Path $remoteFolder $label
    Confirm-Test (![IO.File]::Exists($path))
    [IO.File]::WriteAllBytes($path,$old)
    $target=Join-Path $localFolder 'rejected.aegis'
    Confirm-Refusal { Invoke-AegisTransport 'Fetch' $unc $target $label $digest }
    Confirm-Test (![IO.File]::Exists($target))
    Test-Faults
}

function Test-Faults {
    $check=(Get-Command Assert-AegisReadback).ScriptBlock
    $fakeSession=(Get-Command Get-AegisSession).ScriptBlock
    foreach ($fault in 'handle','partial','collision','session','published','probe') {
        $label='aegis-20261230T234501Z-'+[guid]::NewGuid().ToString('N')+'.aegis'
        $target=Join-Path $remoteFolder $label
        $state=@{changed=$false; path=''}
        function Get-AegisSession($Site,$Handle) {
            $value=& $fakeSession $Site $Handle
            if ($fault -eq 'handle' -and $null -ne $Handle) {
                $value.Encrypted=$false
                $state.changed=$true
            }
            if ($fault -eq 'session' -and $state.changed) { $value.Principal='other' }
            return $value
        }
        function Assert-AegisReadback($Path,$Length,$Hash,$Site,$Session) {
            if ($fault -eq 'collision') { [IO.File]::WriteAllText($target,'other writer') }
            if (($fault -eq 'partial' -and $Path.EndsWith('.partial')) -or
                ($fault -eq 'probe' -and $Path.EndsWith('.check')) -or
                ($fault -eq 'published' -and $Path -ceq $target)) {
                [IO.File]::WriteAllBytes($Path,[byte[]]::new($Length))
                $state.path=$Path
            }
            $state.changed=$true
            & $check $Path $Length $Hash $Site $Session
        }
        if ($fault -eq 'probe') {
            Confirm-Refusal { Invoke-AegisTransport 'Probe' $unc '' '' '' }
            Confirm-Test ([IO.File]::Exists($state.path))
        } else {
            Confirm-Refusal { Invoke-AegisTransport 'Publish' $unc $original $label $sha }
            Confirm-Test $state.changed
            if ($fault -eq 'handle') {
                $partial=@(Get-ChildItem -LiteralPath $remoteFolder -Filter '*.partial' -File)
                Confirm-Test ($partial.Count -eq 1 -and $partial[0].Length -eq 0)
            }
            if ($fault -eq 'collision') { Confirm-Test ([IO.File]::ReadAllText($target) -ceq 'other writer') }
            elseif ($fault -eq 'published') { Confirm-Test ($state.path -ceq $target) }
            else { Confirm-Test (![IO.File]::Exists($target)) }
        }
    }
}

function Test-Mutations {
    # Falsify the session, content and framing guards in separate child scopes.
    & {
        function Get-AegisProtection { return $true }
        Confirm-Refusal { Test-SignedOnly }
    }
    & {
        function Assert-AegisReadback {}
        Confirm-Refusal { Test-Readback }
    }
    & {
        function Assert-AegisEnvelope {}
        Confirm-Refusal { Test-Envelope }
    }
}

Test-Endpoint
Test-Stage
$payload=[byte[]]::new(256)
[Text.Encoding]::ASCII.GetBytes("AEGIS-BACKUP/1`n").CopyTo($payload,0)
Test-Envelope
Test-Length
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath())
Confirm-Test ($parent -match '^[A-Za-z]:\\' -and [IO.DriveInfo]::new($parent.Substring(0,3)).DriveType -eq 'Fixed')
$root=[IO.Path]::Combine($parent,'aegis-test-'+[guid]::NewGuid().ToString('N'))
$localFolder=Join-Path $root 'stage'
$remoteFolder=Join-Path $root 'fake'
$null=New-Item -ItemType Directory -Path $root
try {
    foreach ($folder in $localFolder,$remoteFolder) { $null=New-Item -ItemType Directory -Path $folder }
    $original=Join-Path $localFolder 'source.aegis'
    [IO.File]::WriteAllBytes($original,$payload)
    $sha=(Get-FileHash -LiteralPath $original).Hash.ToLowerInvariant()
    Test-LocalHandles
    Test-Readback
    Test-BufferedReadback
    Test-Transfer
    Test-Mutations
} finally {
    # Delete only regular files in the two self-created, non-linked temporary directories.
    Confirm-Test ([IO.Path]::GetFullPath($root).StartsWith($parent))
    Assert-AegisRegular $root $true
    foreach ($folder in $localFolder,$remoteFolder) {
        if (![IO.Directory]::Exists($folder)) { continue }
        Assert-AegisRegular $folder $true
        foreach ($item in [IO.Directory]::GetFiles($folder)) {
            Assert-AegisRegular $item $false
            [IO.File]::Delete($item)
        }
        [IO.Directory]::Delete($folder)
    }
    [IO.Directory]::Delete($root)
}
Write-Output 'PASS Aegis SMB offline checks and three in-memory mutations'
