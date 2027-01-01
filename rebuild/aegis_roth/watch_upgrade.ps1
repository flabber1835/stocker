#requires -Version 5.1
# Load only from the independently pinned release. The controller owns the
# credential, the host checks and the separate held promotion operation.
function Get-WatchModules {
    return 'pipe.mjs','guest.py','store.mjs','retention.mjs','collect.py','provider.py','advance.py','watch568.bin'
}

function Get-WatchOriginals {
    return 'worker.ps1','service.mjs','display.mjs','network.mjs','store.mjs','pipe.mjs','guest.py',
        'advance.py','collect.py','provider.py','ops.mjs'
}

function Get-WatchBytesHash([byte[]]$Bytes) {
    $stream=[IO.MemoryStream]::new($Bytes,$false)
    try { return Get-AegisHash $stream } finally { $stream.Dispose() }
}

function Get-WatchJson($Record) {
    return ,[Text.Encoding]::ASCII.GetBytes(($Record | ConvertTo-Json -Compress -Depth 5))
}

function Read-WatchBytes($Path,$Sid,$Digest='',[int]$Limit=1MB) {
    if ($Sid) { Assert-RothReaderAccess $Path $false $Sid }
    else { Assert-AegisRegular $Path $false }
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    Assert-AegisTransport ($item.Name -ceq [IO.Path]::GetFileName($Path) -and $item.Length -gt 0 -and
        $item.Length -le $Limit)
    $bytes=[IO.File]::ReadAllBytes($Path)
    Assert-AegisTransport ($bytes.Length -eq $item.Length -and (!$Digest -or
        ($Digest -is [string] -and (Get-WatchBytesHash $bytes).Equals($Digest,[StringComparison]::Ordinal))))
    return ,$bytes
}

function ConvertTo-WatchPins($Map,$Names) {
    Assert-AegisTransport ($Map -is [Collections.IDictionary] -and $Map.Count -eq $Names.Count)
    $pins=[ordered]@{}
    foreach ($name in $Names) {
        $value=$Map[$name]
        Assert-AegisTransport ($name -cin $Map.Keys -and $value -is [string] -and
            $value -cmatch '\A[0-9a-fA-F]{64}\z' -and $value -cne ('0'*64))
        $pins[$name]=$value.ToLowerInvariant()
    }
    return $pins
}

function Read-WatchBundle($Base,$Sid,$Digest) {
    $path="$($Base.support)\watch568"
    Assert-RothReaderAccess $Base.support $true $Sid
    Assert-RothReaderAccess $path $true $Sid
    $names=@(Get-WatchModules)
    Assert-AegisTransport ($Digest -is [string] -and $Digest -cmatch '\A[a-f0-9]{64}\z' -and
        @(Get-ChildItem -LiteralPath $path -Force).Count -eq $names.Count+4)
    $bytes=Read-WatchBytes "$path\release.json" $Sid $Digest 8192
    $record=[Text.Encoding]::ASCII.GetString($bytes)|ConvertFrom-Json
    Assert-AegisSplitKeys $record @('version','build','sid','prior','ops','selection','settings','previous','source',
        'held','trading','bound')
    Assert-AegisSplitKeys $record.previous (Get-WatchOriginals)
    Assert-AegisSplitKeys $record.source ($names+'service.mjs'+'ops.mjs')
    Assert-AegisTransport ($record.version -is [int] -and $record.version -eq 1 -and $record.sid -ceq $Sid -and
        $record.build -cmatch '\A[0-9a-f]{40}\z' -and $record.selection -cmatch '\A[0-9a-f]{64}\z' -and
        $record.held -is [bool] -and $record.held -and $record.trading -is [bool] -and !$record.trading -and
        $record.bound -is [bool] -and !$record.bound -and (Get-WatchBytesHash (Get-WatchJson $record)) -ceq $Digest)
    foreach ($name in $names) { $null=Read-WatchBytes "$path\$name" $Sid $record.source.$name }
    $null=Read-WatchBytes "$path\prior-service.mjs" $Sid $record.previous.'service.mjs'
    $null=Read-WatchBytes "$path\prior-ops.mjs" $Sid $record.previous.'ops.mjs'
    $null=Read-WatchBytes "$path\prior-release.json" $Sid $record.prior 8192
    return $record
}

