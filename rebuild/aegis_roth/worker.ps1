#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Display','Observe','Market','Backup','Drill')][string]$Role)

function Test-RothSupportCommand($Process,[string]$Exe,[string]$Options) {
    foreach ($name in $Exe,('"'+$Exe+'"')) {
        $prefix=$name+' '
        if (!$Process.CommandLine.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) { continue }
        $actual=$Process.CommandLine.Substring($prefix.Length)
        if ($actual.Equals($Options,[StringComparison]::Ordinal)) { return $true }
        # Windows PowerShell 5.1 Start-Process appends a space after the quoted WSL launch.
        if ($Exe -ceq 'C:\Windows\System32\wsl.exe' -and $name.StartsWith('"') -and
            $actual.Equals($Options+' ',[StringComparison]::Ordinal)) { return $true }
    }
    return $false
}

function Assert-RothSupportEngine($Context,$Config,$Engine,$Process,$Anchor,[long]$Now) {
    $proof=$Context.proof
    if ($proof.PSObject.Properties['recovery_checkpoint'] -or $Config.PSObject.Properties['recovery_checkpoint']) {
        Assert-AegisTransport ($proof.fresh -ceq 'shared-only-v1' -and $proof.recovery_checkpoint -is [string] -and
            $proof.recovery_checkpoint -cmatch '\A[a-f0-9]{64}\z' -and
            $Config.recovery_checkpoint -is [string] -and $Config.recovery_checkpoint -ceq $proof.recovery_checkpoint)
    }
    $shell='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth54\roth_worker.ps1" -Step Engine'
    $start=$Process.CreationDate.ToUniversalTime().Ticks
    $launched=$Anchor.CreationDate.ToUniversalTime().Ticks
    Assert-AegisTransport ($proof.sid -ceq $Config.sid -and $Context.guid -ceq $Config.guid -and
        $proof.image -ceq $Config.image -and $proof.build -ceq $Config.engine -and
        $proof.shared_sha256 -ceq $Config.seed.shared_sha256 -and $proof.close -ceq $Config.seed.close -and
        $proof.lineage -ceq $Config.seed.lineage -and $Engine.guid -ceq $Config.guid -and
        [math]::Abs([long]$Context.boot-[long]$Engine.boot) -le 30000000 -and
        $Process.ProcessId -eq $Engine.pid -and $Process.SessionId -eq 0 -and
        $Process.ExecutablePath -ieq $shell -and
        (Test-RothSupportCommand $Process $shell $arguments) -and
        $start -ge [long]$Context.boot -and $start -le [long]$Engine.started -and
        [long]$Engine.started-$start -le 1200000000 -and [long]$Engine.verified -le $Now -and
        $Anchor.ParentProcessId -eq $Engine.pid -and $Anchor.SessionId -eq 0 -and
        $Anchor.ExecutablePath -ieq 'C:\Windows\System32\wsl.exe' -and
        (Test-RothSupportCommand $Anchor 'C:\Windows\System32\wsl.exe' ((Get-AegisRothCommand anchor) -join ' ')) -and
        $launched -ge [long]$Engine.started -and $launched -le [long]$Engine.verified)
}

