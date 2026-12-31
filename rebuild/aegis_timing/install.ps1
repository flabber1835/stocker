#requires -Version 5.1
# Dot-source only from the independently hash-verified owner stage.
function Get-RothTimingSource($Leaf) {
    if ($Leaf -ceq 'timing.py') { return [IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_ira\timing.py") }
    return Join-Path $PSScriptRoot $Leaf
}

function New-RothTimingPackage($Check) {
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD')}
    foreach ($leaf in 'worker.ps1','timing.mjs','timing_entry.py','timing.py') {
        $path=Get-RothTimingSource $leaf
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
    }
    $pins=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $pins[$leaf]=Get-RothFundingDigest $payload[$leaf] }
    $record=[ordered]@{version=1;build=$Check.build;sid=$Check.sid;run=$Check.run;boot=$Check.boot;ops=$Check.ops;files=$pins}
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Compress -Depth 4))
    $Check.pin=Get-RothFundingDigest $payload['release.json']
    return $payload
}

function Publish-RothTimingPackage($Check,$Payload) {
    $target=Get-RothTimingProgram
    $parent=[IO.Path]::GetDirectoryName($target)
    Assert-AegisRegular $parent $true
    Assert-AegisTransport (!(Test-Path -LiteralPath $target -ErrorAction Stop))
    $qualificationRoot=Join-Path $parent ('AegisMaxRoth529.stage-'+$Check.run)
    New-AegisQualificationFolder $Check.sid
    foreach ($leaf in $Payload.Keys) { Write-AegisQualificationFile $leaf $Payload[$leaf] }
    Assert-RothFundingPackage $qualificationRoot $Payload $Check.sid
    [IO.Directory]::Move($qualificationRoot,$target)
    Assert-RothFundingPackage $target $Payload $Check.sid
}

function Read-RothTimingPrivate($Path,$Sid,$Limit) {
    function Open-RothReaderData($Path) {
        Assert-RothReaderPrivate $Path $false $Sid
        return [IO.File]::Open($Path,'Open','Read',[IO.FileShare]'ReadWrite, Delete')
    }
    return Read-RothReaderData $Path $Limit
}

function Get-RothTimingSelection($Check,$Boot,$Engine) {
    $proofPath="$Engine\proof.json"
    Assert-RothReaderAccess $proofPath $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new($proofPath).Length -le 4096 -and
        (Get-FileHash -LiteralPath $proofPath).Hash -ieq $Check.proof)
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($proofPath))
    Assert-AegisTransport ($proof.sid -ceq $Check.sid -and $proof.close -ceq '2026-12-30')
    $frame=Get-RothFundingSelection $Check $Boot
    $service=$Check.service
    $key=$frame.shared_sha256
    Assert-AegisTransport ($frame.close -ceq '2026-12-31' -and $frame.next -ceq '2027-01-04' -and
        $key -cne $proof.shared_sha256 -and $frame.lineage -cne $proof.lineage)
    # The 5.5 publisher advances published.json only after NAS readback and detached restore.
    # Bind that pointer to the sealed selection, its verification object and the prior checkpoint.
    $seal=Read-RothTimingPrivate "$service\$key.seal" $Check.sid 64
    $raw=Read-RothTimingPrivate "$service\current.json" $Check.sid 1MB
    $row=$raw|ConvertFrom-Json
    $verified=@($row.objects | Where-Object name -CEQ "$key.verified.json")
    Assert-AegisTransport ($seal -ceq $frame.selection -and
        (Get-RothFundingDigest ([Text.Encoding]::UTF8.GetBytes($raw))) -ceq $seal -and
        $row.result.status -ceq 'verified' -and $row.result.voters -eq 60 -and
        $verified.Count -eq 1 -and $verified[0].sha -cmatch '\A[a-f0-9]{64}\z')
    $publication=(Read-RothTimingPrivate "$service\published.json" $Check.sid 8192) | ConvertFrom-Json
    $record=Read-RothTimingPrivate "$service\$key.checkpoint.json" $Check.sid 8192
    $checkpoint=$record|ConvertFrom-Json
    $prior=Read-RothTimingPrivate "$service\$($proof.shared_sha256).checkpoint.json" $Check.sid 8192
    $original=$prior|ConvertFrom-Json
    foreach ($field in 'close','lineage','shared_sha256') {
        Assert-AegisTransport ($row.previous.$field -ceq $proof.$field -and $original.$field -ceq $proof.$field -and
            $publication.$field -ceq $frame[$field] -and $checkpoint.$field -ceq $frame[$field])
    }
    foreach ($entry in $publication,$checkpoint,$original) {
        Assert-AegisTransport ($entry.held -is [bool] -and $entry.held -and $entry.trading -is [bool] -and !$entry.trading)
    }
    $frame.checkpoint=Get-RothFundingDigest ([Text.Encoding]::UTF8.GetBytes($record))
    Assert-AegisTransport ($publication.source -ceq 'independent' -and $publication.checkpoint_sha256 -ceq $frame.checkpoint -and
        $checkpoint.version -eq 1 -and $checkpoint.legacy -is [bool] -and !$checkpoint.legacy -and
        $checkpoint.seed -ceq $proof.shared_sha256 -and $checkpoint.seed_close -ceq $proof.close -and
        $checkpoint.seed_lineage -ceq $proof.lineage -and $checkpoint.verification_sha256 -ceq $verified[0].sha -and
        $checkpoint.previous_shared_sha256 -ceq $proof.shared_sha256 -and
        $checkpoint.previous_checkpoint_sha256 -ceq (Get-RothFundingDigest ([Text.Encoding]::UTF8.GetBytes($prior))))
    return $frame
}

