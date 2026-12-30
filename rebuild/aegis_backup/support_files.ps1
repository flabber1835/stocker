#requires -Version 5.1
# Called only by the elevated installer. No SMB or broker access here.
function Add-AegisAccess($Acl,$Id,$Rights,$Inherit='ContainerInherit, ObjectInherit',$Propagation='None') {
    $Acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        [Security.Principal.SecurityIdentifier]::new($Id),$Rights,$Inherit,$Propagation,'Allow'))
}

function New-AegisSupportAcl($Service,$Owner,$Kind) {
    $localSid='\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z'
    Assert-AegisSchedule ($Service -cmatch $localSid -and $Owner -cmatch $localSid -and
        $Service -cne $Owner -and $Kind -cin 'Application','State','Transfer','Inbox','Outbox')
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    foreach ($id in 'S-1-5-32-544','S-1-5-18') { Add-AegisAccess $acl $id FullControl }
    if ($Kind -cin 'State','Application') {
        Add-AegisAccess $acl $Service Modify
        if ($Kind -ceq 'State') { Add-AegisAccess $acl $Owner Modify }
    } else {
        foreach ($id in $Service,$Owner) { Add-AegisAccess $acl $id ReadAndExecute }
        if ($Kind -cne 'Transfer') {
            $writer=if ($Kind -ceq 'Inbox') { $Service } else { $Owner }
            Add-AegisAccess $acl $writer Write None
            Add-AegisAccess $acl $writer Modify 'ContainerInherit, ObjectInherit' InheritOnly
        }
    }
    return $acl
}

function Assert-AegisSupportFolder([string]$Path) {
    Assert-AegisSchedule ($Path -cmatch '\A[A-Za-z]:\\' -and [IO.Path]::GetFullPath($Path) -ceq $Path)
    $cursor=$Path.Substring(0,3)
    foreach ($part in $Path.Substring(3).Split([char]92)) {
        $cursor=[IO.Path]::Combine($cursor,$part)
        Assert-AegisRegular $cursor $true
    }
}

