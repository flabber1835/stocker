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
    $qualificationRoot=Join-Path $parent ('AegisMaxRoth526.stage-'+$Check.run)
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
    # The held timing experiment uses the frozen 5.4 seed only.
    $proofPath="$Engine\proof.json"
    Assert-RothReaderAccess $proofPath $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new($proofPath).Length -le 4096 -and
        (Get-FileHash -LiteralPath $proofPath).Hash -ieq $Check.proof)
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($proofPath))
    Assert-AegisTransport ($proof.sid -ceq $Check.sid -and $proof.close -ceq '2026-12-30')
    $frame=@{source='seed';boot=$Boot;checked=(Get-RothReaderClock);close=$proof.close;next='2026-12-31'
        shared_sha256=$proof.shared_sha256;lineage=$proof.lineage}
    $timingSid=$Check.sid
    function Open-RothReaderData($Path) {
        Assert-RothReaderPrivate $Path $false $timingSid
        return [IO.File]::Open($Path,'Open','Read',[IO.FileShare]'ReadWrite, Delete')
    }
    Assert-RothReaderPrivate $Check.service $true $Check.sid
    $selected=Assert-RothReaderSelection $Check.service $frame opening
    $market=($selected|ConvertFrom-Json).result
    Assert-AegisTransport ($market.recovery_hold -is [bool] -and $market.recovery_hold -and
        $market.trading_enabled -is [bool] -and !$market.trading_enabled -and
        $market.deadline -is [long] -and $market.deadline -gt (Get-RothReaderClock))
    $frame.selection=Get-RothFundingDigest ([Text.Encoding]::UTF8.GetBytes($selected))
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
        $status.alert.basis -ceq 'prior-close-v1' -and $status.alert.next -ceq '2026-12-31' -and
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
    $reference=[ordered]@{boot=$receipt.boot;ops=$pin;generation=$frame.selection;task=$current.Xml}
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
            'version,held,trading,bound,calls,assets,rows1,rows2,setup_ms,first_ms,second_ms,clock_ms,read_ms,total_ms,passed' -and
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
    $stage526='verification'
    try {
        $folder526=$Scheduler.GetFolder('\')
        Assert-RothTimingWindow (Get-RothReaderClock) 145000
        Assert-RothTimingUnused $folder526 $Check
        Wait-RothTimingSlot $folder526 $Check
        Confirm-RothTimingHost $folder526 $Check
        if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
        $stage526='service approval'
        $account526="$env:COMPUTERNAME\AegisSvc"
        $credential526=Get-Credential -UserName $account526 -Message 'AegisSvc password for one read-only Roth 5.26 prepared connection timing observation. No trading.'
        try {
            Assert-AegisTransport ($credential526 -and $credential526.UserName -ieq $account526 -and
                $credential526.Password.Length -gt 0)
            $stage526='Session interval'
            Wait-RothTimingSlot $folder526 $Check
            Confirm-RothTimingHost $folder526 $Check
            Assert-RothTimingUnused $folder526 $Check
            Assert-RothTimingLaunch $folder526 $Check -BeforeStage
            $stage526='protected package'
            $payload526=New-RothTimingPackage $Check
            Publish-RothTimingPackage $Check $payload526
            $null=Read-TimingPackage (Get-RothTimingProgram) $Check.pin
            $stage526='registration'
            Register-RothTimingJob $Scheduler $folder526 $Check $credential526
        } finally { if ($credential526) { $credential526.Password.Dispose() } }
        $stage526='single observation'
        Start-RothTimingJob $folder526 $Check
        $stage526='continuity'
        Confirm-RothTimingHost $folder526 $Check
        Assert-RothFundingPackage (Get-RothTimingProgram) $payload526 $Check.sid
        $stage526='receipt'
        $report526=Read-RothTimingReceipt $Check
        $stage526='retirement'
        Remove-RothTimingJob $folder526 $Check
        return $report526
    } catch { throw "Held timing observation blocked during $stage526" }
}

function Invoke-RothTimingInstall([Alias('Build524')]$Build526,$PinnedSid,$Proof54,[switch]$CheckOnly) {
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
        Assert-AegisTransport ($Build526 -is [string] -and $Build526 -cmatch '\A[a-f0-9]{40}\z' -and
            $PinnedSid -is [string] -and $PinnedSid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
            $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z')
        $check526=@{build=$Build526;sid=$PinnedSid;proof=$Proof54;run=[guid]::NewGuid().ToString('N')
            private=Get-RothTimingPrivateRoot
            service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
        $scheduler526=Get-AegisRecoveryScheduler
    } catch { throw 'Held timing observation blocked during verification' }
    return Invoke-RothTimingStep $scheduler526 $check526 -CheckOnly:$CheckOnly
}