function Assert-WatchDependencies($Base,$Sid,$Record,$Pin) {
    $ops=Read-RothOpsPin $Base $Pin
    Assert-RothOpsAccess $Base $ops $Sid
    $reader=Read-RothReaderRelease $Base.reader $Sid $true
    Assert-AegisTransport ($reader.run -ceq $ops.run -and $reader.engine -ceq $ops.engine -and
        $reader.build -ceq $ops.reader -and $reader.support -ceq $ops.support -and
        $ops.files.'support-settings.json' -ieq $Record.settings -and
        !(Get-RothOpsStop $Base.ops $Sid $Base.prior))
    foreach ($name in Get-WatchOriginals) {
        if ($name -notin 'ops.mjs','service.mjs') {
            $null=Read-WatchBytes "$($Base.support)\$name" $Sid $Record.previous.$name
        }
    }
    return $ops
}

# Also callable by the service worker. No scheduler or administrator APIs.
function Assert-RothWatchRuntime($Sid,$Digest) {
    $base=Get-RothOpsBases -Upgrade
    $record=Read-WatchBundle $base $Sid $Digest
    $null=Read-WatchBytes "$($base.support)\service.mjs" $Sid $record.source.'service.mjs'
    $ops=Assert-WatchDependencies $base $Sid $record $record.ops
    Assert-AegisTransport ($ops.build -ceq $record.build -and $ops.files.'ops-ops.mjs' -ieq $record.source.'ops.mjs')
    return $record
}

function Get-WatchSelection($C) {
    $dir=$C.storage
    Assert-RothReaderPrivate $dir $true $C.sid
    Assert-RothReaderPrivate "$dir\shared" $true $C.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $dir -Force | Where-Object { $_.Name -match '\.(pending|ahead)\z' }).Count -eq 0 -and
        !(Test-Path -LiteralPath "$dir\shared\2026-12-31.sha256" -ErrorAction Stop))
    $pins=foreach ($leaf in 'current.json','published.json') {
        $path="$dir\$leaf"
        Assert-RothReaderPrivate $path $false $C.sid
        Assert-AegisTransport ([IO.FileInfo]::new($path).Length -gt 0 -and [IO.FileInfo]::new($path).Length -le 1MB)
        $bytes=[IO.File]::ReadAllBytes($path)
        $row=[Text.Encoding]::UTF8.GetString($bytes)|ConvertFrom-Json
        if ($leaf -ceq 'current.json') { $current=$row }
        else { Assert-CaptureState $current $row $C.seed }
        Get-WatchBytesHash $bytes
    }
    return Get-WatchBytesHash ([Text.Encoding]::ASCII.GetBytes(($pins -join '|')))
}

function Get-WatchTaskSpec($Record,$Pin) {
    return @{sid=$Record.sid;run=$Record.run;build=$Record.reader;previous=$true;build511=$Record.build;pin=$Pin}
}

