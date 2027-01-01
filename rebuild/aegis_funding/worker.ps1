#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$FundingPin)

function Read-FundingManifest($Root,$Pin) {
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

function Assert-FundingFile($Path,$Expected) {
    $item=Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $Expected -isnot [string] -or $Expected -cnotmatch '\A[a-f0-9]{64}\z' -or
        (Get-FileHash -LiteralPath $Path).Hash -ine $Expected) { throw 'Unexpected file' }
}

function Read-FundingPackage($Root,$Digest520) {
    $folder=Get-Item -LiteralPath $Root -Force
    if (!$folder.PSIsContainer -or $folder.LinkType -or ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected funding directory'
    }
    $package=Read-FundingManifest $Root $Digest520
    $leaves='worker.ps1','funding.mjs','funding_entry.py','funding.py','sizing.py','HOLD','owner.bin',
        'watch_upgrade.ps1','custody.ps1'
    if (($package.PSObject.Properties.Name -join ' ') -cne 'version build sid run boot ops proof publication files' -or
        $package.version -isnot [int] -or $package.version -ne 3 -or
        $package.build -isnot [string] -or $package.build -cnotmatch '\A[a-f0-9]{40}\z' -or
        $package.run -isnot [string] -or $package.run -cnotmatch '\A[a-f0-9]{32}\z' -or
        $package.boot -isnot [long] -or $package.boot -le 0 -or $package.sid -isnot [string] -or
        $package.sid -cnotmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -or
        $package.ops -isnot [string] -or $package.ops -cnotmatch '\A[a-f0-9]{64}\z' -or
        $package.proof -isnot [pscustomobject] -or !$package.ops.Equals($package.proof.ops,[StringComparison]::Ordinal) -or
        $package.publication -isnot [string] -or $package.publication -cnotmatch '\A[a-f0-9]{64}\z' -or
        @($package.files.PSObject.Properties).Count -ne $leaves.Count -or
        @(Get-ChildItem -LiteralPath $Root -Force).Count -ne ($leaves.Count+1)) { throw 'Unexpected package' }
    foreach ($leaf in $leaves) {
        if ($leaf -cnotin $package.files.PSObject.Properties.Name) { throw 'Unexpected funding member' }
        Assert-FundingFile (Join-Path $Root $leaf) $package.files.$leaf
    }
    return $package
}

function Assert-FundingObserver($Installed,$Package) {
    $observer=Read-FundingManifest $Installed $Package.ops
    if ($observer.build -cne 'b002864067a10759e00ad21753698ceb9fede5d3' -or
        $observer.sid -cne $Package.sid -or $observer.version -ne 2) { throw 'Unexpected observer' }
    Assert-FundingFile "$Installed\worker.ps1" ($observer.files.'ops-worker.ps1').ToLowerInvariant()
}

