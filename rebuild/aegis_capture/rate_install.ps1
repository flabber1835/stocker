#requires -Version 5.1
# Dot-source only from the authenticated release. All prior bytes stay in place.
function Get-RateAdvanceSource { return "$PSScriptRoot\advance.py" }

function Get-RateHistoricalPins {
    # These two files changed since e913d4ec. Use the LF blob digests of that
    # reviewed build, never a hash supplied by the old installation itself.
    return @{
        'worker.ps1'='e50cc52f8cf4f278913aa37d04b21c694f7c7ebfc2b73ff804d3cec54f762546'
        'review.mjs'='b1b76c584d47088bc58f4d5c4d3e420ca73f1aa31e97b20e2294095b1a82b1fa'
    }
}

function New-RothRatePackage($Check,[switch]$ReviewPinOnly,[switch]$ReplayPinOnly,[switch]$DiagnosticPinOnly) {
    $replay=$Check.ContainsKey('reviewProgram') -and !$ReviewPinOnly
    Assert-AegisTransport ((!$ReplayPinOnly -and !$DiagnosticPinOnly) -or ($replay -and !($ReplayPinOnly -and $DiagnosticPinOnly)))
    $notices=$Check.ContainsKey('completedManifest')
    $spin=$Check.ContainsKey('noticeManifest')
    $duplicate=$Check.ContainsKey('spinManifest')
    $inventory=$Check.ContainsKey('duplicateProgram')
    $watch=$Check.ContainsKey('inventoryProgram')
    Assert-AegisTransport (!$watch -or $inventory)
    Assert-AegisTransport (!$inventory -or $duplicate)
    Assert-AegisTransport (!$duplicate -or $spin)
    Assert-AegisTransport (!$spin -or $notices)
    Assert-AegisTransport (!$notices -or ($replay -and !$ReplayPinOnly -and !$DiagnosticPinOnly))
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD')}
    foreach ($leaf in (Get-RateFiles -Replay:$replay -Notices:$notices -Spin:$spin -Duplicate:$duplicate -Inventory:$inventory -Watch:$watch)) {
        $path=switch ($leaf) {
            'worker.ps1' { "$PSScriptRoot\rate_worker.ps1" }
            'proof.ps1' { "$PSScriptRoot\worker.ps1" }
            'transport.ps1' { "$PSScriptRoot\..\aegis_timing\worker.ps1" }
            'advance.py' { Get-RateAdvanceSource }
            default { Join-Path $PSScriptRoot $leaf }
        }
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
    }
    $pins=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $pins[$leaf]=Get-RothFundingDigest $payload[$leaf] }
    if ($ReviewPinOnly -or $ReplayPinOnly -or $DiagnosticPinOnly) {
        $historical=if ($ReviewPinOnly) { Get-RateHistoricalPins }
            elseif ($ReplayPinOnly) { Get-RateReplayPins }
            else { Get-RateDiagnosticPins }
        foreach ($leaf in $historical.Keys) { $pins[$leaf]=$historical[$leaf] }
    }
    $record=[ordered]@{version=1;build=$Check.build;sid=$Check.sid;run=$Check.run;boot=$Check.boot;engine=$Check.engine
        latest=$Check.latest;prior=$Check.prior;ops=$Check.ops;files=$pins;modules=$Check.modules
        capture=$Check.capture;claim=$Check.claim;receipt=$Check.receipt;selection=$Check.selection}
    if ($replay) {
        $record.review=$Check.review
        $record.reviewRun=$Check.reviewRun
        if (!$ReplayPinOnly) {
            $record.replay=$Check.replay
            $record.replayRun=$Check.replayRun
            if (!$DiagnosticPinOnly) {
                $record.diagnostic=$Check.diagnostic
                $record.diagnosticRun=$Check.diagnosticRun
            }
        }
    }
    if ($notices) {
        $record.paired=$Check.paired
        $record.pairedRun=$Check.pairedRun
        $record.historicalSelection=$Check.historicalSelection
    }
    if ($spin) {
        $record.notice=$Check.notice
        $record.noticeRun=$Check.noticeRun
        $record.noticeSelection=$Check.noticeSelection
    }
    if ($duplicate) {
        foreach ($name in 'spin','spinRun','spinSelection','spinCompletion','result') {
            $record[$name]=$Check[$name]
        }
    }
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Compress -Depth 4))
    $Check.pin=Get-RothFundingDigest $payload['release.json']
    if ($ReviewPinOnly -or $ReplayPinOnly -or $DiagnosticPinOnly) { return }
    return $payload
}

