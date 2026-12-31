#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$CapturePin)

# The task pins release.json. Authenticate the shared helpers before the first import.
function Read-CapturePackage($Root,$Pin) {
    $manifest="$Root\release.json"
    $item=Get-Item -LiteralPath $manifest -Force
    if ($Pin -isnot [string] -or $Pin -cnotmatch '\A[a-f0-9]{64}\z' -or $item.PSIsContainer -or
        $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -gt 8192 -or (Get-FileHash -LiteralPath $manifest).Hash -ine $Pin) {throw 'Manifest'}
    $record533=[IO.File]::ReadAllText($manifest)|ConvertFrom-Json
    $leaves='worker.ps1','capture.mjs','vault.mjs','diagnose.py','difference.py','preserve.py','transport.ps1','HOLD'
    if ($record533.version -ne 1 -or $record533.run -cnotmatch '\A[a-f0-9]{32}\z' -or
        $record533.ops -cnotmatch '\A[a-f0-9]{64}\z' -or $record533.boot -isnot [long] -or
        $record533.prior -isnot [string] -or $record533.prior -cnotmatch '\A[a-f0-9]{32}\z' -or
        @(Get-ChildItem -LiteralPath $Root -Force).Count -ne ($leaves.Count+1)) {throw 'Package'}
    foreach ($leaf in $leaves) {
        $entry=Get-Item -LiteralPath (Join-Path $Root $leaf) -Force
        if ($entry.PSIsContainer -or $entry.LinkType -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            $record533.files.$leaf -cnotmatch '\A[a-f0-9]{64}\z' -or
            (Get-FileHash -LiteralPath $entry.FullName).Hash -ine $record533.files.$leaf) {throw 'Unexpected file'}
    }
    return $record533
}

function Confirm-CaptureCode($Code) {
    Assert-AegisTransport ($Code -is [string] -and $Code.Length -le 1280 -and $Code -cmatch '\A[!-~]+\z')
    if ($Code -cmatch '\AC533\.(?:0[1-9]|[1-9][0-9])(?:\.[0-9]{2}-[1-9][0-9]{0,3}){0,4}\z' -or
        $Code -ceq 'Q533.CLEAR.OK') { return $Code }
    $rows=$Code.Split('|')
    Assert-AegisTransport ($rows[0] -cin 'Q533.CONFLICT.OK','Q533.CONFLICT.FAILED' -and $rows.Count -ge 2)
    if ($rows.Count -eq 2 -and $rows[1] -ceq 'UNKNOWN') { return $Code }
    $count=$rows.Count-1
    if ($rows[-1] -ceq 'MORE') { $count-- }
    Assert-AegisTransport ($count -ge 1 -and $count -le 8)
    $families='capital_gains_distributions','cash_dividends','forward_splits','stock_dividends','reverse_splits',
        'spin_offs','rights_distributions','unit_splits','cash_mergers','stock_mergers','stock_and_cash_mergers',
        'reorganizations','redemptions','partial_calls','worthless_removals','name_changes'
    $allowed='rate','special','foreign','process_date','ex_date','payable_date','record_date','effective_date',
        'currency','symbol','cusip','old_rate','new_rate','other'
    for ($i=1;$i -le $count;$i++) {
        $parts=$rows[$i].Split(':')
        Assert-AegisTransport ($parts.Count -eq 5 -and $parts[0] -cmatch '\A[A-Z][A-Z0-9.-]{0,14}\z' -and
            $parts[1] -cin $families -and $parts[2] -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and
            $parts[3] -cin 'added','removed','changed')
        $date=[datetime]::MinValue
        Assert-AegisTransport ([datetime]::TryParseExact($parts[2],'yyyy-MM-dd',
            [Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::None,[ref]$date) -and
            $date -le [datetime]::new(2026,12,30))
        if ($parts[3] -ceq 'changed') {
            $seen=@{}
            foreach ($field in $parts[4].Split(',')) {
                Assert-AegisTransport ($field -cin $allowed -and !$seen.ContainsKey($field))
                $seen[$field]=$true
            }
        } else { Assert-AegisTransport ($parts[4] -ceq 'none') }
    }
    return $Code
}

# The service and administrator both check custody, with their respective ACL helpers.
function Assert-CapturePrivate($Path,[bool]$Directory,$AdminSid) {
    if ($AdminSid) { Assert-RothReaderPrivate $Path $Directory $AdminSid }
    else {
        Assert-AegisRegular $Path $Directory
        Assert-AegisPrivate $Path
    }
}

function Read-CaptureText($Path,$Limit,$AdminSid) {
    $text=if ($AdminSid) { Read-RothTimingPrivate $Path $AdminSid $Limit }
        else { Read-RothReaderData $Path $Limit }
    Assert-AegisTransport ($text -is [string] -and $text -cmatch '\A[!-~]+\z')
    return $text
}

function Read-CapturePrior($Folder,$AdminSid=$null) {
    Assert-CapturePrivate $Folder $true $AdminSid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Folder -Force).Count -eq 2)
    $claim=Read-CaptureText "$Folder\capture.claim" 32 $AdminSid
    $result=Read-CaptureText "$Folder\capture.code" 64 $AdminSid
    Assert-AegisTransport ($claim -cmatch '\A[a-f0-9]{32}\z' -and $result -ceq 'C532.30.02-328.22-134.25-255.25-89')
    return $claim
}

