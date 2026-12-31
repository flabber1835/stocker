#requires -Version 5.1
# Dot-source only from a separately verified, protected release. No enrollment,
# credential reads, task registration, forced stops, or changes to Display.
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\..\aegis_corona\install.ps1"

function Get-RothUpgradeFiles($Reviewed,$Manifest) {
    $files=Get-RothSupportFiles
    $files['roth_worker.ps1']=[IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_backup\roth_worker.ps1")
    $bundle=[ordered]@{}
    foreach ($leaf in $files.Keys) {
        $source=switch ($leaf) {
            'network.mjs' { 'rebuild/aegis_watch/network.mjs' }
            'roth_worker.ps1' { 'rebuild/aegis_backup/roth_worker.ps1' }
            default { "rebuild/aegis_roth/$leaf" }
        }
        Assert-AegisTransport ([IO.Path]::GetFullPath($files[$leaf]) -ceq
            [IO.Path]::GetFullPath((Join-Path $Reviewed $source)))
        $before=Read-CoronaBytes $Reviewed $Manifest "prior-support/$leaf"
        $after=Read-CoronaBytes $Reviewed $Manifest $source
        $bundle[$leaf]=@{bytes=$after;old=$Manifest."prior-support/$leaf".ToLowerInvariant()
            new=$Manifest.$source.ToLowerInvariant();original=(Join-Path $Reviewed "prior-support/$leaf")}
    }
    Assert-AegisTransport ($bundle.Count -eq 12 -and $bundle.Contains('retention.mjs') -and
        $bundle['worker.ps1'].old -cne $bundle['worker.ps1'].new -and
        $bundle['roth_worker.ps1'].old -cne $bundle['roth_worker.ps1'].new)
    return $bundle
}

function Get-RothUpgradeRoot($C,$Leaf) {
    if ($Leaf -ceq 'roth_worker.ps1') { return $C.engineRoot }
    return $C.root
}

function Get-RothUpgradeHash($Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
}

function Assert-RothUpgradeAccess($C,$Path,[bool]$Directory) {
    Assert-AegisRegular $Path $Directory
    $acl=Get-Acl -LiteralPath $Path -ErrorAction Stop
    $type=[Security.Principal.SecurityIdentifier]
    $allowed=@($C.sid,'S-1-5-18','S-1-5-32-544')
    Assert-AegisTransport ($acl.GetOwner($type).Value -cin $allowed)
    foreach ($entry in $acl.GetAccessRules($true,$true,$type)) {
        if ($entry.AccessControlType -eq 'Allow') {
            Assert-AegisTransport ($entry.IdentityReference.Value -cin $allowed)
        }
    }
}

function Get-RothUpgradeReceipt($C) {
    $path="$($C.storage)\published.json"
    Assert-RothUpgradeAccess $C $path $false
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 8192)
    $receipt=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    Assert-AegisSplitKeys $receipt @('slot','started','run','verified','close','source','probe','shared_sha256','lineage','held','trading')
    $key=$receipt.shared_sha256
    Assert-AegisTransport ($key -is [string] -and $key -cmatch '\A[a-f0-9]{64}\z' -and
        $receipt.held -is [bool] -and $receipt.held -and $receipt.trading -is [bool] -and !$receipt.trading -and
        [datetimeoffset]::Parse($receipt.verified) -le [datetimeoffset]::UtcNow)
    $selection="$($C.storage)\$key.selection.json"
    $seal="$($C.storage)\$key.seal"
    $current="$($C.storage)\current.json"
    foreach ($item in $selection,$seal,$current) { Assert-RothUpgradeAccess $C $item $false }
    $hash=Get-RothUpgradeHash $selection
    Assert-AegisTransport ([IO.FileInfo]::new($selection).Length -le 1MB -and
        [IO.FileInfo]::new($seal).Length -eq 64 -and [IO.File]::ReadAllText($seal) -ceq $hash -and
        (Get-RothUpgradeHash $current) -ceq $hash)
    $row=[IO.File]::ReadAllText($selection) | ConvertFrom-Json
    Assert-AegisTransport ($row.result.shared_sha256 -ceq $key -and $row.result.close -ceq $receipt.close -and
        $row.result.lineage -ceq $receipt.lineage -and $row.result.recovery_hold -and !$row.result.trading_enabled)
    return Get-RothUpgradeHash $path
}

