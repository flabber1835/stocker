#requires -Version 5.1
# Library only. The caller must independently authenticate the completion
# and manifest as a pair for the same 5.54 launch and retain both anchors.
function Get-RothSpinPins {
    # Ordered LF blobs from 3e45c824, including HELD. Never load retained code.
    $files=Get-RothNoticePins
    $files['worker.ps1']='ac4ca91a5c45922ea36cf030de16aca7e0d380fad9f0f17729a04f1c9554cc96'
    $files['review.mjs']='ee16585ba329abd36413d27ec03f8cc3c3a89f920d6ca44fc34d188d5870b630'
    $files['replay.py']='8f4ab86ed6d92d4e9d878be28a9a93068c6f68f52b44c4193d8c0000166b0d06'
    $files['notices_proof.ps1']='05d91c1d9c2b6f5f11d0dc605263495ccd78a364c982af9d010daa3c8b607f3d'
    $files['transfer.mjs']='672b1741725a04f121b14ef970ad319e45ee9dd69334a23d31a5e1ba53e7585d'
    $files['witness.mjs']='e62adb17c77b9e71abae0c7336a58fb756db09640c2169067a720e334ba6daf8'
    $files['spin_proof.ps1']='f5ddb0f276bae3e784abf9b6915a764ad31a5424249d8f6418970e20b6d65421'
    $files['spin_protocol.ps1']='6f9a5786b8a108c43168b3efb68fd32787282e634d674b41b55445b2a465748c'
    $files['spin.mjs']='fb77c57ab1974bee7486ba77956071b77380e3f6c29ad6a7182c00a1dcc75330'
    $files['spin.py']='20a57a00ae74e732f8081f9355b78c6289dd7ba479d2a88e8b2014a06af03ac9'
    return $files
}

function Confirm-RothSpinTransferProof($Check,$CompletedManifest,$NoticeManifest,$SpinManifest,
        $CompletionBytes,$CompletionSha256,[switch]$Worker) {
    Assert-AegisTransport ($args.Count -eq 0)
    return Confirm-RothSpinCustody $Check $CompletedManifest $NoticeManifest $SpinManifest $CompletionBytes $CompletionSha256 -Worker:$Worker
}

function Confirm-RothDuplicateProof($Check,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$Worker) {
    Assert-AegisTransport ($args.Count -eq 0)
    # The authenticated launcher verifies the original completion record.
    # Only this specific refusal may enter the separate diagnostic.
    $prior=Get-RateDuplicatePredecessor
    $completion='{"held":true,"trading":false,"bound":false,"code":"'+$prior.result+'"}'
    $bytes=[Text.Encoding]::ASCII.GetBytes($completion)
    return Confirm-RothSpinCustody $Check $CompletedManifest $NoticeManifest $SpinManifest $bytes $prior.spinCompletion -Worker:$Worker -Duplicate
}

function Confirm-RothSpinCustody($Check,$CompletedManifest,$NoticeManifest,$SpinManifest,
        $CompletionBytes,$CompletionSha256,[switch]$Worker,[switch]$Duplicate) {
    Assert-AegisTransport ($args.Count -eq 0 -and $Check -is [hashtable] -and
        $Check.boot -is [long] -and $Check.latest -is [long] -and
        $SpinManifest -is [string] -and $SpinManifest -cmatch '\A[a-f0-9]{64}\z' -and
        $CompletionBytes -is [byte[]] -and $CompletionBytes.Length -gt 0 -and $CompletionBytes.Length -le 256 -and
        $CompletionSha256 -is [string] -and $CompletionSha256 -cmatch '\A[a-f0-9]{64}\z')
    $root=$Check.spinProgram
    $private=$Check.spinPrivate
    Assert-RothReaderAccess $root $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $root -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    $old=Read-RatePackage $root $SpinManifest -Replay -Notices -Spin
    Assert-AegisTransport ($old.latest -le $Check.latest -and $old.boot -eq $Check.boot)
    $runs=[Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($run in $Check.run,$old.run,$old.prior,$old.claim,$old.reviewRun,$old.replayRun,
            $old.diagnosticRun,$old.pairedRun,$old.noticeRun) {
        Assert-AegisTransport ($run -is [string] -and $run -cmatch '\A[a-f0-9]{32}\z' -and $runs.Add($run))
    }

    # Only the private job can supply this code. Match every byte of the
    # independently witnessed completion, including its exact compact shape.
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-CaptureText "$private\spin.claim" 32 $Check.sid).Equals($old.run,[StringComparison]::Ordinal))
    $code=Confirm-SpinCode (Read-CaptureText "$private\spin.code" 128 $Check.sid)
    $exact='{"held":true,"trading":false,"bound":false,"code":"'+$code+'"}'
    if ($Duplicate) {
        $prior=Get-RateDuplicatePredecessor
        Assert-AegisTransport ($code.Equals($prior.result,[StringComparison]::Ordinal) -and
            $CompletionSha256.Equals($prior.spinCompletion,[StringComparison]::Ordinal))
    } else {
        Assert-AegisTransport ($code.StartsWith('R554|MATCH|',[StringComparison]::Ordinal))
    }
    Assert-AegisTransport ([Text.Encoding]::ASCII.GetString($CompletionBytes).Equals($exact,[StringComparison]::Ordinal) -and
        (Get-RateDigest $exact).Equals($CompletionSha256,[StringComparison]::Ordinal))
    $proof=[ordered]@{spin=$SpinManifest;spinRun=$old.run;spinSelection=$old.selection
        spinCompletion=$CompletionSha256;result=$code}
    $recheck=$Worker -or @($proof.Keys | Where-Object { $Check.ContainsKey($_) }).Count -gt 0
    if ($recheck) {
        foreach ($name in $proof.Keys) {
            Assert-AegisTransport ($Check[$name] -is [string] -and
                $Check[$name].Equals($proof[$name],[StringComparison]::Ordinal))
        }
    }

    # Pin 5.53 to its own slot and deadline no later than 5.54. Then
    # independently verify 5.54's slot, even if the active receipt advanced.
    Assert-RateCustody $Check.program $Check.evidence $Check $Check.seed
    $chain=$Check.Clone()
    $chain.latest=$old.latest
    Confirm-RothSpinProof $chain $CompletedManifest $NoticeManifest -Worker:$recheck
    Assert-NoticesSlots $chain $chain.historicalSelection $old
    $record=[ordered]@{version=1;build='3e45c824bd2cf8fec199d6b5c992ef16a6b965bc';sid=$Check.sid;run=$old.run
        boot=$Check.boot;engine=$Check.engine;latest=$old.latest;prior=$Check.prior;ops=$Check.ops
        files=Get-RothSpinPins;modules=$Check.modules;capture=$Check.capture;claim=$Check.claim
        receipt=$Check.receipt;selection=$old.selection}
    $fields='review','reviewRun','replay','replayRun','diagnostic','diagnosticRun','paired','pairedRun',
        'historicalSelection','notice','noticeRun','noticeSelection'
    foreach ($name in $fields) { $record[$name]=$chain[$name] }
    Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)).Equals(
        $SpinManifest,[StringComparison]::Ordinal))
    if (!$recheck) {
        foreach ($name in $fields) { $Check[$name]=$chain[$name] }
        foreach ($name in $proof.Keys) { $Check[$name]=$proof[$name] }
    }
    return $proof
}
