#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$CapturePin)

# Only the authenticated package can supply the two bootstrap helpers.
function Get-RateFiles([switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    if ($Watch -and !$Inventory) { throw 'Mode' }
    if ($Inventory -and !$Duplicate) { throw 'Mode' }
    if ($Duplicate -and (!$Replay -or !$Notices -or !$Spin)) { throw 'Mode' }
    'worker.ps1','proof.ps1','transport.ps1','review.mjs','rate.py','vault.mjs','difference.py'
    if ($Replay) { 'rate_rule.py','replay.py','advance.py' }
    if ($Notices) {
        'paired_proof.ps1','notices_proof.ps1','notice_protocol.ps1','notices.mjs','transfer.mjs','witness.mjs','notices.py'
    }
    if ($Spin) { 'spin_proof.ps1','spin_protocol.ps1','spin.mjs','spin.py' }
    if ($Duplicate) { 'spin_transfer.ps1','duplicate_protocol.ps1','duplicate.mjs' }
    if ($Inventory) { 'inventory.mjs','inventory_protocol.ps1' }
    if ($Watch) { 'watch.mjs','watch_protocol.ps1','watch.py' }
}

function Get-RateDuplicatePredecessor {
    # Independent administrator postflight. No other HELD outcome qualifies.
    return @{
        result='R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000'
        spinCompletion='549275c3b5897b10d4acf3a77cadddd466c00d326026af4e3930a972fa3a25fa'
    }
}

function Get-RateReplayPins {
    # SHA-256 of the original LF blobs at b1bac6a3. The other files are unchanged.
    return @{
        'worker.ps1'='f7c01caa881d99e938ec64c1a4021e5717077576f0137a23b18b5cca402d0b64'
        'review.mjs'='fca324318128270e45e89467303cd0a160528d2a0ab51a5446f2ba9f3950b807'
        'rate_rule.py'='72ea3d5b7bd934102b88a97dd601177ee27ef23d26ad66a935efced0ae0b57a9'
        'replay.py'='e92712e85ec7d5b87a0fe979a8c68066e2c7b86cddd71499d6ab74fe2d455290'
    }
}

function Get-RateDiagnosticPins {
    # Original LF blobs at 889c7b0fe. Never execute the earlier package.
    return @{
        'worker.ps1'='8f8f00c0037c82eda523dee56a66f35cd619d4a68344d01b44dae49ceac92879'
        'review.mjs'='c8796b3d2d6f9beeaaa9d8cf73e109283e7b28bd52943c44024f99b893f7794f'
        'rate_rule.py'='b14f5814e21436b451624dfd17141b492a4814e669c942f4e10ae5542968f03c'
        'replay.py'='28d79a9af1df99268e1e493eb11ec87de1c11714616408ab8e20b0552ac23718'
    }
}

function Read-RatePackage($Root,$Pin,[switch]$Replay,[switch]$PriorReplay,[switch]$PriorDiagnostic,
        [switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    if ($Spin -and !$Notices) { throw 'Mode' }
    if ($Notices -and (!$Replay -or $PriorReplay -or $PriorDiagnostic)) { throw 'Mode' }
    if (($PriorReplay -and $PriorDiagnostic) -or (($PriorReplay -or $PriorDiagnostic) -and !$Replay)) { throw 'Mode' }
    $files=@(Get-RateFiles -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch)+'HOLD'
    if ($Pin -isnot [string] -or $Pin -cnotmatch '\A[a-f0-9]{64}\z' -or
        @(Get-ChildItem -LiteralPath $Root -Force).Count -ne ($files.Count+1)) { throw 'Package' }
    foreach ($name in (@('release.json')+$files)) {
        $item=Get-Item -LiteralPath "$Root\$name" -Force
        if ($item.Name -cne $name -or $item.PSIsContainer -or $item.LinkType -or
            ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or
            $item.Length -gt 1MB) { throw 'File' }
        $hash=(Get-FileHash -LiteralPath $item.FullName).Hash.ToLowerInvariant()
        if ($name -ceq 'release.json') {
            if ($item.Length -gt 8192 -or $hash -cne $Pin) { throw 'Pin' }
            $text=[IO.File]::ReadAllText($item.FullName)
            $pkg=$text|ConvertFrom-Json
            if (!$text.Equals(($pkg|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal) -or
                $pkg.version -isnot [int] -or $pkg.version -ne 1 -or $pkg.latest -isnot [long] -or
                $pkg.boot -isnot [long] -or $pkg.build -isnot [string] -or $pkg.build -cnotmatch '\A[a-f0-9]{40}\z' -or
                @($pkg.files.PSObject.Properties).Count -ne $files.Count) { throw 'Manifest' }
            foreach ($key in 'capture','receipt','selection','ops') {
                if ($pkg.$key -isnot [string] -or $pkg.$key -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Proof' }
            }
            foreach ($key in 'run','prior','claim','engine') {
                if ($pkg.$key -isnot [string] -or $pkg.$key -cnotmatch '\A[a-f0-9]{32}\z') { throw 'Run' }
            }
            if ($pkg.run -cin $pkg.prior,$pkg.claim) { throw 'Claim' }
            if ($Replay -and ($pkg.review -isnot [string] -or $pkg.review -cnotmatch '\A[a-f0-9]{64}\z' -or
                $pkg.reviewRun -isnot [string] -or $pkg.reviewRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                $pkg.reviewRun -cin $pkg.run,$pkg.prior,$pkg.claim)) { throw 'Review' }
            if ($Replay -and !$PriorReplay -and ($pkg.replay -isnot [string] -or $pkg.replay -cnotmatch '\A[a-f0-9]{64}\z' -or
                $pkg.replayRun -isnot [string] -or $pkg.replayRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                $pkg.replayRun -cin $pkg.run,$pkg.prior,$pkg.claim,$pkg.reviewRun)) { throw 'Replay' }
            if ($Replay -and !$PriorReplay -and !$PriorDiagnostic -and (
                $pkg.diagnostic -isnot [string] -or $pkg.diagnostic -cnotmatch '\A[a-f0-9]{64}\z' -or
                $pkg.diagnosticRun -isnot [string] -or $pkg.diagnosticRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                $pkg.diagnosticRun -cin $pkg.run,$pkg.prior,$pkg.claim,$pkg.reviewRun,$pkg.replayRun)) { throw 'Diagnostic' }
            if ($Notices) {
                foreach ($key in 'historicalSelection','paired') {
                    if ($pkg.$key -isnot [string] -or $pkg.$key -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Notice proof' }
                }
                if ($pkg.pairedRun -isnot [string] -or $pkg.pairedRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                    $pkg.pairedRun -cin $pkg.run,$pkg.prior,$pkg.claim,$pkg.reviewRun,$pkg.replayRun,$pkg.diagnosticRun) {
                    throw 'Notice run'
                }
            }
            if ($Spin) {
                foreach ($key in 'noticeSelection','notice') {
                    if ($pkg.$key -isnot [string] -or $pkg.$key -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Spin proof' }
                }
                if ($pkg.noticeRun -isnot [string] -or $pkg.noticeRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                    $pkg.noticeRun -cin $pkg.run,$pkg.prior,$pkg.claim,$pkg.reviewRun,$pkg.replayRun,$pkg.diagnosticRun,$pkg.pairedRun) {
                    throw 'Spin run'
                }
            }
            if ($Duplicate) {
                foreach ($key in 'spin','spinSelection') {
                    if ($pkg.$key -isnot [string] -or $pkg.$key -cnotmatch '\A[a-f0-9]{64}\z') { throw 'Duplicate proof' }
                }
                $expected=Get-RateDuplicatePredecessor
                foreach ($key in $expected.Keys) {
                    if ($pkg.$key -isnot [string] -or !$pkg.$key.Equals($expected[$key],[StringComparison]::Ordinal)) {
                        throw 'Duplicate predecessor'
                    }
                }
                if ($pkg.spinRun -isnot [string] -or $pkg.spinRun -cnotmatch '\A[a-f0-9]{32}\z' -or
                    $pkg.spinRun -cin $pkg.run,$pkg.prior,$pkg.claim,$pkg.reviewRun,$pkg.replayRun,$pkg.diagnosticRun,
                        $pkg.pairedRun,$pkg.noticeRun) { throw 'Duplicate run' }
            }
            if ($PriorReplay -or $PriorDiagnostic) {
                $expected=if ($PriorReplay) { Get-RateReplayPins } else { Get-RateDiagnosticPins }
                foreach ($leaf in $expected.Keys) {
                    if ($pkg.files.$leaf -cne $expected[$leaf]) { throw 'Historical bytes' }
                }
            }
        } elseif ($pkg.files.$name -isnot [string] -or $hash -cne $pkg.files.$name) { throw 'Bytes' }
    }
    return $pkg
}

function Confirm-RateCode($Code,[switch]$Replay) {
    Assert-AegisTransport ($Code -is [string] -and $Code.Length -le 128 -and $Code -cmatch '\A[!-~]+\z')
    if ($Replay) {
        Assert-AegisTransport ($Code -cmatch '\A(?:R548\.(?:ONE|TWO)\.63\.60|C548\.(?:1[0-6]|2[0-357-9]|2[46]\.[0-9]{2}\.[0-9]{2}))\z')
        return $Code
    }
    if ($Code -cmatch '\AC540\.(?:0[1-9]|[1-9][0-9])\z') { return $Code }
    $rate='(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,18})?'
    Assert-AegisTransport ($Code -cmatch ('\AR540\|'+$rate+'\|'+$rate+
        '\|(?:USD|XXX)\|[0-9]{4}-[0-9]{2}-[0-9]{2}\|(?:EQUAL|CHANGED)\|(?:YES|NO|UNKNOWN)\|(?:YES|NO)\z'))
    $fields=$Code.Split('|')
    $culture=[Globalization.CultureInfo]::InvariantCulture
    $first=[decimal]::Parse($fields[1],$culture)
    $second=[decimal]::Parse($fields[2],$culture)
    $date=[datetime]::MinValue
    Assert-AegisTransport ($first -gt 0 -and $second -gt 0 -and ($first -eq $second) -eq ($fields[5] -ceq 'EQUAL') -and
        [datetime]::TryParseExact($fields[4],'yyyy-MM-dd',$culture,[Globalization.DateTimeStyles]::None,[ref]$date) -and
        $date -ge [datetime]::new(2026,12,21))
    return $Code
}

function Get-RateDigest([string]$Text) {
    $stream=[IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($Text),$false)
    try { return Get-AegisHash $stream } finally { $stream.Dispose() }
}

function Assert-RateObservation($Text,$Boot,$Now) {
    $row=$Text|ConvertFrom-Json
    $start=[datetimeoffset]::new([datetime]::new($Boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($row.version -is [int] -and $row.version -eq 1 -and $row.boot -is [long] -and
        $row.boot -eq $start -and $row.observed -is [long] -and $row.observed -ge $start -and
        $row.observed -le $Now -and $row.observed -gt ($Now-150000) -and
        $row.nonce -is [string] -and $row.nonce -cmatch '\A[a-f0-9]{32}\z' -and
        $row.held -is [bool] -and $row.held -and $row.bound -is [bool] -and !$row.bound -and
        $row.trading -is [bool] -and !$row.trading -and $row.source -is [string] -and $row.source -ceq 'seed' -and
        $row.close -is [string] -and $row.close -ceq '2026-12-30' -and $row.due -is [string] -and $row.due -ceq '2026-12-31')
}

function Assert-RateCustody($Program,$Evidence,$Record,$Seed) {
    $sid=$Record.sid
    Assert-RothReaderAccess $Program $true $sid
    foreach ($item in Get-ChildItem -LiteralPath $Program -Force) {
        Assert-RothReaderAccess $item.FullName $false $sid
    }
    $original=Read-CapturePackage $Program $Record.capture
    Assert-AegisTransport ($original.build -ceq 'b63d0121713115bc9d426ab047fdf103a01d120a' -and
        $original.sid -ceq $sid -and $original.run -ceq $Record.claim -and $original.ops -ceq $Record.ops -and
        $original.prior -ceq $Record.prior)
    $report='Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate'
    Assert-CaptureEvidence $Evidence $Record.claim $report $Seed $sid
    Assert-AegisTransport ((Read-CaptureText "$Evidence\capture.code" 1280 $sid) -ceq $report -and
        (Get-RateDigest (Read-CaptureText "$Evidence\review.json" 4096 $sid)) -ceq $Record.receipt)
}

function Read-RateClaimCode($Private,$Sid,$Claim) {
    Assert-RothReaderPrivate $Private $true $Sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Private -Force).Count -eq 2 -and
        (Read-CaptureText "$Private\rate.claim" 32 $Sid) -ceq $Claim)
    return Read-CaptureText "$Private\rate.code" 128 $Sid
}

function Read-RateOutcome($Private,$Sid,$Claim,[switch]$Replay) {
    return Confirm-RateCode (Read-RateClaimCode $Private $Sid $Claim) -Replay:$Replay
}

function Read-RateReview($Program,$Private,$Record,$Pin,[switch]$PriorReplay,[switch]$PriorDiagnostic) {
    # This installation is evidence only. Never import code from it.
    Assert-RothReaderAccess $Program $true $Record.sid
    foreach ($item in Get-ChildItem -LiteralPath $Program -Force) {
        Assert-RothReaderAccess $item.FullName $false $Record.sid
    }
    $old=Read-RatePackage $Program $Pin -Replay:($PriorReplay -or $PriorDiagnostic) -PriorReplay:$PriorReplay -PriorDiagnostic:$PriorDiagnostic
    $build=if ($PriorDiagnostic) { '889c7b0fe0f7ed7a24b7e0257cd7d02ad1c36915' }
        elseif ($PriorReplay) { 'b1bac6a3dd5de87559a7c39cc4551e084a9bb3ab' }
        else { 'e913d4ecca4fee7857482ed07f78764a6780339b' }
    Assert-AegisTransport ($old.build -ceq $build -and
        $old.run -cne $Record.run -and $old.boot -gt 0 -and $old.boot -le $Record.boot -and
        ($old.boot -ne $Record.boot -or $old.engine -ceq $Record.engine) -and
        $old.latest -gt 1798762800000L -and $old.latest -le $Record.latest)
    foreach ($field in 'sid','prior','ops','capture','claim','receipt','selection') {
        Assert-AegisTransport ($old.$field -is [string] -and $old.$field -ceq $Record.$field)
    }
    $code=Read-RateClaimCode $Private $Record.sid $old.run
    if ($PriorReplay -or $PriorDiagnostic) {
        Assert-AegisTransport ($old.review -ceq $Record.review -and $old.reviewRun -ceq $Record.reviewRun)
        if ($PriorDiagnostic) {
            Assert-AegisTransport ($old.replay -ceq $Record.replay -and $old.replayRun -ceq $Record.replayRun -and
                $code -ceq 'C546.24.41')
        } else { Assert-AegisTransport ($code -ceq 'C544.24') }
    } else {
        Assert-AegisTransport ($code -ceq 'R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO')
    }
    return $old
}

function Get-RateProgram([switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    if ($Watch) {
        if (!$Replay -or !$Notices -or !$Spin -or !$Duplicate -or !$Inventory) { throw 'Mode' }
        return 'C:\ProgramData\AegisMaxRoth567'
    }
    if ($Inventory) { return 'C:\ProgramData\AegisMaxRoth565' }
    if ($Duplicate) { return 'C:\ProgramData\AegisMaxRoth564' }
    if ($Spin) { return 'C:\ProgramData\AegisMaxRoth554' }
    if ($Notices) { return 'C:\ProgramData\AegisMaxRoth553' }
    if ($Replay) { return 'C:\ProgramData\AegisMaxRoth548' }
    return 'C:\ProgramData\AegisMaxRoth540'
}

function Get-RateStartInfo([long]$Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    if ($Watch -and !$Inventory) { throw 'Mode' }
    if ($Inventory -and !$Duplicate) { throw 'Mode' }
    if ($Duplicate -and (!$Replay -or !$Notices -or !$Spin)) { throw 'Mode' }
    $info=Get-RothReaderStartInfo
    $variable=if ($Watch) { 'AEGIS_WATCH_BEFORE' } elseif ($Inventory) { 'AEGIS_INVENTORY_BEFORE' }
        elseif ($Duplicate) { 'AEGIS_DUPLICATE_BEFORE' } elseif ($Spin) { 'AEGIS_SPIN_BEFORE' }
        elseif ($Notices) { 'AEGIS_NOTICE_BEFORE' } else { 'AEGIS_RATE_BEFORE' }
    $scriptName=if ($Watch) { 'watch.mjs' } elseif ($Inventory) { 'inventory.mjs' }
        elseif ($Duplicate) { 'duplicate.mjs' } elseif ($Spin) { 'spin.mjs' }
        elseif ($Notices) { 'notices.mjs' } else { 'review.mjs' }
    $info.EnvironmentVariables[$variable]=$Latest.ToString([Globalization.CultureInfo]::InvariantCulture)
    $info.WorkingDirectory=Get-RateProgram -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch
    $info.Arguments='--no-warnings "'+$info.WorkingDirectory+'\'+$scriptName+'"'
    return $info
}

function Invoke-RateNode([long]$Latest,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    $info=Get-RateStartInfo $Latest -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch
    $child=[Diagnostics.Process]::Start($info)
    try {
        $child.StandardInput.Close()
        $maximum=if ($Inventory -and !$Watch) { 40 } elseif ($Duplicate) { 1024 } elseif ($Notices -and !$Spin) { 8192 } else { 128 }
        $buffer=[char[]]::new($maximum+1)
        $stdout=$child.StandardOutput
        $stderr=$child.StandardError
        if ($Duplicate) {
            # A BOM must not disappear before the exact ASCII comparison.
            $stdout=[IO.StreamReader]::new($stdout.BaseStream,[Text.Encoding]::ASCII,$false)
            $stderr=[IO.StreamReader]::new($stderr.BaseStream,[Text.Encoding]::ASCII,$false)
        }
        $output=$stdout.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$stderr.ReadBlockAsync([char[]]::new(1),0,1)
        Assert-AegisTransport ($child.WaitForExit(1270000) -and $child.ExitCode -eq 0 -and
            $output.Wait(3000) -and $diagnostics.Wait(3000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        $response=[string]::new($buffer,0,$output.Result)
        if ($Watch) { return Confirm-WatchCode $response }
        if ($Inventory) { return Confirm-InventoryCode $response }
        if ($Duplicate) { return Confirm-DuplicateCode $response }
        if ($Spin) { return Confirm-SpinCode $response }
        if ($Notices) { return Confirm-NoticeCode $response }
        return Confirm-RateCode $response -Replay:$Replay
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(3000) } }
        finally { $child.Dispose() }
    }
}

function Confirm-RateInputs($Ctx) {
    # Use the service's own private-file readers for the complete four-file
    # capture. The original administrator check uses exactly the same receipt.
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-CapturePrivate $Path $Directory $null }
    function Read-RothTimingPrivate($Path,$Sid,$Limit) { return Read-RothReaderData $Path $Limit }
    $pkg=$Ctx.package
    $replay=$Ctx.ContainsKey('reviewProgram')
    $notices=$Ctx.ContainsKey('pairedProgram')
    $spin=$Ctx.ContainsKey('noticeProgram')
    $duplicate=$Ctx.ContainsKey('spinProgram')
    $inventory=$Ctx.ContainsKey('duplicateProgram')
    $watch=$Ctx.ContainsKey('inventoryProgram')
    $null=Read-RatePackage $Ctx.root $Ctx.digest -Replay:$replay -Notices:$notices -Spin:$spin -Duplicate:$duplicate -Inventory:$inventory -Watch:$watch
    Assert-RothReaderAccess $Ctx.root $true $pkg.sid
    foreach ($item in Get-ChildItem -LiteralPath $Ctx.root -Force) {
        Assert-RothReaderAccess $item.FullName $false $pkg.sid
    }
    Assert-RothOpsAccess $Ctx.bases (Read-RothOpsPin $Ctx.bases $pkg.ops) $pkg.sid
    # Duplicate proof performs this check itself through the 5.60 chain.
    if (!$duplicate) { Assert-RateCustody $Ctx.program $Ctx.evidence $pkg $Ctx.config.seed }
    if ($notices) {
        $chain=@{service=$Ctx.service;seed=$Ctx.config.seed}
        foreach ($leaf in 'reviewProgram','reviewPrivate','replayProgram','replayPrivate','diagnosticProgram',
            'diagnosticPrivate','pairedProgram','pairedPrivate') { $chain[$leaf]=$Ctx[$leaf] }
        foreach ($leaf in 'sid','run','boot','engine','latest','prior','ops','modules','capture','claim','receipt',
            'selection','historicalSelection','review','reviewRun','replay','replayRun','diagnostic','diagnosticRun',
            'paired','pairedRun') { $chain[$leaf]=$pkg.$leaf }
        if ($spin) {
            $chain.noticeProgram=$Ctx.noticeProgram
            $chain.noticePrivate=$Ctx.noticePrivate
            foreach ($leaf in 'notice','noticeRun','noticeSelection') { $chain[$leaf]=$pkg.$leaf }
            if ($duplicate) {
                foreach ($leaf in 'program','evidence','spinProgram','spinPrivate') { $chain[$leaf]=$Ctx[$leaf] }
                foreach ($leaf in 'spin','spinRun','spinSelection','spinCompletion','result') { $chain[$leaf]=$pkg.$leaf }
                if ($inventory) {
                    $chain.duplicateProgram=$Ctx.duplicateProgram
                    $chain.duplicatePrivate=$Ctx.duplicatePrivate
                    if ($watch) {
                        $chain.inventoryProgram=$Ctx.inventoryProgram
                        $chain.inventoryPrivate=$Ctx.inventoryPrivate
                        $null=Confirm-RothWatchProof $chain $pkg.paired $pkg.notice $pkg.spin -Worker
                    } else { $null=Confirm-RothInventoryProof $chain $pkg.paired $pkg.notice $pkg.spin -Worker }
                } else { $null=Confirm-RothDuplicateProof $chain $pkg.paired $pkg.notice $pkg.spin -Worker }
            } else { Confirm-RothSpinProof $chain $pkg.paired $pkg.notice -Worker }
        } else { $null=Confirm-RothNoticesProof $chain $pkg.paired -Worker }
    } elseif ($replay) {
        $old=Read-RateReview $Ctx.reviewProgram $Ctx.reviewPrivate $pkg $pkg.review
        Assert-AegisTransport ($old.run -ceq $pkg.reviewRun)
        $prior=Read-RateReview $Ctx.replayProgram $Ctx.replayPrivate $pkg $pkg.replay -PriorReplay
        Assert-AegisTransport ($prior.run -ceq $pkg.replayRun)
        $diagnostic=Read-RateReview $Ctx.diagnosticProgram $Ctx.diagnosticPrivate $pkg $pkg.diagnostic -PriorDiagnostic
        Assert-AegisTransport ($diagnostic.run -ceq $pkg.diagnosticRun)
    }
    Assert-AegisTransport ((Get-RateDigest (Confirm-CaptureSelection $Ctx)) -ceq $pkg.selection)
    Assert-RateObservation (Read-RothReaderData "$($Ctx.service)\status.json" 1024) $pkg.boot (Get-RothReaderClock)
}

function Invoke-RateReview($Ctx) {
    $pkg=$Ctx.package
    $private=$Ctx.private
    $start=Get-RothReaderClock
    Assert-AegisTransport ($start -ge 1798762800000L -and $start -lt $pkg.latest -and
        @(Get-ChildItem -LiteralPath $private -Force).Count -eq 0)
    $notices=$Ctx.ContainsKey('pairedProgram')
    $spin=$Ctx.ContainsKey('noticeProgram')
    $duplicate=$Ctx.ContainsKey('spinProgram')
    $inventory=$Ctx.ContainsKey('duplicateProgram')
    $watch=$Ctx.ContainsKey('inventoryProgram')
    $name=if ($watch) { 'watch' } elseif ($inventory) { 'inventory' } elseif ($duplicate) { 'duplicate' }
        elseif ($spin) { 'spin' } elseif ($notices) { 'notice' } else { 'rate' }
    Write-TimingOnce "$private\$name.claim" $pkg.run
    $path="$($Ctx.service)\writer.lock"
    Assert-CapturePrivate $path $false $null
    $lock=[IO.File]::Open($path,'Open','Read','None')
    try {
        Confirm-RateInputs $Ctx
        if ($duplicate) {
            Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 1 -and
                (Read-CaptureText "$private\$name.claim" 32 $null).Equals($pkg.run,[StringComparison]::Ordinal))
        }
        $now=Get-RothReaderClock
        Assert-AegisTransport ($now -ge $start -and $now -lt $pkg.latest)
        $replay=$Ctx.ContainsKey('reviewProgram')
        if ($watch) { $result=Confirm-WatchCode (Invoke-RateNode $pkg.latest -Replay -Notices -Spin -Duplicate -Inventory -Watch) }
        elseif ($inventory) { $result=Confirm-InventoryCode (Invoke-RateNode $pkg.latest -Replay -Notices -Spin -Duplicate -Inventory) }
        elseif ($duplicate) { $result=Confirm-DuplicateCode (Invoke-RateNode $pkg.latest -Replay -Notices -Spin -Duplicate) }
        elseif ($spin) { $result=Confirm-SpinCode (Invoke-RateNode $pkg.latest -Replay -Notices -Spin) }
        elseif ($notices) { $result=Confirm-NoticeCode (Invoke-RateNode $pkg.latest -Replay -Notices) }
        else { $result=Confirm-RateCode (Invoke-RateNode $pkg.latest -Replay:$replay) -Replay:$replay }
        Confirm-RateInputs $Ctx
        $end=Get-RothReaderClock
        Assert-AegisTransport ($end -ge $now -and $end-$start -lt 1310000 -and $end -lt ($pkg.latest+1500000) -and
            @(Get-ChildItem -LiteralPath $private -Force).Count -eq 1 -and
            (Read-CaptureText "$private\$name.claim" 32 $null) -ceq $pkg.run)
        Write-TimingOnce "$private\$name.code" $result
    } finally { $lock.Dispose() }
}

function Invoke-RateWorker($Digest540,[switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch) {
    $root540=Get-RateProgram -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch
    $pkg540=Read-RatePackage $root540 $Digest540 -Replay:$Replay -Notices:$Notices -Spin:$Spin -Duplicate:$Duplicate -Inventory:$Inventory -Watch:$Watch
    if ($Notices) {
        . "$root540\notice_protocol.ps1"
        . "$root540\paired_proof.ps1"
        . "$root540\notices_proof.ps1"
    }
    if ($Spin) {
        . "$root540\spin_protocol.ps1"
        . "$root540\spin_proof.ps1"
    }
    if ($Duplicate) {
        . "$root540\spin_transfer.ps1"
        . "$root540\duplicate_protocol.ps1"
    }
    if ($Inventory) { . "$root540\inventory_protocol.ps1" }
    if ($Watch) { . "$root540\watch_protocol.ps1" }
    . "$root540\transport.ps1"
    . "$root540\proof.ps1"
    $base515='C:\ProgramData\AegisMaxRoth515'
    $prior540=Read-TimingManifest $base515 $pkg540.ops
    if ($prior540.build -cne 'd65ad37f7072f6930d70a7cf7786870baaedd6e8') { throw 'Observer' }
    Assert-TimingFile "$base515\worker.ps1" ($prior540.files.'ops-worker.ps1').ToLowerInvariant()
    . "$base515\worker.ps1"
    $bases540=Get-RothOpsBases -Upgrade
    $ops540=Read-RothOpsPin $bases540 $pkg540.ops
    foreach ($leaf540 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($bases540.engine)\$leaf540"
    }
    . "$($bases540.reader)\worker.ps1"
    . "$($bases540.support)\worker.ps1"
    . "$($bases540.ops)\alerts.ps1"
    $who540=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who540 $who540.LocalSid
    Assert-AegisTransport ($pkg540.sid -ceq $who540.Sid)
    Assert-RothOpsAccess $bases540 $ops540 $who540.Sid
    $config540=[IO.File]::ReadAllText("$($bases540.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($config540.sid -ceq $who540.Sid -and $config540.build -ceq $ops540.support)
    $ctx540=@{root=$root540;digest=$Digest540;package=$pkg540;bases=$bases540;config=$config540
        program='C:\ProgramData\AegisMaxRoth533'
        readerDir=Join-Path $who540.Local 'AegisMaxRoth59'
        service=Join-Path $who540.Local 'AegisMaxRoth55'
        previous=Join-Path $who540.Local 'AegisMaxRoth532'
        evidence=Join-Path $who540.Local 'AegisMaxRoth533'
        private=Join-Path $who540.Local ([IO.Path]::GetFileName($root540))}
    if ($Replay) {
        $ctx540.reviewProgram=Get-RateProgram
        $ctx540.reviewPrivate=Join-Path $who540.Local 'AegisMaxRoth540'
        $ctx540.replayProgram='C:\ProgramData\AegisMaxRoth544'
        $ctx540.replayPrivate=Join-Path $who540.Local 'AegisMaxRoth544'
        $ctx540.diagnosticProgram='C:\ProgramData\AegisMaxRoth546'
        $ctx540.diagnosticPrivate=Join-Path $who540.Local 'AegisMaxRoth546'
    }
    if ($Notices) {
        $ctx540.pairedProgram=Get-RateProgram -Replay
        $ctx540.pairedPrivate=Join-Path $who540.Local 'AegisMaxRoth548'
    }
    if ($Spin) {
        $ctx540.noticeProgram=Get-RateProgram -Replay -Notices
        $ctx540.noticePrivate=Join-Path $who540.Local 'AegisMaxRoth553'
    }
    if ($Duplicate) {
        $ctx540.spinProgram=Get-RateProgram -Replay -Notices -Spin
        $ctx540.spinPrivate=Join-Path $who540.Local 'AegisMaxRoth554'
    }
    if ($Inventory) {
        $ctx540.duplicateProgram=Get-RateProgram -Duplicate
        $ctx540.duplicatePrivate=Join-Path $who540.Local 'AegisMaxRoth564'
    }
    if ($Watch) {
        $ctx540.inventoryProgram=Get-RateProgram -Inventory
        $ctx540.inventoryPrivate=Join-Path $who540.Local 'AegisMaxRoth565'
    }
    Assert-AegisTransport (!(Test-Path -LiteralPath $ctx540.private -ErrorAction Stop))
    New-AegisPrivateDirectory $ctx540.private
    foreach ($folder540 in $ctx540.readerDir,$ctx540.service,"$($ctx540.service)\shared",$ctx540.private) {
        Assert-CapturePrivate $folder540 $true $null
    }
    Invoke-RateReview $ctx540
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $watch567=$PSScriptRoot -ceq (Get-RateProgram -Replay -Notices -Spin -Duplicate -Inventory -Watch)
    $inventory565=$watch567 -or $PSScriptRoot -ceq (Get-RateProgram -Inventory)
    $duplicate564=$inventory565 -or $PSScriptRoot -ceq (Get-RateProgram -Duplicate)
    $spin554=$duplicate564 -or $PSScriptRoot -ceq (Get-RateProgram -Spin)
    $notice553=$spin554 -or $PSScriptRoot -ceq (Get-RateProgram -Notices)
    $replay548=$notice553 -or $PSScriptRoot -ceq (Get-RateProgram -Replay)
    if (!$replay548 -and $PSScriptRoot -cne (Get-RateProgram)) { exit 540 }
    try {
        $env:WSL_UTF8='1'
        Invoke-RateWorker $CapturePin -Replay:$replay548 -Notices:$notice553 -Spin:$spin554 -Duplicate:$duplicate564 -Inventory:$inventory565 -Watch:$watch567
    } catch {
        if ($watch567) { exit 567 }
        if ($inventory565) { exit 565 }
        if ($duplicate564) { exit 564 }
        if ($spin554) { exit 554 }
        if ($notice553) { exit 553 }
        if ($replay548) { exit 548 }
        exit 540
    }
}