function Confirm-RothPriorReview($Check,[switch]$PriorReplay,[switch]$PriorDiagnostic) {
    $key=if ($PriorDiagnostic) { 'diagnostic' } elseif ($PriorReplay) { 'replay' } else { 'review' }
    $root=$Check[$key+'Program']
    $private=$Check[$key+'Private']
    Assert-RothReaderAccess $root $true $Check.sid
    Assert-RothReaderAccess "$root\release.json" $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new("$root\release.json").Length -le 8192)
    $pin=(Get-FileHash -LiteralPath "$root\release.json").Hash.ToLowerInvariant()
    $old=Read-RateReview $root $private $Check $pin -PriorReplay:$PriorReplay -PriorDiagnostic:$PriorDiagnostic
    if ($Check.ContainsKey($key)) {
        Assert-AegisTransport ($Check[$key] -ceq $pin -and $Check[$key+'Run'] -ceq $old.run)
    } else {
        # Reconstruct each original manifest in order. Only the five job-specific
        # values come from that generation, never the earlier evidence pins.
        $original=$Check.Clone()
        foreach ($field in 'build','run','boot','engine','latest') { $original[$field]=$old.$field }
        New-RothRatePackage $original -ReviewPinOnly:(!$PriorReplay -and !$PriorDiagnostic) -ReplayPinOnly:$PriorReplay -DiagnosticPinOnly:$PriorDiagnostic
        Assert-AegisTransport ($original.pin -ceq $pin)
        $Check[$key]=$pin
        $Check[$key+'Run']=$old.run
    }
}

function Assert-RateEngine($Folder,$Check) {
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText('C:\ProgramData\AegisMaxRoth54\proof.json'))
    Assert-AegisTransport ($proof.sid -ceq $Check.sid -and $proof.shared_sha256 -ceq $Check.seed.shared_sha256)
    $null=Assert-AegisRothEngine $Folder $proof $true
}

function Confirm-RothRateHost($Folder,$Check,[switch]$Completed) {
    Confirm-RothCaptureHost $Folder $Check -Completed:$Completed
    Assert-RateEngine $Folder $Check
    $sid=$Check.sid
    $root=$Check.program
    Assert-RothReaderAccess $root $true $sid
    Assert-RothReaderAccess "$root\release.json" $false $sid
    $pin=(Get-FileHash -LiteralPath "$root\release.json").Hash.ToLowerInvariant()
    $old=Read-CapturePackage $root $pin
    $original=@{build='b63d0121713115bc9d426ab047fdf103a01d120a';sid=$sid;prior=$Check.prior;ops=$Check.ops
        run=$old.run;boot=$old.boot;engine=$old.engine;latest=$old.latest}
    $files=New-RothCapturePackage $original -OriginalVault
    Assert-RothFundingPackage $root $files $sid
    Assert-AegisTransport ($pin -ceq $original.pin -and $old.run -is [string] -and
        $old.run -cnotin $Check.prior,$Check.run -and $old.engine -is [string] -and
        $old.engine -cmatch '\A[a-f0-9]{32}\z' -and $old.boot -gt 0 -and $old.boot -le $Check.boot -and
        $old.latest -is [long] -and $old.latest -gt 1798755600000L -and $old.latest -le 1798778100000L)
    $evidence=$Check.evidence
    Assert-RothReaderPrivate $evidence $true $sid
    $receipt=Get-RateDigest (Read-CaptureText "$evidence\review.json" 4096 $sid)
    $base=$Check.service
    $selection=(Read-RothTimingPrivate "$base\current.json" $sid 1MB)+'|'+(Read-RothTimingPrivate "$base\published.json" $sid 8192)
    Assert-AegisTransport ($Check.anchor.StartsWith(($selection+'|'),[StringComparison]::Ordinal))
    $selectionPin=Get-RateDigest $selection
    if ($Check.ContainsKey('capture')) {
        Assert-AegisTransport ($Check.capture -ceq $pin -and $Check.claim -ceq $old.run -and
            $Check.receipt -ceq $receipt -and $Check.selection -ceq $selectionPin)
    } else {
        $Check.capture=$pin
        $Check.claim=$old.run
        $Check.modules=$old.modules
        $Check.receipt=$receipt
        $Check.selection=$selectionPin
    }
    if ($Check.ContainsKey('inventoryProgram')) {
        $null=Confirm-RothWatchProof $Check $Check.completedManifest $Check.noticeManifest $Check.spinManifest
    } elseif ($Check.ContainsKey('duplicateProgram')) {
        $null=Confirm-RothInventoryProof $Check $Check.completedManifest $Check.noticeManifest $Check.spinManifest
    } elseif ($Check.ContainsKey('spinManifest')) {
        # The transfer proof checks the captured files and the entire prior chain.
        $null=Confirm-RothDuplicateProof $Check $Check.completedManifest $Check.noticeManifest $Check.spinManifest
    } else {
        Assert-RateCustody $root $evidence $Check $Check.seed
        if ($Check.ContainsKey('noticeManifest')) {
            Confirm-RothSpinProof $Check $Check.completedManifest $Check.noticeManifest
        } elseif ($Check.ContainsKey('completedManifest')) {
            $null=Confirm-RothNoticesProof $Check $Check.completedManifest
        } elseif ($Check.ContainsKey('reviewProgram')) {
            Confirm-RothPriorReview $Check
            Confirm-RothPriorReview $Check -PriorReplay
            Confirm-RothPriorReview $Check -PriorDiagnostic
        }
    }
    Assert-RateObservation (Read-RothTimingPrivate "$base\status.json" $sid 1024) $Check.boot (Get-RothCaptureClock)
}

