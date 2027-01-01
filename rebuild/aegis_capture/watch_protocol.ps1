#requires -Version 5.1
# The Windows host checks the bounded held envelope. The pinned Node
# verifier separately checks the input digests against the original frame.
function Confirm-WatchCode($Code) {
    Assert-AegisTransport ($args.Count -eq 0 -and $Code -is [string] -and
        $Code.Length -le 1024 -and $Code -cmatch '\A[!-~]+\z')
    if ($Code -cmatch '\AC567\.[1-4][0-9]\z') { return $Code }
    $pin='(?!0{64})[0-9a-f]{64}'
    $shape='\A\{"admitted":false,"books":63,"close":"2026-12-31","format":"aegis-held-review/1",' +
        '"frame":"'+$pin+'","held":true,"lineage":"(?<lineage>'+$pin+')","observation":"'+$pin+'",' +
        '"previous":"(?<previous>'+$pin+')","prior_shared":"(?<prior>'+$pin+')","receipt":"'+$pin+'",' +
        '"result":"R567\|WATCH\|63\|60","reviews":"'+$pin+'","shared_sha256":"(?<shared>'+$pin+')",' +
        '"supplement":"'+$pin+'","trading":false,"voters":60\}\z'
    $match=[regex]::Match($Code,$shape)
    Assert-AegisTransport ($match.Success -and $match.Groups['lineage'].Value -cne $match.Groups['previous'].Value -and
        $match.Groups['shared'].Value -cne $match.Groups['prior'].Value)
    return $Code
}

function Get-RothWatchPins {
    # The separate administrator launcher verifies the original completion
    # independently. The service can only read the protected claim and code.
    return @{
        inventory='8fc85cdf3cdba749da954a03dff5956d0cf56ab387dd3e2299dd29cf73354889'
        completion='79b342fa5b19ff87031f9381746971f9e7f0468fe2c85f269c2e13c774aec8ef'
    }
}

function Confirm-RothWatchProof($Check,$CompletedManifest,$NoticeManifest,$SpinManifest,[switch]$Worker) {
    Assert-AegisTransport ($args.Count -eq 0 -and $Check -is [hashtable] -and $Check.latest -is [long])
    $pins=Get-RothWatchPins
    $root=$Check.inventoryProgram
    $private=$Check.inventoryPrivate
    Assert-RothReaderAccess $root $true $Check.sid
    foreach ($item in Get-ChildItem -LiteralPath $root -Force) {
        Assert-RothReaderAccess $item.FullName $false $Check.sid
    }
    $old=Read-RatePackage $root $pins.inventory -Replay -Notices -Spin -Duplicate -Inventory
    Assert-AegisTransport ($old.build -ceq 'f5d457ef105ea9ec30be1e938ca2352e09c287c7' -and
        $old.latest -le $Check.latest -and $old.run -cne $Check.run)
    Assert-RothReaderPrivate $private $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 2 -and
        (Read-CaptureText "$private\inventory.claim" 32 $Check.sid).Equals($old.run,[StringComparison]::Ordinal))
    $code=Confirm-InventoryCode (Read-CaptureText "$private\inventory.code" 40 $Check.sid)
    $completion='{"held":true,"trading":false,"bound":false,"code":"'+$code+'"}'
    Assert-AegisTransport ($code.Equals('R565|23|00100000011000000001000000000000',[StringComparison]::Ordinal) -and
        (Get-RateDigest $completion).Equals($pins.completion,[StringComparison]::Ordinal))

    # Keep the 5.65 writer deadline for the earlier chain. A later backup
    # can change the current selection without changing the original one.
    $chain=$Check.Clone()
    $chain.latest=$old.latest
    $proof=Confirm-RothInventoryProof $chain $CompletedManifest $NoticeManifest $SpinManifest -Worker:$Worker
    Assert-AegisTransport ((Read-CaptureText "$($chain.duplicatePrivate)\duplicate.claim" 32 $Check.sid) -cne $old.run)
    Assert-NoticesSlots $chain $chain.historicalSelection $old
    $record=[ordered]@{version=1;build=$old.build;sid=$Check.sid;run=$old.run;boot=$Check.boot;engine=$Check.engine
        latest=$old.latest;prior=$Check.prior;ops=$Check.ops;files=$old.files;modules=$Check.modules
        capture=$Check.capture;claim=$Check.claim;receipt=$Check.receipt;selection=$old.selection}
    $fields='review','reviewRun','replay','replayRun','diagnostic','diagnosticRun','paired','pairedRun',
        'historicalSelection','notice','noticeRun','noticeSelection','spin','spinRun','spinSelection','spinCompletion','result'
    foreach ($name in $fields) { $record[$name]=$chain[$name] }
    Assert-AegisTransport ((Get-RateDigest ($record|ConvertTo-Json -Compress -Depth 4)).Equals(
        $pins.inventory,[StringComparison]::Ordinal))
    if (!$Worker) {
        foreach ($name in $fields) { $Check[$name]=$chain[$name] }
    }
    return $proof
}