function Test-RothSupportEngine($Config) {
    $ctx=Get-AegisRothContext Engine
    Assert-AegisRothRegistration $ctx
    $engine=Read-AegisRothReceipt $ctx "$($ctx.base)\engine.json" Engine
    $process=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$($engine.pid)"
    $anchors=@(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId=$($engine.pid) AND Name='wsl.exe'")
    Assert-AegisTransport ($anchors.Count -eq 1)
    foreach ($p in $process,$anchors[0]) {
        Assert-AegisTransport ((Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid).Sid -ceq $ctx.proof.sid)
    }
    Assert-AegisRothRunning $true
    Assert-RothSupportEngine $ctx $Config $engine $process $anchors[0] ([datetime]::UtcNow.Ticks)
    return $engine
}

function New-RothWorkWindow($Task,[datetime]$Start) {
    $clock=[Diagnostics.Stopwatch]::StartNew()
    $limit=48*60000
    if ($Task -ceq 'Backup') {
        $hour=if ((Get-RothSupportSlot $Start) -ceq 'morning') { 500 } else { 1030 }
        $limit=($Start.Date.AddMinutes($hour+25)-$Start).TotalMilliseconds
    } elseif ($Task -ceq 'Market') {
        # Include the two 33-minute repeat gaps and the 17:10 backup.
        foreach ($minute in 500,647,680,827,860,980,1030,1100,1220) {
            $next=$Start.Date.AddMinutes($minute)
            if ($next -gt $Start) {
                $limit=[math]::Min([double]$limit,($next-$Start).TotalMilliseconds-60000)
                break
            }
        }
    }
    return @{clock=$clock;limit=[long]$limit}
}

function Get-RothRemaining {
    # One task-scoped clock, including lock wait, SMB, and all prior subprocesses.
    $remaining=$workWindow.limit-$workWindow.clock.ElapsedMilliseconds
    Assert-AegisTransport ($remaining -gt 0 -and $remaining -le 3000000)
    return $remaining
}

function Open-RothWriter($Path) {
    do {
        $null=Get-RothRemaining
        try { return [IO.File]::Open($Path,'OpenOrCreate','ReadWrite','None') }
        catch [IO.IOException] {
            if (($_.Exception.HResult -band 65535) -ne 32 -or
                $workWindow.clock.ElapsedMilliseconds -ge 120000) { throw }
            Start-Sleep -Milliseconds 500
        }
    } while ($true)
}

function Invoke-RothSupportNode([string]$Action,[string]$Option='') {
    $node='C:\Program Files\nodejs\node.exe'
    $params=@('--no-warnings')
    if ($Action -ceq 'Display') {
        $params+=@('--permission',"--allow-fs-read=$storage\status.json")
        foreach ($leaf in 'service.mjs','store.mjs','pipe.mjs','display.mjs','settings.json') {
            $params+="--allow-fs-read=$PSScriptRoot\$leaf"
        }
    }
    $params+=@("$PSScriptRoot\service.mjs",$Action)
    if ($Option) { $params+=$Option }
    if ($Action -cin 'Market','Inspect','Restore','Backup') {
        $params+=[string](Get-RothRemaining)
    }
    if ($Action -cin 'Observe','Backup','Market','Probe') {
        Add-Type -AssemblyName System.Security
        $file=if ($Action -cin 'Market','Probe') { 'market.bin' } else { 'checks.bin' }
        $path=Join-Path $PSScriptRoot $file
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $config.sid
        $raw=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($path),
            [Text.Encoding]::ASCII.GetBytes($file),[Security.Cryptography.DataProtectionScope]::LocalMachine)
        try {
            Assert-AegisTransport ($raw.Length -le 16384)
            [Text.Encoding]::ASCII.GetString($raw) | & $node @params
        } finally { [array]::Clear($raw,0,$raw.Length) }
    } else { & $node @params }
    if ($LASTEXITCODE -ne 0) { throw 'Roth worker blocked' }
}

function Get-RothSupportSlot([datetime]$Time) {
    Assert-AegisTransport ($Time.DayOfWeek -notin 'Saturday','Sunday')
    $minute=$Time.Hour*60+$Time.Minute
    if ($minute -ge 500 -and $minute -lt 505) { return 'morning' }
    if ($minute -ge 1030 -and $minute -lt 1035) { return 'evening' }
    throw 'Outside the backup slot'
}

function Get-RothPrivateDigest($Path,[long]$Limit=8192) {
    Assert-AegisRegular $Path $false
    Assert-AegisPrivate $Path
    $stream=[IO.File]::OpenRead($Path)
    try {
        Assert-AegisTransport ($stream.Length -gt 0 -and $stream.Length -le $Limit)
        return Get-AegisHash $stream
    } finally { $stream.Dispose() }
}

