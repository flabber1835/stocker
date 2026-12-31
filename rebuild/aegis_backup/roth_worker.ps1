#requires -Version 5.1
# Fixed, limited batch jobs. No default guest, account data, SMB or broker calls.
[CmdletBinding(PositionalBinding=$false)]
param([Alias('Step')][ValidateSet('Initialize','Engine')][string]$RothWorkerStep)

function ConvertFrom-AegisRothProof([string]$Text) {
    $proof = $Text | ConvertFrom-Json
    $keys = @('sid','build','image','shared_sha256','lineage','close')
    if ($proof.PSObject.Properties['fresh']) {
        $keys += 'fresh','plan_sha256','recovery_checkpoint'
        Assert-AegisTransport ($proof.fresh -is [string] -and $proof.fresh -ceq 'shared-only-v1')
        foreach ($key in 'plan_sha256','recovery_checkpoint') {
            Assert-AegisTransport ($proof.$key -is [string] -and $proof.$key -cmatch '\A[0-9a-f]{64}\z')
        }
    }
    Assert-AegisSplitKeys $proof $keys
    Assert-AegisTransport ($Text -ceq ($proof | ConvertTo-Json -Compress) -and
        $proof.sid -is [string] -and $proof.sid -cmatch '\AS-1-5-21-(?:\d{1,10}-){3}\d{1,10}\z' -and
        $proof.build -is [string] -and $proof.build -cmatch '\A[0-9a-f]{40}\z')
    foreach ($key in 'image','shared_sha256','lineage') {
        Assert-AegisTransport ($proof.$key -is [string] -and $proof.$key -cmatch '\A[0-9a-f]{64}\z')
    }
    Assert-AegisDate $proof.close
    return $proof
}

function Assert-AegisRothResult($Record,$Proof) {
    foreach ($key in 'shared_sha256','lineage','close') {
        Assert-AegisTransport ($Record.$key -is [string] -and $Record.$key -ceq $Proof.$key)
    }
    Assert-AegisTransport ($Record.status -is [string] -and $Record.status -ceq 'verified' -and
        $Record.recovery_hold -is [bool] -and $Record.recovery_hold -and
        $Record.account_bound -is [bool] -and !$Record.account_bound -and
        $Record.trading_enabled -is [bool] -and !$Record.trading_enabled -and
        ($Record.books -is [int] -or $Record.books -is [long]) -and $Record.books -ge 60 -and $Record.books -le 1000 -and
        ($Record.voters -is [int] -or $Record.voters -is [long]) -and $Record.voters -eq 60)
}

function Assert-AegisRothReceipt($Record,$Proof,$Role) {
    Assert-AegisSplitKeys $Record @('sid','build','image','shared_sha256','lineage','close',
        'guid','step','boot','started','verified','run','pid','status','recovery_hold',
        'account_bound','trading_enabled','books','voters')
    Assert-AegisRothResult $Record $Proof
    foreach ($key in 'sid','build','image') {
        Assert-AegisTransport ($Record.$key -is [string] -and $Record.$key -ceq $Proof.$key)
    }
    foreach ($key in 'boot','started','verified') {
        Assert-AegisTransport ($Record.$key -is [string] -and $Record.$key -cmatch '\A[1-9][0-9]{17}\z')
    }
    Assert-AegisTransport ($Role -cin 'Initialize','Engine' -and
        $Record.step -is [string] -and $Record.step -ceq $Role -and
        $Record.guid -is [string] -and $Record.guid -match '\A\{[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\}\z' -and
        $Record.run -is [string] -and $Record.run -cmatch '\A[a-f0-9]{32}\z' -and
        ($Record.pid -is [int] -or $Record.pid -is [long]) -and $Record.pid -gt 0 -and $Record.pid -le [int]::MaxValue -and
        [long]$Record.boot -le [long]$Record.started -and [long]$Record.started -le [long]$Record.verified)
}

