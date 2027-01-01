#requires -Version 5.1
# Inventory is diagnostic only. The first nine flags name the exact 5.64
# refusal in priority order. A clean or contradictory report is invalid.
function Confirm-InventoryCode($Code) {
    Assert-AegisTransport ($args.Count -eq 0 -and $Code -is [string] -and $Code.Length -le 40)
    if ($Code -cmatch '\AC565\.[1-4][0-9]\z') { return $Code }
    Assert-AegisTransport ($Code -cmatch '\AR565\|2[1-9]\|[01]{32}\z')
    Assert-AegisTransport ($Code.Substring(8).IndexOf([char]'1') -eq ([int]$Code.Substring(5,2)-21))
    return $Code
}

function Get-RothInventoryPins {
    return @{
        spin='3b05153dcfba583b90b4b5b2fe8ceb63ecb8f85d34c65a900fe720d4a41e9f87'
        duplicate='81cb8bb402be2ffab9179610084c75dae3483d6d9c38a3f0023bdb2fae023e87'
    }
}

function Confirm-RothInventoryProof($Check,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$Worker) {
    $pins=Get-RothInventoryPins
    Assert-AegisTransport ($args.Count -eq 0 -and $Check -is [hashtable] -and $Check.latest -is [long] -and
        $SpinManifest -is [string] -and $SpinManifest.Equals($pins.spin,[StringComparison]::Ordinal))
    $root=$Check.duplicateProgram
    $private=$Check.duplicatePrivate
    Assert-RothReaderAccess $root $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $root -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    # This fixed release digest authenticates the full ordered file map.
    # Read-RatePackage rehashes each member. Never import prior-job code.
    $old=Read-RatePackage $root $pins.duplicate -Replay -Notices -Spin -Duplicate
    Assert-AegisTransport ($old.build -ceq '6bf53aa9c051fb2705ecb562a8edf4ca5fdf69c6' -and
        $old.latest -le $Check.latest -and $old.run -cne $Check.run)
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-CaptureText "$private\duplicate.claim" 32 $Check.sid).Equals($old.run,[StringComparison]::Ordinal) -and
        (Read-CaptureText "$private\duplicate.code" 7 $Check.sid).Equals('C564.32',[StringComparison]::Ordinal))

    # Check each earlier receipt against its own slot and enforce
    # latest(554) <= latest(564) <= latest(565) on this same boot.
    $chain=$Check.Clone()
    $chain.latest=$old.latest
    $proof=Confirm-RothDuplicateProof $chain $CompletedManifest $NoticeManifest $SpinManifest -Worker:$Worker
    Assert-NoticesSlots $chain $chain.historicalSelection $old
    $record=[ordered]@{version=1;build=$old.build;sid=$Check.sid;run=$old.run;boot=$Check.boot;engine=$Check.engine
        latest=$old.latest;prior=$Check.prior;ops=$Check.ops;files=$old.files;modules=$Check.modules
        capture=$Check.capture;claim=$Check.claim;receipt=$Check.receipt;selection=$old.selection}
    $fields='review','reviewRun','replay','replayRun','diagnostic','diagnosticRun','paired','pairedRun',
        'historicalSelection','notice','noticeRun','noticeSelection','spin','spinRun','spinSelection','spinCompletion','result'
    foreach ($name in $fields) { $record[$name]=$chain[$name] }
    Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)).Equals(
        $pins.duplicate,[StringComparison]::Ordinal))
    if (!$Worker) {
        foreach ($name in $fields) { $Check[$name]=$chain[$name] }
    }
    return $proof
}