function Read-RothSelection($Key) {
    Assert-AegisTransport ($Key -is [string] -and $Key -cmatch '\A[a-f0-9]{64}\z')
    $path="$storage\$Key.selection.json"
    $seal="$storage\$Key.seal"
    Assert-AegisRegular $seal $false
    Assert-AegisPrivate $seal
    Assert-AegisTransport ([IO.FileInfo]::new($seal).Length -eq 64 -and
        (Get-RothPrivateDigest $path 1MB) -ceq [IO.File]::ReadAllText($seal))
    $row=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    Assert-AegisTransport ($row.result.shared_sha256 -ceq $Key -and $row.objects.Count -gt 3 -and
        $row.objects.Count -le 5000 -and $row.result.lineage -cmatch '\A[a-f0-9]{64}\z' -and
        $row.result.close -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
    $seen=@{}
    foreach ($item in $row.objects) {
        $leaf=$item.name
        Assert-AegisTransport ($leaf -is [string] -and
            $leaf -cmatch '\A(?:aegis-archive\.role|[0-9]{4}-[0-9]{2}-[0-9]{2}\.sha256|[a-f0-9]{64}\.(?:aegis|verified\.json))\z' -and
            !$seen.ContainsKey($leaf) -and $item.sha -cmatch '\A[a-f0-9]{64}\z' -and
            $item.size -gt 0 -and $item.size -le 384MB)
        $seen[$leaf]=$item.sha
    }
    Assert-AegisTransport ($seen["$Key.aegis"] -ceq $Key -and $seen["$Key.verified.json"] -and
        $seen['aegis-archive.role'] -and $seen[$row.result.close+'.sha256'])
    return $row
}

function Clear-RothReturn {
    $marker="$storage\return.json"
    if (!(Test-Path -LiteralPath $marker)) { return }
    $null=Get-RothPrivateDigest $marker
    $saved=[IO.File]::ReadAllText($marker) | ConvertFrom-Json
    Assert-AegisTransport ($saved.version -eq 1 -and $saved.id -is [string] -and
        $saved.id -cmatch '\A[a-f0-9]{32}\z')
    $expected=Read-RothSelection $saved.shared_sha256
    $dir="$storage\$($saved.id)"
    if (Test-Path -LiteralPath $dir) {
        Assert-AegisRegular $dir $true
        Assert-AegisPrivate $dir
        $files=@([IO.Directory]::GetFileSystemEntries($dir))
        $partial=0
        foreach ($path in $files) {
            Assert-AegisRegular $path $false
            Assert-AegisPrivate $path
            $leaf=[IO.Path]::GetFileName($path)
            if ($leaf -cmatch '\Aaegis-[a-f0-9]{32}\.partial\z') { $partial++ }
            else { Assert-AegisTransport ($leaf -cin $expected.objects.name) }
        }
        Assert-AegisTransport ($partial -le 1)
        foreach ($path in $files) { [IO.File]::Delete($path) }
        [IO.Directory]::Delete($dir,$false)
    }
    [IO.File]::Delete($marker)
}

function Get-RothPublicationSite($Config) {
    Assert-AegisTransport ($Config.share -ieq '\\kingdom\home\AegisMaxBackup' -and
        $Config.principal -cmatch '\A[a-f0-9]{64}\z')
    $site=Get-AegisEndpoint $Config.share
    Assert-AegisTransport ((Connect-AegisDestination $site) -ceq $Config.principal)
    $session=Get-AegisSession $site
    Assert-AegisTransport ($session.Encrypted -and $session.Principal -ceq $Config.principal)
    return @{site=$site;session=$session;shared="$($site.Path)\RothShared";proofs="$($site.Path)\RothCheckpoints"}
}

function Copy-RothGeneration($Target,$Row,$Id,[bool]$Repeat) {
    Assert-AegisTransport ($Id -cmatch '\A[a-f0-9]{32}\z')
    $returnDir="$storage\$Id"
    Assert-AegisTransport (!(Test-Path -LiteralPath $returnDir))
    Write-AegisLocal "$storage\return.json" ([ordered]@{version=1;id=$Id;shared_sha256=$Row.result.shared_sha256})
    try {
        New-AegisPrivateDirectory $returnDir
        $items=@($Row.objects | Sort-Object { [int]$_.name.EndsWith('.verified.json') })
        Assert-AegisTransport ($items[-1].name -ceq ($Row.result.shared_sha256+'.verified.json'))
        foreach ($item in $items) {
            $null=Get-RothRemaining
            $name=$item.name
            $metadata=!$name.EndsWith('.aegis')
            $remote="$($Target.shared)\$name"
            Assert-AegisRegular $Target.shared $true
            Assert-AegisSession $Target.site $Target.session
            if (!(Test-Path -LiteralPath $remote)) {
                Assert-AegisTransport (!$Repeat)
                $null=Copy-AegisObject "$storage\shared\$name" $remote $item.sha $true $Target.site $Target.session $item.size $metadata
                $null=Get-RothRemaining
            }
            # Fetch checks the pinned hash on the bytes from the authenticated handle.
            $null=Copy-AegisObject $remote "$returnDir\$name" $item.sha $false $Target.site $Target.session $item.size $metadata
        }
        Assert-AegisSession $Target.site $Target.session
        Invoke-RothSupportNode Restore $Id
        $null=Get-RothRemaining
    } finally { Clear-RothReturn }
}

function Get-RothLegacyPin($Config) {
    $path="$PSScriptRoot\publication.json"
    Assert-AegisRegular $path $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Config.sid
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 128)
    $pin=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    Assert-AegisTransport ($pin.version -eq 1 -and $pin.receipt -is [string] -and
        $pin.receipt -cmatch '\A[a-f0-9]{64}\z')
    return $pin.receipt
}