function Assert-CaptureEvidence($Folder,$Claim,$Code,$Seed,$AdminSid=$null) {
    Assert-CapturePrivate $Folder $true $AdminSid
    $expected=if ($AdminSid) { 2 } else { 1 } # Only admin readback includes capture.code.
    if ($Code.StartsWith('Q533.',[StringComparison]::Ordinal)) {
        $expected+=2
        $raw=Read-CaptureText "$Folder\review.json" 4096 $AdminSid
        $receipt=$raw|ConvertFrom-Json
        Assert-AegisSplitKeys $receipt @('sha256','claim','report','held','trading','admitted','selected','captured','digest')
        Assert-AegisSplitKeys $receipt.selected @('close','lineage','shared_sha256')
        Assert-AegisTransport ($raw.Equals(($receipt|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal) -and
            $receipt.claim -is [string] -and $receipt.claim -ceq $Claim -and
            $receipt.report -is [string] -and $receipt.report -ceq $Code -and
            $receipt.held -is [bool] -and $receipt.held -and $receipt.trading -is [bool] -and !$receipt.trading -and
            $receipt.admitted -is [bool] -and !$receipt.admitted -and
            $receipt.captured -is [string] -and $receipt.captured -ceq '2026-12-31' -and
            $receipt.digest -is [string] -and $receipt.digest -cmatch '\A[a-f0-9]{64}\z' -and
            $receipt.sha256 -is [string] -and $receipt.sha256 -cmatch '\A[a-f0-9]{64}\z')
        foreach ($key in 'lineage','shared_sha256','close') {
            Assert-AegisTransport ($receipt.selected.$key -is [string] -and $receipt.selected.$key -ceq $Seed.$key)
        }
        $binary="$Folder\review.bin"
        Assert-CapturePrivate $binary $false $AdminSid
        $stream=[IO.File]::Open($binary,'Open','Read','Read')
        try {
            Assert-AegisTransport ($stream.Length -gt 0 -and $stream.Length -le 384MB -and
                (Get-AegisHash $stream) -ceq $receipt.sha256)
        } finally { $stream.Dispose() }
    }
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Folder -Force).Count -eq $expected -and
        (Read-CaptureText "$Folder\capture.claim" 32 $AdminSid) -ceq $Claim)
}

function Get-CaptureStartInfo([long]$Latest) {
    $info=Get-RothReaderStartInfo
    $info.EnvironmentVariables['AEGIS_CAPTURE_BEFORE']=$Latest.ToString([Globalization.CultureInfo]::InvariantCulture)
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth533'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth533\capture.mjs"'
    return $info
}

