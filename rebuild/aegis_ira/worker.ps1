#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$RunTag)

function Assert-RothObservationReport($Report) {
    Assert-AegisSplitKeys $Report @('result','reason','identity','roth','obligations','positions','orders',
        'assets','funding','equities','sleeve','intended','close','held','bound','trading',
        'settlement','marginAgreement','liveLimit')
    foreach ($key in 'identity','sleeve','held','bound','trading') {
        Assert-AegisTransport ($Report.$key -is [bool])
    }
    foreach ($key in 'positions','orders','assets','equities','intended') {
        Assert-AegisTransport ($Report.$key -is [int] -or $Report.$key -is [long])
    }
    foreach ($key in 'result','reason','roth','obligations','funding','close','settlement','marginAgreement','liveLimit') {
        Assert-AegisTransport ($Report.$key -is [string] -and $Report.$key -cmatch '\A[a-z0-9_-]{1,20}\z')
    }
    $reasons=@('none','input','stale','transport','response','identity','subtype','restriction','obligations',
        'configuration','positions','orders','incomplete','asset','changed','funding','missing')
    Assert-AegisTransport ($Report.held -and !$Report.bound -and !$Report.trading -and
        $Report.settlement -ceq 'unknown' -and $Report.marginAgreement -ceq 'unknown' -and $Report.liveLimit -ceq 'unset' -and
        $Report.close -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and
        $Report.result -cin 'observed','blocked' -and $Report.reason -cin $reasons -and
        $Report.roth -cin 'unknown','owner','broker' -and $Report.obligations -cin 'unknown','clear','present' -and
        $Report.positions -ge -1 -and $Report.positions -le 100000 -and $Report.orders -ge -1 -and $Report.orders -lt 500 -and
        $Report.intended -ge 1 -and $Report.intended -le 21 -and $Report.assets -ge 0 -and $Report.assets -le $Report.intended -and
        $Report.equities -ge 0 -and $Report.equities -lt $Report.intended)
    if ($Report.result -ceq 'observed') {
        Assert-AegisTransport ($Report.reason -ceq 'none' -and $Report.identity -and $Report.roth -cne 'unknown' -and
            $Report.obligations -cne 'present' -and $Report.assets -eq $Report.intended -and
            !$Report.positions -and !$Report.orders -and $Report.funding -cin 'illustrated','unfunded','insufficient')
    } else {
        Assert-AegisTransport ($Report.reason -cne 'none' -and $Report.funding -cin 'model_blocked','unchecked')
    }
    Assert-AegisTransport (($Report.funding -ceq 'illustrated') -eq ($Report.equities -gt 0 -or $Report.sleeve))
    if ($Report.funding -ceq 'illustrated') {
        # BIL is checked even when its weight is zero.
        Assert-AegisTransport ($Report.equities -eq ($Report.intended - 1))
    }
}

function Assert-RothObservationRequest($InputRecord,$Tag,$Sid,$Build,$Support,$Engine,[long]$Now) {
    Assert-AegisSplitKeys $InputRecord @('run','issued','sid','build','support','engine','account_number')
    foreach ($field in 'run','sid','build','support','engine','account_number') {
        Assert-AegisTransport ($InputRecord.$field -is [string])
    }
    Assert-AegisTransport ($Tag -cmatch '\A[a-f0-9]{32}\z' -and $InputRecord.run -ceq $Tag -and
        $InputRecord.issued -is [long] -and $InputRecord.issued -le $Now -and $Now-$InputRecord.issued -le 120000 -and
        $InputRecord.sid -ceq $Sid -and $Build -cmatch '\A[a-f0-9]{40}\z' -and $InputRecord.build -ceq $Build -and
        $InputRecord.support -ceq $Support -and $InputRecord.engine -ceq $Engine -and
        $InputRecord.account_number -cmatch '\A[A-Za-z0-9]{6,32}\z')
}

function Read-RothProtectedInput($Path,$Entropy,$Sid) {
    Assert-AegisRegular $Path $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $Path) $Sid
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 16384)
    $raw=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($Path),
        [Text.Encoding]::ASCII.GetBytes($Entropy),[Security.Cryptography.DataProtectionScope]::LocalMachine)
    try {
        $text=[Text.Encoding]::ASCII.GetString($raw)
        $record=$text|ConvertFrom-Json
        Assert-AegisTransport ($text.Equals(($record|ConvertTo-Json -Compress),[StringComparison]::Ordinal))
        return $record
    } finally { [array]::Clear($raw,0,$raw.Length) }
}