function Set-AegisSupportOwner([string]$Path) {
    # Elevated creates may be owned by the interactive user. The service's
    # private-file checks accept Administrators, SYSTEM and AegisSvc only.
    if (!$Path.StartsWith('C:\Users\AegisSvc\AppData\Local\',[StringComparison]::OrdinalIgnoreCase)) { return }
    $type=[Security.Principal.SecurityIdentifier]
    $admins='S-1-5-32-544'
    $acl=Get-Acl -LiteralPath $Path
    if ($acl.GetOwner($type).Value -cne $admins) {
        $acl.SetOwner([Security.Principal.SecurityIdentifier]::new($admins))
        Set-Acl -LiteralPath $Path -AclObject $acl
        Assert-AegisSchedule ((Get-Acl -LiteralPath $Path).GetOwner($type).Value -ceq $admins)
    }
}

function New-AegisSupportChild($Root,$Relative) {
    Assert-AegisSupportFolder $Root
    $path=$Root
    foreach ($part in $Relative.Split([char]92)) {
        if ($part -cnotin '.bin','.github' -or $path -cnotmatch '\\node_modules(?:\\[^\\]+)*\z') {
            Assert-AegisComponent $part
        }
        $path=[IO.Path]::Combine($path,$part)
        if (!(Test-Path -LiteralPath $path)) {
            $null=New-Item -Path $path -ItemType Directory -ErrorAction Stop
            Assert-AegisRegular $path $true
            Set-AegisSupportOwner $path
        } else { Assert-AegisRegular $path $true }
    }
}

function New-AegisSupportDirectory($Path,$Context,$Kind) {
    Assert-AegisSupportFolder ([IO.Path]::GetDirectoryName($Path))
    Assert-AegisSchedule (!(Test-Path -LiteralPath $Path))
    $acl=New-AegisSupportAcl $Context.sid $Context.owner $Kind
    $dir=[IO.DirectoryInfo]::new($Path)
    if ($PSVersionTable.PSVersion.Major -eq 5) { $dir.Create($acl) }
    else { [IO.FileSystemAclExtensions]::Create($dir,$acl) }
    Assert-AegisRegular $Path $true
    $actual=Get-Acl -LiteralPath $Path
    # Windows can set the auto-inherited metadata flag on a protected DACL.
    # Compare the owner and every ACE, ignoring only that metadata flag.
    Assert-AegisSchedule ($actual.AreAccessRulesProtected -and
        $actual.GetSecurityDescriptorSddlForm('Owner, Access').Replace('D:PAI(', 'D:P(') -ceq
        $acl.GetSecurityDescriptorSddlForm('Owner, Access'))
}

function Write-AegisSupportData($Path,[byte[]]$Bytes,[switch]$Refresh) {
    $parent=[IO.Path]::GetDirectoryName($Path)
    Assert-AegisSupportFolder $parent
    $replace=Test-Path -LiteralPath $Path
    if ($replace) {
        Assert-AegisRegular $Path $false
        Assert-AegisSchedule ([bool]$Refresh)
    }
    $tmp=Join-Path $parent ([guid]::NewGuid().ToString('N')+'.tmp')
    $handle=[IO.File]::Open($tmp,'CreateNew','Write','None')
    try {
        try { $handle.Write($Bytes,0,$Bytes.Length); $handle.Flush($true) } finally { $handle.Dispose() }
        if ($replace) {
            Assert-AegisRegular $Path $false
            [IO.File]::Replace($tmp,$Path,[NullString]::Value)
        } else { [IO.File]::Move($tmp,$Path) }
    } catch {
        # Never leave a failed replacement beside the stopped SQLite queue.
        if ([IO.File]::Exists($tmp)) {
            Assert-AegisSupportFolder $parent
            Assert-AegisRegular $tmp $false
            [IO.File]::Delete($tmp)
        }
        throw
    }
    Assert-AegisRegular $Path $false
    Set-AegisSupportOwner $Path
    $sha=[Security.Cryptography.SHA256]::Create()
    try {
        Assert-AegisSchedule ([BitConverter]::ToString($sha.ComputeHash($Bytes)) -ceq
            [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($Path))))
    } finally { $sha.Dispose() }
}

function Copy-AegisSupportData($From,$To,[switch]$Refresh) {
    Assert-AegisSupportFolder ([IO.Path]::GetDirectoryName($From))
    Assert-AegisRegular $From $false
    Assert-AegisSchedule ([IO.FileInfo]::new($From).Length -le 64MB)
    Write-AegisSupportData $To ([IO.File]::ReadAllBytes($From)) -Refresh:$Refresh
}

function Assert-AegisStagedCopy($From,$To,$Sid) {
    Assert-AegisRegular $From $false
    Assert-AegisPrivate $From
    Assert-AegisRegular $To $false
    Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $To) $Sid
    $size=[IO.FileInfo]::new($From).Length
    Assert-AegisSchedule ($size -le 64MB)
    Assert-AegisReadback $To $size (Get-FileHash -LiteralPath $From).Hash.ToLowerInvariant()
}

function Copy-AegisDisplayPackage($From,$To) {
    Assert-AegisSupportFolder $From
    Assert-AegisPrivate $From
    Assert-AegisSchedule (!(Test-Path -LiteralPath $To))
    New-AegisSupportChild ([IO.Path]::GetDirectoryName($To)) ([IO.Path]::GetFileName($To))
    foreach ($item in (Get-ChildItem -LiteralPath $From -Force)) {
        $dest=Join-Path $To $item.Name
        if ($item.PSIsContainer) { Copy-AegisDisplayPackage $item.FullName $dest }
        else {
            Assert-AegisRegular $item.FullName $false
            Assert-AegisPrivate $item.FullName
            Copy-AegisSupportData $item.FullName $dest
        }
    }
}

function Assert-AegisStagedDisplay($From,$To,$Sid) {
    Assert-AegisSupportFolder $From
    Assert-AegisPrivate $From
    Assert-AegisSupportFolder $To
    Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $To) $Sid
    $source=@(Get-ChildItem -LiteralPath $From -Force)
    Assert-AegisSchedule (@(Get-ChildItem -LiteralPath $To -Force).Count -eq $source.Count)
    foreach ($item in $source) {
        $dest=Join-Path $To $item.Name
        if ($item.PSIsContainer) { Assert-AegisStagedDisplay $item.FullName $dest $Sid }
        else { Assert-AegisStagedCopy $item.FullName $dest $Sid }
    }
}

function ConvertTo-AegisServiceView([string]$Config,$From,$To) {
    $suffix='\AegisMax\state\view.json'
    $old=$From+$suffix
    Assert-AegisSchedule ([regex]::Matches($Config,[regex]::Escape($old)).Count -eq 1 -and
        [regex]::Matches($Config,'(?im)^[ \t]*(?:export[ \t]+)?STOCKER_MOBILE_VIEW[ \t]*=').Count -eq 1 -and
        $Config -cmatch ('(?m)^STOCKER_MOBILE_VIEW=([''"]?)' + [regex]::Escape($old) + '\1\r?$'))
    return $Config.Replace($old,($To+$suffix))
}

