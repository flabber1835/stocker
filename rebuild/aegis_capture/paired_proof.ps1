#requires -Version 5.1
# Library only. The authenticated wrapper supplies its independently witnessed
# launcher result and the current Confirm-RothRateHost chain through 5.46.
# Neither a private job file nor this comparison proves historical postflight.

function Get-RothPairedPins {
    # Exact New-RothRatePackage order, including the four ASCII bytes HELD.
    # LF blobs at 2b99cf621e3b5470918117c94202f169de60c571, irrespective of
    # the code used by the later witness. Never execute the retained files.
    return [ordered]@{
        HOLD='0b6463c43302171e8a8a76146f2e45c471999bd4f2bded4a86b87a10838b3ac2'
        'worker.ps1'='e76e6cd5a3699138051a86efccd08a92d5f60ec7b4a3bf516bc6c33f8a647d38'
        'proof.ps1'='0c9672fc40e0e59359905b731202fed75338cbda40663a354212a12074434846'
        'transport.ps1'='b022d648b6aac9e7850865d8732b0169d9caf0d7c5a3e70f45664e1871dad91d'
        'review.mjs'='0aeda7819ceedc61db45cdb5e5babfa567b54e8f110e6dd56bf5d44637b087ba'
        'rate.py'='98f70c6e4e3dde2f23fdae6bace58b31a84731b65330e7436edc90373b2e6398'
        'vault.mjs'='65bec4a2441d38a127dbfa4176a54a212bc1ae81f62f696299d2f9f3e2af9f24'
        'difference.py'='8236279767e9961d1dd2efd8614dc793cd9f96aa1c1f754d71ea03e0dc371a5d'
        'rate_rule.py'='9558ab6267c4447270993c74e5ab6ef0a6f8beb977427b7089c351c56274b250'
        'replay.py'='741d212da9a519b09b3c14263809bac269b61860d9e248f73e2ee3442786e424'
        'advance.py'='5f7c8b5e1f37dd844ee48177a5e99827e447954b0f2a6aaf15fd415e4f28c56d'
    }
}

function Confirm-RothPairedProof($Program,$Private,$Check,$Completion,$CompletedManifest) {
    Assert-AegisTransport ($Completion -is [string] -and $Completion -cmatch '\AR548\.(?:ONE|TWO)\.63\.60\z' -and
        $Check.run -is [string] -and $Check.run -cmatch '\A[a-f0-9]{32}\z' -and
        $Check.run -cnotin $Check.prior,$Check.claim,$Check.reviewRun,$Check.replayRun,$Check.diagnosticRun)
    Assert-RothReaderAccess $Program $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $Program -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    $path=Join-Path $Program 'release.json'
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 8192)
    $pin=(Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
    $old=Read-RatePackage $Program $pin -Replay
    $bootMs=[datetimeoffset]::new([datetime]::new($old.boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($old.run -cne $Check.run -and $old.boot -gt 0 -and $old.boot -le $Check.boot -and
        ($old.boot -ne $Check.boot -or $old.engine -ceq $Check.engine) -and
        $bootMs -lt $old.latest -and $old.latest -gt 1798762800000L -and $old.latest -le $Check.latest)

    # Only these four job-specific fields come from the old release. Rebuild
    # all other bytes from the trusted chain and the reviewed payload pins.
    $record=[ordered]@{version=1;build='2b99cf621e3b5470918117c94202f169de60c571';sid=$Check.sid
        run=$old.run;boot=$old.boot;engine=$old.engine;latest=$old.latest;prior=$Check.prior;ops=$Check.ops
        files=Get-RothPairedPins;modules=$Check.modules;capture=$Check.capture;claim=$Check.claim
        receipt=$Check.receipt;selection=$Check.selection;review=$Check.review;reviewRun=$Check.reviewRun
        replay=$Check.replay;replayRun=$Check.replayRun;diagnostic=$Check.diagnostic;diagnosticRun=$Check.diagnosticRun}
    Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)) -ceq $pin)
    # Validate chronology and engine identity relative to 5.48 itself, even
    # if the new wrapper is running on a later boot or in a later writer slot.
    $review=Read-RateReview $Check.reviewProgram $Check.reviewPrivate $old $old.review
    $replay=Read-RateReview $Check.replayProgram $Check.replayPrivate $old $old.replay -PriorReplay
    $diagnostic=Read-RateReview $Check.diagnosticProgram $Check.diagnosticPrivate $old $old.diagnostic -PriorDiagnostic
    Assert-AegisTransport ($review.run -ceq $old.reviewRun -and $replay.run -ceq $old.replayRun -and
        $diagnostic.run -ceq $old.diagnosticRun)
    Assert-AegisTransport ((Read-RateClaimCode $Private $Check.sid $old.run) -ceq $Completion)
    # Reconstructing the historical release cannot by itself bind its run ID.
    # An independent postflight anchor is mandatory even on the first call.
    Assert-AegisTransport ($CompletedManifest -is [string] -and
        $CompletedManifest.Equals($pin,[StringComparison]::Ordinal))
    $proof=[ordered]@{paired=$pin;pairedRun=$old.run;result=$Completion}
    if ($Check.ContainsKey('paired') -or $Check.ContainsKey('pairedRun') -or $Check.ContainsKey('result')) {
        foreach ($key in $proof.Keys) {
            Assert-AegisTransport ($Check[$key] -is [string] -and
                $Check[$key].Equals($proof[$key],[StringComparison]::Ordinal))
        }
    } else {
        foreach ($key in $proof.Keys) { $Check[$key]=$proof[$key] }
    }
    return $proof
}