function Write-RothCheckpoint($Target,$Config,$Row,[string]$Link,[string]$Verified,[bool]$Legacy) {
    $key=$Row.result.shared_sha256
    $local="$storage\$key.checkpoint.json"
    $remote="$($Target.proofs)\$key.json"
    $saved=Test-Path -LiteralPath $local
    if ($saved) {
        # Retry after a crash between local proof, remote commit and pointer update.
        $null=Get-RothPrivateDigest $local
        $prior=[IO.File]::ReadAllText($local) | ConvertFrom-Json
        Assert-AegisTransport ([datetimeoffset]::Parse($prior.verified) -le [datetimeoffset]::Parse($Verified))
        $Verified=$prior.verified
    }
    $verifiedFile=$Row.objects | Where-Object { $_.name -ceq "$key.verified.json" }
    $record=[ordered]@{version=1;seed=$Config.seed.shared_sha256;seed_close=$Config.seed.close
        seed_lineage=$Config.seed.lineage;close=$Row.result.close;lineage=$Row.result.lineage
        shared_sha256=$key;verification_sha256=$verifiedFile.sha;verified=$Verified;legacy=$Legacy
        previous_shared_sha256=if ($Row.previous) { $Row.previous.shared_sha256 } else { '' }
        previous_checkpoint_sha256=$Link;held=$true;trading=$false}
    $null=Get-RothRemaining
    if (!$saved) { Write-AegisLocal $local $record }
    $sha=Get-RothPrivateDigest $local
    Assert-AegisTransport ([IO.File]::ReadAllText($local) -ceq ($record | ConvertTo-Json -Compress))
    $size=[IO.FileInfo]::new($local).Length
    Assert-AegisRegular $Target.proofs $true
    Assert-AegisSession $Target.site $Target.session
    if (!(Test-Path -LiteralPath $remote)) {
        $null=Copy-AegisObject $local $remote $sha $true $Target.site $Target.session $size $true
    }
    Assert-AegisReadback $remote $size $sha $Target.site $Target.session
    $null=Get-RothRemaining
    return $sha
}

