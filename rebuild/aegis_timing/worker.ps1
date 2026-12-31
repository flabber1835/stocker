#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$TimingPin)

function Read-TimingManifest($Root,$Pin) {
    $path=Join-Path $Root 'release.json'
    $item=Get-Item -LiteralPath $path -Force
    if ($Pin -isnot [string] -or $Pin -cnotmatch '\A[a-f0-9]{64}\z' -or $item.PSIsContainer -or
        $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -gt 8192) { throw 'Invalid package' }
    $raw=[IO.File]::ReadAllBytes($path)
    $sha=[Security.Cryptography.SHA256]::Create()
    try { $actual=[BitConverter]::ToString($sha.ComputeHash($raw)).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($actual -cne $Pin) { throw 'Package changed' }
    $text=[Text.Encoding]::ASCII.GetString($raw)
    $record=$text|ConvertFrom-Json
    if (!$text.Equals(($record|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal)) {
        throw 'Invalid manifest'
    }
    return $record
}

function Assert-TimingFile($Path,$Expected) {
    $item=Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $Expected -isnot [string] -or $Expected -cnotmatch '\A[a-f0-9]{64}\z' -or
        (Get-FileHash -LiteralPath $Path).Hash -ine $Expected) { throw 'Unexpected file' }
}

function Read-TimingPackage($Root,$Digest526) {
    $package=Read-TimingManifest $Root $Digest526
    $leaves='worker.ps1','timing.mjs','timing_entry.py','timing.py','HOLD'
    if ($package.version -isnot [int] -or $package.version -ne 1 -or
        $package.build -isnot [string] -or $package.build -cnotmatch '\A[a-f0-9]{40}\z' -or
        $package.run -isnot [string] -or $package.run -cnotmatch '\A[a-f0-9]{32}\z' -or
        $package.boot -isnot [long] -or $package.boot -le 0 -or $package.sid -isnot [string] -or
        @($package.PSObject.Properties).Count -ne 7 -or @($package.files.PSObject.Properties).Count -ne 5 -or
        @(Get-ChildItem -LiteralPath $Root -Force).Count -ne 6) { throw 'Unexpected package' }
    foreach ($leaf in $leaves) { Assert-TimingFile (Join-Path $Root $leaf) $package.files.$leaf }
    return $package
}

function Write-TimingOnce($Path,[string]$Text) {
    $stream=[IO.File]::Open($Path,'CreateNew','Write','None')
    try {
        $raw=[Text.Encoding]::ASCII.GetBytes($Text)
        $stream.Write($raw,0,$raw.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    Assert-AegisRegular $Path $false
    Assert-AegisPrivate $Path
    Assert-AegisTransport ([IO.File]::ReadAllText($Path).Equals($Text,[StringComparison]::Ordinal))
}

function ConvertFrom-TimingOutput([string]$Text) {
    $report=$Text|ConvertFrom-Json
    $times='setup_ms','first_ms','second_ms','clock_ms','read_ms','total_ms'
    Assert-AegisSplitKeys $report (@('version','held','trading','bound','calls','assets','rows1','rows2','passed')+$times)
    Assert-RothOpsFlags $report
    foreach ($key in $times) {
        Assert-AegisTransport ($report.$key -is [int] -and $report.$key -ge 1 -and $report.$key -le 65000)
    }
    $sum=$report.first_ms+$report.second_ms+$report.clock_ms
    $elapsed=$report.setup_ms+$report.read_ms
    Assert-AegisTransport ($Text.Equals(($report|ConvertTo-Json -Compress),[StringComparison]::Ordinal) -and
        $report.calls -is [int] -and $report.calls -eq 13 -and $report.assets -is [int] -and
        $report.assets -ge 1 -and $report.assets -le 21 -and $report.passed -is [bool] -and
        $report.passed -eq ($report.read_ms -le 2000) -and
        $report.total_ms -ge ($elapsed-1) -and $report.total_ms -le $elapsed -and
        $report.rows1 -eq $report.rows2 -and $report.read_ms -ge ($sum-2) -and $report.read_ms -le $sum)
    foreach ($key in 'rows1','rows2') {
        Assert-AegisTransport ($report.$key -is [int] -and $report.$key -ge $report.assets -and $report.$key -le 100000)
    }
    return $report
}

function Get-TimingStartInfo {
    $info=Get-RothReaderStartInfo
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth526'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth526\timing.mjs"'
    return $info
}

function Invoke-TimingNode($Payload,$Private59) {
    $body=$Payload|ConvertTo-Json -Depth 4 -Compress
    Assert-AegisTransport ($Payload.mode -ceq 'timing' -and $body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-TimingStartInfo))
    try {
        $buffer=[char[]]::new(1025)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        $child.StandardInput.Write($body)
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit(85000))
        Assert-RothReaderExit $child.ExitCode $Private59
        Assert-AegisTransport ($output.Wait(3000) -and $diagnostics.Wait(3000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return ConvertFrom-TimingOutput ([string]::new($buffer,0,$output.Result))
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(3000) } }
        finally { $child.Dispose() }
    }
}

function Assert-TimingWindow($Now) {
    # December 31, 2026 only. Require more than two minutes before the close.
    Assert-AegisTransport ($Now -is [long] -and $Now -ge 1798727400000L -and $Now -lt 1798750680000L)
}

function Confirm-TimingHost($Ctx,$Now) {
    $bases=$Ctx.bases
    $sid=$Ctx.package.sid
    Assert-AegisTransport (!(Test-Path -LiteralPath "$($Ctx.readerDir)\identity.hold" -ErrorAction Stop) -and
        !(Get-RothOpsStop $bases.ops $sid $bases.prior))
    Assert-RothReaderText "$($Ctx.root)\HOLD" 'HELD' $sid
    $engine=Test-RothSupportEngine $Ctx.config
    $boot=([datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc))).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($boot -eq $Ctx.package.boot -and $Now -ge $boot)
    $raw=Read-RothReaderData "$($Ctx.service)\current.json" 1MB
    $market=($raw|ConvertFrom-Json).result
    $frame=@{boot=$boot;checked=$Now;source='seed';next='2026-12-31';close='2026-12-30'
        lineage=$market.lineage;shared_sha256=$market.shared_sha256}
    $selected=Assert-RothReaderSelection $Ctx.service $frame opening
    Assert-AegisTransport ($raw.Equals($selected,[StringComparison]::Ordinal) -and
        $market.recovery_hold -is [bool] -and $market.recovery_hold -and
        $market.trading_enabled -is [bool] -and !$market.trading_enabled)
    return $selected
}

