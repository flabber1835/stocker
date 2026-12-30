#requires -Version 5.1
# Real private staging, local "NAS" under TemporaryRoot, simulated owner replies.
[CmdletBinding()]
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\bridge.ps1"

function Expect([bool]$Condition) {
    if (!$Condition) { throw "Bridge regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Expect-Blocked([scriptblock]$Body) {
    try { $null=& $Body } catch {
        if ($_.Exception.Message -cne 'Aegis backup transport check failed') { throw }
        return
    }
    throw "Unexpected bridge acceptance at line $($MyInvocation.ScriptLineNumber)"
}

function Test-Access {
    $svc='S-1-5-21-1-2-3-1002'
    $owner='S-1-5-21-1-2-3-1001'
    $admins='S-1-5-32-544'
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new($admins))
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($id in @($admins,'S-1-5-18',$svc,$owner)) {
        $rights=if ($id -in @($svc,$owner)) { 'ReadAndExecute' } else { 'FullControl' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($id),$rights,'ContainerInherit,ObjectInherit','None','Allow'))
    }
    Assert-AegisTransferAcl $acl $svc $owner '' $false
    Expect-Blocked { Assert-AegisTransferAcl $acl $svc $owner $svc $false }
    $sid=[Security.Principal.SecurityIdentifier]::new($svc)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'Write','None','None','Allow'))
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $sid,'Modify','ContainerInherit,ObjectInherit','InheritOnly','Allow'))
    Assert-AegisTransferAcl $acl $svc $owner $svc $false
    Expect-Blocked { Assert-AegisTransferAcl $acl $svc $owner $owner $false }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'Delete','None','None','Allow'))
    Expect-Blocked { Assert-AegisTransferAcl $acl $svc $owner $svc $false }
}

function Get-AegisTransferRoot { return $script:transfer }
function Assert-AegisTransferRoot {}
function Get-AegisLocalRoot { return $script:localRoot }
function Get-AegisQualificationRoot { return $script:qualification }
function Get-AegisProbeIdentity { return @{Local=$script:localRoot;Sid='S-1-5-21-1-2-3-1002'} }
function Assert-AegisProbeAcl($Acl,$Sid) { Expect ($Sid -ceq 'S-1-5-21-1-2-3-1002') }
function Assert-AegisProbeIdentity($Identity,$Sid) { Assert-AegisTransport ($Identity.Sid -ceq $Sid) }

function Test-BridgePin {
    $proof=@{share=$script:destination.share;principal=$script:destination.principal
        sid='S-1-5-21-1-2-3-1002';sha256='b'*64;name='aegis-20261229T210900Z-abcdef1234567890.aegis';bytes=100}
    $file="$script:qualification\proof.json"
    foreach ($key in 'share','principal','sid') {
        $bad=$proof.Clone()
        $bad[$key]=switch ($key) {
            'share' { '\\other.invalid\home\AegisMaxBackup' }
            'principal' { 'c'*64 }
            'sid' { 'S-1-5-21-1-2-3-1001' }
        }
        Write-AegisLocal $file $bad $true
        Expect-Blocked { Get-AegisBridgePin }
    }
    Write-AegisLocal $file $proof $true
    $pin=Get-AegisBridgePin
    Expect ($pin.principal -ceq $proof.principal -and $pin.share -ceq $proof.share)
}

