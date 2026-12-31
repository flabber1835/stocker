#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$ReaderMode,[string]$ReaderRun)

function Get-RothReaderFiles {
    return 'worker.ps1','protected.ps1','reader.mjs','runner.mjs','entry.py','observer.py',
        'projection.py','sizing.py','guard.py','opening.py','session.py','store.mjs','pipe.mjs',
        'guest.py','bells.mjs','calendar.json'
}

function Assert-RothReaderAccess($Path,[bool]$Directory,$Sid) {
    Assert-AegisRegular $Path $Directory
    $acl=Get-Acl -LiteralPath $Path
    Assert-AegisProbeAcl $acl $Sid
    Assert-AegisTransport (!$Directory -or $acl.AreAccessRulesProtected)
    $rights=[Security.AccessControl.FileSystemRights]::ReadAndExecute
    $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    Assert-AegisTransport (@($rules | Where-Object {
        $_.IdentityReference.Value -ceq $Sid -and
        !($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
        ($_.FileSystemRights -band $rights) -eq $rights
    }).Count -eq 1)
}

function Assert-RothReaderText($Path,$Expected,$Sid) {
    Assert-RothReaderAccess $Path $false $Sid
    $bytes=[Text.Encoding]::ASCII.GetBytes($Expected)
    $stream=[IO.MemoryStream]::new($bytes)
    try { Assert-AegisReadback $Path $bytes.Length (Get-AegisHash $stream) }
    finally { $stream.Dispose() }
}

function Read-RothReaderRelease($Root,$Sid,[bool]$Qualified) {
    Assert-RothReaderAccess $Root $true $Sid
    Assert-RothReaderText "$Root\HOLD" 'HELD' $Sid
    $path="$Root\release.json"
    Assert-RothReaderAccess $path $false $Sid
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 8192)
    $text=[IO.File]::ReadAllText($path)
    $record=$text | ConvertFrom-Json
    Assert-AegisSplitKeys $record @('run','sid','build','support','engine','market','issued','hashes')
    Assert-AegisTransport ($text.Equals(($record|ConvertTo-Json -Compress -Depth 4),[StringComparison]::Ordinal) -and
        $record.sid -is [string] -and $record.sid -ceq $Sid -and $record.issued -is [long] -and $record.issued -gt 0 -and
        $record.run -is [string] -and $record.run -cmatch '\A[0-9a-f]{32}\z' -and
        $record.build -is [string] -and $record.build -cmatch '\A[a-f0-9]{40}\z' -and
        $record.support -is [string] -and $record.support -cmatch '\A[a-f0-9]{40}\z' -and
        $record.engine -is [string] -and $record.engine -cmatch '\A[a-f0-9]{64}\z' -and
        $record.market -is [string] -and $record.market -cmatch '\A[a-f0-9]{64}\z')
    $files=@(Get-RothReaderFiles)+'binding.bin'
    Assert-AegisSplitKeys $record.hashes $files
    foreach ($leaf in $files) {
        $pin=$record.hashes.$leaf
        Assert-RothReaderAccess "$Root\$leaf" $false $Sid
        Assert-AegisTransport ($pin -is [string] -and $pin -cmatch '\A[A-F0-9]{64}\z' -and
            (Get-FileHash -LiteralPath "$Root\$leaf").Hash -ceq $pin)
    }
    $names=$files+'HOLD'+'release.json'
    if ($Qualified) {
        Assert-RothReaderText "$Root\session-only.txt" $record.run $Sid
        $names+='session-only.txt'
    }
    $items=@(Get-ChildItem -LiteralPath $Root -Force)
    Assert-AegisTransport ($items.Count -eq $names.Count)
    foreach ($item in $items) { Assert-AegisTransport ($item.Name -cin $names) }
    return $record
}

function Assert-RothReaderReport($Report,$Kind) {
    Assert-AegisSplitKeys $Report @('version','mode','held','trading','bound','identity','result')
    foreach ($bit in 'held','trading','bound','identity') { Assert-AegisTransport ($Report.$bit -is [bool]) }
    Assert-AegisTransport (($Report.version -is [int] -or $Report.version -is [long]) -and $Report.version -eq 1 -and
        $Report.mode -is [string] -and $Report.mode.Equals($Kind,[StringComparison]::Ordinal) -and
        $Report.held -and !$Report.trading -and !$Report.bound -and $Report.result -is [string])
    if ($Kind -ceq 'opening') {
        Assert-AegisTransport ($Report.result -ceq 'blocked' -or ($Report.result -ceq 'illustrated' -and $Report.identity))
    } else {
        Assert-AegisTransport ($Kind -ceq 'session' -and $Report.result -cin 'available','unavailable' -and
            $Report.identity -eq ($Report.result -ceq 'available'))
    }
}

