#requires -Version 5.1
# Only dot-source from the owner launcher after its source manifest was verified.
function New-RothCapturePackage($Check) {
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD')}
    foreach ($leaf in 'worker.ps1','capture.mjs','diagnose.py','transport.ps1') {
        $path=if ($leaf -ceq 'transport.ps1') { "$PSScriptRoot\..\aegis_timing\worker.ps1" }
            else { Join-Path $PSScriptRoot $leaf }
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
    }
    $pins=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $pins[$leaf]=Get-RothFundingDigest $payload[$leaf] }
    $modules=[ordered]@{}
    foreach ($leaf in 'pipe.mjs','store.mjs','guest.py','collect.py','provider.py') {
        $modules[$leaf]=(Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_roth\$leaf").Hash
    }
    $record=[ordered]@{version=1;build=$Check.build;sid=$Check.sid;run=$Check.run;boot=$Check.boot
        engine=$Check.engine;latest=$Check.latest;ops=$Check.ops;files=$pins;modules=$modules}
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Compress -Depth 4))
    $Check.pin=Get-RothFundingDigest $payload['release.json']
    return $payload
}

function Publish-RothCapturePackage($Check,$Payload) {
    $target=Get-RothCaptureProgram
    $parent=[IO.Path]::GetDirectoryName($target)
    Assert-AegisRegular $parent $true
    Assert-AegisTransport (!(Test-Path -LiteralPath $target -ErrorAction Stop))
    $qualificationRoot=Join-Path $parent ('AegisMaxRoth532.stage-'+$Check.run)
    New-AegisQualificationFolder $Check.sid
    foreach ($leaf in $Payload.Keys) { Write-AegisQualificationFile $leaf $Payload[$leaf] }
    Assert-RothFundingPackage $qualificationRoot $Payload $Check.sid
    [IO.Directory]::Move($qualificationRoot,$target)
    Assert-RothFundingPackage $target $Payload $Check.sid
}

function Confirm-RothCaptureHost($Folder,$Check,[switch]$Completed) {
    Assert-RothCaptureSlot $Folder $Check -Completed:$Completed
    Assert-RothReaderAbsent $Folder opening
    $bases=Get-RothOpsBases -Upgrade
    $sid=$Check.sid
    $session=$Folder.GetTask((Get-RothReaderName session))
    $pin=[regex]::Match($session.Definition.Actions.Item(1).Arguments,' -OpsPin ([0-9a-f]{64})\z').Groups[1].Value
    Assert-AegisTransport ($pin.Length -eq 64)
    $ops=Read-RothOpsPin $bases $pin
    Assert-RothOpsAccess $bases $ops $sid
    $config=Confirm-RothSupportBytes $bases.support $sid '698a09879769dff2d45e26c62bd887c09c031582'
    Assert-AegisTransport ($ops.build -ceq 'd65ad37f7072f6930d70a7cf7786870baaedd6e8' -and
        $ops.files.'ops-worker.ps1' -ceq (Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1").Hash -and
        $ops.engine -ceq $Check.proof -and $ops.support -ceq $config.build -and
        $ops.reader -ceq 'fdfcbaec8467c2f06a731486dbcfddaccf8ec13a' -and
        !(Get-RothOpsStop $bases.ops $sid $bases.prior) -and
        !(Test-Path -LiteralPath 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth59\identity.hold' -ErrorAction Stop))
    $observer=@{sid=$sid;previous=$true;build511=$ops.build;run=$ops.run;pin=$pin}
    $job=Get-RothOpsJob $Folder $observer $true
    Assert-AegisTransport ($job.Enabled -and $job.Xml -ceq $session.Xml)
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText("$($bases.engine)\proof.json"))
    $engine=Read-AegisRothServiceRecord $proof Engine
    $dir=$Check.service
    Assert-RothReaderPrivate $dir $true $sid
    Assert-RothReaderPrivate "$dir\shared" $true $sid
    $raw=Read-RothTimingPrivate "$dir\current.json" $sid 1MB
    $receipt=Read-RothTimingPrivate "$dir\published.json" $sid 8192
    Assert-CaptureState ($raw|ConvertFrom-Json) ($receipt|ConvertFrom-Json) $config.seed
    Assert-AegisTransport ($proof.sid -ceq $sid -and $config.seed.close -ceq $proof.close -and
        $config.seed.shared_sha256 -ceq $proof.shared_sha256 -and $config.seed.lineage -ceq $proof.lineage -and
        @(Get-ChildItem -LiteralPath $dir -Force | Where-Object { $_.Name -match '\.(pending|ahead)\z' }).Count -eq 0 -and
        !(Test-Path -LiteralPath "$dir\shared\2026-12-31.sha256" -ErrorAction Stop))
    $anchor=$raw+'|'+$receipt+'|'+$job.Xml
    if ($Check.ContainsKey('anchor')) {
        Assert-AegisTransport ($Check.anchor.Equals($anchor,[StringComparison]::Ordinal) -and
            $Check.ops -ceq $pin -and $Check.engine -ceq $engine.run -and $Check.boot -eq [long]$engine.boot)
    } else {
        $Check.anchor=$anchor
        $Check.ops=$pin
        $Check.engine=$engine.run
        $Check.boot=[long]$engine.boot
    }
}

function Assert-CaptureUnused($Folder,$Check) {
    Assert-RothCaptureAbsent $Folder
    foreach ($path in (Get-RothCaptureProgram),$Check.private) {
        Assert-AegisTransport (!(Test-Path -LiteralPath $path -ErrorAction Stop))
    }
}

function Read-CaptureResult($Check) {
    $private=$Check.private
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-RothTimingPrivate "$private\capture.claim" $Check.sid 32).Equals($Check.run,[StringComparison]::Ordinal))
    return Confirm-CaptureCode (Read-RothTimingPrivate "$private\capture.code" $Check.sid 64)
}