function Invoke-CaptureNode($Provider,[long]$Latest) {
    $body=[ordered]@{provider=$Provider}|ConvertTo-Json -Depth 4 -Compress
    Assert-AegisTransport ($body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-CaptureStartInfo $Latest))
    try {
        $buffer=[char[]]::new(1281)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        $child.StandardInput.Write($body)
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit(1270000))
        Assert-AegisTransport ($child.ExitCode -eq 0)
        Assert-AegisTransport ($output.Wait(3000) -and $diagnostics.Wait(3000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return Confirm-CaptureCode ([string]::new($buffer,0,$output.Result))
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(3000) } }
        finally { $child.Dispose() }
    }
}

function Assert-CaptureState($Current,$Published,$Seed) {
    $r=$Current.result
    Assert-AegisTransport ($Seed.close -ceq '2026-12-30' -and $r.next -ceq '2026-12-31' -and
        $r.status -ceq 'verified' -and $r.recovery_hold -is [bool] -and $r.recovery_hold -and
        $r.trading_enabled -is [bool] -and !$r.trading_enabled -and $Current.source -ceq 'seed' -and
        $Published.held -is [bool] -and $Published.held -and
        $Published.trading -is [bool] -and !$Published.trading -and $Published.source -ceq 'seed')
    foreach ($key in 'lineage','shared_sha256','close') {
        Assert-AegisTransport ($r.$key -ceq $Seed.$key -and $Published.$key -ceq $Seed.$key)
    }
}

function Assert-CaptureFiles($Root,$Sid,$List) {
    $names='pipe.mjs','store.mjs','guest.py','collect.py','provider.py'
    Assert-AegisSplitKeys $List $names
    foreach ($name in $names) {
        Assert-RothReaderAccess "$Root\$name" $false $Sid
        Assert-AegisTransport ($List.$name -cmatch '\A[A-F0-9]{64}\z' -and
            (Get-FileHash -LiteralPath "$Root\$name").Hash -ceq $List.$name)
    }
}

function Confirm-CaptureSelection($Ctx) {
    $bases=$Ctx.bases
    $sid=$Ctx.package.sid
    $dir=$Ctx.service
    Assert-AegisTransport ((Read-CapturePrior $Ctx.previous) -ceq $Ctx.package.prior)
    Assert-AegisTransport (!(Test-Path -LiteralPath "$($Ctx.readerDir)\identity.hold" -ErrorAction Stop) -and
        !(Get-RothOpsStop $bases.ops $sid $bases.prior))
    Assert-RothReaderText "$($Ctx.root)\HOLD" 'HELD' $sid
    Assert-CaptureFiles $bases.support $sid $Ctx.package.modules
    $engine=Test-RothSupportEngine $Ctx.config
    Assert-AegisTransport ([long]$engine.boot -eq $Ctx.package.boot -and $engine.run -ceq $Ctx.package.engine)
    $raw=Read-RothReaderData "$dir\current.json" 1MB
    $published=Read-RothReaderData "$dir\published.json" 8192
    Assert-CaptureState ($raw|ConvertFrom-Json) ($published|ConvertFrom-Json) $Ctx.config.seed
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $dir -Force | Where-Object {
        $_.Name -match '\.(pending|ahead)\z'
    }).Count -eq 0 -and !(Test-Path -LiteralPath "$dir\shared\2026-12-31.sha256" -ErrorAction Stop))
    return $raw+'|'+$published
}