function Invoke-TimingReview($Ctx) {
    $package=$Ctx.package
    $bases=$Ctx.bases
    $sid=$package.sid
    $private=$Ctx.private
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 0)
    Write-TimingOnce "$private\timing.claim" $package.run
    $started=Get-RothReaderClock
    Assert-TimingWindow $started
    $before=Confirm-TimingHost $Ctx $started
    Assert-TimingWindow (Get-RothReaderClock)
    $intent=Read-RothProtectedInput "$($bases.reader)\binding.bin" "AegisMaxRoth59:$($Ctx.reader.run)" $sid
    Assert-RothReaderInput $intent $Ctx.reader
    $market="$($bases.support)\market.bin"
    Assert-RothReaderAccess $market $false $sid
    $provider=Read-RothReaderMarket $market $Ctx.reader.market $sid
    $payload=[ordered]@{mode='timing';expected=$intent.account_number;provider=$provider;support=$Ctx.reader.support
        boot=$package.boot}
    Assert-TimingWindow (Get-RothReaderClock)
    $result=Invoke-TimingNode $payload $Ctx.readerDir
    $null=Read-TimingPackage $Ctx.root $Ctx.digest
    $null=Read-RothReaderRelease $bases.reader $sid $true
    Assert-RothOpsAccess $bases (Read-RothOpsPin $bases $package.ops) $sid
    $selected=Confirm-TimingHost $Ctx (Get-RothReaderClock)
    $completed=Get-RothReaderClock
    Assert-AegisTransport ($before.Equals($selected,[StringComparison]::Ordinal) -and
        $started -le $completed -and $completed-$started -lt 90000 -and $completed -lt 1798750800000L -and
        [IO.File]::ReadAllText("$private\timing.claim") -ceq $package.run)
    $receipt=[ordered]@{run=$package.run;observed=$completed;report=$result}
    Write-TimingOnce "$private\timing.json" ($receipt|ConvertTo-Json -Depth 4 -Compress)
}

function Invoke-TimingWorker([string]$Digest526) {
    Add-Type -AssemblyName System.Security
    $root526='C:\ProgramData\AegisMaxRoth526'
    $pkg526=Read-TimingPackage $root526 $Digest526
    $installed515='C:\ProgramData\AegisMaxRoth515'
    # Verify the bootstrap before importing the prior reader. It then checks its transitive set.
    $prior526=Read-TimingManifest $installed515 $pkg526.ops
    if ($prior526.build -cne 'd65ad37f7072f6930d70a7cf7786870baaedd6e8') { throw 'Unexpected observer' }
    Assert-TimingFile "$installed515\worker.ps1" ($prior526.files.'ops-worker.ps1').ToLowerInvariant()
    . "$installed515\worker.ps1"
    $locations526=Get-RothOpsBases -Upgrade
    $ops526=Read-RothOpsPin $locations526 $pkg526.ops
    foreach ($leaf526 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($locations526.engine)\$leaf526"
    }
    . "$($locations526.reader)\worker.ps1"
    . "$($locations526.reader)\protected.ps1"
    . "$($locations526.support)\worker.ps1"
    . "$($locations526.ops)\alerts.ps1"
    $who526=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who526 $who526.LocalSid
    Assert-AegisTransport ($pkg526.sid -ceq $who526.Sid)
    Assert-RothOpsAccess $locations526 $ops526 $who526.Sid
    Assert-RothReaderAccess $root526 $true $who526.Sid
    foreach ($item526 in Get-ChildItem -LiteralPath $root526 -Force) {
        Assert-RothReaderAccess $item526.FullName $false $who526.Sid
    }
    $reader526=Read-RothReaderRelease $locations526.reader $who526.Sid $true
    $config526=[IO.File]::ReadAllText("$($locations526.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($reader526.run -ceq $ops526.run -and $reader526.engine -ceq $ops526.engine -and
        $reader526.build -ceq $ops526.reader -and $reader526.support -ceq $ops526.support -and
        $config526.build -ceq $reader526.support -and $config526.sid -ceq $who526.Sid)
    $ctx526=@{root=$root526;digest=$Digest526;package=$pkg526;bases=$locations526;config=$config526;reader=$reader526
        readerDir=Join-Path $who526.Local 'AegisMaxRoth59'
        service=Join-Path $who526.Local 'AegisMaxRoth55'
        private=Join-Path $who526.Local 'AegisMaxRoth526'}
    New-AegisPrivateDirectory $ctx526.private
    foreach ($dir526 in $ctx526.readerDir,$ctx526.service,$ctx526.private) {
        Assert-AegisRegular $dir526 $true
        Assert-AegisPrivate $dir526
    }
    Invoke-TimingReview $ctx526
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth526') { exit 526 }
    try {
        $env:WSL_UTF8='1'
        Invoke-TimingWorker $TimingPin
    } catch { exit 526 }
}