function ConvertFrom-RothReaderOutput([string]$Text,$Kind) {
    $report=$Text|ConvertFrom-Json
    Assert-RothReaderReport $report $Kind
    Assert-AegisTransport ($Text.Equals(($report|ConvertTo-Json -Compress),[StringComparison]::Ordinal))
    return $report
}

function Get-RothReaderStartInfo {
    $si=[Diagnostics.ProcessStartInfo]::new('C:\Program Files\nodejs\node.exe',
        '--no-warnings "C:\ProgramData\AegisMaxRoth59\reader.mjs"')
    $si.WorkingDirectory='C:\ProgramData\AegisMaxRoth59'
    $si.UseShellExecute=$false
    $si.CreateNoWindow=$true
    $si.RedirectStandardInput=$true
    $si.RedirectStandardOutput=$true
    $si.RedirectStandardError=$true
    $si.EnvironmentVariables.Clear()
    $si.EnvironmentVariables['SystemRoot']='C:\Windows'
    $si.EnvironmentVariables['WSL_UTF8']='1'
    return $si
}

function Stop-RothReaderIdentity($PrivateDir) {
    # Presence alone suspends the next read, including after a restart.
    $hold=[IO.File]::Open("$PrivateDir\identity.hold",'CreateNew','Write','None')
    try { $hold.Flush($true) } finally { $hold.Dispose() }
    throw 'Reader identity requires review'
}

function Assert-RothReaderExit($Code,$PrivateDir) {
    if ($Code -eq 61) { Stop-RothReaderIdentity $PrivateDir }
    Assert-AegisTransport ($Code -is [int] -and $Code -eq 0)
}

function Invoke-RothReaderNode($Payload,$PrivateDir) {
    $timeout=if ($Payload.mode -ceq 'opening') { 1260000 } else { 150000 }
    $body=$Payload|ConvertTo-Json -Compress -Depth 4
    Assert-AegisTransport ($body.Length -lt 2048)
    $child=[Diagnostics.Process]::Start((Get-RothReaderStartInfo))
    try {
        $buffer=[char[]]::new(513)
        $output=$child.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $diagnostics=$child.StandardError.ReadBlockAsync([char[]]::new(1),0,1)
        $child.StandardInput.Write($body)
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit($timeout))
        Assert-RothReaderExit $child.ExitCode $PrivateDir
        Assert-AegisTransport ($output.Wait(5000) -and $diagnostics.Wait(5000) -and $diagnostics.Result -eq 0 -and
            $output.Result -gt 0 -and $output.Result -lt $buffer.Length)
        return ConvertFrom-RothReaderOutput ([string]::new($buffer,0,$output.Result)) $Payload.mode
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(5000) } }
        finally { $child.Dispose() }
    }
}

function Assert-RothReaderInput($Intent,$Release) {
    Assert-AegisSplitKeys $Intent @('run','sid','market','account_number')
    foreach ($key in 'run','sid','market') {
        Assert-AegisTransport ($Intent.$key -is [string] -and $Intent.$key -ceq $Release.$key)
    }
    Assert-AegisTransport ($Intent.account_number -is [string] -and $Intent.account_number -cmatch '\A[A-Za-z0-9]{6,32}\z')
}

function Assert-RothReaderWindow($Kind,$Tag,$Release,[long]$Now) {
    Assert-AegisTransport ($Kind -cin 'session','opening' -and $Tag -cmatch '\A[a-f0-9]{32}\z' -and
        $Release.run -ceq $Tag -and $Release.issued -le $Now -and
        ($Kind -ceq 'session' -or $Now-$Release.issued -le 120000))
}

function New-RothOpeningClaim($Directory) {
    $claim=[IO.File]::Open("$Directory\opening.claim",'CreateNew','Write','None')
    $claim.Dispose()
}

function Open-RothReaderData($Path) {
    Assert-AegisRegular $Path $false
    Assert-AegisPrivate $Path
    # The 5.5 publishers replace files atomically and never wait for readers.
    return [IO.File]::Open($Path,'Open','Read',[IO.FileShare]'ReadWrite, Delete')
}

