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
    $record532=[IO.File]::ReadAllText($manifest)|ConvertFrom-Json
    $leaves='worker.ps1','capture.mjs','diagnose.py','transport.ps1','HOLD'
    if ($record532.version -ne 1 -or $record532.run -cnotmatch '\A[a-f0-9]{32}\z' -or
        $record532.ops -cnotmatch '\A[a-f0-9]{64}\z' -or $record532.boot -isnot [long] -or
        @(Get-ChildItem -LiteralPath $Root -Force).Count -ne 6) {throw 'Package'}
    foreach ($leaf in $leaves) {
        $entry=Get-Item -LiteralPath (Join-Path $Root $leaf) -Force
        if ($entry.PSIsContainer -or $entry.LinkType -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            $record532.files.$leaf -cnotmatch '\A[a-f0-9]{64}\z' -or
            (Get-FileHash -LiteralPath $entry.FullName).Hash -ine $record532.files.$leaf) {throw 'Unexpected file'}
    }
    return $record532
}

function Confirm-CaptureCode($Code) {
    if ($Code -isnot [string] -or $Code -cnotmatch '\AC532\.(?:00|(?:0[1-9]|[1-9][0-9])(?:\.[0-9]{2}-[1-9][0-9]{0,3}){0,4})\z') {
        throw 'Invalid capture status'
    }
    return $Code
}

function Get-CaptureStartInfo([long]$Latest) {
    $info=Get-RothReaderStartInfo
    $info.EnvironmentVariables['AEGIS_CAPTURE_BEFORE']=$Latest.ToString([Globalization.CultureInfo]::InvariantCulture)
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth532'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth532\capture.mjs"'
    return $info
}

function Invoke-CaptureNode($Provider,[long]$Latest) {
    $body=[ordered]@{provider=$Provider}|ConvertTo-Json -Depth 4 -Compress
    Assert-AegisTransport ($body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-CaptureStartInfo $Latest))
    try {
        $buffer=[char[]]::new(65)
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
        $end=Get-RothReaderClock
        Assert-AegisTransport ($before.Equals($after,[StringComparison]::Ordinal) -and $end -ge $started -and
            $end-$started -lt 1310000 -and $end -lt 1798779600000L -and
            [IO.File]::ReadAllText("$private\capture.claim") -ceq $package.run)
        Write-TimingOnce "$private\capture.code" $code
    } finally { $lock.Dispose() }
}

function Invoke-CaptureWorker([string]$Digest532) {
    Add-Type -AssemblyName System.Security
    $root532='C:\ProgramData\AegisMaxRoth532'
    $pkg532=Read-CapturePackage $root532 $Digest532
    . "$root532\transport.ps1"
    $installed515='C:\ProgramData\AegisMaxRoth515'
    # Verify the bootstrap before importing the prior reader. It then checks its transitive set.
    $prior532=Read-TimingManifest $installed515 $pkg532.ops
    if ($prior532.build -cne 'd65ad37f7072f6930d70a7cf7786870baaedd6e8') { throw 'Unexpected observer' }
    Assert-TimingFile "$installed515\worker.ps1" ($prior532.files.'ops-worker.ps1').ToLowerInvariant()
    . "$installed515\worker.ps1"
    $locations532=Get-RothOpsBases -Upgrade
    $ops532=Read-RothOpsPin $locations532 $pkg532.ops
    foreach ($leaf532 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($locations532.engine)\$leaf532"
    }
    . "$($locations532.reader)\worker.ps1"
    . "$($locations532.reader)\protected.ps1"
    . "$($locations532.support)\worker.ps1"
    . "$($locations532.ops)\alerts.ps1"
    $who532=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who532 $who532.LocalSid
    Assert-AegisTransport ($pkg532.sid -ceq $who532.Sid)
    Assert-RothOpsAccess $locations532 $ops532 $who532.Sid
    Assert-RothReaderAccess $root532 $true $who532.Sid
    foreach ($item532 in Get-ChildItem -LiteralPath $root532 -Force) {
        Assert-RothReaderAccess $item532.FullName $false $who532.Sid
    }
    # The pinned 5.15 imports already authenticated the reader manifest. No binding input.
    $reader532=[IO.File]::ReadAllText("$($locations532.reader)\release.json")|ConvertFrom-Json
    $config532=[IO.File]::ReadAllText("$($locations532.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($reader532.run -ceq $ops532.run -and $reader532.engine -ceq $ops532.engine -and
        $reader532.build -ceq $ops532.reader -and $reader532.support -ceq $ops532.support -and
        $config532.build -ceq $reader532.support -and $config532.sid -ceq $who532.Sid)
    $ctx532=@{root=$root532;digest=$Digest532;package=$pkg532;bases=$locations532;config=$config532;reader=$reader532
        readerDir=Join-Path $who532.Local 'AegisMaxRoth59'
        service=Join-Path $who532.Local 'AegisMaxRoth55'
        private=Join-Path $who532.Local 'AegisMaxRoth532'}
    New-AegisPrivateDirectory $ctx532.private
    foreach ($dir532 in $ctx532.readerDir,$ctx532.service,$ctx532.private) {
        Assert-AegisRegular $dir532 $true
        Assert-AegisPrivate $dir532
    }
    Invoke-CaptureReview $ctx532
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth532') { exit 532 }
    try {
        $env:WSL_UTF8='1'
        Invoke-CaptureWorker $CapturePin
    } catch { exit 532 }
}