function Get-AegisSupportCodeRoot { return $PSScriptRoot }

function Get-AegisSupportPrograms($Build) {
    Assert-AegisSchedule ($Build -cmatch '\A[a-f0-9]{40}\z')
    $root=Get-AegisSupportCodeRoot
    return @(
        @{source=$root;target="AegisMaxBackup\app-$Build\rebuild\aegis_backup"
            files=@('backup.ps1','bridge.ps1','smb.ps1','split_smb.ps1','service_probe.ps1',
                'publish.ps1','support_check.ps1','support_route.mjs')},
        @{source=(Join-Path ([IO.Path]::GetDirectoryName($root)) 'aegis_watch');target="AegisMaxWatch\app-$Build"
            files=@('watch.mjs','network.mjs','backups.mjs')}
    )
}

function Get-AegisSupportSettings($Context) {
    $from=$Context.local
    $to=$Context.service
    $envPath='AegisMax\display.env'
    Assert-AegisTaskFile $from $envPath
    $data=ConvertTo-AegisServiceView ([IO.File]::ReadAllText("$from\$envPath")) $from $to
    $binding=[ordered]@{share=$Context.proof.share;principal=$Context.proof.principal} | ConvertTo-Json -Compress
    return @{
        'AegisMax\display.env'=[Text.Encoding]::UTF8.GetBytes($data)
        'AegisMaxBackup\destination.json'=[Text.Encoding]::UTF8.GetBytes($binding)
    }
}

function Assert-AegisStagedFiles($Context) {
    $from=$Context.local
    $to=$Context.service
    $sid=$Context.sid
    Assert-AegisSchedule ($Context.display -cmatch '\Aapp-[a-f0-9]{40}\z')
    foreach ($group in (Get-AegisSupportPrograms $Context.build)) {
        $source=$group.source
        $target="$to\$($group.target)"
        Assert-AegisSupportFolder $source
        Assert-AegisSupportFolder $target
        Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $target) $sid
        Assert-AegisSchedule (@(Get-ChildItem -LiteralPath $target -Force).Count -eq $group.files.Count)
        foreach ($file in $group.files) { Assert-AegisStagedCopy "$source\$file" "$target\$file" $sid }
    }
    $display="AegisMax\$($Context.display)"
    Assert-AegisStagedDisplay "$from\$display" "$to\$display" $sid
    foreach ($leaf in 'AegisMax\push\sender.env','AegisMaxWatch\settings.json') {
        Assert-AegisTaskFile $from $leaf
        Assert-AegisSupportFolder ([IO.Path]::GetDirectoryName("$to\$leaf"))
        Assert-AegisStagedCopy "$from\$leaf" "$to\$leaf" $sid
    }
    $settings=Get-AegisSupportSettings $Context
    foreach ($leaf in $settings.Keys) {
        $file="$to\$leaf"
        Assert-AegisSupportFolder ([IO.Path]::GetDirectoryName($file))
        Assert-AegisRegular $file $false
        Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $file) $sid
        $reader=[IO.MemoryStream]::new($settings[$leaf])
        try { Assert-AegisReadback $file $reader.Length (Get-AegisHash $reader) }
        finally { $reader.Dispose() }
    }
}