function Read-RothReaderData($Path,[long]$Limit) {
    $file=Open-RothReaderData $Path
    try {
        $length=$file.Length
        Assert-AegisTransport ($length -gt 0 -and $length -le $Limit)
        $bytes=[byte[]]::new($length)
        $offset=0
        while ($offset -lt $length) {
            $count=$file.Read($bytes,$offset,$length-$offset)
            Assert-AegisTransport ($count -gt 0)
            $offset+=$count
        }
        Assert-AegisTransport ($file.Length -eq $length)
        return [Text.UTF8Encoding]::new($false,$true).GetString($bytes)
    } finally { $file.Dispose() }
}

function Write-RothReaderData($Path,[string]$Text,[scriptblock]$BeforeCommit=$null) {
    $tmp=Join-Path ([IO.Path]::GetDirectoryName($Path)) ([guid]::NewGuid().ToString('N')+'.tmp')
    $raw=[Text.Encoding]::UTF8.GetBytes($Text)
    $file=[IO.File]::Open($tmp,'CreateNew','Write','None')
    try {
        $file.Write($raw,0,$raw.Length)
        $file.Flush($true)
    } finally { $file.Dispose() }
    Assert-AegisRegular $tmp $false
    Assert-AegisPrivate $tmp
    if ([IO.File]::Exists($Path)) {
        Assert-AegisRegular $Path $false
        Assert-AegisPrivate $Path
        if ($BeforeCommit) {
            try { & $BeforeCommit }
            catch { [IO.File]::Delete($tmp); throw }
        }
        [IO.File]::Replace($tmp,$Path,[NullString]::Value)
    } else {
        Assert-AegisTransport (!$BeforeCommit)
        [IO.File]::Move($tmp,$Path)
    }
}

function Assert-RothPending($Frame,$Summary,$Boot,$Started) {
    $fields=@('version','held','trading','bound','boot','close','shared_sha256','lineage','source','checked')
    if ($Summary.mode -ceq 'opening') {
        Assert-AegisSplitKeys $Frame ($fields+'next'+'report')
        Assert-AegisTransport ($Frame.report.identity -is [bool] -and $Frame.report.identity -eq $Summary.identity -and
            $Frame.report.result -ceq $Summary.result -and $Frame.report.held -and !$Frame.report.trading -and !$Frame.report.bound)
    } elseif ($Summary.result -ceq 'unavailable') {
        Assert-AegisSplitKeys $Frame ($fields+'issue')
        Assert-AegisTransport ($Frame.issue -is [string] -and
            $Frame.issue -cin 'baseline','history','cashflow','stale','transport','account','unavailable')
    } else {
        Assert-AegisSplitKeys $Frame ($fields+'value')
        Assert-AegisSplitKeys $Frame.value @('cents','date','kind','timestamp')
        Assert-AegisTransport (($Frame.value.cents -is [long] -or $Frame.value.cents -is [int]) -and
            $Frame.value.kind -cin 'intraday','close' -and $Frame.value.timestamp -is [long] -and
            $Frame.value.timestamp -le $Frame.checked -and $Frame.value.date -cmatch '\A\d{4}-\d{2}-\d{2}\z')
    }
    Assert-AegisTransport ($Frame.version -eq 1 -and $Frame.held -is [bool] -and $Frame.held -and
        $Frame.trading -is [bool] -and !$Frame.trading -and $Frame.bound -is [bool] -and !$Frame.bound -and
        $Frame.boot -is [long] -and $Frame.boot -eq $Boot -and $Frame.checked -is [long] -and
        $Frame.checked -ge $Started -and $Frame.shared_sha256 -cmatch '\A[0-9a-f]{64}\z' -and
        $Frame.lineage -cmatch '\A[0-9a-f]{64}\z' -and $Frame.close -cmatch '\A\d{4}-\d{2}-\d{2}\z')
}