function Invoke-RothCaptureStep($Scheduler,$Check,[switch]$CheckOnly) {
    $phase532='verification'
    $credential532=$null
    try {
        $folder532=$Scheduler.GetFolder('\')
        Assert-CaptureUnused $folder532 $Check
        Confirm-RothCaptureHost $folder532 $Check
        if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
        $phase532='service approval'
        $account532="$env:COMPUTERNAME\AegisSvc"
        $credential532=Get-Credential -UserName $account532 -Message 'AegisSvc password for one read-only market capture diagnostic. No account reads or orders.'
        try {
            Assert-AegisTransport ($credential532 -and $credential532.UserName -ieq $account532 -and
                $credential532.Password.Length -gt 0)
            $phase532='recheck'
            Assert-CaptureUnused $folder532 $Check
            Confirm-RothCaptureHost $folder532 $Check
            $phase532='protected package'
            $payload532=New-RothCapturePackage $Check
            Publish-RothCapturePackage $Check $payload532
            $null=Read-CapturePackage (Get-RothCaptureProgram) $Check.pin
            $phase532='registration'
            Register-RothCaptureJob $Scheduler $folder532 $Check $credential532
        } finally { if ($credential532) { $credential532.Password.Dispose() } }
        $phase532='one collection'
        Start-RothCaptureJob $folder532 $Check
        $phase532='continuity'
        Confirm-RothCaptureHost $folder532 $Check -Completed
        Assert-RothFundingPackage (Get-RothCaptureProgram) $payload532 $Check.sid
        $phase532='receipt'
        $result532=Read-CaptureResult $Check
    } catch { throw "Held capture diagnostic blocked during $phase532" }
    finally {
        if ($Check.ContainsKey('registered') -and $Check.ContainsKey('retireTime')) {
            try { Remove-RothCaptureJob $folder532 $Check }
            catch { throw 'Held capture diagnostic blocked during retirement' }
        }
    }
    return [ordered]@{held=$true;trading=$false;bound=$false;code=$result532}
}

function Invoke-RothCaptureInstall($Build532,$PinnedSid,$Proof54,[switch]$CheckOnly) {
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
        . "$PSScriptRoot\..\aegis_timing\install.ps1"
        . "$PSScriptRoot\..\aegis_roth\jobs.ps1"
        . "$PSScriptRoot\worker.ps1"
        . "$PSScriptRoot\task.ps1"
        Assert-AegisTransport ($Build532 -is [string] -and $Build532 -cmatch '\A[a-f0-9]{40}\z' -and
            $PinnedSid -is [string] -and $PinnedSid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
            $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z')
        $check532=@{build=$Build532;sid=$PinnedSid;proof=$Proof54;run=[guid]::NewGuid().ToString('N')
            private=Get-RothCapturePrivateRoot
            service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
        $scheduler532=Get-AegisRecoveryScheduler
    } catch { throw 'Held capture diagnostic blocked during verification' }
    return Invoke-RothCaptureStep $scheduler532 $check532 -CheckOnly:$CheckOnly
}