function Get-AegisSupportUser($Root) {
    if ($Root -ieq 'C:\Users\AegisSvc\AppData\Local') {
        $user=[Security.Principal.NTAccount]::new([Environment]::MachineName,'AegisSvc')
        return $user.Translate([Security.Principal.SecurityIdentifier]).Value
    }
    return [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
}

function Assert-AegisSupportPrivacy($Acl,$User) {
    $type=[Security.Principal.SecurityIdentifier]
    $allowed=@('S-1-5-18','S-1-5-32-544',$User)
    Assert-AegisSchedule ($Acl.GetOwner($type).Value -cin $allowed)
    $seen=$false
    foreach ($rule in $Acl.GetAccessRules($true,$true,$type)) {
        if ($rule.AccessControlType -eq 'Allow') {
            Assert-AegisSchedule ($rule.IdentityReference.Value -cin $allowed)
            if ($rule.IdentityReference.Value -ceq $User) { $seen=$true }
        }
    }
    Assert-AegisSchedule $seen
}

function Read-AegisSupportRecord($Path,$User,[bool]$Watch) {
    Assert-AegisRegular $Path $false
    Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $Path) $User
    Assert-AegisSchedule ([IO.FileInfo]::new($Path).Length -le 4096)
    $bytes=[IO.File]::ReadAllBytes($Path)
    $text=[Text.Encoding]::UTF8.GetString($bytes)
    $row=$text | ConvertFrom-Json
    if ($Watch) {
        foreach ($n in $row.lastHeartbeat,$row.checkedAt) {
            Assert-AegisSchedule (($n -is [long] -or $n -is [int]) -and $n -ge 0)
        }
        Assert-AegisSchedule ($row.lastHeartbeat -le $row.checkedAt)
        foreach ($slot in 'morning','evening') {
            $ack=$row.$slot
            if ($null -ne $ack) {
                Assert-AegisSchedule (($ack.start -is [long] -or $ack.start -is [int]) -and
                    $ack.start -gt 0 -and $ack.start -le $row.checkedAt -and $ack.outcome -cin 'fail','success')
            }
        }
        $stamp=$row.checkedAt
    } else {
        # Read the UTC token as written. PowerShell Core may coerce JSON dates.
        $match=[regex]::Match($text,'"utc":"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{7}Z)"')
        Assert-AegisSchedule ($match.Success -and [regex]::Matches($text,'"utc"\s*:').Count -eq 1)
        $stamp=[DateTimeOffset]::Parse($match.Groups[1].Value,[Globalization.CultureInfo]::InvariantCulture)
    }
    return @{row=$row;stamp=$stamp;bytes=$bytes}
}

function Copy-AegisSupportRecords($From,$To) {
    $history='AegisMaxBackup\receipts'
    $sourceUser=Get-AegisSupportUser $From
    $targetUser=Get-AegisSupportUser $To
    foreach ($root in $From,$To) {
        $user=Get-AegisSupportUser $root
        foreach ($dir in $history,'AegisMaxBackup','AegisMaxWatch\state') {
            Assert-AegisSupportFolder "$root\$dir"
            Assert-AegisSupportPrivacy (Get-Acl -LiteralPath "$root\$dir") $user
        }
        $settings="$root\AegisMaxWatch\settings.json"
        Assert-AegisRegular $settings $false
        Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $settings) $user
    }
    # A different event origin or installation time would invalidate these acknowledgements.
    Assert-AegisSchedule ((Get-FileHash -LiteralPath "$From\AegisMaxWatch\settings.json").Hash -ceq
        (Get-FileHash -LiteralPath "$To\AegisMaxWatch\settings.json").Hash)
    $pending=@{}
    foreach ($leaf in 'AegisMaxBackup\status.json','AegisMaxWatch\state\report.json') {
        $target="$To\$leaf"
        $watch=$leaf.EndsWith('report.json')
        $next=Read-AegisSupportRecord "$From\$leaf" $sourceUser $watch
        if (Test-Path -LiteralPath $target) {
            $old=Read-AegisSupportRecord $target $targetUser $watch
            Assert-AegisSchedule ($next.stamp -ge $old.stamp)
            if ($next.stamp -eq $old.stamp) {
                Assert-AegisSchedule ([Linq.Enumerable]::SequenceEqual($next.bytes,$old.bytes))
                continue
            }
            if ($watch) {
                Assert-AegisSchedule ($next.row.lastHeartbeat -ge $old.row.lastHeartbeat)
                foreach ($slot in 'morning','evening') {
                    $before=$old.row.$slot
                    $after=$next.row.$slot
                    if ($before) {
                        Assert-AegisSchedule ($after -and ($after.start -gt $before.start -or
                            ($after.start -eq $before.start -and $after.outcome -ceq $before.outcome)))
                    }
                }
            }
        }
        $pending[$target]=$next.bytes
    }
    foreach ($item in (Get-ChildItem -LiteralPath "$From\$history" -Force)) {
        Assert-AegisSchedule ($item.Name -cmatch '\A[a-zA-Z0-9.-]+\.json\z')
        Assert-AegisRegular $item.FullName $false
        Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $item.FullName) $sourceUser
        $file="$To\$history\$($item.Name)"
        if (Test-Path -LiteralPath $file) {
            Assert-AegisRegular $file $false
            Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $file) $targetUser
            Assert-AegisSchedule ((Get-FileHash -LiteralPath $file).Hash -ceq (Get-FileHash -LiteralPath $item.FullName).Hash)
        } else { Copy-AegisSupportData $item.FullName $file }
    }
    foreach ($file in $pending.Keys) { Write-AegisSupportData $file $pending[$file] -Refresh }
}