function Assert-FundingOwner($Owner,$Account,$Boot,$Now) {
    Assert-AegisSplitKeys $Owner @('account_number','cash','settled','clear','confirmed','close','next','shared_sha256','lineage')
    Assert-AegisTransport ($Owner.account_number -is [string] -and $Owner.account_number -ceq $Account -and
        $Owner.account_number -cmatch '\A[A-Za-z0-9]{6,32}\z' -and
        $Owner.settled -is [bool] -and $Owner.settled -and $Owner.clear -is [bool] -and $Owner.clear -and
        $Owner.cash -is [string] -and $Owner.cash -cmatch '\A(?:0|[1-9][0-9]{0,15})\.[0-9]{2}\z' -and
        $Owner.cash -cne '0.00' -and $Owner.confirmed -is [long] -and $Boot -le $Owner.confirmed -and
        $Owner.confirmed -le $Now -and $Now-$Owner.confirmed -lt 300000)
    foreach ($key in 'shared_sha256','lineage') {
        Assert-AegisTransport ($Owner.$key -is [string] -and $Owner.$key -cmatch '\A[a-f0-9]{64}\z')
    }
    foreach ($key in 'close','next') {
        Assert-AegisTransport ($Owner.$key -is [string] -and $Owner.$key -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
    }
}

function Write-FundingOnce($Path,[string]$Text) {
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

function New-FundingPrivateRun($Path) {
    # The common directory helper accepts existing directories. An interrupted
    # rehearsal must not reuse one, even when it stopped before writing a claim.
    Assert-AegisTransport (!(Test-Path -LiteralPath $Path -ErrorAction Stop))
    New-AegisPrivateDirectory $Path
}

function ConvertFrom-FundingOutput([string]$Text) {
    $report=$Text|ConvertFrom-Json
    Assert-AegisSplitKeys $report @('version','held','trading','bound','matched','missing','window','equities','sleeve')
    Assert-RothOpsFlags $report
    Assert-AegisTransport ($Text.Equals(($report|ConvertTo-Json -Compress),[StringComparison]::Ordinal) -and
        $report.matched -is [bool] -and $report.matched -and $report.missing -is [int] -and
        $report.missing -in 0,2,4,6 -and $report.window -is [string] -and $report.window -cin 'preopen','opening' -and
        $report.equities -is [int] -and $report.equities -ge 0 -and $report.equities -le 20 -and
        $report.sleeve -is [bool] -and ($report.equities -gt 0 -or $report.sleeve))
    return $report
}

function Get-FundingStartInfo {
    $info=Get-RothReaderStartInfo
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth520'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth520\funding.mjs"'
    return $info
}

function Invoke-FundingNode($Payload,$Private59) {
    $body=$Payload|ConvertTo-Json -Depth 4 -Compress
    Assert-AegisTransport ($Payload.mode -ceq 'funding' -and $body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-FundingStartInfo))
    try {
        $buffer=[char[]]::new(1025)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        $child.StandardInput.Write($body)
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit(183000))
        Assert-RothReaderExit $child.ExitCode $Private59
        Assert-AegisTransport ($output.Wait(3000) -and $diagnostics.Wait(3000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return ConvertFrom-FundingOutput ([string]::new($buffer,0,$output.Result))
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(3000) } }
        finally { $child.Dispose() }
    }
}

function Assert-FundingGeneration($Ctx) {
    $package=$Ctx.package
    $null=Assert-FundingProof $package.proof
    Assert-AegisTransport ($package.proof.ops -ceq $package.ops)
    # A later scheduled backup may be current. Pin its exact receipt for this
    # run, while the original publication remains part of the proof.
    $digest=Assert-FundingCustody $Ctx.service $package.sid $package.proof -Worker
    Assert-AegisTransport ($digest -is [string] -and $package.publication.Equals($digest,[StringComparison]::Ordinal))
}

function Confirm-FundingHost($Ctx,$Claim,$Now) {
    $bases=$Ctx.bases
    $sid=$Ctx.package.sid
    Assert-AegisTransport (!(Test-Path -LiteralPath "$($Ctx.readerDir)\identity.hold" -ErrorAction Stop) -and
        !(Get-RothOpsStop $bases.ops $sid $bases.prior))
    Assert-RothReaderText "$($Ctx.root)\HOLD" 'HELD' $sid
    Assert-FundingOwner $Claim $Ctx.expected $Ctx.package.boot $Now
    Assert-AegisTransport ($Claim.close -ceq '2026-12-31' -and $Claim.next -ceq '2027-01-04' -and
        $Claim.shared_sha256 -ceq $Ctx.package.proof.shared_sha256 -and $Claim.lineage -ceq $Ctx.package.proof.lineage)
    Assert-FundingGeneration $Ctx
    $engine=Test-RothSupportEngine $Ctx.config
    $boot=([datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc))).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($boot -eq $Ctx.package.boot)
    $frame=@{boot=$boot;checked=$Now;source='independent';next=$Claim.next
        close=$Claim.close;lineage=$Claim.lineage;shared_sha256=$Claim.shared_sha256}
    return Assert-RothReaderSelection $Ctx.service $frame opening
}