function Read-RateResult($Check) {
    if ($Check.ContainsKey('completedManifest')) {
        $spin=$Check.ContainsKey('noticeManifest')
        $duplicate=$Check.ContainsKey('spinManifest')
        $inventory=$Check.ContainsKey('duplicateProgram')
        $watch=$Check.ContainsKey('inventoryProgram')
        $name=if ($watch) { 'watch' } elseif ($inventory) { 'inventory' } elseif ($duplicate) { 'duplicate' }
            elseif ($spin) { 'spin' } else { 'notice' }
        Assert-CapturePrivate $Check.private $true $Check.sid
        Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Check.private -Force).Count -eq 2 -and
            (Read-CaptureText "$($Check.private)\$name.claim" 32 $Check.sid) -ceq $Check.run)
        if ($watch) { return Confirm-WatchCode (Read-CaptureText "$($Check.private)\watch.code" 1024 $Check.sid) }
        if ($inventory) { return Confirm-InventoryCode (Read-CaptureText "$($Check.private)\inventory.code" 40 $Check.sid) }
        if ($duplicate) { return Confirm-DuplicateCode (Read-CaptureText "$($Check.private)\duplicate.code" 1024 $Check.sid) }
        if ($spin) { return Confirm-SpinCode (Read-CaptureText "$($Check.private)\spin.code" 128 $Check.sid) }
        return Confirm-NoticeCode (Read-CaptureText "$($Check.private)\notice.code" 8192 $Check.sid)
    }
    return Read-RateOutcome $Check.private $Check.sid $Check.run -Replay:($Check.ContainsKey('reviewProgram'))
}

function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
    $folder=$Scheduler.GetFolder('\')
    Assert-CaptureUnused $folder $Check
    Confirm-RothRateHost $folder $Check
    if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
    $account="$env:COMPUTERNAME\AegisSvc"
    $replay=$Check.ContainsKey('reviewProgram')
    $notices=$Check.ContainsKey('completedManifest')
    $spin=$Check.ContainsKey('noticeManifest')
    $duplicate=$Check.ContainsKey('spinManifest')
    $inventory=$Check.ContainsKey('duplicateProgram')
    $watch=$Check.ContainsKey('inventoryProgram')
    $operation=if ($watch) { 'future spin-off comparison' } elseif ($inventory) { 'FLEX identity inventory' }
        elseif ($duplicate) { 'FLEX duplicate review' }
        elseif ($spin) { 'spin-off review' } elseif ($notices) { 'announcement review' }
        elseif ($replay) { 'paired replay' } else { 'comparison' }
    $credential=Get-Credential -UserName $account -Message "AegisSvc password for one offline $operation of held market evidence. No broker access or trading."
    try {
        try {
            Assert-AegisTransport ($credential -and $credential.UserName -ieq $account -and $credential.Password.Length -gt 0)
            Assert-CaptureUnused $folder $Check
            Confirm-RothRateHost $folder $Check
            $payload=New-RothRatePackage $Check
            Publish-RothCapturePackage $Check $payload
            $null=Read-RatePackage (Get-RothCaptureProgram) $Check.pin -Replay:$replay -Notices:$notices -Spin:$spin -Duplicate:$duplicate -Inventory:$inventory -Watch:$watch
            Register-RothCaptureJob $Scheduler $folder $Check $credential
        } finally { if ($credential) { $credential.Password.Dispose() } }
        Start-RothCaptureJob $folder $Check
    } finally {
        if ($Check.ContainsKey('registered') -and $Check.ContainsKey('retireTime')) {
            Remove-RothCaptureJob $folder $Check
        }
    }
    Assert-RothCaptureAbsent $folder
    Assert-RothFundingPackage (Get-RothCaptureProgram) $payload $Check.sid
    Confirm-RothRateHost $folder $Check -Completed
    $code=Read-RateResult $Check
    return [ordered]@{held=$true;trading=$false;bound=$false;code=$code}
}