function Get-RothReaderClock {
    return [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
}

function Assert-RothReaderSelection($Service,$Frame,$Kind) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $selected=Read-RothReaderData "$Service\current.json" 1MB
    $selection=$selected | ConvertFrom-Json
    for ($attempt=0;$attempt -lt 2;$attempt++) {
        try {
            $published=Read-RothReaderData "$Service\published.json" 8192 | ConvertFrom-Json
            $status=Read-RothReaderData "$Service\status.json" 1024 | ConvertFrom-Json
            break
        } catch [IO.IOException] {
            if ($attempt -or $timer.Elapsed.TotalSeconds -ge 5) { throw }
            $again=Read-RothReaderData "$Service\current.json" 1MB
            Assert-AegisTransport ($selected.Equals($again,[StringComparison]::Ordinal))
        }
    }
    # Observe publishes concurrently. A status committed during this read
    # is legitimate, but a time later than the end of the read is not.
    $now=Get-RothReaderClock
    Assert-AegisTransport ($timer.Elapsed.TotalSeconds -lt 5)
    $current=$selection.result
    foreach ($key in 'shared_sha256','lineage','close') {
        Assert-AegisTransport ($current.$key -ceq $Frame.$key -and $published.$key -ceq $Frame.$key)
    }
    Assert-AegisTransport ($Frame.checked -le $Now -and $Now-$Frame.checked -lt 90000 -and
        $current.deadline -gt $Now -and $current.recovery_hold -and !$current.trading_enabled -and
        ($Kind -ne 'opening' -or $Frame.next -ceq $current.next) -and
        $selection.source -ceq $Frame.source -and $published.source -ceq $Frame.source -and
        $published.held -and !$published.trading -and $status.source -ceq $Frame.source -and
        $status.boot -eq $Frame.boot -and $status.observed -ge $Frame.boot -and $status.observed -le $Now -and
        $Now-$status.observed -lt 150000 -and $status.held -and !$status.trading -and !$status.bound -and
        $status.close -ceq $Frame.close -and $status.due -ceq $Frame.close -and
        $status.target -eq $current.target -and $status.voters -eq $current.voters -and $status.books -eq $current.books)
    return $selected
}

function Assert-RothOpeningReady($Service,$Boot) {
    $selected=Read-RothReaderData "$Service\current.json" 1MB
    $selection=$selected|ConvertFrom-Json
    $market=$selection.result
    $frame=@{boot=$Boot;checked=(Get-RothReaderClock);source=$selection.source;next=$market.next
        shared_sha256=$market.shared_sha256;lineage=$market.lineage;close=$market.close}
    $same=Assert-RothReaderSelection $Service $frame opening
    Assert-AegisTransport ($selected.Equals($same,[StringComparison]::Ordinal) -and
        $market.deadline -is [long] -and $market.deadline-(Get-RothReaderClock) -gt 1500000)
}

function Publish-RothReaderResult($Context,$Payload,$Config) {
    $kind=$Payload.mode
    Assert-AegisTransport ($kind -cin 'opening','session')
    $private=$Context.private
    $service=$Context.service
    $pending="$private\pending-$kind.json"
    $target="$service\$kind.json"
    $serial=[IO.File]::Open("$private\reader.lock",'OpenOrCreate','ReadWrite','None')
    try {
        Assert-AegisTransport (!(Test-Path -LiteralPath "$private\identity.hold" -ErrorAction Stop))
        if ($kind -ceq 'opening') { Assert-RothOpeningReady $service $Payload.boot }
        $started=Get-RothReaderClock
        Assert-RothReaderWindow $kind $Context.tag $Context.release $started
        if ($kind -ceq 'opening') { New-RothOpeningClaim $private }
        Write-RothReaderData $target 'null'
        if ($kind -ceq 'session') { Write-RothReaderData "$private\session.json" 'null' }
        Write-RothReaderData $pending 'null'
        $summary=Invoke-RothReaderNode $Payload $private
        Assert-RothReaderReport $summary $kind
        $text=Read-RothReaderData $pending 16384
        $frame=$text | ConvertFrom-Json
        if (($frame.PSObject.Properties['issue'] -and $frame.issue -ceq 'identity') -or
            ($kind -ceq 'opening' -and $frame.report.PSObject.Properties['reason'] -and
             $frame.report.reason -cin 'identity','subtype','changed')) { Stop-RothReaderIdentity $private }
        Assert-RothPending $frame $summary $Payload.boot $started
        # Promote exactly the bytes just read. A failed or concurrent run cannot
        # substitute a different file at the pending path after validation.
        Write-RothReaderData $pending 'null'
        $end=Test-RothSupportEngine $Config
        Assert-AegisTransport ($end.run -ceq $Context.engine -and
            (Get-FileHash -LiteralPath $Context.market).Hash -ieq $Context.release.market)
        $snapshot=Assert-RothReaderSelection $service $frame $kind
        Assert-RothReaderText "$($Context.base)\HOLD" 'HELD' $Context.release.sid
        $stream=[IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($text))
        try { $digest59=Get-AegisHash $stream } finally { $stream.Dispose() }
        Write-RothReaderData $target $text {
            Assert-RothReaderText "$($Context.base)\HOLD" 'HELD' $Context.release.sid
            $latest=Read-RothReaderData "$service\current.json" 1MB
            Assert-AegisTransport ($snapshot.Equals($latest,[StringComparison]::Ordinal))
        }
        try {
            Assert-AegisReadback $target ([Text.Encoding]::UTF8.GetByteCount($text)) $digest59
            $receipt=[ordered]@{run=$Context.tag;boot=$Payload.boot;observed=(Get-RothReaderClock);sha256=$digest59;report=$summary}
            Write-AegisLocal "$private\$kind.json" $receipt ($kind -ceq 'session')
        } catch {
            Write-RothReaderData $target 'null'
            throw
        }
        return $summary
    } finally { $serial.Dispose() }
}

