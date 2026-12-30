#requires -Version 5.1
# Only the existing owner's Linux registration may capture or restore. The
# service never invokes wsl.exe. Reuse the Windows transport and receipt flow.
param()
if ($MyInvocation.InvocationName -ne '.' -and $args.Count) { exit 1 }
. "$PSScriptRoot\backup.ps1"
. "$PSScriptRoot\service_probe.ps1"

function Get-AegisQualificationRoot { return 'C:\ProgramData\AegisMaxQualification' }

function Get-AegisBridgePin {
    $identity=Get-AegisProbeIdentity
    $dir=Get-AegisQualificationRoot
    foreach ($path in $dir,"$dir\proof.json") {
        Assert-AegisRegular $path ($path -ceq $dir)
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $identity.Sid
    }
    Assert-AegisTransport ([IO.FileInfo]::new("$dir\proof.json").Length -le 4096)
    $proof=ConvertFrom-AegisProbeText ([IO.File]::ReadAllText("$dir\proof.json"))
    Assert-AegisProbeIdentity $identity $proof.sid
    $base=Join-Path $identity.Local 'AegisMaxBackup'
    foreach ($path in $base,"$base\destination.json") {
        Assert-AegisRegular $path ($path -ceq $base)
        Assert-AegisPrivate $path
    }
    Assert-AegisTransport ([IO.FileInfo]::new("$base\destination.json").Length -le 4096)
    $raw=[IO.File]::ReadAllText("$base\destination.json")
    $pin=$raw | ConvertFrom-Json
    Assert-AegisSplitKeys $pin @('share','principal')
    Assert-AegisTransport ($raw -ceq ($pin | ConvertTo-Json -Compress) -and
        $pin.share -is [string] -and $pin.share -ceq $proof.share -and
        $pin.principal -is [string] -and $pin.principal -ceq $proof.principal)
    return $pin
}

function Assert-AegisTransferAcl($Acl,[string]$Service,[string]$Owner,[string]$Writer,[bool]$File) {
    $type=[Security.Principal.SecurityIdentifier]
    $admins='S-1-5-32-544'
    Assert-AegisTransport ($Acl.GetOwner($type).Value -ceq $admins -and ($File -or $Acl.AreAccessRulesProtected))
    $seen=@{}
    foreach ($ace in $Acl.GetAccessRules($true,$true,$type)) {
        $id=$ace.IdentityReference.Value
        Assert-AegisTransport ($ace.AccessControlType -eq 'Allow' -and
            $id -cin @($admins,'S-1-5-18',$Service,$Owner) -and
            !($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::NoPropagateInherit))
        if (!$seen.ContainsKey($id)) { $seen[$id]=@(0,0,0) }
        if (!($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) {
            $seen[$id][0]=$seen[$id][0] -bor [int]$ace.FileSystemRights
        }
        foreach ($mask in 1,2) {
            if ([int]$ace.InheritanceFlags -band $mask) {
                $seen[$id][$mask]=$seen[$id][$mask] -bor [int]$ace.FileSystemRights
            }
        }
    }
    Assert-AegisTransport ($seen.Count -eq 4)
    foreach ($id in $seen.Keys) {
        $rights=if ($id -cin @($Service,$Owner)) { 'ReadAndExecute, Synchronize' } else { 'FullControl' }
        $here=[Security.AccessControl.FileSystemRights]$rights
        $child=$here
        if ($id -ceq $Writer) {
            $here=$here -bor [Security.AccessControl.FileSystemRights]::Write
            $child=[Security.AccessControl.FileSystemRights]'Modify, Synchronize'
        }
        Assert-AegisTransport ($seen[$id][0] -eq [int]$here -and
            ($File -or ($seen[$id][1] -eq [int]$child -and $seen[$id][2] -eq [int]$child)))
    }
}

function Get-AegisTransferRoot { return 'C:\ProgramData\AegisMaxTransfer53' }

function Assert-AegisTransferRoot {
    $root=Get-AegisTransferRoot
    $service=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $path="$root\owner.txt"
    Assert-AegisRegular 'C:\ProgramData' $true
    Assert-AegisRegular $root $true
    Assert-AegisRegular $path $false
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 128)
    $owner=[IO.File]::ReadAllText($path)
    Assert-AegisTransport ($owner -cmatch '\AS-1-5-21-(?:\d{1,10}-){3}\d{1,10}\z' -and $owner -cne $service)
    Assert-AegisTransferAcl (Get-Acl -LiteralPath $root) $service $owner '' $false
    Assert-AegisTransferAcl (Get-Acl -LiteralPath $path) $service $owner '' $true
    foreach ($leg in 'Inbox','Outbox') {
        $writer=if ($leg -ceq 'Inbox') { $service } else { $owner }
        Assert-AegisRegular "$root\$leg" $true
        Assert-AegisTransferAcl (Get-Acl -LiteralPath "$root\$leg") $service $owner $writer $false
    }
}