function New-WatchPlan($C,$Stage,$SourcePins,$PriorPins,$OpsPin,$Step) {
    $base=$C.base
    $sid=$C.sid
    $names=@(Get-WatchModules)+'service.mjs'+'ops.mjs'
    $source=ConvertTo-WatchPins $SourcePins $names
    $prior=ConvertTo-WatchPins $PriorPins (Get-WatchOriginals)
    Assert-AegisRegular $Stage $true
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Stage -Force).Count -eq $source.Count -and
        $source['service.mjs'] -cne $prior['service.mjs'] -and $source['ops.mjs'] -cne $prior['ops.mjs'])
    $files=[ordered]@{}
    foreach ($name in $names) { $files[$name]=Read-WatchBytes "$Stage\$name" $null $source[$name] }
    $C.service=$files['service.mjs']
    $C.module=$files['ops.mjs']
    $files.Remove('service.mjs')
    $files.Remove('ops.mjs')
    $present=Test-Path -LiteralPath $C.root -ErrorAction Stop
    if ($present) {
        Assert-RothReaderAccess $C.root $true $sid
        $service="$($C.root)\prior-service.mjs"
        $module="$($C.root)\prior-ops.mjs"
        $manifest="$($C.root)\prior-release.json"
    } else {
        Assert-AegisTransport ($Step -cin 'Check','Install')
        $service="$($base.support)\service.mjs"
        $module="$($base.ops)\ops.mjs"
        $manifest="$($base.ops)\release.json"
    }
    $files['prior-service.mjs']=Read-WatchBytes $service $sid $prior['service.mjs']
    $files['prior-ops.mjs']=Read-WatchBytes $module $sid $prior['ops.mjs']
    $files['prior-release.json']=Read-WatchBytes $manifest $sid $OpsPin 8192
    $old=[Text.Encoding]::ASCII.GetString($files['prior-release.json'])|ConvertFrom-Json
    Assert-AegisTransport ($old.version -eq 2 -and $old.build -ceq 'd65ad37f7072f6930d70a7cf7786870baaedd6e8' -and
        $old.build -cne $C.build -and $old.sid -ceq $sid -and $old.support -ceq '698a09879769dff2d45e26c62bd887c09c031582' -and
        $old.reader -ceq 'fdfcbaec8467c2f06a731486dbcfddaccf8ec13a' -and
        $old.files.'ops-ops.mjs' -ieq $prior['ops.mjs'] -and (Get-WatchBytesHash (Get-WatchJson $old)) -ceq $OpsPin)
    $C.original=Get-WatchTaskSpec $old $OpsPin
    $C.engine=$old.engine
    $settings=$old.files.'support-settings.json'.ToLowerInvariant()
    $config=Read-WatchBytes "$($base.support)\settings.json" $sid $settings 65536
    $C.seed=([Text.Encoding]::UTF8.GetString($config)|ConvertFrom-Json).seed
    $old.build=$C.build
    $old.files.'ops-ops.mjs'=$source['ops.mjs'].ToUpperInvariant()
    $C.manifest=Get-WatchJson $old
    $pin=Get-WatchBytesHash $C.manifest
    $C.next=Get-WatchTaskSpec $old $pin
    if ($Step -ceq 'Verify') {
        $saved=Read-WatchBytes "$($C.root)\release.json" $sid '' 8192
        $selection=([Text.Encoding]::ASCII.GetString($saved)|ConvertFrom-Json).selection
    } else { $selection=Get-WatchSelection $C }
    $C.record=[ordered]@{version=1;build=$C.build;sid=$sid;prior=$OpsPin;ops=$pin;selection=$selection;settings=$settings
        previous=$prior;source=$source;held=$true;trading=$false;bound=$false}
    $files['release.json']=Get-WatchJson $C.record
    $C.release=Get-WatchBytesHash $files['release.json']
    $C.files=$files
    if ($present) { $null=Read-WatchBundle $base $sid $C.release }
}

function Assert-WatchHost($C,[switch]$Switching) {
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $C.sid
    Assert-AegisTransport ((Get-RothSupportZone) -ceq 'Pacific Standard Time')
    foreach ($root in $C.base.engine,$C.base.ops,$C.base.support) { Assert-RothReaderAccess $root $true $C.sid }
    $bytes=Read-WatchBytes "$($C.base.engine)\proof.json" $C.sid $C.engine 4096
    $proof=ConvertFrom-AegisRothProof ([Text.Encoding]::ASCII.GetString($bytes))
    Assert-AegisTransport ($proof.sid -ceq $C.sid -and $proof.close -ceq $C.seed.close -and
        $proof.shared_sha256 -ceq $C.seed.shared_sha256 -and $proof.lineage -ceq $C.seed.lineage)
    $null=Assert-AegisRothEngine $C.folder $proof $true
    $run=Read-AegisRothServiceRecord $proof Engine
    if ($C.ContainsKey('anchor')) {
        foreach ($key in 'run','boot','guid','pid','started') {
            Assert-AegisTransport ($run.$key -ceq $C.anchor.$key)
        }
    } else { $C.anchor=$run }
    foreach ($role in 'Display','Observe','Drill','Market','Backup') {
        $job=Get-RothSupportJob $C.folder $role $C.sid '698a09879769dff2d45e26c62bd887c09c031582' ($role -cne 'Drill')
        if ($Switching -and $role -cin 'Market','Backup') {
            Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and
                $job.NextRunTime.ToUniversalTime() -gt [datetime]::UtcNow.AddMinutes(8))
        }
    }
    Assert-AegisTransport (!(Get-RothOpsStop $C.base.ops $C.sid $C.base.prior))
    Assert-RothReaderAbsent $C.folder opening
    if ($Switching) { Assert-AegisTransport ((Get-WatchSelection $C) -ceq $C.record.selection) }
}