function Invoke-RothRateReplayInstall($SignedBuild,$sid59,$anchor59,[switch]$CheckOnly) {
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -CheckOnly:$CheckOnly
}

# Require the external digest from the separate, protected administrator
# reading. A prior failure string by itself never selects this procedure.
function Invoke-RothNoticeInstall($SignedBuild,$sid59,$anchor59,$CompletedManifest,[switch]$CheckOnly) {
    if ($CompletedManifest -isnot [string] -or $CompletedManifest -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Missing anchor' }
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -CheckOnly:$CheckOnly -CompletedManifest $CompletedManifest
}

function Invoke-RothSpinInstall($SignedBuild,$sid59,$anchor59,$CompletedManifest,$NoticeManifest,[switch]$CheckOnly) {
    if ($CompletedManifest -isnot [string] -or
        !$CompletedManifest.Equals('638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc',[StringComparison]::Ordinal) -or
        $NoticeManifest -isnot [string] -or $NoticeManifest -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Missing spin proof' }
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -CheckOnly:$CheckOnly `
        -CompletedManifest $CompletedManifest -NoticeManifest $NoticeManifest
}

function Invoke-RothDuplicateInstall($SignedBuild,$sid59,$anchor59,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$CheckOnly) {
    if ($args.Count -ne 0) { throw 'Unexpected duplicate inputs' }
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -CheckOnly:$CheckOnly `
        -CompletedManifest $CompletedManifest -NoticeManifest $NoticeManifest -SpinManifest $SpinManifest
}

function Invoke-RothInventoryInstall($SignedBuild,$sid59,$anchor59,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$CheckOnly) {
    if ($args.Count -ne 0) { throw 'Unexpected inventory inputs' }
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -Inventory -CheckOnly:$CheckOnly `
        -CompletedManifest $CompletedManifest -NoticeManifest $NoticeManifest -SpinManifest $SpinManifest
}

function Invoke-RothWatchInstall($SignedBuild,$sid59,$anchor59,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$CheckOnly) {
    if ($args.Count -ne 0) { throw 'Unexpected watch inputs' }
    $proof=@{CompletedManifest=$CompletedManifest;NoticeManifest=$NoticeManifest;SpinManifest=$SpinManifest}
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -Inventory -Watch @proof -CheckOnly:$CheckOnly
}

function Invoke-RothLabExport($SignedBuild,$sid59,$anchor59,$CompletedManifest,$NoticeManifest,$SpinManifest,$InteractiveSid) {
    if ($args.Count -ne 0) { throw 'Unexpected export inputs' }
    $proof=@{CompletedManifest=$CompletedManifest;NoticeManifest=$NoticeManifest;SpinManifest=$SpinManifest}
    return Invoke-RothRateInstall $SignedBuild $sid59 $anchor59 -Replay -Inventory @proof -PrepareMarketLab -InteractiveSid $InteractiveSid
}

function Invoke-RothRateInstall($SignedBuild,$sid59,$anchor59,[switch]$CheckOnly,[switch]$Replay,$CompletedManifest,$NoticeManifest,$SpinManifest,
        [switch]$Inventory,[switch]$PrepareMarketLab,$InteractiveSid,[switch]$Watch) {
    $notices=$PSBoundParameters.ContainsKey('CompletedManifest')
    $spin=$PSBoundParameters.ContainsKey('NoticeManifest')
    $duplicate=$PSBoundParameters.ContainsKey('SpinManifest')
    $labRequest=$PSBoundParameters.ContainsKey('PrepareMarketLab') -or $PSBoundParameters.ContainsKey('InteractiveSid')
    if ($Watch -and ($labRequest -or !$Inventory -or !$duplicate -or !$spin -or !$notices -or !$Replay -or $args.Count)) {
        throw 'Invalid watch context'
    }
    if ($labRequest -and ($args.Count -ne 0 -or !$PrepareMarketLab -or $CheckOnly -or !$Replay -or !$Inventory -or
        !$duplicate -or !$spin -or !$notices -or $InteractiveSid -isnot [string] -or
        $InteractiveSid -cnotmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -or $InteractiveSid -ceq $sid59)) {
        throw 'Invalid market lab context'
    }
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
        . "$PSScriptRoot\install.ps1"
        . "$PSScriptRoot\worker.ps1"
        if ($notices) {
            Assert-AegisTransport ($Replay -and $CompletedManifest -is [string] -and
                $CompletedManifest -cmatch '\A[a-f0-9]{64}\z')
            . "$PSScriptRoot\notice_protocol.ps1"
            . "$PSScriptRoot\paired_proof.ps1"
            . "$PSScriptRoot\notices_proof.ps1"
        }
        if ($spin) {
            Assert-AegisTransport ($notices -and $NoticeManifest -is [string] -and $NoticeManifest -cmatch '\A[a-f0-9]{64}\z')
            . "$PSScriptRoot\spin_protocol.ps1"
            . "$PSScriptRoot\spin_proof.ps1"
        }
        if ($duplicate) {
            Assert-AegisTransport ($spin -and $SpinManifest -is [string] -and $SpinManifest -cmatch '\A[a-f0-9]{64}\z' -and
                $CompletedManifest.Equals('638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc',[StringComparison]::Ordinal) -and
                $NoticeManifest.Equals('9ba3b2edbdd244b88e6e5b84dd13518b7a005428cab94aa8ec41f04a75ef1a41',[StringComparison]::Ordinal))
            . "$PSScriptRoot\duplicate_protocol.ps1"
            . "$PSScriptRoot\spin_transfer.ps1"
        }
        if ($Inventory) {
            Assert-AegisTransport ($duplicate -and $SpinManifest.Equals('3b05153dcfba583b90b4b5b2fe8ceb63ecb8f85d34c65a900fe720d4a41e9f87',[StringComparison]::Ordinal))
            . "$PSScriptRoot\inventory_protocol.ps1"
        }
        if ($Watch) { . "$PSScriptRoot\watch_protocol.ps1" }
        . "$PSScriptRoot\rate_task.ps1" -Replay:$Replay -Notices:$notices -Spin:$spin -Duplicate:$duplicate -Inventory:$Inventory -Watch:$Watch
        . "$PSScriptRoot\rate_worker.ps1"
        Assert-AegisTransport ($PSVersionTable.PSVersion.Major -eq 5 -and
            $SignedBuild -is [string] -and $SignedBuild -cmatch '\A[a-f0-9]{40}\z' -and
            $sid59 -is [string] -and $sid59 -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
            $anchor59 -is [string] -and $anchor59 -cmatch '\A[a-f0-9]{64}\z')
        $check540=@{build=$SignedBuild;sid=$sid59;proof=$anchor59;run=[guid]::NewGuid().ToString('N')
            private=Get-RothCapturePrivateRoot
            program='C:\ProgramData\AegisMaxRoth533'
            evidence='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth533'
            previous='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth532'
            service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
        if ($Replay) {
            $check540.reviewProgram=Get-RateProgram
            $check540.reviewPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth540'
            $check540.replayProgram='C:\ProgramData\AegisMaxRoth544'
            $check540.replayPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth544'
            $check540.diagnosticProgram='C:\ProgramData\AegisMaxRoth546'
            $check540.diagnosticPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth546'
        }
        if ($notices) {
            $check540.completedManifest=$CompletedManifest
            $check540.pairedProgram=Get-RateProgram -Replay
            $check540.pairedPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth548'
        }
        if ($spin) {
            $check540.noticeManifest=$NoticeManifest
            $check540.noticeProgram=Get-RateProgram -Replay -Notices
            $check540.noticePrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth553'
        }
        if ($duplicate) {
            $check540.spinManifest=$SpinManifest
            $check540.spinProgram=Get-RateProgram -Replay -Notices -Spin
            $check540.spinPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth554'
        }
        if ($Inventory) {
            $check540.duplicateProgram=Get-RateProgram -Replay -Notices -Spin -Duplicate
            $check540.duplicatePrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth564'
        }
        if ($Watch) {
            $check540.inventoryProgram=Get-RateProgram -Inventory
            $check540.inventoryPrivate='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth565'
        }
        Assert-AegisTransport ((Get-RothCaptureProgram) -ceq (Get-RateProgram -Replay:$Replay -Notices:$notices -Spin:$spin -Duplicate:$duplicate -Inventory:$Inventory -Watch:$Watch))
        if ($labRequest) {
            # No unused-package check, credentials, task registration or
            # worker invocation. Verify the original completed 5.65 in place.
            . "$PSScriptRoot\lab_export.ps1"
            return Invoke-RothLabStep (Get-AegisRecoveryScheduler) $check540 $InteractiveSid
        }
        return Invoke-RothRateStep (Get-AegisRecoveryScheduler) $check540 -CheckOnly:$CheckOnly
    } catch { throw 'Held offline comparison blocked' }
}