function Confirm-RothPublished($Target,$Config,$Slot,$Next) {
    $path="$storage\published.json"
    $null=Get-RothRemaining
    Assert-AegisSession $Target.site $Target.session
    if (!(Test-Path -LiteralPath $path)) {
        Assert-AegisTransport ($Slot -ceq 'manual' -and $Next -ceq $Config.seed.shared_sha256 -and
            !(Test-Path -LiteralPath "$PSScriptRoot\publication.json"))
        if ($Config.PSObject.Properties['recovery_checkpoint']) {
            foreach ($leaf in 'fresh_anchor.ps1','fresh-anchor.json') {
                Assert-AegisRegular "$PSScriptRoot\$leaf" $false
                Assert-AegisProbeAcl (Get-Acl -LiteralPath "$PSScriptRoot\$leaf") $Config.sid
            }
            . "$PSScriptRoot\fresh_anchor.ps1"
            return Confirm-RothFreshAnchor $Target $Config $Next
        }
        foreach ($directory in $Target.shared,$Target.proofs) {
            $null=[IO.Directory]::CreateDirectory($directory)
            Assert-AegisRegular $directory $true
        }
        return
    }
    Assert-AegisRegular $Target.shared $true
    $receiptHash=Get-RothPrivateDigest $path
    $published=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    $key=$published.shared_sha256
    $row=Read-RothSelection $key
    Assert-AegisTransport ($published.close -ceq $row.result.close -and $published.lineage -ceq $row.result.lineage -and
        $published.held -is [bool] -and $published.held -and $published.trading -is [bool] -and !$published.trading -and
        [datetimeoffset]::Parse($published.verified) -le [datetimeoffset]::UtcNow)
    $legacy='checkpoint_sha256' -cnotin $published.PSObject.Properties.Name
    if ($legacy) {
        Assert-AegisTransport ($receiptHash -ceq (Get-RothLegacyPin $Config))
    } else {
        Assert-AegisRegular $Target.proofs $true
        $local="$storage\$key.checkpoint.json"
        Assert-AegisTransport ((Get-RothPrivateDigest $local) -ceq $published.checkpoint_sha256)
        Assert-AegisReadback "$($Target.proofs)\$key.json" ([IO.FileInfo]::new($local).Length) (
            $published.checkpoint_sha256) $Target.site $Target.session
    }
    # Repeated slots already fetch and verify every prior object. A no-op
    # Market tick still checks the checkpoint and verification record.
    if ($legacy -or $Next -cne $key) {
        foreach ($item in $row.objects) {
            if (!$legacy -and !$Next -and !$item.name.EndsWith('.verified.json')) { continue }
            $null=Get-RothRemaining
            Assert-AegisReadback "$($Target.shared)\$($item.name)" $item.size $item.sha $Target.site $Target.session
        }
    }
    if ($legacy) {
        $null=[IO.Directory]::CreateDirectory($Target.proofs)
        $pin=Write-RothCheckpoint $Target $Config $row '' $published.verified $true
        $published | Add-Member -NotePropertyName checkpoint_sha256 -NotePropertyValue $pin
        Write-AegisLocal $path $published $true
    }
    return $published
}

function Publish-RothGenerations($Config,$Engine,$Slot,[datetime]$Start,[bool]$Probed) {
    Clear-RothReturn
    $raw=[IO.File]::ReadAllText("$storage\current.json")
    $current=$raw | ConvertFrom-Json
    $lastPublished=''
    do {
        $null=Get-RothRemaining
        $next=@(Invoke-RothSupportNode Inspect $Slot)
        Assert-AegisTransport (($next.Count -eq 1 -and $next[0] -cmatch '\A[a-f0-9]{64}\z') -or
            (!$next.Count -and $Slot -ceq 'close'))
        $target=Get-RothPublicationSite $Config
        $key=$next -join ''
        $prior=Confirm-RothPublished $target $Config $Slot $key
        if (!$key) {
            Assert-AegisTransport ($prior.shared_sha256 -ceq $current.result.shared_sha256)
            break
        }
        $row=Read-RothSelection $key
        $repeat=$prior -and $key -ceq $prior.shared_sha256
        Assert-AegisTransport ((!$lastPublished -or $prior.shared_sha256 -ceq $lastPublished) -and
            (!$repeat -or ($Slot -cne 'close' -and $key -ceq $current.result.shared_sha256)))
        if (!$repeat) {
            Assert-AegisTransport ((!$prior -and !$row.previous -and $key -ceq $Config.seed.shared_sha256) -or
                ($prior -and $row.previous.shared_sha256 -ceq $prior.shared_sha256 -and
                $row.previous.close -ceq $prior.close -and $row.previous.lineage -ceq $prior.lineage))
        }
        $final=$key -ceq $current.result.shared_sha256
        $kind=if ($final) { $Slot } else { 'close' }
        $id=[guid]::NewGuid().ToString('N')
        Copy-RothGeneration $target $row $id $repeat
        $end=Test-RothSupportEngine $Config
        Assert-AegisTransport ($end.run -ceq $Engine.run -and
            [IO.File]::ReadAllText("$storage\current.json") -ceq $raw)
        $verified=[datetime]::UtcNow.ToString('o')
        $link=if ($prior) { $prior.checkpoint_sha256 } else { '' }
        if (!$repeat) { $link=Write-RothCheckpoint $target $Config $row $link $verified $false }
        $null=Get-RothRemaining
        $receipt=[ordered]@{slot=$kind;started=$Start.ToUniversalTime().ToString('o');run=$Engine.run
            verified=$verified;close=$row.result.close;source=$row.source;probe=($final -and $Probed)
            shared_sha256=$key;lineage=$row.result.lineage;held=$true;trading=$false;checkpoint_sha256=$link}
        Write-AegisLocal "$storage\$kind-$id.json" $receipt
        Write-AegisLocal "$storage\published.json" $receipt $true
        $lastPublished=$key
    } until ($final)
    $null=Get-RothRemaining
    Assert-AegisTransport ([datetimeoffset]::UtcNow.ToUnixTimeMilliseconds() -lt $current.result.deadline)
    if ($Slot -in 'morning','evening') {
        $elapsed=([datetime]::Now-$Start).TotalMinutes
        Assert-AegisTransport ($elapsed -ge 0 -and $elapsed -lt 25)
        Invoke-RothSupportNode Backup $Slot
    }
}