function Get-RothUpgradeJournal($C,$Receipt) {
    $pairs=@(foreach ($leaf in $C.files.Keys) {
        $leaf+':'+$C.files[$leaf].old+':'+$C.files[$leaf].new
    })
    $stream=[IO.MemoryStream]::new([Text.Encoding]::ASCII.GetBytes(($pairs -join ',')))
    try { $release=Get-AegisHash $stream } finally { $stream.Dispose() }
    Assert-AegisTransport ($Receipt -is [string] -and $Receipt -cmatch '\A[a-f0-9]{64}\z')
    $record=[ordered]@{version=1;sid=$C.sid;build=$C.build;proof=$C.proof;release=$release
        settings=(Get-RothUpgradeHash "$($C.root)\settings.json");receipt=$Receipt}
    return ,[Text.Encoding]::ASCII.GetBytes(($record | ConvertTo-Json -Compress))
}

function Write-RothUpgradeFile($C,$Leaf,[byte[]]$Bytes,$Expected='') {
    $qualificationRoot=Get-RothUpgradeRoot $C $Leaf
    $path="$qualificationRoot\$Leaf"
    $stage='support-'+[guid]::NewGuid().ToString('N')+'.tmp'
    $temp="$qualificationRoot\$stage"
    Write-AegisQualificationFile $stage $Bytes
    Assert-CoronaBytes $temp $Bytes $C.sid
    $stream=[IO.File]::Open($temp,'Open','Write','None')
    try { $stream.Flush($true) } finally { $stream.Dispose() }
    if ($Expected) {
        Assert-CoronaAccess $path $false $C.sid
        Assert-AegisTransport ((Get-RothUpgradeHash $path) -ceq $Expected)
        [IO.File]::Replace($temp,$path,[NullString]::Value)
    } else { [IO.File]::Move($temp,$path) }
    Assert-CoronaBytes $path $Bytes $C.sid
}

function Get-RothUpgradeImage($C) {
    $allOld=$true
    $allNew=$true
    foreach ($leaf in $C.files.Keys) {
        $path=Join-Path (Get-RothUpgradeRoot $C $leaf) $leaf
        Assert-CoronaAccess $path $false $C.sid
        $hash=Get-RothUpgradeHash $path
        Assert-AegisTransport ($hash -cin $C.files[$leaf].old,$C.files[$leaf].new)
        $allOld=$allOld -and $hash -ceq $C.files[$leaf].old
        $allNew=$allNew -and $hash -ceq $C.files[$leaf].new
    }
    if ($allOld) { return 'prior' }
    if ($allNew) { return 'installed' }
    return 'partial'
}

function Assert-RothUpgradeEngine($C) {
    $path="$($C.engineRoot)\roth_worker.ps1"
    Assert-CoronaAccess $path $false $C.sid
    Assert-AegisTransport ((Get-Acl -LiteralPath $path).Sddl -ceq $C.engineAcl -and
        (Get-RothUpgradeHash "$($C.engineRoot)\proof.json") -ceq $C.proof)
    $null=Assert-AegisRothEngine $C.folder $C.engineProof $true
    $running=Read-AegisRothServiceRecord $C.engineProof Engine
    Assert-AegisTransport ($running.run -ceq $C.engineRun.run -and $running.pid -eq $C.engineRun.pid -and
        $running.started -ceq $C.engineRun.started -and $running.guid -ceq $C.engineRun.guid)
}

function Assert-RothUpgradeHost($C,[bool]$Previous) {
    if ($Previous) {
        $priorFiles=[ordered]@{}
        foreach ($leaf in $C.files.Keys) {
            if ($leaf -cne 'roth_worker.ps1') { $priorFiles[$leaf]=$C.files[$leaf].original }
        }
        function Get-RothSupportFiles { return $priorFiles }
    }
    Assert-RothUpgradeEngine $C
    $null=Invoke-RothSetup Verify $C.build $C.proof
}

function Get-RothUpgradeJob($C,$Role) {
    $enabled=$C.folder.GetTask("Aegis 5.5 Roth $Role").Enabled
    return Get-RothSupportJob $C.folder $Role $C.sid $C.build $enabled
}