function Write-AegisSignal([string]$Folder,[string]$Leaf,[string]$Text) {
    Assert-AegisRegular $Folder $true
    $temp=Join-Path $Folder ([guid]::NewGuid().ToString('N')+'.tmp')
    $bytes=[Text.Encoding]::ASCII.GetBytes($Text)
    $stream=[IO.File]::Open($temp,'CreateNew','Write','None')
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    [IO.File]::Move($temp,"$Folder\$Leaf")
}

function Assert-AegisRequest($Exchange) {
    Assert-AegisRegular $Exchange.path $false
    Assert-AegisTransport ([IO.FileInfo]::new($Exchange.path).Length -eq $Exchange.json.Length -and
        [IO.File]::ReadAllText($Exchange.path) -ceq $Exchange.json)
}

function Assert-AegisTime($Exchange) {
    Assert-AegisTransport ($Exchange.clock.Elapsed.TotalSeconds -lt 2400)
}

function Remove-AegisRequest($Exchange) {
    if ($Exchange.requested) {
        Assert-AegisRequest $Exchange
        [IO.File]::Delete($Exchange.path)
        $Exchange.requested=$false
    }
}

function Wait-AegisResponse($Exchange,[string]$Leaf) {
    $dir=$Exchange.outbox
    while ($true) {
        Assert-AegisTime $Exchange
        Assert-AegisRequest $Exchange
        if (Test-Path -LiteralPath $dir) {
            try { Assert-AegisRegular $dir $true }
            catch [System.Management.Automation.ItemNotFoundException] {
                # Linux may have just removed this directory after done.ready.
                if (!$Leaf -and !(Test-Path -LiteralPath $dir)) { return }
                throw
            }
            Assert-AegisTransport (!(Test-Path -LiteralPath "$dir\failed.json"))
            $path="$dir\$Leaf"
            if ($Leaf -and (Test-Path -LiteralPath $path)) {
                Assert-AegisRegular $path $false
                $limit=if ($Leaf -ceq 'plan.json') { 8MB } else { 16KB }
                Assert-AegisTransport ([IO.FileInfo]::new($path).Length -lt $limit)
                $raw=[IO.File]::ReadAllText($path)
                # PowerShell 5.1 preserves the ISO observation as text. Request
                # the same behavior on newer test hosts with DateKind support.
                $options=@{}
                if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) {
                    $options.DateKind='String'
                }
                $value=$raw | ConvertFrom-Json @options
                Assert-AegisTransport ($value -is [pscustomobject] -and
                    ($value | ConvertTo-Json -Depth 8 -Compress) -ceq $raw)
                return $value
            }
        } elseif (!$Leaf) { return }
        Start-Sleep -Seconds 1
    }
}

function Copy-AegisExchangeFile([string]$From,[string]$To,[long]$Size,[string]$Hash) {
    Assert-AegisRegular $From $false
    Assert-AegisTransport ($Size -gt 0 -and $Size -le (16GB+32MB+23) -and $Hash -cmatch '\A[a-f0-9]{64}\z' -and
        [IO.DriveInfo]::new([IO.Path]::GetPathRoot($To)).AvailableFreeSpace -ge (10GB+$Size))
    $source=[IO.File]::OpenRead($From)
    try {
        Assert-AegisTransport ($source.Length -eq $Size)
        $output=[IO.File]::Open($To,'CreateNew','Write','None')
        try { Copy-AegisBytes $source $output $Size; $output.Flush($true) } finally { $output.Dispose() }
    } finally { $source.Dispose() }
    Assert-AegisReadback $To $Size $Hash
}