function Confirm-RothTimingHost($Folder,$Check) {
    $build515='d65ad37f7072f6930d70a7cf7786870baaedd6e8'
    $build511='b019a571c4c303666bb65fca56a32d6f24f5a3ea'
    $build59='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a'
    $build55='698a09879769dff2d45e26c62bd887c09c031582'
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    Assert-AegisTransport ($Check.build -cnotin $build515,$build511,$build59,$build55,('0'*40))
    $status=Invoke-RothOpsUpgrade Verify $build515 $build511 $build59 $build55 $Check.proof
    Assert-AegisTransport ($status.held -and !$status.trading -and !$status.bound -and !$status.stop -and
        $status.scheduled -and $status.drill.issue -ceq 'none' -and $status.archive -ceq 'verified' -and
        $status.alert.basis -ceq 'prior-close-v1' -and $status.alert.next -ceq '2027-01-04' -and
        $status.evidence.issue -cnotin 'changed','identity' -and $status.evidence.detail -cne 'identity')
    $base=Get-RothOpsBases -Upgrade
    $job=$Folder.GetTask((Get-RothReaderName session))
    $pin=[regex]::Match($job.Definition.Actions.Item(1).Arguments,' -OpsPin ([0-9a-f]{64})\z').Groups[1].Value
    Assert-AegisTransport ($pin.Length -eq 64)
    $record=Read-RothOpsPin $base $pin
    Assert-RothOpsAccess $base $record $Check.sid
    $reviewed=Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1"
    Assert-AegisTransport ($record.build -ceq $build515 -and $record.engine -ceq $Check.proof -and
        $record.reader -ceq $build59 -and $record.support -ceq $build55 -and
        $record.files.'ops-worker.ps1' -ceq $reviewed.Hash -and
        !(Get-RothOpsStop $base.ops $Check.sid $base.prior))
    $observer=@{sid=$Check.sid;previous=$true;build511=$build515;run=$record.run;pin=$pin}
    $current=Get-RothOpsJob $Folder $observer $true
    Assert-AegisTransport ($current.Xml -ceq $job.Xml -and $current.Enabled -and $current.State -eq 3 -and
        !$current.GetInstances(0).Count -and $current.LastTaskResult -eq 0)
    $private515='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth515'
    $receipt=Read-RothOpsPrivate "$private515\completion.json" $Check.sid
    Assert-AegisTransport ($receipt.observed -eq $status.observed -and $receipt.pin -ceq $pin -and
        $receipt.boot -is [long] -and $receipt.boot -gt 0)
    $frame=Get-RothTimingSelection $Check $receipt.boot $base.engine
    Assert-AegisTransport ($status.alert.generation -ceq $frame.shared_sha256)
    $reference=[ordered]@{boot=$receipt.boot;ops=$pin;generation=$frame.selection;checkpoint=$frame.checkpoint;task=$current.Xml}
    $text=$reference|ConvertTo-Json -Compress
    if ($Check.ContainsKey('anchor')) {
        Assert-AegisTransport ($Check.anchor.Equals($text,[StringComparison]::Ordinal))
    } else {
        $Check.anchor=$text
        $Check.ops=$pin
        $Check.boot=$receipt.boot
        $Check.observer=$observer
    }
    # A normal Session completion may occur while the owner responds to Windows.
    # After staging, both its start time and its full completion record must stay fixed.
    $completion=$receipt|ConvertTo-Json -Compress
    if ($Check.ContainsKey('started')) {
        Assert-AegisTransport ($Check.sessionTime -eq $current.LastRunTime -and
            $Check.completion.Equals($completion,[StringComparison]::Ordinal))
    } else {
        $Check.sessionTime=$current.LastRunTime
        $Check.completion=$completion
    }
}

function Assert-RothTimingUnused($Folder,$Check) {
    Assert-RothTimingAbsent $Folder
    Assert-RothFundingAbsent $Folder
    foreach ($path in (Get-RothTimingProgram),$Check.private) {
        Assert-AegisTransport (!(Test-Path -LiteralPath $path -ErrorAction Stop))
    }
}

