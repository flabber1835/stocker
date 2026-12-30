#requires -Version 5.1
# Run from the verified, private owner package in Windows PowerShell 5.1.
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Install','Resume','Verify','Backup','Rollback')][string]$Step,
      [string]$Build,[switch]$NasConfirmed)

. "$PSScriptRoot\unattended.ps1"
. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\bridge.ps1"
. "$PSScriptRoot\support_jobs.ps1"
. "$PSScriptRoot\support_files.ps1"
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

function Assert-AegisSupportWindow([datetime]$Time,[bool]$Manual) {
    # Pacific schedule. Keep a full task allowance before either slot.
    $minute=60*$Time.Hour+$Time.Minute
    if ($Time.DayOfWeek -notin 'Saturday','Sunday') {
        foreach ($start in 500,1030) {
            Assert-AegisSchedule ($minute -lt ($start-45) -or $minute -ge ($start+45))
        }
    }
    if ($Manual) {
        # A manual proof may start only in a quiet mid-day or afternoon interval.
        Assert-AegisSchedule (($minute -ge 560 -and $minute -lt 790) -or
            ($minute -ge 895 -and $minute -lt 915) -or ($minute -ge 1135 -and $minute -lt 1155))
    }
}

function Get-AegisSupportContext($Hash,[bool]$Switched,[bool]$Reversing) {
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $local=Get-AegisLocalRoot
    Assert-AegisSchedule ($Hash -cmatch '\A[a-f0-9]{40}\z' -and
        [Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -and
        (Get-AegisSupportZone) -ceq 'Pacific Standard Time' -and
        $local -ceq "C:\Users\$env:USERNAME\AppData\Local" -and
        $PSScriptRoot -ceq "$local\AegisMaxBackup\app-$Hash\rebuild\aegis_backup")
    $scheduler=New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $folder=$scheduler.GetFolder('\')
    $probe=Get-AegisQualificationJob $folder
    $proof=ConvertFrom-AegisProbeText ([IO.File]::ReadAllText("$qualificationRoot\proof.json"))
    $owner=$identity.User.Value
    Assert-AegisSchedule ($owner -cne $proof.sid -and $probe.LastTaskResult -eq 0 -and
        $probe.LastRunTime.Year -ge 2026 -and $probe.GetInstances(0).Count -eq 0)
    $context=@{local=$local;service='C:\Users\AegisSvc\AppData\Local';owner=$owner;sid=$proof.sid
        folder=$folder;scheduler=$scheduler;probe=$probe;proof=$proof;build=$Hash;originals=@{};old=@{};new=@{}
        evidence="$local\AegisMaxSupport53";roles=@('Display','Watch','Backup')}
    foreach ($role in $context.roles) {
        $job=$folder.GetTask((Get-AegisTaskName $role))
        Assert-AegisSchedule ($job.Enabled -ne $Switched)
        $doc=[xml]$job.Xml
        if ($Switched) {
            Assert-AegisSchedule ($job.GetInstances(0).Count -eq 0)
            $doc.Task.Settings.Enabled='true'
        }
        $release=Assert-AegisDefinition $doc $role $owner $local
        Assert-AegisSchedule ($doc.Task.Principals.Principal.LogonType -ceq 'InteractiveToken')
        $context[$role]=$release
        $context.old[$role]=$job
        $context.originals[$role]=$doc
        if ($Switched) {
            $enabled=$folder.GetTask((Get-AegisSupportName $role)).Enabled
            Assert-AegisSchedule ($enabled -or $Reversing)
            $context.new[$role]=Get-AegisSupportJob $folder $role $proof.sid $Hash $context.originals $enabled
        }
    }
    $original=Get-AegisPrivateRecord "$local\AegisMaxBackup\destination.json"
    Assert-AegisSchedule ($original.share -ceq $proof.share -and $original.principal -cne $proof.principal)
    return $context
}

function Invoke-AegisSupportLinux($Context,$Command) {
    Assert-AegisSchedule ($Command -cin 'Check','Switch','Verify','Rollback','CheckRollback')
    $file=ConvertTo-AegisLinuxPath "$PSScriptRoot\support_linux.py"
    $params=@('-d','Ubuntu','--cd','/','-u','stocker-testudo','--exec','/usr/bin/env','-i',
        'HOME=/home/stocker-testudo','LANG=C.UTF-8','PATH=/usr/bin:/bin','XDG_RUNTIME_DIR=/run/user/1002',
        'OPENBLAS_NUM_THREADS=1','OMP_NUM_THREADS=1','/home/stocker-testudo/testudo/release-0a1c5525d/.venv/bin/python',
        '-IB',$file,$env:USERNAME,$Context.build,$Command)
    $ErrorActionPreference='Continue'
    $reply=@(& "$env:SystemRoot\System32\wsl.exe" @params 2>$null)
    $exitCode=$LASTEXITCODE
    $ErrorActionPreference='Stop'
    if ($reply.Count -eq 1 -and $reply[0] -cmatch '^Blocked Linux support transition [0-9]+$') {
        throw $reply[0]
    }
    Assert-AegisSchedule ($exitCode -eq 0 -and $reply.Count -eq 0)
}

function Register-AegisSupportGroup($Context,[bool]$Resume) {
    $cred=$null
    try {
        $present=@($Context.folder.GetTasks(1) | ForEach-Object { $_.Name })
        foreach ($role in 'Check','Display','Watch','Backup') {
            $name=Get-AegisSupportName $role
            if ($name -in $present) {
                Assert-AegisSchedule $Resume
                $job=Get-AegisSupportJob $Context.folder $role $Context.sid $Context.build $Context.originals $false
            } else {
                if (!$cred) {
                    $cred=Get-Credential -UserName "$env:COMPUTERNAME\AegisSvc" -Message 'Enter the existing local AegisSvc password for the Aegis support tasks.'
                    Assert-AegisSchedule ($null -ne $cred)
                }
                $job=Register-AegisSupportJob $Context.scheduler $Context.folder $role $Context.sid $cred $Context.build $Context.originals
            }
            Assert-AegisSchedule ($job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
            $Context.new[$role]=$job
        }
    } finally {
        if ($cred) { $cred.Password.Dispose() }
    }
}

function Test-AegisSupportGroup($Context) {
    $check=$Context.new.Check
    try { $code=Test-AegisQualificationJob $check }
    finally { $check.Enabled=$false }
    if ($code -ne 0) { throw "Support preflight code $code" }
    Assert-AegisSchedule ($check.GetInstances(0).Count -eq 0)
    Invoke-AegisSupportLinux $Context Check
}

function Get-AegisSupportReport($Root,[switch]$Frozen) {
    $path="$Root\AegisMaxWatch\state\report.json"
    Assert-AegisRegular $path $false
    $record=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    if ($Frozen) { return $record }
    $now=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    Assert-AegisSchedule ($record.ready -is [bool] -and $record.ready -and
        $record.checkedAt -le $now -and $record.checkedAt -ge ($now-150000) -and
        $record.lastHeartbeat -le $record.checkedAt -and $record.lastHeartbeat -ge ($now-360000))
    return $record
}

function Get-AegisListener {
    $listeners=@([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object Port -eq 8186)
    if (!$listeners.Count) { return $false }
    Assert-AegisSchedule ($listeners.Count -eq 1 -and $listeners[0].Address.ToString() -ceq '127.0.0.1')
    return $true
}

function Get-AegisListenerInfo {
    Assert-AegisSchedule (Get-AegisListener)
    $socket=Get-NetTCPConnection -State Listen -LocalPort 8186 -LocalAddress 127.0.0.1
    $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($socket.OwningProcess)"
    return @{pid=$process.ProcessId;path=$process.ExecutablePath;started=$process.CreationDate
        arguments=$process.CommandLine;sid=(Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid).Sid}
}

function Assert-AegisListener($Sid,$Job) {
    $info=Get-AegisListenerInfo
    $doc=[xml]$Job.Xml
    $principal=$doc.Task.Principals.Principal.UserId
    if ($principal -notlike 'S-1-*') {
        $principal=[Security.Principal.NTAccount]::new($principal).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $exec=$doc.Task.Actions.Exec
    $owner=Get-AegisLocalRoot
    $role=$Job.Name
    Assert-AegisSchedule ($role -cin 'Aegis-Max-Display','Aegis 5.3 Display' -and
        $doc.Task.RegistrationInfo.URI -ceq ('\'+$role) -and $principal -ceq $Sid -and
        $info.sid -ceq $Sid -and $info.path -ieq "$env:ProgramFiles\nodejs\node.exe" -and
        $exec.Command -ieq "$env:SystemRoot\System32\conhost.exe" -and
        $exec.Arguments.StartsWith('--headless "',[StringComparison]::Ordinal))
    $root=if ($role -ceq 'Aegis 5.3 Display') { 'C:\Users\AegisSvc\AppData\Local' } else { $owner }
    $wd=$exec.WorkingDirectory
    $line=$exec.Arguments
    $mapped=@{Command=$exec.Command;WorkingDirectory=$wd.Replace($root,$owner);Arguments=$line.Replace($root,$owner)}
    $null=Assert-AegisAction $mapped Display $owner
    Assert-AegisSchedule ($mapped.Arguments.Replace($owner,$root) -ceq $line -and
        $mapped.WorkingDirectory.Replace($owner,$root) -ceq $wd -and
        $line.EndsWith('"' + $wd + '\server.mjs"',[StringComparison]::Ordinal))
    # conhost can remove the redundant quotes around arguments with no spaces.
    $node=$line.Substring('--headless '.Length)
    $normalized=[regex]::Replace($node,'"([^"\s]+)"','$1')
    Assert-AegisSchedule ($info.arguments -ceq $node -or $info.arguments -ceq $normalized)
    return $info
}

function Get-AegisDisplayHandle($Id) {
    $process=Get-Process -Id $Id -ErrorAction Stop
    $null=$process.Handle
    return $process
}

function Stop-AegisDetachedDisplay($Job,$Sid) {
    Assert-AegisSchedule (!$Job.Enabled -and $Job.GetInstances(0).Count -eq 0)
    $before=Assert-AegisListener $Sid $Job
    $handle=Get-AegisDisplayHandle $before.pid
    try {
        $after=Assert-AegisListener $Sid $Job
        # Win32_Process reports microseconds. The bound handle uses 100 ns ticks.
        $delta=$after.started.ToUniversalTime().Ticks-$handle.StartTime.ToUniversalTime().Ticks
        Assert-AegisSchedule (!$Job.Enabled -and $Job.GetInstances(0).Count -eq 0 -and
            $before.pid -eq $after.pid -and $handle.Id -eq $after.pid -and
            $before.started -eq $after.started -and [math]::Abs($delta) -lt 10 -and
            $before.arguments -ceq $after.arguments -and !$handle.HasExited)
        $handle.Kill()
        Assert-AegisSchedule ($handle.WaitForExit(10000))
    } finally { $handle.Dispose() }
}

function Stop-AegisSupportGroup($Jobs,$Sid) {
    # Never terminate a publisher, including on rollback.
    Assert-AegisSchedule ($Jobs.Backup.GetInstances(0).Count -eq 0)
    foreach ($role in 'Backup','Watch','Display') {
        $job=$Jobs[$role]
        $job.Enabled=$false
        if ($role -ceq 'Display' -and $job.GetInstances(0).Count) { $job.Stop(0) }
        for ($n=0;$n -lt 60 -and $job.GetInstances(0).Count;$n++) { Start-Sleep -Seconds 1 }
        Assert-AegisSchedule (!$job.Enabled -and $job.GetInstances(0).Count -eq 0)
    }
    for ($n=0;$n -lt 5 -and (Get-AegisListener);$n++) { Start-Sleep -Seconds 1 }
    if (Get-AegisListener) { Stop-AegisDetachedDisplay $Jobs.Display $Sid }
    Assert-AegisSchedule (!(Get-AegisListener))
}

function Start-AegisSupportDisplay($Job,$Sid) {
    $Job.Enabled=$true
    if (!$Job.GetInstances(0).Count) { $null=$Job.Run($null) }
    for ($n=0;$n -lt 30 -and !(Get-AegisListener);$n++) { Start-Sleep -Seconds 1 }
    $null=Assert-AegisListener $Sid $Job
    Assert-AegisSchedule ($Job.Enabled -and $Job.GetInstances(0).Count -le 1)
}

function Restore-AegisOriginalJobs($Context) {
    foreach ($role in $Context.roles) {
        Assert-AegisSchedule (!$Context.new[$role].Enabled -and $Context.new[$role].GetInstances(0).Count -eq 0)
    }
    $Context.probe.Enabled=$true
    $Context.old.Backup.Enabled=$true
    $Context.old.Watch.Enabled=$true
    Start-AegisSupportDisplay $Context.old.Display $Context.owner
}

function Undo-AegisSupportSwitch($Context,[bool]$Linux,[bool]$Started) {
    if ($Linux) { Invoke-AegisSupportLinux $Context CheckRollback }
    if ($Started) {
        Stop-AegisSupportGroup $Context.new $Context.sid
        Copy-AegisStoppedQueue $Context.service $Context.local
        Copy-AegisSupportRecords $Context.service $Context.local
    }
    if ($Linux) { Invoke-AegisSupportLinux $Context Rollback }
    Invoke-AegisSupportLinux $Context Check
    Restore-AegisOriginalJobs $Context
}

function Get-AegisBackupLock($Root) {
    $path="$Root\AegisMaxBackup\operation.lock"
    if (Test-Path -LiteralPath $path) { Assert-AegisRegular $path $false }
    return [IO.File]::Open($path,'OpenOrCreate','ReadWrite','None')
}

function Switch-AegisSupportGroup($Context) {
    Assert-AegisSupportWindow ([datetime]::Now) $false
    $report=Get-AegisSupportReport $Context.local
    $null=Assert-AegisListener $Context.owner $Context.old.Display
    $lock=Get-AegisBackupLock $Context.local
    $linux=$false
    $started=$false
    try {
        try {
            Stop-AegisSupportGroup $Context.old $Context.owner
            Copy-AegisSupportRecords $Context.local $Context.service
            Copy-AegisStoppedQueue $Context.local $Context.service
            Invoke-AegisSupportLinux $Context Switch
            $linux=$true
            $started=$true
            Start-AegisSupportDisplay $Context.new.Display $Context.sid
            $prior=(Get-AegisSupportReport $Context.service -Frozen).checkedAt
            $watch=$Context.new.Watch
            $watch.Enabled=$true
            if (!$watch.GetInstances(0).Count) { $null=$watch.Run($null) }
            for ($n=0;$n -lt 90;$n++) {
                Start-Sleep -Seconds 1
                $next=Get-AegisSupportReport $Context.service -Frozen
                if ($next.checkedAt -gt $prior -and $next.ready) { break }
            }
            $next=Get-AegisSupportReport $Context.service
            Assert-AegisSchedule ($next.checkedAt -gt $prior -and $next.lastHeartbeat -ge $report.lastHeartbeat)
            Invoke-AegisSupportLinux $Context Verify
            Assert-AegisSupportWindow ([datetime]::Now) $false
            $Context.new.Backup.Enabled=$true
            foreach ($role in $Context.roles) {
                $null=Get-AegisSupportJob $Context.folder $role $Context.sid $Context.build $Context.originals $true
            }
            Assert-AegisSchedule ($Context.new.Backup.NextRunTime -gt [datetime]::Now)
            $Context.probe.Enabled=$false
        } catch {
            Undo-AegisSupportSwitch $Context $linux $started
            throw
        }
    } finally { $lock.Dispose() }
}

function Invoke-AegisSupportBackup($Context) {
    Assert-AegisSupportWindow ([datetime]::Now) $true
    Invoke-AegisSupportLinux $Context Verify
    $job=$Context.new.Backup
    $base="$($Context.service)\AegisMaxBackup"
    Assert-AegisSchedule ($job.State -eq 3 -and $job.GetInstances(0).Count -eq 0)
    $old=[IO.File]::ReadAllText("$base\status.json")|ConvertFrom-Json
    $before=$job.LastRunTime
    $start=[DateTimeOffset]::UtcNow.AddSeconds(-2)
    $null=$job.Run($null)
    do {
        Start-Sleep -Seconds 5
        Assert-AegisSchedule ([DateTimeOffset]::UtcNow -lt $start.AddMinutes(46))
    } while ($job.State -in 2,4 -or ($job.LastRunTime -le $before -and [DateTimeOffset]::UtcNow -lt $start.AddSeconds(30)))
    Assert-AegisSchedule ($job.LastRunTime -gt $before -and $job.LastTaskResult -eq 0 -and $job.State -eq 3)
    $fresh=[IO.File]::ReadAllText("$base\status.json")|ConvertFrom-Json
    Assert-AegisSchedule ((!$old.PSObject.Properties['name'] -or $fresh.name -cne $old.name) -and
        [DateTimeOffset]::Parse($fresh.utc) -ge $start -and
        $fresh.status -ceq 'verified' -and $fresh.split.status -ceq 'verified' -and
        $fresh.split.recovery_hold -and !$fresh.split.trading_enabled -and !$fresh.trading_enabled)
    Invoke-AegisSupportLinux $Context Verify
}

function Invoke-AegisSupportInstall($Command,$Hash,[bool]$Confirmed) {
    Assert-AegisSchedule ($Command -cin 'Install','Resume','Verify','Backup','Rollback')
    $active=$Command -cin 'Verify','Backup','Rollback'
    $c=Get-AegisSupportContext $Hash $active ($Command -ceq 'Rollback')
    if ($active) {
        if ($Command -ceq 'Rollback') {
            Assert-AegisSupportWindow ([datetime]::Now) $false
            $lock=Get-AegisBackupLock $c.service
            try { Undo-AegisSupportSwitch $c $true $true } finally { $lock.Dispose() }
        } elseif ($Command -ceq 'Backup') { Invoke-AegisSupportBackup $c }
        else {
            Invoke-AegisSupportLinux $c Verify
            $null=Assert-AegisListener $c.sid $c.new.Display
            $report=Get-AegisSupportReport $c.service
            $previous=[IO.File]::ReadAllText("$($c.local)\AegisMaxWatch\state\report.json")|ConvertFrom-Json
            Assert-AegisSchedule ($report.lastHeartbeat -gt $previous.lastHeartbeat)
        }
        return
    }
    Assert-AegisSchedule ($Confirmed -and $c.probe.Enabled)
    Assert-AegisSupportWindow ([datetime]::Now) $false
    $journal="$($c.evidence)\prepared.json"
    if ($Command -ceq 'Install') {
        New-AegisPrivateDirectory $c.evidence
        Assert-AegisSchedule (!(Test-Path -LiteralPath $journal))
        foreach ($role in $c.roles) {
            $null=New-AegisSupportDefinition $c.scheduler $role $c.sid $Hash $c.originals
            Write-AegisSupportData "$($c.evidence)\$role.xml" ([Text.Encoding]::UTF8.GetBytes($c.originals[$role].OuterXml))
        }
        $lock=Get-AegisBackupLock $c.local
        try { Initialize-AegisSupportStorage $c } finally { $lock.Dispose() }
        Write-AegisLocal $journal @{build=$Hash;owner=$c.owner;service=$c.sid}
    } else {
        $saved=Get-AegisPrivateRecord $journal
        Assert-AegisSchedule ($saved.build -ceq $Hash -and $saved.owner -ceq $c.owner -and $saved.service -ceq $c.sid)
        # A prior staged attempt may have waited for its local prompt.
        foreach ($file in 'view.json','health.json') {
            $leaf="AegisMax\state\$file"
            Copy-AegisSupportData "$($c.local)\$leaf" "$($c.service)\$leaf" -Refresh
        }
    }
    Assert-AegisStagedFiles $c
    Invoke-AegisSupportLinux $c Check
    Register-AegisSupportGroup $c ($Command -ceq 'Resume')
    Test-AegisSupportGroup $c
    Switch-AegisSupportGroup $c
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-AegisSupportInstall $Step $Build ([bool]$NasConfirmed)
}
