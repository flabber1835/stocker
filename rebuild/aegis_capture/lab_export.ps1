#requires -Version 5.1
# Dot-source only in the authenticated launcher's separate inventory context.
function Get-RothLabInventoryPin { return '8fc85cdf3cdba749da954a03dff5956d0cf56ab387dd3e2299dd29cf73354889' }

function Confirm-RothLabInventory($Check) {
    $program=Get-RothCaptureProgram
    $private=Get-RothCapturePrivateRoot
    Assert-AegisTransport ((Get-RothCaptureTaskName) -ceq 'Aegis 5.65 Roth Identity Inventory' -and
        $Check.private.Equals($private,[StringComparison]::Ordinal) -and
        $Check.spinManifest.Equals((Get-RothInventoryPins).spin,[StringComparison]::Ordinal) -and
        $Check.spin.Equals($Check.spinManifest,[StringComparison]::Ordinal))
    Assert-RothReaderAccess $program $true $Check.sid
    foreach ($file in Get-ChildItem -LiteralPath $program -Force) {
        Assert-RothReaderAccess $file.FullName $false $Check.sid
    }
    # Read-RatePackage checks the exact release digest and every file. Never
    # import any code from the retained package or rerun its inventory.
    $old=Read-RatePackage $program (Get-RothLabInventoryPin) -Replay -Notices -Spin -Duplicate -Inventory
    Assert-AegisTransport ($old.build -ceq 'f5d457ef105ea9ec30be1e938ca2352e09c287c7' -and
        $old.run -cne $Check.run -and $old.boot -eq $Check.boot -and $old.latest -le $Check.latest -and
        ($old.modules|ConvertTo-Json -Compress).Equals(($Check.modules|ConvertTo-Json -Compress),[StringComparison]::Ordinal))
    foreach ($field in 'sid','engine','prior','ops','capture','claim','receipt','review','reviewRun','replay',
            'replayRun','diagnostic','diagnosticRun','paired','pairedRun','historicalSelection','notice',
            'noticeRun','noticeSelection','spin','spinRun','spinSelection','spinCompletion','result') {
        Assert-AegisTransport ($old.$field -is [string] -and $old.$field.Equals($Check[$field],[StringComparison]::Ordinal))
    }
    # An intervening backup can legitimately change the publication receipt.
    # Tie the old and current selections to their own verified writer slots.
    Assert-NoticesSlots $Check $Check.historicalSelection $old
    $original=$Check.Clone()
    $original.run=$old.run
    $original.private=$private
    $code=Read-RateResult $original
    Assert-AegisTransport ($code -is [string] -and
        $code.Equals('R565|23|00100000011000000001000000000000',[StringComparison]::Ordinal))
}