function New-AegisRothReceipt($Context,$Role) {
    $proof = $Context.proof
    $record = [pscustomobject][ordered]@{
        sid=$proof.sid;build=$proof.build;image=$proof.image;shared_sha256=$proof.shared_sha256
        lineage=$proof.lineage;close=$proof.close;guid=$Context.guid;step=$Role
        boot=$Context.boot;started=$Context.started;verified=[string][datetime]::UtcNow.Ticks
        run=$Context.run;pid=$PID;status='verified';recovery_hold=$true;trading_enabled=$false
        account_bound=$false;books=$Context.books;voters=60
    }
    Assert-AegisRothReceipt $record $proof $Role
    return $record
}

function Read-AegisRothText($Path) {
    Assert-AegisRegular $Path $false
    Assert-AegisPrivate $Path
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 2048)
    return [IO.File]::ReadAllText($Path)
}

function ConvertFrom-AegisRothReceipt([string]$Text,$Proof,$Role) {
    $row = $Text | ConvertFrom-Json
    Assert-AegisTransport ($Text -ceq ($row | ConvertTo-Json -Compress))
    Assert-AegisRothReceipt $row $Proof $Role
    return $row
}

function Read-AegisRothReceipt($Context,$Path,$Role) {
    $row = ConvertFrom-AegisRothReceipt (Read-AegisRothText $Path) $Context.proof $Role
    Assert-AegisTransport ($row.guid -ceq $Context.guid)
    return $row
}

function Get-AegisRothContext($Role) {
    $started = [string][datetime]::UtcNow.Ticks
    Assert-AegisTransport ($Role -cin 'Initialize','Engine' -and $PSVersionTable.PSVersion.Major -eq 5 -and
        [Environment]::Is64BitProcess -and $PSScriptRoot -ceq 'C:\ProgramData\AegisMaxRoth54')
    $identity = Get-AegisProbeIdentity
    Assert-AegisRegular 'C:\ProgramData' $true
    $files = @('','roth_worker.ps1','service_probe.ps1','rehearsal_worker.ps1','backup.ps1',
               'smb.ps1','split_smb.ps1','publish.ps1','proof.json')
    if ($Role -ceq 'Initialize') { $files += 'base.tar' }
    foreach ($name in $files) {
        $path = if ($name) { "$PSScriptRoot\$name" } else { $PSScriptRoot }
        Assert-AegisRegular $path (!$name)
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $identity.Sid
    }
    $file = "$PSScriptRoot\proof.json"
    Assert-AegisTransport ([IO.FileInfo]::new($file).Length -le 2048)
    $proof = ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($file))
    Assert-AegisProbeIdentity $identity $proof.sid
    $base = "$($identity.Local)\AegisMaxRoth54"
    $boot = (Get-CimInstance -ClassName Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
    return @{
        proof=$proof;boot=[string]$boot.Ticks;started=$started;run=[guid]::NewGuid().ToString('N')
        local=$identity.Local;base=$base;disk="$base\disk";image="$PSScriptRoot\base.tar"
        guid='';phase=54
    }
}