function Invoke-CaptureReview($Ctx) {
    $package=$Ctx.package
    $private=$Ctx.private
    $sid=$package.sid
    $started=Get-RothReaderClock
    Assert-AegisTransport ($started -ge 1798755600000L -and $started -lt $package.latest -and
        $package.latest -le 1798778100000L -and @(Get-ChildItem -LiteralPath $private -Force).Count -eq 0)
    Write-TimingOnce "$private\capture.claim" $package.run
    $path="$($Ctx.service)\writer.lock"
    Assert-AegisRegular $path $false
    Assert-AegisPrivate $path
    $lock=[IO.File]::Open($path,'Open','Read','None')
    try {
        $before=Confirm-CaptureSelection $Ctx
        $market="$($Ctx.bases.support)\market.bin"
        Assert-RothReaderAccess $market $false $sid
        Assert-AegisTransport ((Get-RothReaderClock) -lt $package.latest)
        $provider=Read-RothReaderMarket $market $Ctx.reader.market $sid
        Assert-AegisTransport ((Get-RothReaderClock) -lt $package.latest)
        $code=Confirm-CaptureCode (Invoke-CaptureNode $provider $package.latest)
        $null=Read-CapturePackage $Ctx.root $Ctx.digest
        Assert-RothOpsAccess $Ctx.bases (Read-RothOpsPin $Ctx.bases $package.ops) $sid
        $after=Confirm-CaptureSelection $Ctx
        Assert-CaptureEvidence $private $package.run $code $Ctx.config.seed
        $end=Get-RothReaderClock
        Assert-AegisTransport ($before.Equals($after,[StringComparison]::Ordinal) -and $end -ge $started -and
            $end-$started -lt 1310000 -and $end -lt 1798779600000L)
        Write-TimingOnce "$private\capture.code" $code
    } finally { $lock.Dispose() }
}

function Invoke-CaptureWorker([string]$Digest533) {
    Add-Type -AssemblyName System.Security
    $root533='C:\ProgramData\AegisMaxRoth533'
    $pkg533=Read-CapturePackage $root533 $Digest533
    . "$root533\transport.ps1"
    $installed515='C:\ProgramData\AegisMaxRoth515'
    # Verify the bootstrap before importing the prior reader. It then checks its transitive set.
    $prior533=Read-TimingManifest $installed515 $pkg533.ops
    if ($prior533.build -cne 'd65ad37f7072f6930d70a7cf7786870baaedd6e8') { throw 'Unexpected observer' }
    Assert-TimingFile "$installed515\worker.ps1" ($prior533.files.'ops-worker.ps1').ToLowerInvariant()
    . "$installed515\worker.ps1"
    $locations533=Get-RothOpsBases -Upgrade
    $ops533=Read-RothOpsPin $locations533 $pkg533.ops
    foreach ($leaf533 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($locations533.engine)\$leaf533"
    }
    . "$($locations533.reader)\worker.ps1"
    . "$($locations533.reader)\protected.ps1"
    . "$($locations533.support)\worker.ps1"
    . "$($locations533.ops)\alerts.ps1"
    $who533=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who533 $who533.LocalSid
    Assert-AegisTransport ($pkg533.sid -ceq $who533.Sid)
    Assert-RothOpsAccess $locations533 $ops533 $who533.Sid
    Assert-RothReaderAccess $root533 $true $who533.Sid
    foreach ($item533 in Get-ChildItem -LiteralPath $root533 -Force) {
        Assert-RothReaderAccess $item533.FullName $false $who533.Sid
    }
    # The pinned 5.15 imports already authenticated the reader manifest. No binding input.
    $reader533=[IO.File]::ReadAllText("$($locations533.reader)\release.json")|ConvertFrom-Json
    $config533=[IO.File]::ReadAllText("$($locations533.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($reader533.run -ceq $ops533.run -and $reader533.engine -ceq $ops533.engine -and
        $reader533.build -ceq $ops533.reader -and $reader533.support -ceq $ops533.support -and
        $config533.build -ceq $reader533.support -and $config533.sid -ceq $who533.Sid)
    $ctx533=@{root=$root533;digest=$Digest533;package=$pkg533;bases=$locations533;config=$config533;reader=$reader533
        readerDir=Join-Path $who533.Local 'AegisMaxRoth59'
        service=Join-Path $who533.Local 'AegisMaxRoth55'
        previous=Join-Path $who533.Local 'AegisMaxRoth532'
        private=Join-Path $who533.Local 'AegisMaxRoth533'}
    New-AegisPrivateDirectory $ctx533.private
    foreach ($dir533 in $ctx533.readerDir,$ctx533.service,$ctx533.private) {
        Assert-AegisRegular $dir533 $true
        Assert-AegisPrivate $dir533
    }
    Invoke-CaptureReview $ctx533
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth533') { exit 533 }
    try {
        $env:WSL_UTF8='1'
        Invoke-CaptureWorker $CapturePin
    } catch { exit 533 }
}