function Get-WatchSession($C) {
    $job=$C.folder.GetTask((Get-RothReaderName session))
    $action=$job.Definition.Actions.Item(1).Arguments
    $spec=if ($action.Equals((Get-RothOpsArgs $C.next),[StringComparison]::Ordinal)) { $C.next } else { $C.original }
    $verified=Get-RothOpsJob $C.folder $spec $true
    Assert-AegisTransport ($verified.Xml -ceq $job.Xml)
    return $spec
}

function Assert-WatchVersion($C,$Spec,[bool]$Enabled) {
    $job=Get-RothOpsJob $C.folder $Spec $true
    Assert-AegisTransport ($job.Enabled -eq $Enabled)
    if (!$Enabled) { Assert-AegisTransport ($job.State -eq 1 -and !$job.GetInstances(0).Count) }
    if ($Spec.pin -ceq $C.record.ops) {
        $null=Assert-RothWatchRuntime $C.sid $C.release
    } else {
        Assert-AegisTransport ($Spec.pin -ceq $C.record.prior)
        $null=Read-WatchBytes "$($C.base.support)\service.mjs" $C.sid $C.record.previous['service.mjs']
        $null=Assert-WatchDependencies $C.base $C.sid $C.record $Spec.pin
    }
}

function Publish-WatchBundle($C) {
    if (!(Test-Path -LiteralPath $C.root -ErrorAction Stop)) {
        $qualificationRoot=$C.root+'.stage-'+[guid]::NewGuid().ToString('N')
        New-AegisQualificationFolder $C.sid
        foreach ($leaf in $C.files.Keys) {
            Write-AegisQualificationFile $leaf $C.files[$leaf]
            $path="$qualificationRoot\$leaf"
            $file=[IO.File]::Open($path,'Open','Write','None')
            try { $file.Flush($true) } finally { $file.Dispose() }
            $null=Read-WatchBytes $path $C.sid (Get-WatchBytesHash $C.files[$leaf])
        }
        [IO.Directory]::Move($qualificationRoot,$C.root)
    }
    $null=Read-WatchBundle $C.base $C.sid $C.release
}

function Get-WatchPairs($C) {
    return @(
        @{path="$($C.base.ops)\ops.mjs";old=$C.files['prior-ops.mjs'];updated=$C.module}
        @{path="$($C.base.ops)\release.json";old=$C.files['prior-release.json'];updated=$C.manifest}
        @{path="$($C.base.support)\service.mjs";old=$C.files['prior-service.mjs'];updated=$C.service}
    )
}

function Get-WatchImage($C,$Pair) {
    $hash=Get-WatchBytesHash (Read-WatchBytes $Pair.path $C.sid)
    if ($hash -ceq (Get-WatchBytesHash $Pair.old)) { return 'old' }
    if ($hash -ceq (Get-WatchBytesHash $Pair.updated)) { return 'updated' }
    throw 'Unknown watch dependency'
}

function Switch-WatchFile($C,$Pair,$Target) {
    $from=Get-WatchImage $C $Pair
    if ($from -ceq $Target) { return }
    # The 5.15 folder has an exact inventory even when Session is disabled.
    # Stage replacements in the protected 5.5 root on the same volume.
    $qualificationRoot=$C.base.support
    $leaf='switch568-'+[guid]::NewGuid().ToString('N')+'.tmp'
    $temp="$qualificationRoot\$leaf"
    $bytes=$Pair[$Target]
    Write-AegisQualificationFile $leaf $bytes
    $file=[IO.File]::Open($temp,'Open','Write','None')
    try { $file.Flush($true) } finally { $file.Dispose() }
    $null=Read-WatchBytes $temp $C.sid (Get-WatchBytesHash $bytes)
    Assert-AegisTransport ((Get-WatchImage $C $Pair) -ceq $from)
    [IO.File]::Replace($temp,$Pair.path,[NullString]::Value)
    Assert-AegisTransport ((Get-WatchImage $C $Pair) -ceq $Target)
}