function Assert-AegisRothDisk($Item,$Disk) {
    Assert-AegisTransport ($Item.Version -eq 2 -and
        $Item.PSChildName -match '\A\{[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\}\z' -and
        ($Item.BasePath -replace '^\\\\\?\\','').TrimEnd('\') -ieq $Disk)
    if ($Item.PSObject.Properties['VhdFileName']) {
        Assert-AegisTransport ($Item.VhdFileName -ieq 'ext4.vhdx')
    }
    Assert-AegisRegular $Disk $true
    Assert-AegisRegular "$Disk\ext4.vhdx" $false
}

function Assert-AegisRothRegistration($Context,[switch]$BeforeImport) {
    $all = @(Get-AegisRecoveryDistros)
    $held = @($all | Where-Object DistributionName -CEQ 'AegisRecovery52')
    if ($Context.proof.PSObject.Properties['fresh']) {
        Assert-AegisTransport ($Context.proof.fresh -ceq 'shared-only-v1' -and $held.Count -eq 0)
    } else {
        Assert-AegisTransport ($held.Count -eq 1)
        Assert-AegisRothDisk $held[0] "$($Context.local)\AegisMaxRecovery52\disk"
    }
    if ($BeforeImport) {
        Assert-AegisTransport ($all.Count -eq $held.Count -and !(Test-Path -LiteralPath $Context.base))
        return
    }
    $roth = @($all | Where-Object DistributionName -CEQ 'AegisRoth54')
    Assert-AegisTransport ($all.Count -eq ($held.Count + 1) -and $roth.Count -eq 1 -and
        (!$held.Count -or $roth[0].PSChildName -ine $held[0].PSChildName))
    Assert-AegisRegular $Context.base $true
    Assert-AegisPrivate $Context.base
    Assert-AegisRothDisk $roth[0] $Context.disk
    $id = $roth[0].PSChildName
    Assert-AegisTransport (!$Context.guid -or $Context.guid -ceq $id)
    $Context.guid = $id
}

function Get-AegisRothClientInfo($Action) {
    Assert-AegisTransport ($Action -cin 'list','verify')
    $line=if ($Action -ceq 'list') { '--list --running --quiet' }
        else { (Get-AegisRothCommand verify) -join ' ' }
    $info=[Diagnostics.ProcessStartInfo]::new('C:\Windows\System32\wsl.exe',$line)
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    $info.RedirectStandardOutput=$true
    $info.RedirectStandardError=$true
    $info.EnvironmentVariables['WSL_UTF8']='1'
    return $info
}

function Wait-AegisRothClient($Client,[int]$Milliseconds) {
    # Only the returned child handle can be stopped. Never target a
    # distribution, a process name or an unrelated WSL session.
    try {
        if (!$Client.WaitForExit($Milliseconds)) { throw 'Roth bootstrap timed out' }
    } finally {
        if (!$Client.HasExited) { $Client.Kill(); $null=$Client.WaitForExit(5000) }
    }
}

function Invoke-AegisRothClient($Action) {
    $info=Get-AegisRothClientInfo $Action
    $client=[Diagnostics.Process]::Start($info)
    try {
        $buffer=[char[]]::new(8193)
        $output=$client.StandardOutput.ReadBlockAsync($buffer,0,$buffer.Length)
        $errors=$client.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
        $limit=if ($Action -ceq 'list') { 20000 } else { 240000 }
        Wait-AegisRothClient $client $limit
        Assert-AegisTransport ($output.Wait(2000) -and $errors.Wait(2000) -and $output.Result -lt $buffer.Length)
        $text=[string]::new($buffer,0,$output.Result)
        $lines=@(($text -replace '\x00','').TrimEnd([char[]]"`r`n") -split '\r?\n')
        return @{code=$client.ExitCode;lines=$lines}
    } finally { $client.Dispose() }
}

function Assert-AegisRothRunning([bool]$Expected,[switch]$AfterStop) {
    for ($i=0;$i -le 10;$i++) {
        $listed=Invoke-AegisRothClient list
        Assert-AegisTransport ($listed.code -eq 0)
        $names = @($listed.lines |
            ForEach-Object { ($_ -replace '\x00','').Trim() } | Where-Object { $_ })
        if (!$AfterStop -or $names.Count -ne 1 -or $names[0] -cne 'AegisRoth54') { break }
        if ($i -lt 10) { Start-Sleep -Milliseconds 500 }
    }
    if ($Expected) { Assert-AegisTransport ($names.Count -eq 1 -and $names[0] -ceq 'AegisRoth54') }
    else { Assert-AegisTransport ($names.Count -eq 0) }
}

function Get-AegisRothCommand($Action) {
    Assert-AegisTransport ($Action -cin 'initialize','verify','anchor')
    $arguments = @('-d','AegisRoth54','--cd','/','-u','root','--exec','/usr/bin/env','-i',
        'PATH=/usr/sbin:/usr/bin:/sbin:/bin','LANG=C.UTF-8','/usr/bin/unshare','--net','--mount',
        '--propagation','private','--pid','--fork','--mount-proc','--')
    if ($Action -ceq 'anchor') {
        return $arguments + @('/usr/bin/setpriv','--reuid=1002','--regid=1003','--clear-groups',
            '--bounding-set=-all','--no-new-privs','/usr/bin/sleep','infinity')
    }
    if ($Action -ceq 'verify') { $arguments += @('/usr/bin/timeout','-k','15s','180s') }
    return $arguments + @('/bin/bash','/opt/aegis54/start.sh',$Action)
}

function Invoke-AegisRothGuest($Action) {
    Assert-AegisTransport ($Action -cin 'initialize','verify')
    if ($Action -ceq 'verify') { return Invoke-AegisRothClient verify }
    $arguments = Get-AegisRothCommand $Action
    $ErrorActionPreference = 'Continue'
    $lines = @(& 'C:\Windows\System32\wsl.exe' @arguments 2>$null)
    return @{code=$LASTEXITCODE;lines=$lines}
}

function Confirm-AegisRothGuest($Context,$Action) {
    $result = Invoke-AegisRothGuest $Action
    Assert-AegisTransport ($result.lines.Count -eq 1 -and $result.lines[0] -is [string] -and
        $result.lines[0].Length -lt 2048)
    $text = $result.lines[0] -replace '\x00',''
    $report = $text | ConvertFrom-Json
    Assert-AegisTransport ($text -ceq ($report | ConvertTo-Json -Compress))
    if ($result.code -ne 0) {
        Assert-AegisSplitKeys $report @('status','stage')
        $stages = @('input','identity','pins','shared','restore','retained','verify')
        Assert-AegisTransport ($report.status -is [string] -and $report.status -ceq 'blocked' -and
            $report.stage -is [string] -and $report.stage -cin $stages)
        $Context.phase = 70 + [array]::IndexOf($stages,$report.stage)
        throw 'Offline verification blocked'
    }
    Assert-AegisSplitKeys $report @('status','step','close','books','voters','recovery_hold',
        'trading_enabled','account_bound','shared_sha256','lineage')
    Assert-AegisTransport ($report.step -is [string] -and $report.step -ceq $Action)
    Assert-AegisRothResult $report $Context.proof
    # The guest checks the actual book roster against its pinned replay.
    # Never accept a count change on the cold pass or a subsequent boot.
    if ($Context.ContainsKey('books')) { Assert-AegisTransport ($Context.books -eq $report.books) }
    else { Assert-AegisTransport ($Action -ceq 'initialize'); $Context.books=$report.books }
}

function Open-AegisRothImage($Path) {
    Assert-AegisTransport ([IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 30GB)
    return [IO.File]::Open($Path,'Open','Read','Read')
}

function Import-AegisRothGuest($Context) {
    $stream = Open-AegisRothImage $Context.image
    try {
        Assert-AegisTransport ((Get-AegisHash $stream) -ceq $Context.proof.image)
        $Context.phase = 57
        New-AegisPrivateDirectory $Context.base
        $null = Invoke-AegisRecoveryWsl @('--import','AegisRoth54',$Context.disk,$Context.image,'--version','2')
    } finally { $stream.Dispose() }
}

function Initialize-AegisRothGuest($Context) {
    $Context.phase = 55
    Assert-AegisRothRegistration $Context -BeforeImport
    $fresh=$Context.proof.PSObject.Properties['fresh']
    if (!$fresh) { Assert-AegisRothRunning $false }
    $Context.phase = 56
    Import-AegisRothGuest $Context
    if ($fresh) {
        Assert-AegisRothRegistration $Context
        Assert-AegisRothRunning $false
    }
    # A successful initialization alone does not qualify a cold start.
    foreach ($action in 'initialize','verify') {
        $Context.phase = 58
        Assert-AegisRothRegistration $Context
        try {
            $Context.phase = if ($action -ceq 'initialize') { 59 } else { 64 }
            Confirm-AegisRothGuest $Context $action
        } finally {
            # Never terminate an existing or substituted registration.
            $prior = $Context.phase
            $Context.phase = 60
            Assert-AegisRothRegistration $Context
            $null = Invoke-AegisRecoveryWsl @('--terminate','AegisRoth54')
            Assert-AegisRothRunning $false -AfterStop
            $Context.phase = $prior
        }
    }
    $Context.phase = 61
    Assert-AegisRothRegistration $Context
    Write-AegisLocal "$($Context.base)\initialized.json" (New-AegisRothReceipt $Context 'Initialize')
}

function Start-AegisRothAnchor {
    $arguments = Get-AegisRothCommand 'anchor'
    return Start-Process -FilePath 'C:\Windows\System32\wsl.exe' -ArgumentList $arguments -WindowStyle Hidden -PassThru
}

function Assert-AegisRothReadyTime([long]$Started,[long]$Now) {
    $elapsed=$Now-$Started
    Assert-AegisTransport ($elapsed -ge 0 -and $elapsed -lt [TimeSpan]::FromMinutes(5).Ticks)
}

function Start-AegisRothEngine($Context) {
    $Context.phase = 62
    Assert-AegisRothRegistration $Context
    $init = Read-AegisRothReceipt $Context "$($Context.base)\initialized.json" 'Initialize'
    $Context.books=$init.books
    Assert-AegisTransport ([long]$init.verified -lt [long]$Context.started -and $init.run -cne $Context.run)
    $path = "$($Context.base)\engine.json"
    $existing = Test-Path -LiteralPath $path
    if ($existing) {
        $last = Read-AegisRothReceipt $Context $path 'Engine'
        Assert-AegisTransport ([long]$last.verified -lt [long]$Context.started -and $last.run -cne $Context.run -and
            $last.books -eq $init.books)
    }
    $Context.phase = 63
    Assert-AegisRothRunning $false
    $Context.phase = 64
    Confirm-AegisRothGuest $Context 'verify'
    Assert-AegisRothRegistration $Context
    $Context.phase = 65
    $anchor = Start-AegisRothAnchor
    try {
        Assert-AegisTransport (!$anchor.WaitForExit(3000))
        Assert-AegisRothRunning $true
        Assert-AegisRothRegistration $Context
        Assert-AegisTransport (!$anchor.HasExited)
        Assert-AegisRothReadyTime $Context.started ([datetime]::UtcNow.Ticks)
        $Context.phase = 66
        Write-AegisLocal $path (New-AegisRothReceipt $Context 'Engine') $existing
        $Context.phase = 67
        $anchor.WaitForExit()
        throw 'Unexpected end of foreground request'
    } finally {
        try { if (!$anchor.HasExited) { $anchor.Kill(); $null=$anchor.WaitForExit(5000) } }
        finally { $anchor.Dispose() }
    }
}

function Invoke-AegisRothWorker($Role) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    try {
        $env:WSL_UTF8 = '1'
        $context = Get-AegisRothContext $Role
    } catch { return 54 }
    try {
        if ($Role -ceq 'Initialize') { Initialize-AegisRothGuest $context }
        elseif ($Role -ceq 'Engine') { Start-AegisRothEngine $context }
        else { return 54 }
        return 0
    } catch { return $context.phase }
}

if ($MyInvocation.InvocationName -ne '.') {
    $ErrorActionPreference = 'Stop'
    if (!$RothWorkerStep -or $PSScriptRoot -cne 'C:\ProgramData\AegisMaxRoth54') { exit 54 }
    . "$PSScriptRoot\backup.ps1"
    . "$PSScriptRoot\service_probe.ps1"
    . "$PSScriptRoot\rehearsal_worker.ps1"
    exit (Invoke-AegisRothWorker $RothWorkerStep)
}