function Copy-AegisExchangeSplit($Exchange,[string]$From,[string]$To,[bool]$Returning) {
    $dirs=@(Get-AegisSplitDirectories $Exchange.plan)
    Assert-AegisTransport ($dirs[0] -ceq 'Shared')
    Assert-AegisRegular $From $true
    if ($Returning) {
        Assert-AegisSplitStage $From $Exchange.plan $dirs $false
        $null=New-Item -ItemType Directory -Path $To -ErrorAction Stop
    } else { Assert-AegisSplitStage $To $Exchange.plan $dirs $true }
    foreach ($dir in $dirs) {
        Assert-AegisRegular "$From\$dir" $true
        if ($Returning) { $null=New-Item -ItemType Directory -Path "$To\$dir" -ErrorAction Stop }
        else { New-AegisPrivateDirectory "$To\$dir" }
    }
    foreach ($file in $Exchange.plan.files) {
        Assert-AegisTime $Exchange
        $part=$file.area.Replace('/','\')+'\'+$file.name
        Copy-AegisExchangeFile "$From\$part" "$To\$part" $file.bytes $file.sha256
    }
    if (!$Returning) { Assert-AegisSplitStage $To $Exchange.plan $dirs $false }
}

function Get-AegisExchangePath([string]$Linux,[string]$Pattern) {
    $stage=Join-Path (Get-AegisStorage) 'stage'
    $leaf=[IO.Path]::GetFileName($Linux)
    $local=Join-Path $stage $leaf
    Assert-AegisTransport ($leaf -cmatch $Pattern -and $Linux -ceq (ConvertTo-AegisLinuxPath $local))
    return $local
}

function Assert-AegisInboxChild([string]$Path,[bool]$Directory) {
    Assert-AegisTransport (Test-Path -LiteralPath $Path)
    Assert-AegisRegular $Path $Directory
    # Both objects must still inherit solely from the checked Inbox boundary.
    $acl=Get-Acl -LiteralPath $Path -ErrorAction Stop
    $type=[Security.Principal.SecurityIdentifier]
    Assert-AegisTransport (!$acl.AreAccessRulesProtected -and
        $acl.GetOwner($type).Value -ceq [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -and
        $acl.GetAccessRules($true,$false,$type).Count -eq 0)
}

function Move-AegisExpiredRequest([string]$Inbox) {
    # Called under the publisher lock. Never reuse a prior id or infer success.
    $path="$Inbox\request.json"
    if (!(Test-Path -LiteralPath $path)) { return }
    Assert-AegisInboxChild $path $false
    $cutoff=[DateTimeOffset]::UtcNow.AddHours(-1)
    $file=[IO.FileInfo]::new($path)
    Assert-AegisTransport ($file.Length -le 256 -and $file.LastWriteTimeUtc -lt $cutoff.UtcDateTime)
    $raw=[Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($path))
    $match=[regex]::Match($raw,'\A\{"id":"([a-f0-9]{32})","started":([1-9][0-9]{9})\}\z')
    Assert-AegisTransport ($match.Success -and [long]$match.Groups[2].Value -lt $cutoff.ToUnixTimeSeconds())
    $prior="$Inbox\$($match.Groups[1].Value)"
    Assert-AegisInboxChild $prior $true
    $evidence="$prior\expired.json"
    Assert-AegisTransport (!(Test-Path -LiteralPath $evidence))
    Assert-AegisRequest @{path=$path;json=$raw}
    [IO.File]::Move($path,$evidence)
    Assert-AegisRequest @{path=$evidence;json=$raw}
}

function Start-AegisExchange($Exchange) {
    $root=Get-AegisTransferRoot
    Move-AegisExpiredRequest "$root\Inbox"
    $id=[guid]::NewGuid().ToString('N')
    $Exchange.id=$id
    $Exchange.path="$root\Inbox\request.json"
    $Exchange.inbox="$root\Inbox\$id"
    $Exchange.outbox="$root\Outbox\$id"
    Assert-AegisTransport (!(Test-Path -LiteralPath $Exchange.path) -and !(Test-Path -LiteralPath $Exchange.outbox))
    $null=New-Item -ItemType Directory -Path $Exchange.inbox -ErrorAction Stop
    $Exchange.json=[ordered]@{id=$id;started=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()} | ConvertTo-Json -Compress
    Write-AegisSignal "$root\Inbox" 'request.json' $Exchange.json
    $Exchange.requested=$true
}

function Complete-AegisExchange($Exchange) {
    $inbox=$Exchange.inbox
    Assert-AegisTime $Exchange
    Assert-AegisRequest $Exchange
    Write-AegisSignal $inbox 'done.ready' $Exchange.id
    Wait-AegisResponse $Exchange ''
    Remove-AegisRequest $Exchange
    # Clean only the generated names. An unexpected file prevents directory deletion.
    Assert-AegisRegular $inbox $true
    Assert-AegisRegular "$inbox\split" $true
    $dirs=@(Get-AegisSplitDirectories $Exchange.plan)
    foreach ($dir in $dirs) { Assert-AegisRegular "$inbox\split\$dir" $true }
    $files=foreach ($entry in $Exchange.plan.files) {
        $path="$inbox\split\$($entry.area.Replace('/','\'))\$($entry.name)"
        Assert-AegisReadback $path $entry.bytes $entry.sha256
        $path
    }
    Assert-AegisReadback "$inbox\full.aegis" $Exchange.size $Exchange.seal.sha256
    foreach ($phase in 'full','split','done') {
        $path="$inbox\$phase.ready"
        Assert-AegisRegular $path $false
        Assert-AegisTransport ([IO.FileInfo]::new($path).Length -eq 32 -and [IO.File]::ReadAllText($path) -ceq $Exchange.id)
        $files+=$path
    }
    foreach ($path in $files) { [IO.File]::Delete($path) }
    for ($i=$dirs.Count-1; $i -ge 0; $i--) { [IO.Directory]::Delete("$inbox\split\$($dirs[$i])") }
    [IO.Directory]::Delete("$inbox\split")
    [IO.File]::Delete("$inbox\full.aegis")
    [IO.Directory]::Delete($inbox)
    Assert-AegisTime $Exchange
}

# Override the one Linux entry point in this script scope. The surrounding backup
# runner still owns the operation lock, digest checks and all local receipts.
function Invoke-AegisWorker([string]$Script,[string[]]$Parameters) {
    $e=$aegisExchange
    Assert-AegisTime $e
    $action=$Parameters[0]
    if ($Script -ceq 'run.py' -and $action -ceq 'seal') {
        Assert-AegisTransport (!$e.requested -and $Parameters.Count -eq 2)
        $path=Get-AegisExchangePath $Parameters[1] '\Aaegis-\d{8}T\d{6}Z-[a-f0-9]{16}\.aegis\z'
        Start-AegisExchange $e
        $e.seal=Wait-AegisResponse $e 'sealed.json'
        Assert-AegisTransport ($e.seal.status -ceq 'sealed')
        $source="$($e.outbox)\full.aegis"
        $e.size=[IO.FileInfo]::new($source).Length
        Copy-AegisExchangeFile $source $path $e.size $e.seal.sha256
        Assert-AegisTime $e
        return $e.seal
    }
    Assert-AegisRequest $e
    if ($Script -ceq 'run.py' -and $action -ceq 'drill') {
        Assert-AegisTransport ($Parameters.Count -eq 3 -and $Parameters[2] -ceq $e.seal.sha256)
        $path=Get-AegisExchangePath $Parameters[1] '\Afetch-[a-f0-9]{32}\.aegis\z'
        Copy-AegisExchangeFile $path "$($e.inbox)\full.aegis" $e.size $e.seal.sha256
        Write-AegisSignal $e.inbox 'full.ready' $e.id
        $drill=Wait-AegisResponse $e 'drill.json'
        if ($drill.status -ceq 'failed') {
            $e.marketOnly=$true
            throw 'Invested drill failed'
        }
        return $drill
    }
    Assert-AegisTransport ($Script -ceq 'publish.py')
    $stage=Get-AegisExchangePath $Parameters[1] '\Ar5-[0-9a-f]{32}\z'
    if ($action -cin @('prepare','prepare-market')) {
        Assert-AegisTransport ($Parameters.Count -eq 5 -and ($action -ceq 'prepare-market') -eq $e.marketOnly -and
            $Parameters[3] -ceq $e.seal.sha256 -and $Parameters[4] -ceq $e.seal.lineage)
        $e.plan=Wait-AegisResponse $e 'plan.json'
        Copy-AegisExchangeSplit $e "$($e.outbox)\split" $stage $false
        Assert-AegisTime $e
        return $e.plan
    }
    Assert-AegisTransport ($action -ceq 'verify' -and $Parameters.Count -eq 6 -and
        $Parameters[2] -ceq $e.seal.sha256 -and $Parameters[3] -ceq $e.seal.lineage -and
        $Parameters[4] -ceq $e.plan.shared_sha256 -and $Parameters[5] -ceq $e.plan.account_sha256)
    Copy-AegisExchangeSplit $e $stage "$($e.inbox)\split" $true
    Write-AegisSignal $e.inbox 'split.ready' $e.id
    $result=Wait-AegisResponse $e 'verified.json'
    Assert-AegisTransport ($result.status -ceq 'verified' -and $result.trading_enabled -is [bool] -and
        !$result.trading_enabled -and $result.recovery_hold -is [bool] -and $result.recovery_hold -and
        $result.attention -is [bool] -and $result.attention -eq $e.plan.attention)
    foreach ($key in 'source_sha256','lineage','shared_sha256','account_sha256','close') {
        Assert-AegisTransport ($result.$key -is [string] -and $result.$key -ceq $e.plan.$key)
    }
    Complete-AegisExchange $e
    return $result
}

function Invoke-AegisBridgeBackup {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $aegisExchange=@{clock=[Diagnostics.Stopwatch]::StartNew();requested=$false;marketOnly=$false}
    Assert-AegisTransferRoot
    $base=Join-Path (Get-AegisLocalRoot) 'AegisMaxBackup'
    # Hold the service destination against replacement until the native runner exits.
    $binding=[IO.File]::Open("$base\destination.json",'Open','Read','Read')
    try {
        $pin=Get-AegisBridgePin
        return Invoke-AegisBackup 'Backup' $pin.share '' ''
    } finally {
        $binding.Dispose()
        Remove-AegisRequest $aegisExchange
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $result=Invoke-AegisBridgeBackup
        exit (Get-AegisExit $result.status)
    } catch { exit 1 }
}