function Invoke-RothObservationNode($Payload) {
    $start=[Diagnostics.ProcessStartInfo]::new()
    $start.FileName='C:\Program Files\nodejs\node.exe'
    $start.WorkingDirectory='C:\ProgramData\AegisMaxRoth56'
    $start.Arguments='--no-warnings "C:\ProgramData\AegisMaxRoth56\runner.mjs"'
    $start.UseShellExecute=$false
    $start.CreateNoWindow=$true
    $start.RedirectStandardInput=$true
    $start.RedirectStandardOutput=$true
    $start.RedirectStandardError=$true
    $start.EnvironmentVariables.Clear()
    $start.EnvironmentVariables['SystemRoot']='C:\Windows'
    $start.EnvironmentVariables['WSL_UTF8']='1'
    $child=[Diagnostics.Process]::Start($start)
    try {
        $out=$child.StandardOutput.ReadToEndAsync()
        $err=$child.StandardError.ReadToEndAsync()
        $child.StandardInput.Write(($Payload|ConvertTo-Json -Depth 4 -Compress))
        $child.StandardInput.Close()
        Assert-AegisTransport ($child.WaitForExit(1200000) -and $child.ExitCode -eq 0 -and
            $out.Wait(5000) -and $err.Wait(5000) -and
            $err.Result.Length -eq 0 -and $out.Result.Length -gt 0 -and $out.Result.Length -le 2048)
        $result=$out.Result|ConvertFrom-Json
        Assert-RothObservationReport $result
        return $result
    } finally {
        try { if (!$child.HasExited) { $child.Kill(); $null=$child.WaitForExit(5000) } }
        finally { $child.Dispose() }
    }
}

function Assert-RothObservationFresh($Market,$Status,$Report,[long]$Now) {
    Assert-AegisTransport ($Market.close -ceq $Report.close -and $Market.deadline -is [long] -and $Now -lt $Market.deadline)
    Assert-AegisTransport ($Status.held -and !$Status.bound -and !$Status.trading -and $Status.close -ceq $Report.close -and
        $Status.close -ceq $Status.due -and $Status.observed -le $Now -and $Now-$Status.observed -lt 150000)
}

function Invoke-RothObservationWorker([string]$Tag) {
    Add-Type -AssemblyName System.Security
    $base54='C:\ProgramData\AegisMaxRoth54'
    $base55='C:\ProgramData\AegisMaxRoth55'
    $base56='C:\ProgramData\AegisMaxRoth56'
    foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$base54\$leaf"
    }
    . "$base55\worker.ps1"
    $who=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who $who.LocalSid
    foreach ($dir in $base55,$base56) {
        Assert-AegisRegular $dir $true
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $dir) $who.Sid
    }
    foreach ($file in 'worker.ps1','runner.mjs','entry.py','observer.py','projection.py','sizing.py',
                      'store.mjs','pipe.mjs','guest.py','revision.txt') {
        Assert-AegisRegular "$base56\$file" $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath "$base56\$file") $who.Sid
    }
    Assert-AegisRegular "$base55\settings.json" $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath "$base55\settings.json") $who.Sid
    $config=[IO.File]::ReadAllText("$base55\settings.json")|ConvertFrom-Json
    $engine=Test-RothSupportEngine $config
    $build=[IO.File]::ReadAllText("$base56\revision.txt")
    $proof=(Get-FileHash -LiteralPath "$base54\proof.json").Hash.ToLowerInvariant()
    $intent=Read-RothProtectedInput "$base56\request.bin" "AegisMaxRoth56:$Tag" $who.Sid
    Assert-RothObservationRequest $intent $Tag $who.Sid $build $config.build $proof ([datetimeoffset]::UtcNow.ToUnixTimeMilliseconds())
    $folder=Join-Path $who.Local 'AegisMaxRoth56'
    New-AegisPrivateDirectory $folder
    Assert-AegisRegular $folder $true
    Assert-AegisPrivate $folder
    Assert-AegisTransport (!(Test-Path -LiteralPath "$folder\$Tag.json"))
    # Exclusive one-use claim. Never replay an interrupted request.
    $claim=[IO.File]::Open("$folder\$Tag.claim",'CreateNew','Write','None')
    $claim.Dispose()
    $credentials=Read-RothProtectedInput "$base55\market.bin" 'market.bin' $who.Sid
    Assert-AegisSplitKeys $credentials @('key','secret')
    $boot=[datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)
    $report=Invoke-RothObservationNode @{boot=([datetimeoffset]::new($boot)).ToUnixTimeMilliseconds()
        expected=$intent.account_number;provider=$credentials;support=$config.build}
    $end=Test-RothSupportEngine $config
    Assert-AegisTransport ($end.run -ceq $engine.run)
    $status=[IO.File]::ReadAllText("$($who.Local)\AegisMaxRoth55\status.json")|ConvertFrom-Json
    $selection=[IO.File]::ReadAllText("$($who.Local)\AegisMaxRoth55\current.json")|ConvertFrom-Json
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    Assert-RothObservationFresh $selection.result $status $report $now
    Write-AegisLocal "$folder\$Tag.json" ([ordered]@{run=$Tag;observed=$now;report=$report})
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if ($PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth56' -or $RunTag -cnotmatch '\A[a-f0-9]{32}\z') { exit 56 }
    try {
        $env:WSL_UTF8='1'
        Invoke-RothObservationWorker $RunTag
    } catch {
        $where=[regex]::Match([string]$_.ScriptStackTrace,'(?im)\\worker\.ps1: line ([0-9]{1,4})\b')
        if ($where.Success) { exit (56000+[int]$where.Groups[1].Value) }
        exit 56
    }
}