function Set-WatchSession($C,$Before,$After,$Credential) {
    $job=Get-RothOpsJob $C.folder $Before $true
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    if ($Before.pin -ceq $After.pin) { return }
    $def=$job.Definition
    $def.Actions.Item(1).Arguments=Get-RothOpsArgs $After
    $def.RegistrationInfo.Description="Held Roth observations $($After.build511) $($After.run)"
    Assert-RothOpsDefinition $def $After $false
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $C.sid
    # TASK_UPDATE only, no registration triggers or added principal ACE.
    $null=$C.folder.RegisterTaskDefinition((Get-RothReaderName session),$def,(4 -bor 16 -bor 32),
        "$env:COMPUTERNAME\AegisSvc",$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $again=Get-RothOpsJob $C.folder $After $true
    Assert-AegisTransport (!$again.Enabled -and $again.State -eq 1 -and !$again.GetInstances(0).Count)
}

function Set-WatchVersion($C,$Credential,[switch]$Recover) {
    $before=Get-WatchSession $C
    $pairs=@(Get-WatchPairs $C)
    foreach ($pair in $pairs) { $null=Get-WatchImage $C $pair }
    $null=Read-WatchBundle $C.base $C.sid $C.release
    Suspend-RothOpsJob $C.folder $before $true
    Assert-WatchHost $C -Switching
    if ($Recover) {
        $after=$C.original
        foreach ($index in 2,1,0) { Switch-WatchFile $C $pairs[$index] old }
        Set-WatchSession $C $before $after $Credential
    } else {
        $after=$C.next
        Assert-WatchVersion $C $C.original $false
        Switch-WatchFile $C $pairs[0] updated
        Switch-WatchFile $C $pairs[1] updated
        Set-WatchSession $C $before $after $Credential
        Switch-WatchFile $C $pairs[2] updated
    }
    Assert-WatchVersion $C $after $false
    Assert-WatchHost $C -Switching
    $null=Enable-RothOpsJob $C.folder $after $true
    Assert-WatchVersion $C $after $true
}

function Get-WatchStorage { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55' }

function Invoke-RothWatchUpgrade($Step,$SignedBuild,$Sid,$OpsPin,$Stage,$SourcePins,$PriorPins,
        $Credential=$null,$ExpectedRelease=$null) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    Assert-AegisTransport ($args.Count -eq 0 -and $PSVersionTable.PSVersion.Major -eq 5 -and
        $Step -is [string] -and $Step -cin 'Check','Install','Verify','Recover' -and
        $SignedBuild -is [string] -and $SignedBuild -cmatch '\A[0-9a-f]{40}\z' -and $SignedBuild -cne ('0'*40) -and
        $Sid -is [string] -and $Sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $OpsPin -is [string] -and $OpsPin -cmatch '\A[0-9a-f]{64}\z' -and
        $Stage -is [string] -and [IO.Path]::GetFullPath($Stage) -ceq $Stage)
    $switching=$Step -cin 'Install','Recover'
    if ($switching) {
        Assert-AegisTransport ($Credential -and $Credential.UserName -ieq "$env:COMPUTERNAME\AegisSvc" -and
            $Credential.Password.Length -gt 0)
    }
    $scheduler=Get-AegisRecoveryScheduler
    $base=Get-RothOpsBases -Upgrade
    $ctx=@{base=$base;root="$($base.support)\watch568";sid=$Sid;build=$SignedBuild
        storage=Get-WatchStorage;folder=$scheduler.GetFolder('\')}
    New-WatchPlan $ctx $Stage $SourcePins $PriorPins $OpsPin $Step
    if ($null -ne $ExpectedRelease) {
        Assert-AegisTransport ($ExpectedRelease -is [string] -and $ExpectedRelease.Equals($ctx.release,[StringComparison]::Ordinal))
    }
    Assert-WatchHost $ctx -Switching:($Step -cne 'Verify')
    if ($Step -ceq 'Verify') { Assert-WatchVersion $ctx $ctx.next $true }
    elseif ($Step -cne 'Recover') { Assert-WatchVersion $ctx $ctx.original $true }
    if ($switching) {
        $path="$($ctx.storage)\writer.lock"
        Assert-RothReaderPrivate $path $false $Sid
        $lock=[IO.File]::Open($path,'Open','ReadWrite','None')
        try {
            Assert-WatchHost $ctx -Switching
            if ($Step -ceq 'Install') {
                Assert-WatchVersion $ctx $ctx.original $true
                Publish-WatchBundle $ctx
                try { Set-WatchVersion $ctx $Credential }
                catch {
                    Set-WatchVersion $ctx $Credential -Recover
                    throw 'Held watch switch rolled back'
                }
            } else { Set-WatchVersion $ctx $Credential -Recover }
        } finally { $lock.Dispose() }
    }
    $active=if ($Step -ceq 'Recover') { $ctx.original.pin } else { $ctx.next.pin }
    return [ordered]@{release=$ctx.release;ops=$active;selection=$ctx.record.selection
        held=$true;trading=$false;bound=$false}
}