function Assert-RothUpgradeWindow($C,[datetime]$Now) {
    foreach ($roleName in 'Market','Backup') {
        $plan=Get-RothSupportSchedule $roleName $C.sid $C.build
        foreach ($time in $plan.times) {
            $slot=$Now.Date.Add([TimeSpan]::Parse($time))
            Assert-AegisTransport ($slot -le $Now -or ($slot-$Now).TotalMinutes -gt 5)
        }
    }
}

function Suspend-RothUpgradeJobs($C) {
    foreach ($roleName in 'Market','Backup','Observe') {
        $job=Get-RothUpgradeJob $C $roleName
        if ($job.Enabled) { $job.Enabled=$false }
    }
    $watch=[Diagnostics.Stopwatch]::StartNew()
    foreach ($roleName in 'Market','Backup','Observe') {
        do {
            $job=Get-RothSupportJob $C.folder $roleName $C.sid $C.build $false
            if (!$job.GetInstances(0).Count -and $job.State -eq 1) { break }
            Assert-AegisTransport ($watch.Elapsed.TotalSeconds -lt 95)
            Start-Sleep -Milliseconds 500
        } while ($true)
    }
}

function Resume-RothUpgradeJobs($C) {
    $start=[datetime]::Now
    foreach ($roleName in 'Observe','Backup','Market') {
        $job=Get-RothUpgradeJob $C $roleName
        if (!$job.Enabled) { $job.Enabled=$true }
        $null=Get-RothSupportJob $C.folder $roleName $C.sid $C.build $true
    }
    $watch=[Diagnostics.Stopwatch]::StartNew()
    do {
        $job=Get-RothSupportJob $C.folder Observe $C.sid $C.build $true
        if ($job.LastRunTime -gt $start -and $job.LastTaskResult -eq 0 -and !$job.GetInstances(0).Count) { break }
        Assert-AegisTransport ($watch.Elapsed.TotalSeconds -lt 135)
        Start-Sleep -Seconds 2
    } while ($true)
    Assert-RothUpgradeHost $C $false
}

function Invoke-RothUpgradeTransition($C,$Step) {
    $prepared="$($C.root)\support-upgrade.json"
    $completed="$($C.root)\support-installed.json"
    $enrollment="$($C.root)\publication.json"
    $image=Get-RothUpgradeImage $C
    $initial=$Step -cin 'Check','Upgrade'
    $verify=$Step -ceq 'Verify'
    Assert-AegisTransport ($verify -eq (Test-Path -LiteralPath $completed) -and
        ($Step -ceq 'Recover') -eq (Test-Path -LiteralPath $prepared))
    foreach ($roleName in 'Market','Backup','Observe') {
        $job=Get-RothUpgradeJob $C $roleName
        if ($initial -or $verify) { Assert-AegisTransport $job.Enabled }
        if (!$verify -and $roleName -cne 'Observe') { Assert-AegisTransport (!$job.GetInstances(0).Count) }
    }
    if ($initial) {
        Assert-AegisTransport ($image -ceq 'prior' -and !(Test-Path -LiteralPath $enrollment))
        Assert-RothUpgradeHost $C $true
    } else {
        $path=if ($verify) { $completed } else { $prepared }
        Assert-CoronaAccess $path $false $C.sid
        Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 2048)
        $receipt=([IO.File]::ReadAllText($path) | ConvertFrom-Json).receipt
        Assert-CoronaBytes $path (Get-RothUpgradeJournal $C $receipt) $C.sid
        $pin=[Text.Encoding]::ASCII.GetBytes(([ordered]@{version=1;receipt=$receipt} | ConvertTo-Json -Compress))
        if (Test-Path -LiteralPath $enrollment) { Assert-CoronaBytes $enrollment $pin $C.sid }
        if ($verify) {
            Assert-AegisTransport ($image -ceq 'installed' -and (Test-Path -LiteralPath $enrollment))
            Assert-RothUpgradeHost $C $false
            return
        }
        if ($image -ceq 'installed') {
            Assert-CoronaBytes $enrollment $pin $C.sid
            Resume-RothUpgradeJobs $C
            [IO.File]::Move($prepared,$completed)
            return
        }
    }
    Assert-RothUpgradeWindow $C ([datetime]::Now)
    $lockPath="$($C.storage)\writer.lock"
    Assert-RothUpgradeAccess $C $lockPath $false
    $writer=[IO.File]::Open($lockPath,'Open','ReadWrite','None')
    try {
        $actual=Get-RothUpgradeReceipt $C
        if ($Step -ceq 'Check') { return }
        if ($initial) {
            $receipt=$actual
            Write-RothUpgradeFile $C support-upgrade.json (Get-RothUpgradeJournal $C $receipt)
        }
        Assert-AegisTransport ($receipt -ceq $actual)
        Suspend-RothUpgradeJobs $C
        $pin=[Text.Encoding]::ASCII.GetBytes(([ordered]@{version=1;receipt=$receipt} | ConvertTo-Json -Compress))
        if (!(Test-Path -LiteralPath $enrollment)) { Write-RothUpgradeFile $C publication.json $pin }
        Assert-CoronaBytes $enrollment $pin $C.sid
        Assert-RothUpgradeEngine $C
        foreach ($leaf in $C.files.Keys) {
            $pair=$C.files[$leaf]
            $path=Join-Path (Get-RothUpgradeRoot $C $leaf) $leaf
            if ((Get-RothUpgradeHash $path) -cne $pair.new) {
                Write-RothUpgradeFile $C $leaf $pair.bytes $pair.old
            }
        }
        Assert-RothUpgradeEngine $C
        Assert-AegisTransport ((Get-RothUpgradeImage $C) -ceq 'installed')
        Assert-CoronaBytes $prepared (Get-RothUpgradeJournal $C $receipt) $C.sid
    } finally { $writer.Dispose() }
    Resume-RothUpgradeJobs $C
    [IO.File]::Move($prepared,$completed)
}