function Connect-AegisDestination($Site) {
    Expect ($Site.Path -ceq $script:destination.share)
    if ($script:sim.fault -ceq 'wrong-owner') { return 'f'*64 }
    return $script:destination.principal
}
function Resolve-AegisEndpoint($Site) {
    Expect ($Site.Path -ceq $script:destination.share)
    return $script:remoteRoot
}
function Get-AegisSession($Site,$Handle=$null) {
    Expect ($Site.Path -ceq $script:destination.share -or $Site.Path.StartsWith("$script:remoteRoot\"))
    return [pscustomobject]@{Principal=$script:destination.principal;Dialect='3.1.1';Signed=$true;Encrypted=$true}
}

function New-Entry($Stage,$Area,$Label,$Text) {
    $bytes=[Text.Encoding]::ASCII.GetBytes($Text)
    $reader=[IO.MemoryStream]::new($bytes)
    try { $hash=Get-AegisHash $reader } finally { $reader.Dispose() }
    if (!$Label) { $Label="$hash.aegis" }
    [IO.File]::WriteAllBytes("$Stage\$($Area.Replace('/','\'))\$Label",$bytes)
    return @{area=$Area;name=$Label;sha256=$hash;bytes=$bytes.Length}
}

function New-Plan($Stage,$Fault,$Source) {
    $null=[IO.Directory]::CreateDirectory("$Stage\Shared")
    $manifest=New-Entry $Stage Shared '' ($script:header+'manifest')
    $files=@(
        New-Entry $Stage Shared 'aegis-archive.role' ('aegis-archive/1 shared'+[char]10)
        New-Entry $Stage Shared '' ($script:header+'epoch')
        $manifest
        New-Entry $Stage Shared "$($manifest.sha256).verified.json" '{"books":60}'
    )
    $plan=@{status='verified';trading_enabled=$false;attention=$false;close='2026-12-29';lineage='b'*64
        shared_sha256=$manifest.sha256;account_sha256=$null;source_sha256=$Source}
    if ($Fault -ceq 'market') { $plan.status='market'; $plan.attention=$true }
    else {
        $null=[IO.Directory]::CreateDirectory("$Stage\Accounts\PAPER")
        $frame=New-Entry $Stage 'Accounts/PAPER' '' ($script:header+'account')
        $files+=@(
            New-Entry $Stage 'Accounts/PAPER' 'aegis-archive.role' ('aegis-archive/1 private'+[char]10)
            $frame
            New-Entry $Stage 'Accounts/PAPER' "$Source.verified.json" '{"test":true}'
        )
        if ($Fault -ceq 'held') { $plan.status='attention'; $plan.attention=$true }
        $plan.account_sha256=$frame.sha256
        $plan.held_at_capture=$plan.attention
        $plan.stale_at_capture=$false
    }
    if ($Fault -ceq 'corrupt') { [IO.File]::WriteAllText("$Stage\Shared\$($files[1].name)",'?'*$files[1].bytes) }
    $plan.files=$files
    return $plan
}

# Only the poll loop calls this. Simulate the owner worker between two polls.
function Start-Sleep($Seconds) {
    $state=$script:sim
    $state.polls++
    Expect ($Seconds -eq 1 -and $state.polls -le 5)
    $out=$Exchange.outbox
    $inbox=$Exchange.inbox
    $id=$Exchange.id
    $fault=$state.fault
    $held=$fault -ceq 'held'
    $raw=[IO.File]::ReadAllText($Exchange.path)
    Expect ($raw -cmatch '\A\{"id":"[a-f0-9]{32}","started":[0-9]{10}\}\z' -and
        ($raw | ConvertFrom-Json).id -ceq $id -and [IO.Directory]::Exists($inbox))
    switch ($Leaf) {
        'sealed.json' {
            $null=[IO.Directory]::CreateDirectory($out)
            $state.seal=New-Entry $out '.' 'full.aegis' ($script:header+$id)
            $row=@{status='sealed';held=$held;lineage='b'*64;close='2026-12-29';sha256=$state.seal.sha256}
            if ($fault -ceq 'failure') { Write-AegisSignal $out 'failed.json' '{"status":"failed"}' }
        }
        'drill.json' {
            Expect ([IO.File]::ReadAllText("$inbox\full.ready") -ceq $id)
            Assert-AegisReadback "$inbox\full.aegis" $state.seal.bytes $state.seal.sha256
            $row=@{status='verified';held=$held;lineage='b'*64;close='2026-12-29';comparison='offline'
                observed='2026-12-30T16:20:51.123456+00:00';opening='2026-12-30';shadow='2026-12-29'
                trading_enabled=$false;newer_evidence=($fault -ceq 'newer');stale=$false}
            if ($fault -ceq 'market') { $row=@{status='failed'} }
        }
        'plan.json' {
            $row=New-Plan "$out\split" $fault $state.seal.sha256
            $state.plan=$row
        }
        'verified.json' {
            Expect ([IO.File]::ReadAllText("$inbox\split.ready") -ceq $id)
            foreach ($item in $state.plan.files) {
                Assert-AegisReadback "$inbox\split\$($item.area)\$($item.name)" $item.bytes $item.sha256
            }
            $row=@{status='verified';trading_enabled=$false;recovery_hold=$true;attention=$held}
            foreach ($key in 'source_sha256','lineage','account_sha256','shared_sha256','close') {
                $row[$key]=$state.plan[$key]
            }
            if ($fault -ceq 'unheld') { $row.recovery_hold=$false }
            if ($fault -ceq 'foreign') { $row.source_sha256='e'*64 }
        }
        '' {
            Expect ([IO.File]::ReadAllText("$inbox\done.ready") -ceq $id)
            [IO.Directory]::Move($out,"$out-complete")
            return
        }
        default { throw 'Unknown poll' }
    }
    Write-AegisSignal $out $Leaf ($row | ConvertTo-Json -Compress -Depth 5)
}

function Test-Exchange($Fault,$Status,$Phase,$Polls) {
    $script:sim=@{polls=0;fault=$Fault}
    $record=Invoke-AegisBridgeBackup
    if ($record.status -cne $Status -or $record.phase -cne $Phase -or $script:sim.polls -ne $Polls) {
        if ($Error.Count) { Write-Host $Error[0].Exception.Message $Error[0].ScriptStackTrace }
        throw "Unexpected result [$Fault] $($record.status) / $($record.phase) / $($script:sim.polls)"
    }
    if ($Fault -ceq 'overlap') {
        Expect ([IO.File]::ReadAllText("$script:transfer\Inbox\request.json") -ceq 'prior')
        return
    }
    Expect (![IO.File]::Exists("$script:transfer\Inbox\request.json"))
    if ($Polls -gt 1) {
        $receipt="$script:base\receipts\$($record.name)"
        Expect ([IO.File]::Exists("$receipt.split.json") -eq ($Polls -eq 5))
        Expect ([IO.File]::Exists("$receipt.market.json") -eq ($Fault -ceq 'market'))
        Assert-AegisReadback "$script:remoteRoot\$($record.name)" $record.bytes $record.sha256
    }
    if ($Polls -eq 5) {
        Expect (!$record.trading_enabled -and $record.split.recovery_hold -and
            $record.split.source_sha256 -ceq $record.sha256)
        $retained=if ($Fault -ceq 'expired') { 1 } else { 0 }
        Expect (@([IO.Directory]::EnumerateFileSystemEntries("$script:transfer\Inbox")).Count -eq $retained)
        Expect (@([IO.Directory]::EnumerateFileSystemEntries("$script:base\stage")).Count -eq 0)
    }
}

function Test-ExpiredRequest {
    $original=$script:transfer
    $id='a'*32
    $now=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $stamp=$now-7200
    $canonical='{"id":"'+$id+'","started":'+$stamp+'}'
    try {
        foreach ($fault in 'young','future','recent-file','missing','private-acl','occupied','duplicate',
                            'order','suffix','uppercase','extra','invalid','oversize','expired') {
            $script:transfer="$original\$fault"
            $inbox="$script:transfer\Inbox"
            $folder="$inbox\$id"
            $path="$inbox\request.json"
            $archive="$folder\expired.json"
            $out="$script:transfer\Outbox\$id"
            $null=[IO.Directory]::CreateDirectory($inbox)
            $null=[IO.Directory]::CreateDirectory($out)
            if ($fault -ceq 'private-acl') { New-AegisPrivateDirectory $folder }
            elseif ($fault -cne 'missing') { $null=[IO.Directory]::CreateDirectory($folder) }
            if ($fault -ceq 'occupied') { Write-AegisSignal $folder 'expired.json' 'prior evidence' }
            $text=switch ($fault) {
                'young' { $canonical.Replace("$stamp",($now-3500).ToString()) }
                'future' { $canonical.Replace("$stamp",($now+7200).ToString()) }
                'duplicate' { $canonical.Replace('{"id"','{"id":"other","id"') }
                'order' { '{"started":'+$stamp+',"id":"'+$id+'"}' }
                'suffix' { $canonical+[char]10 }
                'uppercase' { $canonical.Replace($id,$id.ToUpperInvariant()) }
                'extra' { $canonical.Replace('}',',"command":"unexpected"}') }
                'invalid' { $canonical.Replace($id,'..') }
                'oversize' { 'x'*257 }
                default { $canonical }
            }
            Write-AegisSignal $inbox 'request.json' $text
            # Elevated CI processes may create files as Administrators.
            # Model the standard publisher's ownership on the fixture only.
            $user=[Security.Principal.WindowsIdentity]::GetCurrent().User
            foreach ($item in $path,$folder) {
                if (Test-Path -LiteralPath $item) {
                    $acl=Get-Acl -LiteralPath $item
                    if ($acl.GetOwner($user.GetType()).Value -cne $user.Value) {
                        $acl.SetOwner($user)
                        Set-Acl -LiteralPath $item -AclObject $acl
                    }
                }
            }
            if ($fault -cne 'recent-file') { [IO.File]::SetLastWriteTimeUtc($path,[datetime]::UtcNow.AddHours(-2)) }
            if ($fault -ceq 'expired') {
                Write-AegisSignal $folder 'full.aegis' 'returned bytes'
                Write-AegisSignal $out 'sealed.json' 'previous seal'
                Test-Exchange expired verified complete 5
                Expect ([IO.File]::ReadAllText($archive) -ceq $text)
                Expect ([IO.File]::ReadAllText("$folder\full.aegis") -ceq 'returned bytes')
                Expect ([IO.File]::ReadAllText("$out\sealed.json") -ceq 'previous seal')
            } else {
                Expect-Blocked { Start-AegisExchange @{} }
                Expect ([IO.File]::ReadAllText($path) -ceq $text)
                if ($fault -ceq 'occupied') { Expect ([IO.File]::ReadAllText($archive) -ceq 'prior evidence') }
                else { Expect (![IO.File]::Exists($archive)) }
            }
        }
    } finally { $script:transfer=$original }
}

Test-Access
Expect-Blocked { Assert-AegisTime @{clock=@{Elapsed=@{TotalSeconds=2400}}} }
$parent=[IO.Path]::GetFullPath($TemporaryRoot)
Expect ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($parent) -and
    [IO.DriveInfo]::new($parent.Substring(0,3)).DriveType -eq 'Fixed')
$token='bridge-'+[guid]::NewGuid().ToString('N')
$root=[IO.Path]::Combine($parent,$token)
$script:localRoot="$root\local"
$script:remoteRoot="$root\remote"
$script:qualification="$root\proof"
$script:transfer="$root\transfer"
$script:destination=[pscustomobject]@{share='\\test.invalid\home\AegisMaxBackup';principal='a'*64}
$script:header='AEGIS-BACKUP/1'+[char]10+'synthetic frame '
Expect (!(Test-Path -LiteralPath $root))
New-AegisPrivateDirectory $root
try {
    foreach ($dir in @($localRoot,$remoteRoot,$qualification,$transfer,"$transfer\Inbox","$transfer\Outbox")) {
        New-AegisPrivateDirectory $dir
    }
    $script:base=Get-AegisStorage
    Write-AegisLocal "$base\destination.json" $destination
    Test-BridgePin
    Test-Exchange '' verified complete 5
    Test-Exchange held attention complete 5
    Test-ExpiredRequest
    Test-Exchange newer attention complete 2
    Test-Exchange wrong-owner failed connection 0
    Test-Exchange market failed blocked-drill 3
    Test-Exchange failure failed seal 1
    Test-Exchange corrupt failed split 3
    Test-Exchange unheld failed split 4
    Test-Exchange foreign failed split 4
    Write-AegisSignal "$transfer\Inbox" 'request.json' 'prior'
    Expect-Blocked { Assert-AegisRequest @{path="$transfer\Inbox\request.json";json='other'} }
    Test-Exchange overlap failed seal 0
} finally {
    $actual=(Get-Item -LiteralPath $root -Force).FullName
    Expect ($token -cmatch '\Abridge-[a-f0-9]{32}\z' -and $actual -ceq [IO.Path]::Combine($parent,$token))
    Assert-AegisRegular $actual $true
    Remove-Item -LiteralPath $actual -Recurse -Force
}
Write-Output 'Aegis offline bridge tests passed.'
