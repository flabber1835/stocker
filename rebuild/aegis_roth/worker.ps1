#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Display','Observe','Market','Backup','Drill')][string]$Role)

function Test-RothSupportCommand($Process,[string]$Exe,[string]$Options) {
    foreach ($name in $Exe,('"'+$Exe+'"')) {
        $prefix=$name+' '
        if (!$Process.CommandLine.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) { continue }
        $actual=$Process.CommandLine.Substring($prefix.Length)
        if ($actual.Equals($Options,[StringComparison]::Ordinal)) { return $true }
        # Windows PowerShell 5.1 Start-Process appends a space after the quoted WSL launch.
        if ($Exe -ceq 'C:\Windows\System32\wsl.exe' -and $name.StartsWith('"') -and
            $actual.Equals($Options+' ',[StringComparison]::Ordinal)) { return $true }
    }
    return $false
}

function Assert-RothSupportEngine($Context,$Config,$Engine,$Process,$Anchor,[long]$Now) {
    $proof=$Context.proof
    $shell='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth54\roth_worker.ps1" -Step Engine'
    $start=$Process.CreationDate.ToUniversalTime().Ticks
    $launched=$Anchor.CreationDate.ToUniversalTime().Ticks
    Assert-AegisTransport ($proof.sid -ceq $Config.sid -and $Context.guid -ceq $Config.guid -and
        $proof.image -ceq $Config.image -and $proof.build -ceq $Config.engine -and
        $proof.shared_sha256 -ceq $Config.seed.shared_sha256 -and $proof.close -ceq $Config.seed.close -and
        $proof.lineage -ceq $Config.seed.lineage -and $Engine.guid -ceq $Config.guid -and
        [math]::Abs([long]$Context.boot-[long]$Engine.boot) -le 30000000 -and
        $Process.ProcessId -eq $Engine.pid -and $Process.SessionId -eq 0 -and
        $Process.ExecutablePath -ieq $shell -and
        (Test-RothSupportCommand $Process $shell $arguments) -and
        $start -ge [long]$Context.boot -and $start -le [long]$Engine.started -and
        [long]$Engine.started-$start -le 1200000000 -and [long]$Engine.verified -le $Now -and
        $Anchor.ParentProcessId -eq $Engine.pid -and $Anchor.SessionId -eq 0 -and
        $Anchor.ExecutablePath -ieq 'C:\Windows\System32\wsl.exe' -and
        (Test-RothSupportCommand $Anchor 'C:\Windows\System32\wsl.exe' ((Get-AegisRothCommand anchor) -join ' ')) -and
        $launched -ge [long]$Engine.started -and $launched -le [long]$Engine.verified)
}

function Test-RothSupportEngine($Config) {
    $ctx=Get-AegisRothContext Engine
    Assert-AegisRothRegistration $ctx
    $engine=Read-AegisRothReceipt $ctx "$($ctx.base)\engine.json" Engine
    $process=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$($engine.pid)"
    $anchors=@(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId=$($engine.pid) AND Name='wsl.exe'")
    Assert-AegisTransport ($anchors.Count -eq 1)
    foreach ($p in $process,$anchors[0]) {
        Assert-AegisTransport ((Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid).Sid -ceq $ctx.proof.sid)
    }
    Assert-AegisRothRunning $true
    Assert-RothSupportEngine $ctx $Config $engine $process $anchors[0] ([datetime]::UtcNow.Ticks)
    return $engine
}

function Invoke-RothSupportNode([string]$Action,[string]$Option='') {
    $node='C:\Program Files\nodejs\node.exe'
    $params=@('--no-warnings')
    if ($Action -ceq 'Display') {
        $params+=@('--permission',"--allow-fs-read=$storage\status.json")
        foreach ($leaf in 'service.mjs','store.mjs','pipe.mjs','display.mjs','settings.json') {
            $params+="--allow-fs-read=$PSScriptRoot\$leaf"
        }
    }
    $params+=@("$PSScriptRoot\service.mjs",$Action)
    if ($Option) { $params+=$Option }
    if ($Action -cin 'Observe','Backup','Market','Probe') {
        Add-Type -AssemblyName System.Security
        $file=if ($Action -cin 'Market','Probe') { 'market.bin' } else { 'checks.bin' }
        $path=Join-Path $PSScriptRoot $file
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $config.sid
        $raw=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($path),
            [Text.Encoding]::ASCII.GetBytes($file),[Security.Cryptography.DataProtectionScope]::LocalMachine)
        try {
            Assert-AegisTransport ($raw.Length -le 16384)
            [Text.Encoding]::ASCII.GetString($raw) | & $node @params
        } finally { [array]::Clear($raw,0,$raw.Length) }
    } else { & $node @params }
    if ($LASTEXITCODE -ne 0) { throw 'Roth worker blocked' }
}