function Invoke-RothSupportUpgrade($Step,$Build,$ProofHash,$Manifest) {
    Assert-AegisTransport ($Step -is [string] -and $Step -cin 'Check','Upgrade','Verify','Recover' -and
        $Build -cmatch '\A[0-9a-f]{40}\z' -and $ProofHash -cmatch '\A[0-9a-f]{64}\z' -and
        (Get-RothSupportZone) -ceq 'Pacific Standard Time')
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $root='C:\ProgramData\AegisMaxRoth55'
    $storage='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'
    $engineRoot='C:\ProgramData\AegisMaxRoth54'
    $proofPath="$engineRoot\proof.json"
    $sid=(Get-LocalUser -Name AegisSvc).SID.Value
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $sid
    Assert-CoronaAccess $root $true $sid
    Assert-CoronaAccess $engineRoot $true $sid
    Assert-CoronaAccess "$engineRoot\roth_worker.ps1" $false $sid
    Assert-CoronaAccess $proofPath $false $sid
    Assert-AegisTransport ((Get-RothUpgradeHash $proofPath) -ceq $ProofHash -and
        !(Test-Path -LiteralPath "$root\corona-transition.json"))
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($proofPath))
    Assert-AegisTransport ($proof.sid -ceq $sid)
    $null=Assert-AegisRothEngine $folder $proof $true
    foreach ($leaf in 'settings.json','market.bin','checks.bin') { Assert-CoronaAccess "$root\$leaf" $false $sid }
    $display=Get-RothSupportJob $folder Display $sid $Build $true
    $drill=Get-RothSupportJob $folder Drill $sid $Build $false
    Assert-AegisTransport ($display.State -eq 4 -and $display.GetInstances(0).Count -eq 1 -and
        $drill.State -eq 1 -and !$drill.GetInstances(0).Count)
    $reviewed=[IO.Path]::GetFullPath("$PSScriptRoot\..\..")
    $bundle=Get-RothUpgradeFiles $reviewed $Manifest
    $context=@{root=$root;storage=$storage;folder=$folder;sid=$sid;files=$bundle;build=$Build;proof=$ProofHash
        engineRoot=$engineRoot;engineProof=$proof;engineRun=(Read-AegisRothServiceRecord $proof Engine)
        engineAcl=(Get-Acl -LiteralPath "$engineRoot\roth_worker.ps1").Sddl}
    Assert-RothUpgradeAccess $context $storage $true
    if ($Step -cin 'Check','Verify') { Invoke-RothUpgradeTransition $context $Step; return }
    $gate=[IO.File]::Open("$root\support-upgrade.lock",'OpenOrCreate','ReadWrite','None')
    try { Invoke-RothUpgradeTransition $context $Step }
    finally { $gate.Dispose() }
}
