#requires -Version 5.1
# Dot-source only from the authenticated release. All prior bytes stay in place.
function New-RothRatePackage($Check) {
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD')}
    foreach ($leaf in 'worker.ps1','proof.ps1','transport.ps1','review.mjs','rate.py','vault.mjs','difference.py') {
        $path=switch ($leaf) {
            'worker.ps1' { "$PSScriptRoot\rate_worker.ps1" }
            'proof.ps1' { "$PSScriptRoot\worker.ps1" }
            'transport.ps1' { "$PSScriptRoot\..\aegis_timing\worker.ps1" }
            default { Join-Path $PSScriptRoot $leaf }
        }
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
    }
    $pins=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $pins[$leaf]=Get-RothFundingDigest $payload[$leaf] }
    $record=[ordered]@{version=1;build=$Check.build;sid=$Check.sid;run=$Check.run;boot=$Check.boot;engine=$Check.engine
        latest=$Check.latest;prior=$Check.prior;ops=$Check.ops;files=$pins;modules=$Check.modules
        capture=$Check.capture;claim=$Check.claim;receipt=$Check.receipt;selection=$Check.selection}
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Compress -Depth 4))
    $Check.pin=Get-RothFundingDigest $payload['release.json']
    return $payload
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
    Assert-RateCustody $root $evidence $Check $Check.seed
    Assert-RateObservation (Read-RothTimingPrivate "$base\status.json" $sid 1024) $Check.boot (Get-RothCaptureClock)
}

function Read-RateResult($Check) {
    $private=$Check.private
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-CaptureText "$private\rate.claim" 32 $Check.sid) -ceq $Check.run)
    return Confirm-RateCode (Read-CaptureText "$private\rate.code" 128 $Check.sid)
}

function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
    $folder=$Scheduler.GetFolder('\')
    Assert-CaptureUnused $folder $Check
    Confirm-RothRateHost $folder $Check
    if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
    $account="$env:COMPUTERNAME\AegisSvc"
    $credential=Get-Credential -UserName $account -Message 'AegisSvc password for one offline comparison of held dividend evidence. No broker access or trading.'
    try {
        try {
            Assert-AegisTransport ($credential -and $credential.UserName -ieq $account -and $credential.Password.Length -gt 0)
            Assert-CaptureUnused $folder $Check
            Confirm-RothRateHost $folder $Check
            $payload=New-RothRatePackage $Check
            Publish-RothCapturePackage $Check $payload
            $null=Read-RatePackage (Get-RothCaptureProgram) $Check.pin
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

function Invoke-RothRateInstall($SignedBuild,$sid59,$anchor59,[switch]$CheckOnly) {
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
        . "$PSScriptRoot\rate_task.ps1"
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
        return Invoke-RothRateStep (Get-AegisRecoveryScheduler) $check540 -CheckOnly:$CheckOnly
    } catch { throw 'Held offline comparison blocked' }
}