function Get-RothSupportSlot([datetime]$Time) {
    Assert-AegisTransport ($Time.DayOfWeek -notin 'Saturday','Sunday')
    $minute=$Time.Hour*60+$Time.Minute
    if ($minute -ge 500 -and $minute -lt 505) { return 'morning' }
    if ($minute -ge 1030 -and $minute -lt 1035) { return 'evening' }
    throw 'Outside the backup slot'
}

function Copy-RothGeneration($Config,$Row,$Id) {
    Assert-AegisTransport ($Config.share -ieq '\\kingdom\home\AegisMaxBackup' -and
        $Config.principal -cmatch '\A[a-f0-9]{64}\z' -and $Id -cmatch '\A[a-f0-9]{32}\z')
    $site=Get-AegisEndpoint $Config.share
    Assert-AegisTransport ((Connect-AegisDestination $site) -ceq $Config.principal)
    $session=Get-AegisSession $site
    Assert-AegisTransport ($session.Encrypted -and $session.Principal -ceq $Config.principal)
    $dest="$($site.Path)\RothShared"
    $null=[IO.Directory]::CreateDirectory($dest)
    Assert-AegisRegular $dest $true
    $returnDir="$storage\$Id"
    Assert-AegisTransport (!(Test-Path -LiteralPath $returnDir))
    New-AegisPrivateDirectory $returnDir
    $items=@($Row.objects | Sort-Object { [int]$_.name.EndsWith('.verified.json') })
    Assert-AegisTransport ($items.Count -gt 3 -and $items.Count -le 5000 -and
        $items[-1].name -ceq ($Row.result.shared_sha256+'.verified.json'))
    foreach ($item in $items) {
        $name=$item.name
        Assert-AegisTransport ($name -is [string] -and
            $name -cmatch '\A(?:aegis-archive\.role|\d{4}-\d{2}-\d{2}\.sha256|[a-f0-9]{64}\.(?:aegis|verified\.json))\z' -and
            $item.sha -cmatch '\A[a-f0-9]{64}\z' -and $item.size -gt 0 -and $item.size -le 384MB)
        $metadata=!$name.EndsWith('.aegis')
        $remote="$dest\$name"
        Assert-AegisRegular $dest $true
        Assert-AegisSession $site $session
        if (Test-Path -LiteralPath $remote) {
            Assert-AegisReadback $remote $item.size $item.sha $site $session
        } else {
            $null=Copy-AegisObject "$storage\shared\$name" $remote $item.sha $true $site $session $item.size $metadata
        }
        $null=Copy-AegisObject $remote "$returnDir\$name" $item.sha $false $site $session $item.size $metadata
    }
    Assert-AegisSession $site $session
    Invoke-RothSupportNode Restore $Id
    # Only the exact returned files under this new run directory may be removed.
    Assert-AegisRegular $returnDir $true
    foreach ($item in $items) {
        $file=Join-Path $returnDir $item.name
        Assert-AegisRegular $file $false
        [IO.File]::Delete($file)
    }
    [IO.Directory]::Delete($returnDir,$false)
}