function Invoke-FundingReview($Ctx) {
    $package=$Ctx.package
    $bases=$Ctx.bases
    $sid=$package.sid
    $private=$Ctx.private
    # A crash, operator cancellation or timeout consumes this request permanently.
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $private -Force).Count -eq 0)
    Assert-FundingGeneration $Ctx
    Write-FundingOnce "$private\funding.claim" $package.run
    $owner=Read-RothProtectedInput "$($Ctx.root)\owner.bin" "AegisMaxRoth520:$($package.run)" $sid
    $intent=Read-RothProtectedInput "$($bases.reader)\binding.bin" "AegisMaxRoth59:$($Ctx.reader.run)" $sid
    Assert-RothReaderInput $intent $Ctx.reader
    $Ctx.expected=$intent.account_number
    $started=Get-RothReaderClock
    $before=Confirm-FundingHost $Ctx $owner $started
    $market="$($bases.support)\market.bin"
    Assert-RothReaderAccess $market $false $sid
    $provider=Read-RothReaderMarket $market $Ctx.reader.market $sid
    $facts=[ordered]@{}
    foreach ($key in 'cash','settled','clear','confirmed','close','next','shared_sha256','lineage') {
        $facts[$key]=$owner.$key
    }
    $payload=[ordered]@{mode='funding';expected=$Ctx.expected;provider=$provider;support=$Ctx.reader.support
        boot=$package.boot;owner=$facts}
    $result=Invoke-FundingNode $payload $Ctx.readerDir
    $null=Read-FundingPackage $Ctx.root $Ctx.digest
    $null=Read-RothReaderRelease $bases.reader $sid $true
    Assert-RothOpsAccess $bases (Read-RothOpsPin $bases $package.ops) $sid
    $selected=Confirm-FundingHost $Ctx $owner (Get-RothReaderClock)
    $start=Get-RothAlertStart $owner.next
    $completed=Get-RothReaderClock
    Assert-AegisTransport ($before.Equals($selected,[StringComparison]::Ordinal) -and
        $started -le $completed -and $completed-$owner.confirmed -lt 300000 -and
        (($result.window -ceq 'preopen' -and $completed -lt $start-120000) -or
         ($result.window -ceq 'opening' -and $owner.confirmed -ge $start -and $completed -lt $start+780000)) -and
        [IO.File]::ReadAllText("$private\funding.claim") -ceq $package.run)
    $receipt=[ordered]@{run=$package.run;observed=$completed;report=$result}
    Write-FundingOnce "$private\result.json" ($receipt|ConvertTo-Json -Depth 4 -Compress)
}

function Invoke-FundingWorker([string]$Digest520) {
    Add-Type -AssemblyName System.Security
    $root520='C:\ProgramData\AegisMaxRoth520'
    $pkg520=Read-FundingPackage $root520 $Digest520
    $installed515='C:\ProgramData\AegisMaxRoth515'
    # Verify the bootstrap before importing the prior reader. It then checks its transitive set.
    Assert-FundingObserver $installed515 $pkg520
    . "$installed515\worker.ps1"
    $locations520=Get-RothOpsBases -Upgrade
    $ops520=Read-RothOpsPin $locations520 $pkg520.ops
    foreach ($leaf520 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($locations520.engine)\$leaf520"
    }
    . "$($locations520.reader)\worker.ps1"
    . "$($locations520.reader)\protected.ps1"
    . "$($locations520.support)\worker.ps1"
    . "$($locations520.ops)\alerts.ps1"
    $who520=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who520 $who520.LocalSid
    Assert-AegisTransport ($pkg520.sid -ceq $who520.Sid)
    Assert-RothOpsAccess $locations520 $ops520 $who520.Sid
    Assert-RothReaderAccess $root520 $true $who520.Sid
    foreach ($item520 in Get-ChildItem -LiteralPath $root520 -Force) {
        Assert-RothReaderAccess $item520.FullName $false $who520.Sid
    }
    # The two service helpers are selected only by their fixed authenticated
    # names, after the complete package, identity and ACL checks above.
    . "$root520\watch_upgrade.ps1"
    . "$root520\custody.ps1"
    $reader520=Read-RothReaderRelease $locations520.reader $who520.Sid $true
    $config520=[IO.File]::ReadAllText("$($locations520.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($reader520.run -ceq $ops520.run -and $reader520.engine -ceq $ops520.engine -and
        $reader520.build -ceq $ops520.reader -and $reader520.support -ceq $ops520.support -and
        $config520.build -ceq $reader520.support -and $config520.sid -ceq $who520.Sid)
    $ctx520=@{root=$root520;digest=$Digest520;package=$pkg520;bases=$locations520;config=$config520;reader=$reader520
        readerDir=Join-Path $who520.Local 'AegisMaxRoth59'
        service=Join-Path $who520.Local 'AegisMaxRoth55'
        private=Join-Path $who520.Local 'AegisMaxRoth520'}
    New-FundingPrivateRun $ctx520.private
    foreach ($dir520 in $ctx520.readerDir,$ctx520.service,$ctx520.private) {
        Assert-AegisRegular $dir520 $true
        Assert-AegisPrivate $dir520
    }
    Invoke-FundingReview $ctx520
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth520') { exit 520 }
    try {
        $env:WSL_UTF8='1'
        Invoke-FundingWorker $FundingPin
    } catch { exit 520 }
}
