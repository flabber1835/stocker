#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$CapturePin)

# Only the authenticated 5.40 package can supply the two bootstrap helpers.
function Read-RatePackage($Root,$Pin) {
    $files='worker.ps1','proof.ps1','transport.ps1','review.mjs','rate.py','vault.mjs','difference.py','HOLD'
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
        } elseif ($pkg.files.$name -isnot [string] -or $hash -cne $pkg.files.$name) { throw 'Bytes' }
    }
    return $pkg
}

function Confirm-RateCode($Code) {
    Assert-AegisTransport ($Code -is [string] -and $Code.Length -le 128 -and $Code -cmatch '\A[!-~]+\z')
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

function Get-RateStartInfo([long]$Latest) {
    $info=Get-RothReaderStartInfo
    $info.EnvironmentVariables['AEGIS_RATE_BEFORE']=$Latest.ToString([Globalization.CultureInfo]::InvariantCulture)
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth540'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth540\review.mjs"'
    return $info
}

function Invoke-RateNode([long]$Latest) {
    $child=[Diagnostics.Process]::Start((Get-RateStartInfo $Latest))
    try {
        $child.StandardInput.Close()
        $buffer=[char[]]::new(129)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        Assert-AegisTransport ($child.WaitForExit(1270000) -and $child.ExitCode -eq 0 -and
            $output.Wait(3000) -and $diagnostics.Wait(3000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return Confirm-RateCode ([string]::new($buffer,0,$output.Result))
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
    $null=Read-RatePackage $Ctx.root $Ctx.digest
    Assert-RothReaderAccess $Ctx.root $true $pkg.sid
    foreach ($item in Get-ChildItem -LiteralPath $Ctx.root -Force) {
        Assert-RothReaderAccess $item.FullName $false $pkg.sid
    }
    Assert-RothOpsAccess $Ctx.bases (Read-RothOpsPin $Ctx.bases $pkg.ops) $pkg.sid
    Assert-RateCustody $Ctx.program $Ctx.evidence $pkg $Ctx.config.seed
    Assert-AegisTransport ((Get-RateDigest (Confirm-CaptureSelection $Ctx)) -ceq $pkg.selection)
    Assert-RateObservation (Read-RothReaderData "$($Ctx.service)\status.json" 1024) $pkg.boot (Get-RothReaderClock)
}

function Invoke-RateReview($Ctx) {
    $pkg=$Ctx.package
    $private=$Ctx.private
    $start=Get-RothReaderClock
    Assert-AegisTransport ($start -ge 1798762800000L -and $start -lt $pkg.latest -and
        @(Get-ChildItem -LiteralPath $private -Force).Count -eq 0)
    Write-TimingOnce "$private\rate.claim" $pkg.run
    $path="$($Ctx.service)\writer.lock"
    Assert-CapturePrivate $path $false $null
    $lock=[IO.File]::Open($path,'Open','Read','None')
    try {
        Confirm-RateInputs $Ctx
        $now=Get-RothReaderClock
        Assert-AegisTransport ($now -ge $start -and $now -lt $pkg.latest)
        $result=Confirm-RateCode (Invoke-RateNode $pkg.latest)
        Confirm-RateInputs $Ctx
        $end=Get-RothReaderClock
        Assert-AegisTransport ($end -ge $now -and $end-$start -lt 1310000 -and $end -lt ($pkg.latest+1500000) -and
            @(Get-ChildItem -LiteralPath $private -Force).Count -eq 1 -and
            (Read-CaptureText "$private\rate.claim" 32 $null) -ceq $pkg.run)
        Write-TimingOnce "$private\rate.code" $result
    } finally { $lock.Dispose() }
}

function Invoke-RateWorker($Digest540) {
    $root540='C:\ProgramData\AegisMaxRoth540'
    $pkg540=Read-RatePackage $root540 $Digest540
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
        private=Join-Path $who540.Local 'AegisMaxRoth540'}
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
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth540') { exit 540 }
    try {
        $env:WSL_UTF8='1'
        Invoke-RateWorker $CapturePin
    } catch { exit 540 }
}