function Publish-RothGenerations($Config,$Engine,$Slot,[datetime]$Start,[bool]$Probed) {
    $raw=[IO.File]::ReadAllText("$storage\current.json")
    $current=$raw | ConvertFrom-Json
    $previous=''
    do {
        $next=@(Invoke-RothSupportNode Inspect $Slot)
        if (!$next.Count) { Assert-AegisTransport ($Slot -ceq 'close' -and !$previous); return }
        Assert-AegisTransport ($next.Count -eq 1 -and $next[0] -cmatch '\A[a-f0-9]{64}\z')
        $row=[IO.File]::ReadAllText("$storage\$($next[0]).selection.json") | ConvertFrom-Json
        Assert-AegisTransport ($row.result.shared_sha256 -ceq $next[0] -and
            (!$previous -or $row.previous.shared_sha256 -ceq $previous))
        $final=$next[0] -ceq $current.result.shared_sha256
        $kind=if ($final) { $Slot } else { 'close' }
        $id=[guid]::NewGuid().ToString('N')
        Copy-RothGeneration $Config $row $id
        $end=Test-RothSupportEngine $Config
        Assert-AegisTransport ($end.run -ceq $Engine.run -and
            [IO.File]::ReadAllText("$storage\current.json") -ceq $raw)
        if ($kind -in 'morning','evening') {
            $elapsed=([datetime]::Now-$Start).TotalMinutes
            Assert-AegisTransport ($elapsed -ge 0 -and $elapsed -lt 25 -and
                [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds() -lt $row.result.deadline)
        }
        $receipt=[ordered]@{slot=$kind;started=$Start.ToUniversalTime().ToString('o');run=$Engine.run
            verified=[datetime]::UtcNow.ToString('o');close=$row.result.close;source=$row.source;probe=($final -and $Probed)
            shared_sha256=$row.result.shared_sha256;lineage=$row.result.lineage;held=$true;trading=$false}
        Write-AegisLocal "$storage\$kind-$id.json" $receipt
        Write-AegisLocal "$storage\published.json" $receipt $true
        $previous=$next[0]
    } until ($final)
    if ($Slot -in 'morning','evening') { Invoke-RothSupportNode Backup $Slot }
}

function Invoke-RothSupport($Task) {
    $start=[datetime]::Now
    $identity=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $identity $identity.LocalSid
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $PSScriptRoot) $identity.Sid
    $config=[IO.File]::ReadAllText("$PSScriptRoot\settings.json") | ConvertFrom-Json
    $storage=Join-Path $identity.Local 'AegisMaxRoth55'
    $engine=Test-RothSupportEngine $config
    if ($Task -ceq 'Drill') {
        New-AegisPrivateDirectory $storage
        New-AegisPrivateDirectory "$storage\shared"
    }
    Assert-AegisRegular $storage $true
    Assert-AegisPrivate $storage
    Assert-AegisRegular "$storage\shared" $true
    Assert-AegisPrivate "$storage\shared"
    if ($Task -ceq 'Display') {
        $corona="$PSScriptRoot\corona"
        if (!(Test-Path -LiteralPath $corona)) { Invoke-RothSupportNode Display; return }
        foreach ($path in $corona,"$corona\run.ps1") {
            Assert-AegisRegular $path ($path -ceq $corona)
            Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $identity.Sid
        }
        . "$corona\run.ps1"
        $boot=[datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)
        Start-CoronaDisplay ([datetimeoffset]::new($boot).ToUnixTimeMilliseconds())
        return
    }
    if ($Task -ceq 'Observe') {
        $boot=[datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)
        Invoke-RothSupportNode Observe ([datetimeoffset]::new($boot).ToUnixTimeMilliseconds())
        return
    }
    Assert-AegisTransport ((Get-TimeZone).Id -ceq 'Pacific Standard Time')
    $lock=[IO.File]::Open("$storage\writer.lock",'OpenOrCreate','ReadWrite','None')
    try {
        $observed=$false
        if ($Task -ceq 'Market') { $slot='close'; Invoke-RothSupportNode Market }
        elseif ($Task -ceq 'Drill') {
            $slot='manual'
            Invoke-RothSupportNode Seed
            if ([IO.File]::Exists("$PSScriptRoot\market.bin")) {
                Invoke-RothSupportNode Probe
                $observed=$true
            }
        }
        elseif ($Task -ceq 'Backup') { $slot=Get-RothSupportSlot $start }
        else { throw 'Unknown worker' }
        Publish-RothGenerations $config $engine $slot $start $observed
    } finally { $lock.Dispose() }
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    if (!$Role -or $PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth55') { exit 55 }
    try {
        $env:WSL_UTF8='1'
        $env:NODE_OPTIONS=$null
        $env:NODE_PATH=$null
        $base54='C:\ProgramData\AegisMaxRoth54'
        foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
            . "$base54\$leaf"
        }
        Invoke-RothSupport $Role
    } catch {
        $failed=[regex]::Match([string]$_.ScriptStackTrace,'(?im)\\worker\.ps1: line ([0-9]{1,4})\b')
        if ($failed.Success) { exit (55000+[int]$failed.Groups[1].Value) }
        exit 55
    }
}