function ConvertFrom-RothTimingReceipt([string]$Text,$Check,[long]$Now) {
    Assert-AegisTransport ($Text.Length -le 1024 -and $Text -cmatch '\A[ -~]+\z')
    $receipt=$Text | ConvertFrom-Json
    Assert-AegisSplitKeys $receipt @('run','observed','report')
    Assert-AegisTransport ($receipt.report -is [pscustomobject] -and
        ($receipt.PSObject.Properties.Name -join ',') -ceq 'run,observed,report' -and
        ($receipt.report.PSObject.Properties.Name -join ',') -ceq
            'version,held,trading,bound,calls,assets,rows1,rows2,gzip,setup_ms,account_ms,headers1_ms,body1_ms,validate1_ms,headers2_ms,body2_ms,validate2_ms,bytes1,bytes2,decoded2,total_ms' -and
        $Text.Equals(($receipt|ConvertTo-Json -Compress -Depth 4),[StringComparison]::Ordinal) -and
        $receipt.run -is [string] -and $receipt.run -ceq $Check.run -and
        $receipt.observed -is [long] -and $receipt.observed -ge $Check.started -and
        $receipt.observed -le $Now -and $receipt.observed-$Check.started -lt 100000)
    Assert-RothTimingWindow $Check.started 120000
    Assert-RothTimingWindow $Now 0
    return ConvertFrom-TimingOutput ($receipt.report|ConvertTo-Json -Compress)
}

function Read-RothTimingReceipt($Check) {
    $root=$Check.private
    Assert-RothReaderPrivate $root $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $root -Force).Count -eq 2 -and
        (Read-RothTimingPrivate "$root\timing.claim" $Check.sid 32).Equals($Check.run,[StringComparison]::Ordinal))
    $text=Read-RothTimingPrivate "$root\timing.json" $Check.sid 1024
    return ConvertFrom-RothTimingReceipt $text $Check (Get-RothReaderClock)
}

function Invoke-RothTimingStep($Scheduler,$Check,[switch]$CheckOnly) {
    $stage529='verification'
    try {
        $folder529=$Scheduler.GetFolder('\')
        Assert-RothTimingWindow (Get-RothReaderClock) 145000
        Assert-RothTimingUnused $folder529 $Check
        Wait-RothTimingSlot $folder529 $Check
        Confirm-RothTimingHost $folder529 $Check
        if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
        $stage529='service approval'
        $account529="$env:COMPUTERNAME\AegisSvc"
        $credential529=Get-Credential -UserName $account529 -Message 'AegisSvc password for one read-only Roth 5.29 after-hours directory observation. No trading.'
        try {
            Assert-AegisTransport ($credential529 -and $credential529.UserName -ieq $account529 -and
                $credential529.Password.Length -gt 0)
            $stage529='Session interval'
            Wait-RothTimingSlot $folder529 $Check
            Confirm-RothTimingHost $folder529 $Check
            Assert-RothTimingUnused $folder529 $Check
            Assert-RothTimingLaunch $folder529 $Check -BeforeStage
            $stage529='protected package'
            $payload529=New-RothTimingPackage $Check
            Publish-RothTimingPackage $Check $payload529
            $null=Read-TimingPackage (Get-RothTimingProgram) $Check.pin
            $stage529='registration'
            Register-RothTimingJob $Scheduler $folder529 $Check $credential529
        } finally { if ($credential529) { $credential529.Password.Dispose() } }
        $stage529='single observation'
        Start-RothTimingJob $folder529 $Check
        $stage529='continuity'
        Confirm-RothTimingHost $folder529 $Check
        Assert-RothFundingPackage (Get-RothTimingProgram) $payload529 $Check.sid
        $stage529='receipt'
        $report529=Read-RothTimingReceipt $Check
    } catch { throw "Held timing observation blocked during $stage529" }
    finally {
        if ($Check.ContainsKey('registered') -and $Check.ContainsKey('retireTime')) {
            try { Remove-RothTimingJob $folder529 $Check }
            catch { throw 'Held timing observation blocked during retirement' }
        }
    }
    return $report529
}

function Invoke-RothTimingInstall($Build529,$PinnedSid,$Proof54,[switch]$CheckOnly) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    try {
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\task.ps1"
        . "$PSScriptRoot\..\aegis_reader\worker.ps1"
        . "$PSScriptRoot\..\aegis_ops\install.ps1"
        . "$PSScriptRoot\..\aegis_ops\task.ps1"
        . "$PSScriptRoot\..\aegis_ops\worker.ps1"
        . "$PSScriptRoot\..\aegis_ops\alerts.ps1"
        . "$PSScriptRoot\..\aegis_ops\upgrade.ps1"
        . "$PSScriptRoot\..\aegis_funding\install.ps1"
        . "$PSScriptRoot\..\aegis_funding\task.ps1"
        . "$PSScriptRoot\worker.ps1"
        . "$PSScriptRoot\task.ps1"
        Assert-AegisTransport ($Build529 -is [string] -and $Build529 -cmatch '\A[a-f0-9]{40}\z' -and
            $PinnedSid -is [string] -and $PinnedSid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
            $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z')
        $check529=@{build=$Build529;sid=$PinnedSid;proof=$Proof54;run=[guid]::NewGuid().ToString('N')
            private=Get-RothTimingPrivateRoot
            service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
        $scheduler529=Get-AegisRecoveryScheduler
    } catch { throw 'Held timing observation blocked during verification' }
    return Invoke-RothTimingStep $scheduler529 $check529 -CheckOnly:$CheckOnly
}