function Copy-AegisStoppedQueue($From,$To) {
    $folder='AegisMax\push\queue'
    foreach ($root in $From,$To) {
        $user=Get-AegisSupportUser $root
        Assert-AegisSupportFolder "$root\$folder"
        Assert-AegisSupportPrivacy (Get-Acl -LiteralPath "$root\$folder") $user
        foreach ($file in (Get-ChildItem -LiteralPath "$root\$folder" -Force)) {
            Assert-AegisSchedule ($file.Name -ceq 'aegis.sqlite')
            Assert-AegisRegular $file.FullName $false
            Assert-AegisSupportPrivacy (Get-Acl -LiteralPath $file.FullName) $user
        }
    }
    $src="$From\$folder\aegis.sqlite"
    $dst="$To\$folder\aegis.sqlite"
    Assert-AegisRegular $src $false
    $stream=[IO.File]::Open($src,'Open','Read','None')
    try {
        Assert-AegisSchedule ($stream.Length -gt 0 -and $stream.Length -le 64MB)
        $stamp=[IO.File]::GetLastWriteTimeUtc($src)
        $exists=Test-Path -LiteralPath $dst
        if ($exists) {
            $old=[IO.File]::GetLastWriteTimeUtc($dst)
            Assert-AegisSchedule ($stamp -ge $old)
            if ($stamp -eq $old) {
                Assert-AegisReadback $dst $stream.Length (Get-AegisHash $stream)
                return
            }
        }
        $copy=[IO.MemoryStream]::new()
        try {
            Copy-AegisBytes $stream $copy $stream.Length
            Write-AegisSupportData $dst $copy.ToArray() -Refresh:$exists
        } finally { $copy.Dispose() }
        [IO.File]::SetLastWriteTimeUtc($dst,$stamp)
        Assert-AegisSchedule ([IO.File]::GetLastWriteTimeUtc($dst) -eq $stamp)
    } finally { $stream.Dispose() }
}

function Initialize-AegisSupportStorage($Context) {
    $to=$Context.service
    $from=$Context.local
    $transfer=Get-AegisTransferRoot
    Assert-AegisSchedule ($to -ieq 'C:\Users\AegisSvc\AppData\Local' -and $from -ine $to)
    foreach ($base in 'C:\Users','C:\Users\AegisSvc','C:\Users\AegisSvc\AppData',$to,'C:\ProgramData') {
        Assert-AegisRegular $base $true
    }
    foreach ($root in "$to\AegisMax","$to\AegisMaxBackup","$to\AegisMaxWatch",$transfer) {
        Assert-AegisSchedule (!(Test-Path -LiteralPath $root))
    }
    New-AegisSupportDirectory $transfer $Context Transfer
    foreach ($leg in 'Inbox','Outbox') { New-AegisSupportDirectory "$transfer\$leg" $Context $leg }
    $ownerFile="$transfer\owner.txt"
    Write-AegisSupportData $ownerFile ([Text.Encoding]::ASCII.GetBytes($Context.owner))
    $acl=Get-Acl -LiteralPath $ownerFile
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    Set-Acl -LiteralPath $ownerFile -AclObject $acl
    foreach ($product in 'AegisMax','AegisMaxBackup','AegisMaxWatch') {
        New-AegisSupportDirectory "$to\$product" $Context Application
    }
    New-AegisSupportDirectory "$to\AegisMax\state" $Context State
    foreach ($dir in 'AegisMax\push\queue','AegisMaxWatch\state','AegisMaxBackup\stage','AegisMaxBackup\receipts') {
        New-AegisSupportChild $to $dir
    }
    foreach ($group in (Get-AegisSupportPrograms $Context.build)) {
        New-AegisSupportChild $to $group.target
        foreach ($file in $group.files) {
            Copy-AegisSupportData "$($group.source)\$file" "$to\$($group.target)\$file"
        }
    }
    $display="AegisMax\$($Context.display)"
    Copy-AegisDisplayPackage "$from\$display" "$to\$display"
    $settings=Get-AegisSupportSettings $Context
    foreach ($leaf in $settings.Keys) { Write-AegisSupportData "$to\$leaf" $settings[$leaf] }
    foreach ($leaf in 'AegisMax\push\sender.env','AegisMaxWatch\settings.json',
        'AegisMax\state\view.json','AegisMax\state\health.json') {
        Assert-AegisTaskFile $from $leaf
        Copy-AegisSupportData "$from\$leaf" "$to\$leaf"
    }
    Write-AegisSupportData "$to\AegisMaxBackup\operation.lock" ([byte[]]@())
    Copy-AegisSupportRecords $from $to
}