function Invoke-RothSupport($Task) {
    $start=[datetime]::Now
    $workWindow=New-RothWorkWindow $Task $start
    $identity=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $identity $identity.LocalSid
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $PSScriptRoot) $identity.Sid
    $config=[IO.File]::ReadAllText("$PSScriptRoot\settings.json") | ConvertFrom-Json
    $storage=Join-Path $identity.Local 'AegisMaxRoth55'
    $engine=Test-RothSupportEngine $config
    if ($Task -ceq 'Drill') {
        New-AegisPrivateDirectory $storage
        New-AegisPrivateDirectory "$storage\shared"
    }
    Assert-AegisRegular $storage $true
    Assert-AegisPrivate $storage
    Assert-AegisRegular "$storage\shared" $true
    Assert-AegisPrivate "$storage\shared"
    if ($Task -ceq 'Display') {
        $corona="$PSScriptRoot\corona"
        if (!(Test-Path -LiteralPath $corona)) { Invoke-RothSupportNode Display; return }
        foreach ($path in $corona,"$corona\run.ps1") {
            Assert-AegisRegular $path ($path -ceq $corona)
            Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $identity.Sid
        }
        . "$corona\run.ps1"
        $boot=[datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)
        Start-CoronaDisplay ([datetimeoffset]::new($boot).ToUnixTimeMilliseconds())
        return
    }
    if ($Task -ceq 'Observe') {
        $boot=[datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)
        Invoke-RothSupportNode Observe ([datetimeoffset]::new($boot).ToUnixTimeMilliseconds())
        return
    }
    Assert-AegisTransport ((Get-TimeZone).Id -ceq 'Pacific Standard Time')
    $lock=Open-RothWriter "$storage\writer.lock"
    try {
        $observed=$false
        $marketFailed=$false
        if ($Task -ceq 'Market') {
            $slot='close'
            try { Invoke-RothSupportNode Market }
            catch { $marketFailed=$true } # An earlier committed selection may still need publication.
        }
        elseif ($Task -ceq 'Drill') {
            $slot='manual'
            Invoke-RothSupportNode Seed
            if ([IO.File]::Exists("$PSScriptRoot\market.bin")) {
                Invoke-RothSupportNode Probe
                $observed=$true
            }
        }
        elseif ($Task -ceq 'Backup') { $slot=Get-RothSupportSlot $start }
        else { throw 'Unknown worker' }
        Publish-RothGenerations $config $engine $slot $start $observed
        if ($marketFailed) { throw 'Roth market capture blocked' }
    } finally { $lock.Dispose() }
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if (!$Role -or $PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth55') { exit 55 }
    try {
        $env:WSL_UTF8='1'
        $env:NODE_OPTIONS=$null
        $env:NODE_PATH=$null
        $base54='C:\ProgramData\AegisMaxRoth54'
        foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
            . "$base54\$leaf"
        }
        Invoke-RothSupport $Role
    } catch {
        $failed=[regex]::Match([string]$_.ScriptStackTrace,'(?im)\\worker\.ps1: line ([0-9]{1,4})\b')
        if ($failed.Success) { exit (55000+[int]$failed.Groups[1].Value) }
        exit 55
    }
}
