#requires -Version 5.1
# Diagnostic-only custody. The caller authenticates the current chain through
# 5.33, the protected 5.48 manifest digest and the launcher's postflight.
# The worker has read-only aliases for the same private-directory checks.

function Get-NoticesReleasePins($Name) {
    $pins=Get-RothPairedPins
    switch ($Name) {
        'review' {
            # 5.40 had only the first eight files, with these two LF blobs.
            foreach ($leaf in 'rate_rule.py','replay.py','advance.py') { $pins.Remove($leaf) }
            $pins['worker.ps1']='e50cc52f8cf4f278913aa37d04b21c694f7c7ebfc2b73ff804d3cec54f762546'
            $pins['review.mjs']='b1b76c584d47088bc58f4d5c4d3e420ca73f1aa31e97b20e2294095b1a82b1fa'
            return $pins
        }
        'replay' { $prior=Get-RateReplayPins }
        'diagnostic' { $prior=Get-RateDiagnosticPins }
        'paired' { return $pins }
        default { throw 'Unknown comparison' }
    }
    foreach ($leaf in $prior.Keys) { $pins[$leaf]=$prior[$leaf] }
    return $pins
}

function ConvertTo-NoticesTime($Text) {
    Assert-AegisTransport ($Text -is [string] -and $Text -cmatch '\A[0-9T:.-]{27}Z\z')
    $utc=[datetime]::ParseExact($Text,'o',[cultureinfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)
    Assert-AegisTransport ($utc.Kind -eq [DateTimeKind]::Utc -and $utc.ToString('o').Equals($Text,[StringComparison]::Ordinal))
    return $utc
}

function Assert-NoticesSlots($Check,$Historical,$Notice=$null) {
    $dir=$Check.service
    $sid=$Check.sid
    Assert-RothReaderPrivate $dir $true $sid
    $current=Read-RothTimingPrivate "$dir\current.json" $sid 1MB
    $active=Read-RothTimingPrivate "$dir\published.json" $sid 8192
    Assert-CaptureState ($current|ConvertFrom-Json) ($active|ConvertFrom-Json) $Check.seed
    Assert-AegisTransport ($Check.selection -is [string] -and
        $Check.selection.Equals((Get-RateDigest ($current+'|'+$active)),[StringComparison]::Ordinal))
    $key=$Check.seed.shared_sha256
    Assert-AegisTransport ($key -is [string] -and $key -cmatch '\A[a-f0-9]{64}\z')
    $checkpoint=Get-RateDigest (Read-RothTimingPrivate "$dir\$key.checkpoint.json" $sid 8192)

    # UTC equivalents of Dec 31 17:10 and Jan 1 08:20/17:10 Pacific.
    # Match the worker's five-minute start gate and 25-minute slot budget.
    $windows=@([datetime]::new(2027,1,1,1,10,0,[DateTimeKind]::Utc),
        [datetime]::new(2027,1,1,16,20,0,[DateTimeKind]::Utc),
        [datetime]::new(2027,1,2,1,10,0,[DateTimeKind]::Utc))
    $slots='evening','morning','evening'
    $now=[datetimeoffset]::FromUnixTimeMilliseconds((Get-RothReaderClock)).UtcDateTime
    $receipts=@{}
    $files=@(Get-ChildItem -LiteralPath $dir -Force | Where-Object {
        $_.Name -match '\A(?:manual|close|morning|evening)-.*\.json\z'
    })
    Assert-AegisTransport ($files.Count -gt 0 -and $files.Count -le 256)
    foreach ($file in $files) {
        $raw=Read-RothTimingPrivate $file.FullName $sid 8192
        $row=$raw|ConvertFrom-Json
        $start=ConvertTo-NoticesTime $row.started
        $end=ConvertTo-NoticesTime $row.verified
        if ($start -lt $windows[0] -and $end -lt $windows[0]) { continue }
        $index=0
        while ($index -lt $windows.Count -and $start -ge $windows[$index].AddMinutes(5)) { $index++ }
        Assert-AegisTransport ($index -lt $windows.Count -and !$receipts.ContainsKey($index) -and
            $file.Name -cmatch ('\A'+$slots[$index]+'-[a-f0-9]{32}\.json\z') -and
            $start -ge $windows[$index] -and $start -lt $end -and $end -le $now -and
            $end -lt $windows[$index].AddMinutes(25))
        # Rebuild exactly the ordered publication written by the 5.5 worker.
        # Changes to anything beyond the slot and timestamps are forbidden.
        $expected=[ordered]@{slot=$slots[$index];started=$row.started;run=$Check.engine;verified=$row.verified
            close=$Check.seed.close;source='seed';probe=$false;shared_sha256=$key;lineage=$Check.seed.lineage
            held=$true;trading=$false;checkpoint_sha256=$checkpoint}
        Assert-AegisTransport ($raw.Equals(($expected|ConvertTo-Json -Compress),[StringComparison]::Ordinal))
        $receipts[$index]=$raw
    }
    $required=@($windows|Where-Object { $_ -le $now }).Count
    Assert-AegisTransport ($required -ge 1 -and $receipts.Count -eq $required -and
        $active.Equals($receipts[($required-1)],[StringComparison]::Ordinal) -and
        (Get-RateDigest ($current+'|'+$receipts[0])).Equals($Historical,[StringComparison]::Ordinal))
    if ($Notice) {
        # A new publication can intervene between the two diagnostics. The
        # 5.53 start deadline was 25 minutes before its next scheduled writer.
        $cut=[datetimeoffset]::FromUnixTimeMilliseconds($Notice.latest).UtcDateTime
        $index=@($windows | Where-Object { $_ -lt $cut.AddMinutes(25) }).Count-1
        Assert-AegisTransport ($index -ge 0 -and $index -lt $required -and
            (Get-RateDigest ($current+'|'+$receipts[$index])).Equals($Notice.selection,[StringComparison]::Ordinal) -and
            (ConvertTo-NoticesTime (($receipts[$index]|ConvertFrom-Json).verified)) -lt $cut)
    }
}

function Confirm-RothNoticesProof($Check,$CompletedManifest,[switch]$Worker,$Notice=$null) {
    Assert-AegisTransport ($CompletedManifest -is [string] -and $CompletedManifest -cmatch '\A[a-f0-9]{64}\z' -and
        $Check.run -is [string] -and $Check.run -cmatch '\A[a-f0-9]{32}\z')
    Assert-RothReaderAccess $Check.pairedProgram $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $Check.pairedProgram -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    $old=Read-RatePackage $Check.pairedProgram $CompletedManifest -Replay
    Assert-AegisTransport ($old.build -ceq '2b99cf621e3b5470918117c94202f169de60c571' -and
        $old.boot -eq $Check.boot -and $old.engine -ceq $Check.engine -and
        $old.latest -gt 1798762800000L -and $old.latest -le $Check.latest -and
        $Check.run -cnotin $old.run,$old.prior,$old.claim,$old.reviewRun,$old.replayRun,$old.diagnosticRun -and
        (Read-RateClaimCode $Check.pairedPrivate $Check.sid $old.run) -ceq 'C548.24.69.07')
    if ($Notice) { Assert-AegisTransport ($old.latest -le $Notice.latest) }
    Assert-NoticesSlots $Check $old.selection $Notice

    # Reconstruct the entire chain in order. The 5.48 pin binds every prior
    # manifest, and each manifest binds its own immutable files and run ID.
    $proof=[ordered]@{}
    foreach ($name in 'review','replay','diagnostic','paired') {
        if ($name -ceq 'paired') {
            $pin=$CompletedManifest
            $release=$old
        } else {
            $pin=$old.$name
            $release=Read-RateReview $Check[$name+'Program'] $Check[$name+'Private'] $old $pin `
                -PriorReplay:($name -ceq 'replay') -PriorDiagnostic:($name -ceq 'diagnostic')
            Assert-AegisTransport ($release.run -ceq $old.($name+'Run'))
        }
        $record=[ordered]@{version=1;build=$release.build;sid=$Check.sid;run=$release.run;boot=$release.boot
            engine=$release.engine;latest=$release.latest;prior=$Check.prior;ops=$Check.ops
            files=Get-NoticesReleasePins $name;modules=$Check.modules;capture=$Check.capture;claim=$Check.claim
            receipt=$Check.receipt;selection=$old.selection}
        foreach ($field in $proof.Keys) { $record[$field]=$proof[$field] }
        Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)) -ceq $pin)
        $proof[$name]=$pin
        $proof[$name+'Run']=$release.run
    }
    $proof.historicalSelection=$old.selection
    $present=@($proof.Keys | Where-Object { $Check.ContainsKey($_) })
    if ($Worker -or $present.Count) {
        foreach ($name in $proof.Keys) {
            Assert-AegisTransport ($Check[$name] -is [string] -and
                $Check[$name].Equals($proof[$name],[StringComparison]::Ordinal))
        }
    } else {
        foreach ($name in $proof.Keys) { $Check[$name]=$proof[$name] }
    }
    return $proof
}