function Invoke-RothLabStep($Scheduler,$Check,$OwnerSid) {
    $labFolder=$Scheduler.GetFolder('\')
    $verifyLab={
        param($state)
        Assert-RothCaptureAbsent $labFolder
        Confirm-RothRateHost $labFolder $state
        Confirm-RothLabInventory $state
        Assert-RothCaptureAbsent $labFolder
        return $true
    }
    return Export-RothMarketLab $Check $OwnerSid $verifyLab
}

function Get-RothLabRoot($Check,$OwnerSid) {
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=[Security.Principal.WindowsPrincipal]::new($identity)
    Assert-AegisTransport ($PSVersionTable.PSVersion.Major -eq 5 -and
        $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -and
        $OwnerSid -is [string] -and $OwnerSid.Equals($identity.User.Value,[StringComparison]::Ordinal) -and
        $OwnerSid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and $OwnerSid -cne $Check.sid -and
        $Check.service.Equals('C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55',[StringComparison]::Ordinal) -and
        $Check.evidence.Equals('C:\Users\AegisSvc\AppData\Local\AegisMaxRoth533',[StringComparison]::Ordinal) -and
        [IO.DriveInfo]::new('C').DriveType -eq [IO.DriveType]::Fixed)
    foreach ($base in 'C:\ProgramData',$Check.service,$Check.evidence) {
        for ($dir=[IO.DirectoryInfo]::new($base); $dir.Parent; $dir=$dir.Parent) {
            Assert-AegisRegular $dir.FullName $true
        }
    }
    return 'C:\ProgramData\AegisMarketLab564'
}

# Windows may otherwise leave the interactive user as owner on elevated
# creates. Use explicit protected permissions on every file and directory.
function Get-RothLabAdmin { return [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544') }
function New-RothLabAccess($OwnerSid=$null,[switch]$File) {
    $acl=if ($File) { [Security.AccessControl.FileSecurity]::new() }
        else { [Security.AccessControl.DirectorySecurity]::new() }
    $admin=Get-RothLabAdmin
    $acl.SetOwner($admin)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($id in $admin,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
    }
    if ($OwnerSid) {
        $reader=[Security.Principal.SecurityIdentifier]::new($OwnerSid)
        $rights=if ($File) { 'Read' } else { 'ReadAndExecute' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,$rights,'Allow'))
    }
    return $acl
}

function New-RothLabWriter($Path) {
    return [IO.FileStream]::new($Path,[IO.FileMode]::CreateNew,[Security.AccessControl.FileSystemRights]::Write,
        [IO.FileShare]::None,65536,[IO.FileOptions]::None,(New-RothLabAccess -File))
}

function New-RothLabRoot($Root) {
    # Move an empty protected directory to reserve the final name exclusively.
    # A failed export stays private. Never reuse, erase or repair an old tree.
    Assert-AegisTransport (!(Test-Path -LiteralPath $Root -ErrorAction Stop))
    $empty=$Root+'.'+[guid]::NewGuid().ToString('N')
    $null=[IO.Directory]::CreateDirectory($empty,(New-RothLabAccess))
    Assert-AegisRegular $empty $true
    [IO.Directory]::Move($empty,$Root)
    Assert-AegisRegular $Root $true
    $acl=[IO.Directory]::GetAccessControl($Root)
    $sid=[Security.Principal.SecurityIdentifier]
    $admin=(Get-RothLabAdmin).Value
    $rules=$acl.GetAccessRules($true,$true,$sid)
    Assert-AegisTransport ($acl.AreAccessRulesProtected -and $acl.GetOwner($sid).Value -ceq $admin -and
        $rules.Count -eq 2 -and [IO.Directory]::GetFileSystemEntries($Root).Length -eq 0)
    foreach ($rule in $rules) {
        Assert-AegisTransport ($rule.IdentityReference.Value -cin $admin,'S-1-5-18' -and
            $rule.AccessControlType -eq 'Allow' -and $rule.FileSystemRights -eq 'FullControl' -and
            $rule.InheritanceFlags -eq 'None' -and $rule.PropagationFlags -eq 'None')
    }
}

function Grant-RothLabRead($Root,$OwnerSid,$Names) {
    # Never rely on retroactive ACL inheritance. Grant root traversal last.
    foreach ($name in $Names) {
        [IO.File]::SetAccessControl("$Root\shared\$name",(New-RothLabAccess $OwnerSid -File))
    }
    foreach ($name in 'current.json','review.json','review.bin','lab.json') {
        [IO.File]::SetAccessControl("$Root\$name",(New-RothLabAccess $OwnerSid -File))
    }
    [IO.Directory]::SetAccessControl("$Root\shared",(New-RothLabAccess $OwnerSid))
    [IO.Directory]::SetAccessControl($Root,(New-RothLabAccess $OwnerSid))
}

function Get-RothLabBinding($Check) {
    Assert-AegisTransport ($Check.duplicateProgram -ceq 'C:\ProgramData\AegisMaxRoth564' -and
        $Check.spin.Equals((Get-RothInventoryPins).spin,[StringComparison]::Ordinal) -and
        $Check.result.Equals('R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000',[StringComparison]::Ordinal) -and
        $Check.claim -cmatch '\A[0-9a-f]{32}\z' -and $Check.receipt -cmatch '\A[0-9a-f]{64}\z' -and
        $Check.engine -cmatch '\A[0-9a-f]{32}\z' -and $Check.boot -gt 0 -and $Check.writers -and
        $Check.latest -is [long] -and (Get-RothCaptureClock) -lt $Check.latest)
    $pair=$Check.anchor.Split([char[]]@('|'),3)
    Assert-AegisTransport ($pair.Length -eq 3 -and $pair[0].Length -le 1MB -and
        (Get-RateDigest ($pair[0]+'|'+$pair[1])).Equals($Check.selection,[StringComparison]::Ordinal))
    return Get-RateDigest (@($Check.service,$Check.evidence,$Check.sid,$Check.anchor,$Check.selection,
        $Check.claim,$Check.receipt,$Check.engine,$Check.boot,$Check.writers,$Check.latest,
        $Check.seed.close,$Check.seed.shared_sha256,$Check.seed.lineage) -join [char]0)
}

function Get-RothLabObjects($Raw,$Seed) {
    # The original compact selection is hash-bound. Avoid re-serializing
    # the fractional target through a different floating-point formatter.
    Assert-AegisTransport ($Raw -cmatch '\A[0-9A-Za-z_.:,{}"\[\]-]+\z')
    $row=$Raw|ConvertFrom-Json
    Assert-AegisSplitKeys $row @('objects','previous','result','source')
    $r=$row.result
    Assert-AegisSplitKeys $r @('books','close','deadline','lineage','next','recovery_hold','shared_sha256',
        'status','target','trading_enabled','voters')
    $key=$Seed.shared_sha256
    Assert-AegisTransport ($row.source -ceq 'seed' -and $null -eq $row.previous -and
        $row.objects -is [array] -and $row.objects.Count -ge 4 -and $row.objects.Count -le 5000 -and
        [regex]::Matches($Raw,':').Count -eq (15+3*$row.objects.Count) -and
        $r.books -is [int] -and $r.books -eq 63 -and $r.voters -is [int] -and $r.voters -eq 60 -and
        $r.close -ceq '2026-12-30' -and $r.close -ceq $Seed.close -and $r.next -ceq '2026-12-31' -and
        $r.shared_sha256 -cmatch '\A[0-9a-f]{64}\z' -and $r.shared_sha256 -ceq $key -and
        $r.lineage -cmatch '\A[0-9a-f]{64}\z' -and $r.lineage -ceq $Seed.lineage -and
        $r.status -ceq 'verified' -and $r.recovery_hold -is [bool] -and $r.recovery_hold -and
        $r.trading_enabled -is [bool] -and !$r.trading_enabled -and
        ($r.target -is [int] -or $r.target -is [double] -or $r.target -is [decimal]) -and
        $r.target -ge 0 -and $r.target -le 1 -and
        $r.deadline -is [long] -and [datetimeoffset]::FromUnixTimeMilliseconds($r.deadline).UtcDateTime.Date -eq
            [datetime]::new(2026,12,31))
    $objects=@{}
    $total=0L
    foreach ($item in $row.objects) {
        Assert-AegisSplitKeys $item @('name','sha','size')
        $name=$item.name
        Assert-AegisTransport ($name -is [string] -and !$objects.ContainsKey($name) -and
            $item.size -is [int] -and $item.size -gt 0 -and $item.size -le 384MB -and
            $item.sha -is [string] -and $item.sha -cmatch '\A[0-9a-f]{64}\z')
        $total+=$item.size
        Assert-AegisTransport ($total -le (2GB-64MB))
        if ($name -ceq 'aegis-archive.role') {
            Assert-AegisTransport ($item.sha -ceq (Get-RateDigest ('aegis-archive/1 shared'+[char]10)))
        } elseif ($name -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\.sha256\z') {
            $day=[datetime]::ParseExact($name.Substring(0,10),'yyyy-MM-dd',[cultureinfo]::InvariantCulture)
            Assert-AegisTransport ($day -le [datetime]::new(2026,12,30))
        } else {
            Assert-AegisTransport ($name -ceq ($item.sha+'.aegis') -or $name -ceq ($key+'.verified.json'))
        }
        $objects[$name]=$item
    }
    foreach ($name in 'aegis-archive.role','2026-12-30.sha256',"$key.aegis","$key.verified.json") {
        Assert-AegisTransport ($objects.ContainsKey($name))
    }
    return $objects
}

function Copy-RothLabMember($Source,$Target,$Digest,$Size,$Sid) {
    Assert-RothReaderPrivate $Source $false $Sid
    $stream=[IO.File]::Open($Source,'Open','Read','Read')
    try {
        Assert-AegisRegular $Source $false
        Assert-AegisTransport ($stream.Length -gt 0 -and $stream.Length -le 384MB -and
            $stream.Length -eq $Size -and (Get-AegisHash $stream) -ceq $Digest)
        $stream.Position=0
        $output=New-RothLabWriter $Target
        try { $stream.CopyTo($output); $output.Flush($true) } finally { $output.Dispose() }
    } finally { $stream.Dispose() }
}

function Confirm-RothLabCopy($Source,$Target,$Digest,$Size) {
    foreach ($path in $Source,$Target) {
        if (!$path) { continue }
        Assert-AegisRegular $path $false
        $stream=[IO.File]::Open($path,'Open','Read','Read')
        try { Assert-AegisTransport ($stream.Length -eq $Size -and (Get-AegisHash $stream) -ceq $Digest) }
        finally { $stream.Dispose() }
    }
}

function Export-RothMarketLab($Check,$OwnerSid,$Verify) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    Assert-AegisTransport ($args.Count -eq 0 -and $Check -is [hashtable] -and $Verify -is [scriptblock])
    $root=Get-RothLabRoot $Check $OwnerSid
    # First verification populates the selection, capture and historical
    # evidence pins on the fresh, never-dispatched context.
    $ok=& $Verify $Check
    Assert-AegisTransport ($ok -is [bool] -and $ok)
    $binding=Get-RothLabBinding $Check
    $service=$Check.service
    $evidence=$Check.evidence
    $sid=$Check.sid
    $current=$Check.anchor.Substring(0,$Check.anchor.IndexOf('|'))
    $objects=Get-RothLabObjects $current $Check.seed
    $raw=Read-CaptureText "$evidence\review.json" 4096 $sid
    $review=$raw|ConvertFrom-Json
    $selected=[ordered]@{close=$Check.seed.close;lineage=$Check.seed.lineage;shared_sha256=$Check.seed.shared_sha256}
    $expected=[ordered]@{sha256=$review.sha256;claim=$Check.claim
        report='Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate'
        held=$true;trading=$false;admitted=$false;selected=$selected;captured='2026-12-31';digest=$review.digest}
    Assert-AegisTransport ($review.sha256 -is [string] -and $review.sha256 -cmatch '\A[0-9a-f]{64}\z' -and
        $review.digest -is [string] -and $review.digest -cmatch '\A[0-9a-f]{64}\z' -and
        $raw.Equals(($expected|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal) -and
        (Get-RateDigest $raw) -ceq $Check.receipt)
    $manifest=[ordered]@{version=1;current=(Get-RateDigest $current);receipt=$Check.receipt;wire=$review.sha256}
    $text=$manifest|ConvertTo-Json -Compress
    $digest=Get-RateDigest $text
    $size=[IO.FileInfo]::new("$evidence\review.bin").Length
    Assert-RothReaderPrivate "$service\shared" $true $sid
    New-RothLabRoot $root
    $null=[IO.Directory]::CreateDirectory("$root\shared",(New-RothLabAccess))
    Copy-RothLabMember "$service\current.json" "$root\current.json" $manifest.current $current.Length $sid
    Copy-RothLabMember "$evidence\review.json" "$root\review.json" $manifest.receipt $raw.Length $sid
    Copy-RothLabMember "$evidence\review.bin" "$root\review.bin" $manifest.wire $size $sid
    foreach ($item in $objects.Values) {
        Copy-RothLabMember "$service\shared\$($item.name)" "$root\shared\$($item.name)" $item.sha $item.size $sid
    }
    $stream=New-RothLabWriter "$root\lab.json"
    try {
        $stream.Write([Text.Encoding]::ASCII.GetBytes($text),0,$text.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }

    $ok=& $Verify $Check
    Assert-AegisTransport ($ok -is [bool] -and $ok -and $binding -ceq (Get-RothLabBinding $Check))
    Assert-AegisRegular $root $true
    Assert-AegisRegular "$root\shared" $true
    Assert-AegisTransport ([IO.Directory]::GetFileSystemEntries($root).Length -eq 5 -and
        [IO.Directory]::GetFileSystemEntries("$root\shared").Length -eq $objects.Count)
    Confirm-RothLabCopy "$service\current.json" "$root\current.json" $manifest.current $current.Length
    Confirm-RothLabCopy "$evidence\review.json" "$root\review.json" $manifest.receipt $raw.Length
    Confirm-RothLabCopy "$evidence\review.bin" "$root\review.bin" $manifest.wire $size
    Confirm-RothLabCopy $null "$root\lab.json" $digest $text.Length
    foreach ($item in $objects.Values) {
        Confirm-RothLabCopy "$service\shared\$($item.name)" "$root\shared\$($item.name)" $item.sha $item.size
    }
    Assert-AegisTransport ((Get-RothCaptureClock) -lt $Check.latest)
    Grant-RothLabRead $root $OwnerSid $objects.Keys
    return $digest
}
