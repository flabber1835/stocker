#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$OpsPin)

function Get-RothOpsFiles {
    return 'worker.ps1','publish.ps1','alerts.ps1','ops.mjs','ops_entry.py','observer.py','session.py',
        'evidence.py','guard.py','guard_journal.py','guard_recovery.py','sizing.py',
        'broker.py','execution.py','execution_recovery.py','transition.py','vault.py','qualification.py'
}

function Get-RothOpsBases([switch]$Upgrade) {
    $bases=@{engine='C:\ProgramData\AegisMaxRoth54';support='C:\ProgramData\AegisMaxRoth55'
        reader='C:\ProgramData\AegisMaxRoth59';ops='C:\ProgramData\AegisMaxRoth511'}
    if ($Upgrade) {
        $bases.prior=$bases.ops
        $bases.ops='C:\ProgramData\AegisMaxRoth515'
    }
    return $bases
}

function Get-RothOpsImports {
    # Cover the full transitive dot-source set before importing any deployed script.
    return [ordered]@{
        engine=@('backup.ps1','smb.ps1','split_smb.ps1','publish.ps1','service_probe.ps1',
            'rehearsal_worker.ps1','roth_worker.ps1','proof.json')
        support=@('worker.ps1','settings.json')
        reader=@('worker.ps1','protected.ps1','release.json')
        ops=@(Get-RothOpsFiles)
    }
}

