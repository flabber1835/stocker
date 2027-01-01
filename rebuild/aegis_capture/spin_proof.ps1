#requires -Version 5.1
# 5.53 is read-only evidence. Authenticate it using the separate administrator
# witness supplied by the caller and the reviewed LF payload at 3a0d3b9.
function Get-RothNoticePins {
    $files=Get-RothPairedPins
    $files['worker.ps1']='bf64cfdadeb817a3852a34050ba94b755918c8bdb4f9328d7626d55faab8a870'
    $files['review.mjs']='460e77695cfdbec2008e660d0cfa028d78f01caeacd002ac9e7c8571d9633019'
    $files['replay.py']='d7ec2d469d14365c70d269fe4ffd7685edee670eb26741890738473d001e2828'
    $files['paired_proof.ps1']='da80b8bb4b224e643eaa40ea798326ffe755c150ddbdac98fa9bf1c8bd52d01f'
    $files['notices_proof.ps1']='64c83ed69716d59f090d0581558d2c13cbb939de0ce81ee5afc38377593c84f8'
    $files['notice_protocol.ps1']='e06c0a1f01568247daf0cfc1a889279aa0adc51fd9f2f23320865fcad34bf510'
    $files['notices.mjs']='2cdd30a4b692bbd1e48ca6814d46b75b8e823295b03116c514b48f75fe82f443'
    $files['transfer.mjs']='f7b7a5cfa5109fb8cc5981e14d657836fb170022e39f372f628a96e6972c8f2e'
    $files['witness.mjs']='2fa211f74385454f9445d6c2c0e25bb1125af9a849c60ae71bd37f3fbffff63a'
    $files['notices.py']='e2b07741e9d17a9c0b368f8c5311c7ec0dcdc4f1e249ea9bcf069dc194c1e7b3'
    return $files
}

function Confirm-RothSpinProof($Check,$CompletedManifest,$NoticeManifest,[switch]$Worker) {
    Assert-AegisTransport ($CompletedManifest -is [string] -and
        $CompletedManifest.Equals('638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc',[StringComparison]::Ordinal) -and
        $NoticeManifest -is [string] -and $NoticeManifest -cmatch '\A[a-f0-9]{64}\z')
    $root=$Check.noticeProgram
    $private=$Check.noticePrivate
    Assert-RothReaderAccess $root $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $root -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    $old=Read-RatePackage $root $NoticeManifest -Replay -Notices
    Assert-AegisTransport ($old.run -cne $Check.run -and $old.latest -le $Check.latest)
    $chain=Confirm-RothNoticesProof $Check $CompletedManifest -Worker:$Worker -Notice $old
    $record=[ordered]@{version=1;build='3a0d3b9ba35434953f4d0341bb9ae612ea261ae0';sid=$Check.sid;run=$old.run
        boot=$Check.boot;engine=$Check.engine;latest=$old.latest;prior=$Check.prior;ops=$Check.ops
        files=Get-RothNoticePins;modules=$Check.modules;capture=$Check.capture;claim=$Check.claim
        receipt=$Check.receipt;selection=$old.selection}
    foreach ($name in $chain.Keys) { $record[$name]=$chain[$name] }
    Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)).Equals(
        $NoticeManifest,[StringComparison]::Ordinal))
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-CaptureText "$private\notice.claim" 32 $Check.sid) -ceq $old.run -and
        (Read-CaptureText "$private\notice.code" 8192 $Check.sid) -ceq 'R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other')
    $proof=[ordered]@{notice=$NoticeManifest;noticeRun=$old.run;noticeSelection=$old.selection}
    $present=@($proof.Keys | Where-Object { $Check.ContainsKey($_) })
    if ($Worker -or $present.Count) {
        foreach ($name in $proof.Keys) {
            Assert-AegisTransport ($Check[$name] -is [string] -and
                $Check[$name].Equals($proof[$name],[StringComparison]::Ordinal))
        }
    } else {
        foreach ($name in $proof.Keys) { $Check[$name]=$proof[$name] }
    }
}