function Invoke-RothReaderCheck($Context,$Payload,$Config) {
    $summary59=Publish-RothReaderResult $Context $Payload $Config
    if ($Payload.mode -ceq 'opening' -and $summary59.identity) {
        # The temporary job can perform this qualification only after its
        # exclusive opening claim. The recurring task is still disabled.
        $checkPayload=$Payload.Clone()
        $checkPayload.mode='session'
        $null=Publish-RothReaderResult $Context $checkPayload $Config
    }
}

function Read-RothReaderMarket($MarketPath,$MarketHash,$ServiceSid) {
    # The imported SMB helper declares $File as a string. Use a separate
    # scope and a distinct stream name while pinning the protected input.
    $readerMarketStream=[IO.File]::OpenRead($MarketPath)
    try {
        Assert-AegisTransport ((Get-AegisHash $readerMarketStream) -ceq $MarketHash)
        $provider=Read-RothProtectedInput $MarketPath 'market.bin' $ServiceSid
        Assert-AegisSplitKeys $provider @('key','secret')
        return $provider
    } finally { $readerMarketStream.Dispose() }
}

function Invoke-RothReaderWorker([string]$Kind,[string]$Tag) {
    Add-Type -AssemblyName System.Security
    $base54='C:\ProgramData\AegisMaxRoth54'
    $base55='C:\ProgramData\AegisMaxRoth55'
    $base59='C:\ProgramData\AegisMaxRoth59'
    foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$base54\$leaf"
    }
    $who=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who $who.LocalSid
    $release=Read-RothReaderRelease $base59 $who.Sid ($Kind -ceq 'session')
    Assert-RothReaderAccess $base55 $true $who.Sid
    foreach ($leaf in 'worker.ps1','settings.json','market.bin') {
        Assert-RothReaderAccess "$base55\$leaf" $false $who.Sid
    }
    . "$base55\worker.ps1"
    . "$base59\protected.ps1"
    $config=[IO.File]::ReadAllText("$base55\settings.json")|ConvertFrom-Json
    Assert-AegisTransport ($config.build -ceq $release.support -and $config.sid -ceq $who.Sid -and
        (Get-FileHash -LiteralPath "$base54\proof.json").Hash -ieq $release.engine)
    $engine=Test-RothSupportEngine $config
    $boot=([datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc))).ToUnixTimeMilliseconds()
    $private=Join-Path $who.Local 'AegisMaxRoth59'
    New-AegisPrivateDirectory $private
    Assert-AegisTransport (!(Test-Path -LiteralPath "$private\identity.hold" -ErrorAction Stop))
    $service=Join-Path $who.Local 'AegisMaxRoth55'
    Assert-AegisRegular $service $true
    Assert-AegisPrivate $service
    $intent=Read-RothProtectedInput "$base59\binding.bin" "AegisMaxRoth59:$Tag" $who.Sid
    Assert-RothReaderInput $intent $release
    # Keep exactly the enrolled, protected key file stable across the private read.
    $market="$base55\market.bin"
    $provider=Read-RothReaderMarket $market $release.market $who.Sid
    $context59=@{private=$private;service=$service;base=$base59;market=$market;tag=$Tag;engine=$engine.run;release=$release}
    $payload59=@{mode=$Kind;boot=$boot;support=$config.build;expected=$intent.account_number;provider=$provider}
    Invoke-RothReaderCheck $context59 $payload59 $config
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth59' -or $ReaderMode -cnotin 'opening','session' -or
        $ReaderRun -cnotmatch '\A[a-f0-9]{32}\z') { exit 59 }
    try {
        $env:WSL_UTF8='1'
        Invoke-RothReaderWorker $ReaderMode $ReaderRun
    } catch {
        $line=[regex]::Match([string]$_.ScriptStackTrace,'(?im)\\worker\.ps1: line ([0-9]{1,4})\b')
        if ($line.Success) { exit (59000+[int]$line.Groups[1].Value) }
        exit 59
    }
}