function Read-RothOpsPin($Bases,$Pin) {
    $manifest=Join-Path $Bases.ops 'release.json'
    if ($Pin -isnot [string] -or $Pin -cnotmatch '\A[a-f0-9]{64}\z' -or
        [IO.FileInfo]::new($manifest).Length -gt 8192) { throw 'Invalid release' }
    $raw=[IO.File]::ReadAllBytes($manifest)
    $sha=[Security.Cryptography.SHA256]::Create()
    try { $hash=[BitConverter]::ToString($sha.ComputeHash($raw)).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($Pin -cne $hash) { throw 'Unexpected release' }
    $text=[Text.Encoding]::ASCII.GetString($raw)
    $record=$text|ConvertFrom-Json
    if (!$text.Equals(($record|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal)) { throw 'Release encoding' }
    $imports=Get-RothOpsImports
    foreach ($area in $imports.Keys) {
        foreach ($leaf in $imports[$area]) {
            $expected=$record.files."$area-$leaf"
            $path=Join-Path $Bases[$area] $leaf
            $item=Get-Item -LiteralPath $path -Force -ErrorAction Stop
            if ($expected -isnot [string] -or $expected -cnotmatch '\A[A-F0-9]{64}\z' -or
                $item.PSIsContainer -or $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                (Get-FileHash -LiteralPath $path -ErrorAction Stop).Hash -cne $expected) { throw 'Unexpected dependency' }
        }
    }
    return $record
}

function Get-RothOpsStop($Root,$Sid,$Prior=$null) {
    Assert-RothReaderText "$Root\HOLD" 'HELD' $Sid
    $stopped=$false
    if ($Prior) { $stopped=Get-RothOpsStop $Prior $Sid }
    if (!(Test-Path -LiteralPath "$Root\STOP" -ErrorAction Stop)) { return $stopped }
    Assert-RothReaderText "$Root\STOP" 'STOP' $Sid
    return $true
}

function Assert-RothOpsAccess($Bases,$Record,$Sid) {
    $keys=@('version','build','sid','run','reader','support','engine','files')
    if ($Bases.ContainsKey('prior')) {
        Assert-AegisSplitKeys $Record ($keys+'previous'+'checkpoint')
        Assert-AegisTransport ($Record.version -eq 2 -and $Record.checkpoint -is [string] -and
            $Record.checkpoint -cmatch '\A[a-f0-9]{64}\z')
        $old=$Bases.Clone()
        $old.ops=$old.prior
        $old.Remove('prior')
        $previous=Read-RothOpsPin $old $Record.previous
        Assert-RothOpsAccess $old $previous $Sid
        foreach ($key in 'sid','run','reader','support','engine') {
            Assert-AegisTransport ($Record.$key -ceq $previous.$key)
        }
        Assert-AegisTransport ($Record.build -cne $previous.build)
    } else {
        Assert-AegisSplitKeys $Record $keys
        Assert-AegisTransport ($Record.version -eq 1)
    }
    Assert-AegisTransport ($Record.version -is [int] -and $Record.sid -ceq $Sid -and
        $Record.build -cmatch '\A[a-f0-9]{40}\z' -and $Record.reader -cmatch '\A[a-f0-9]{40}\z' -and
        $Record.support -cmatch '\A[a-f0-9]{40}\z' -and $Record.engine -cmatch '\A[a-f0-9]{64}\z' -and
        $Record.run -cmatch '\A[a-f0-9]{32}\z' -and $Record.files.'engine-proof.json' -ieq $Record.engine)
    $imports=Get-RothOpsImports
    $names=@()
    foreach ($area in $imports.Keys) {
        Assert-RothReaderAccess $Bases[$area] $true $Sid
        foreach ($leaf in $imports[$area]) {
            $names+="$area-$leaf"
            Assert-RothReaderAccess (Join-Path $Bases[$area] $leaf) $false $Sid
        }
    }
    Assert-AegisSplitKeys $Record.files $names
    $root=$Bases.ops
    Assert-RothReaderAccess "$root\release.json" $false $Sid
    Assert-RothReaderAccess "$root\install.lock" $false $Sid
    $null=Get-RothOpsStop $root $Sid
    $allowed=$imports.ops+'HOLD'+'release.json'+'install.lock'+'STOP'+'rollback.json'+'retry.claim'
    foreach ($leaf in 'rollback.json','retry.claim') {
        if (Test-Path -LiteralPath "$root\$leaf" -ErrorAction Stop) { Assert-RothReaderAccess "$root\$leaf" $false $Sid }
    }
    foreach ($item in Get-ChildItem -LiteralPath $root -Force) { Assert-AegisTransport ($item.Name -cin $allowed) }
}

function Assert-RothOpsFlags($Row) {
    Assert-AegisTransport ($Row.version -is [int] -and $Row.version -eq 1 -and $Row.held -is [bool] -and
        $Row.held -and $Row.trading -is [bool] -and !$Row.trading -and $Row.bound -is [bool] -and !$Row.bound)
}

function Assert-RothOpsReport($Result,[long]$Started,[long]$Now) {
    Assert-AegisSplitKeys $Result @('session','evidence','drill')
    Assert-RothReaderReport $Result.session session
    $e=$Result.evidence
    $d=$Result.drill
    $flags=@('version','held','trading','bound','checked','issue')
    Assert-AegisSplitKeys $e ($flags+'identity'+'roth'+'assets'+'positions'+'orders'+'activities'+'obligations'+
        'funding'+'clock'+'marks'+'detail'+'missing')
    Assert-AegisSplitKeys $d ($flags+'scenarios')
    foreach ($row in $e,$d) {
        Assert-RothOpsFlags $row
        Assert-AegisTransport ($row.checked -is [long] -and $row.checked -gt 0 -and $row.checked -le $Now -and
            $row.issue -is [string])
    }
    Assert-AegisTransport ($d.scenarios -is [int] -and $d.scenarios -ge 0 -and $d.scenarios -le 1000 -and
        $d.issue -cin 'none','blocked','failed' -and ($d.issue -cne 'none' -or $d.scenarios -gt 0))
    foreach ($key in 'roth','obligations','funding','clock','detail') { Assert-AegisTransport ($e.$key -is [string]) }
    foreach ($key in 'assets','positions','orders','activities','marks') {
        Assert-AegisTransport ($e.$key -is [int] -and $e.$key -ge -1 -and $e.$key -le 100000)
    }
    Assert-AegisTransport ($e.checked -ge $Started -and $e.identity -is [bool] -and
        $e.assets -ge 0 -and $e.assets -le 21 -and $e.marks -ge 0 -and $e.marks -le $e.assets -and
        $e.orders -le 499 -and $e.activities -le 99 -and $e.identity -eq ($e.roth -cne 'unknown') -and
        $e.missing -is [int] -and $e.missing -ge -1 -and $e.missing -le 31 -and
        $e.roth -cin 'unknown','owner','broker' -and $e.obligations -cin 'unknown','clear','present' -and
        $e.funding -cin 'unknown','empty','discrepancy','observed' -and
        $e.clock -cin 'unknown','closed','outside','opening' -and
        $e.issue -cin 'input','response','identity','changed','restriction','configuration','asset','positions',
            'orders','activities','obligations','funding','clock','window','marks','stale','transport','none' -and
        $e.detail -cin 'none','baseline','history','cashflow','stale','transport','account','unavailable','identity',
            'activity_page','unexplained_activity','ambiguous_activity','history_flow','transfer_visibility','pending_amount')
}

function ConvertFrom-RothOpsOutput([string]$Text,$Private59,$Started) {
    $report=$Text | ConvertFrom-Json
    Assert-RothOpsReport $report $Started (Get-RothReaderClock)
    if ($report.evidence.issue -ceq 'identity' -or $report.evidence.detail -ceq 'identity') {
        Stop-RothReaderIdentity $Private59
    }
    Assert-AegisTransport ($Text.Equals(($report|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal))
    return $report
}

function Get-RothOpsStartInfo {
    $info=Get-RothReaderStartInfo
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth515'
    $info.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth515\ops.mjs"'
    return $info
}

function Invoke-RothOpsNode($Payload,$Private59,$Started) {
    $body=$Payload|ConvertTo-Json -Depth 4 -Compress
    Assert-AegisTransport ($Payload.mode -ceq 'session' -and $body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-RothOpsStartInfo))
    try {
        $buffer=[char[]]::new(4097)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        $child.StandardInput.Write($body)
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit(190000))
        Assert-RothReaderExit $child.ExitCode $Private59
        Assert-AegisTransport ($output.Wait(5000) -and $diagnostics.Wait(5000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return ConvertFrom-RothOpsOutput ([string]::new($buffer,0,$output.Result)) $Private59 $Started
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(5000) } }
        finally { $child.Dispose() }
    }
}

function Publish-RothOpsPoll($Context,$Payload,$Config,$Ops) {
    # This adapter lives only for this call. Keep the reviewed 5.9 lock,
    # pending validation, engine checks and exact publication protocol.
    $capture=@{report=$null}
    function Invoke-RothReaderNode($Payload,$PrivateDir) {
        Assert-AegisTransport ($Payload.mode -ceq 'session' -and !$capture.report)
        $capture.report=Invoke-RothOpsNode $Payload $PrivateDir $Ops.started
        Assert-AegisTransport ($capture.report.drill.checked -ge $Payload.boot)
        $null=Get-RothOpsStop $Ops.root $Context.release.sid $Ops.prior
        return $capture.report.session
    }
    $opsPath="$($Context.service)\ops.json"
    Write-RothReaderData $opsPath 'null'
    Write-RothReaderData "$($Ops.private)\completion.json" 'null'
    $session=Publish-RothReaderResult $Context $Payload $Config
    $report=$capture.report
    Assert-RothOpsReport $report $Ops.started (Get-RothReaderClock)
    $sessionPath="$($Context.service)\session.json"
    $frame=Read-RothReaderData $sessionPath 16384 | ConvertFrom-Json
    Assert-RothPending $frame $session $Payload.boot $Ops.started
    $snapshot=Assert-RothReaderSelection $Context.service $frame session
    $next=($snapshot|ConvertFrom-Json).result.next
    Assert-AegisTransport ($next -is [string] -and $next -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and $next -cgt $frame.close)
    $archive=Publish-RothOpsArchive $Ops.private $Context.service $Config $frame.shared_sha256 $Ops.archive
    $stop=Get-RothOpsStop $Ops.root $Context.release.sid $Ops.prior
    $sessionDigest=(Get-FileHash -LiteralPath $sessionPath).Hash.ToLowerInvariant()
    $status=[ordered]@{version=1;held=$true;trading=$false;bound=$false;boot=$Payload.boot;next=$next;generation=$frame.shared_sha256
        observed=(Get-RothReaderClock);stop=$stop;session=$sessionDigest;evidence=$report.evidence;drill=$report.drill;archive=$archive}
    $text=$status|ConvertTo-Json -Depth 4 -Compress
    $stream=[IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($text))
    try { $digest511=Get-AegisHash $stream } finally { $stream.Dispose() }
    Write-RothReaderData $opsPath $text {
        Assert-AegisTransport (!(Test-Path -LiteralPath "$($Context.private)\identity.hold" -ErrorAction Stop))
        Assert-RothReaderText "$($Context.base)\HOLD" 'HELD' $Context.release.sid
        Assert-AegisTransport ($stop -eq (Get-RothOpsStop $Ops.root $Context.release.sid $Ops.prior))
        $current=Assert-RothReaderSelection $Context.service $frame session
        Assert-AegisTransport ($snapshot.Equals($current,[StringComparison]::Ordinal))
    }
    try {
        Assert-AegisReadback $opsPath ([Text.Encoding]::UTF8.GetByteCount($text)) $digest511
        $receipt=[ordered]@{pin=$Ops.pin;boot=$Payload.boot;started=$Ops.started;observed=$status.observed
            session=$sessionDigest;sha256=$digest511}
        Write-AegisLocal "$($Ops.private)\completion.json" $receipt $true
        $alert=Get-RothOpsAlert ([pscustomobject]$status) (Get-RothReaderClock) $Payload.boot $sessionDigest $Ops.private
        $null=Write-RothOpsAlert $alert $Ops.private
    } catch {
        Write-RothReaderData $opsPath 'null'
        throw
    }
}

function Invoke-RothOpsWorker([string]$Tag511) {
    Add-Type -AssemblyName System.Security
    $bases511=Get-RothOpsBases -Upgrade
    $record511=Read-RothOpsPin $bases511 $Tag511
    foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($bases511.engine)\$leaf"
    }
    . "$($bases511.reader)\worker.ps1"
    . "$($bases511.reader)\protected.ps1"
    . "$($bases511.support)\worker.ps1"
    . "$($bases511.ops)\publish.ps1"
    . "$($bases511.ops)\alerts.ps1"
    $who511=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who511 $who511.LocalSid
    Assert-RothOpsAccess $bases511 $record511 $who511.Sid
    $reader=Read-RothReaderRelease $bases511.reader $who511.Sid $true
    $config511=[IO.File]::ReadAllText("$($bases511.support)\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($reader.run -ceq $record511.run -and $reader.engine -ceq $record511.engine -and
        $reader.build -ceq $record511.reader -and $reader.support -ceq $record511.support -and
        $config511.build -ceq $reader.support -and $config511.sid -ceq $who511.Sid)
    $engine511=Test-RothSupportEngine $config511
    $boot511=([datetimeoffset]::new([datetime]::new([long]$engine511.boot,[DateTimeKind]::Utc))).ToUnixTimeMilliseconds()
    $dir511=Join-Path $who511.Local 'AegisMaxRoth515'
    $archive511=@{private=(Join-Path $who511.Local 'AegisMaxRoth511');sha=$record511.checkpoint}
    $dir59=Join-Path $who511.Local 'AegisMaxRoth59'
    $dir55=Join-Path $who511.Local 'AegisMaxRoth55'
    New-AegisPrivateDirectory $dir511
    foreach ($dir in $dir59,$dir55,$archive511.private) {
        Assert-AegisRegular $dir $true
        Assert-AegisPrivate $dir
    }
    $lock511=[IO.File]::Open("$dir511\ops.lock",'OpenOrCreate','ReadWrite','None')
    try {
        Assert-AegisTransport (!(Test-Path -LiteralPath "$dir59\identity.hold" -ErrorAction Stop))
        $market511="$($bases511.support)\market.bin"
        Assert-RothReaderAccess $market511 $false $who511.Sid
        $intent511=Read-RothProtectedInput "$($bases511.reader)\binding.bin" "AegisMaxRoth59:$($reader.run)" $who511.Sid
        Assert-RothReaderInput $intent511 $reader
        $provider511=Read-RothReaderMarket $market511 $reader.market $who511.Sid
        $context511=@{private=$dir59;service=$dir55;base=$bases511.reader;market=$market511
            tag=$reader.run;engine=$engine511.run;release=$reader}
        $payload511=@{mode='session';boot=$boot511;support=$reader.support;expected=$intent511.account_number
            provider=$provider511}
        $ops511=@{private=$dir511;root=$bases511.ops;pin=$Tag511;started=(Get-RothReaderClock)
            prior=$bases511.prior;archive=$archive511}
        Publish-RothOpsPoll $context511 $payload511 $config511 $ops511
    } finally { $lock511.Dispose() }
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth515' -or $OpsPin -cnotmatch '\A[a-f0-9]{64}\z') { exit 515 }
    try {
        $env:WSL_UTF8='1'
        Invoke-RothOpsWorker $OpsPin
    } catch {
        $failed=[regex]::Match([string]$_.ScriptStackTrace,'(?im)\\AegisMaxRoth515\\(worker|publish)\.ps1: line ([0-9]{1,4})\b')
        if ($failed.Success) {
            $offset=if ($failed.Groups[1].Value -ceq 'worker') { 515000 } else { 516000 }
            exit ($offset+[int]$failed.Groups[2].Value)
        }
        exit 515
    }
}
