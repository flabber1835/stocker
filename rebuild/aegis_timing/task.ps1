#requires -Version 5.1
# One demand-only, non-administrator job. No update, startup, retry or Opening path.
function Get-RothTimingTaskName { return 'Aegis 5.29 Roth Directory' }
function Get-RothTimingProgram { return 'C:\ProgramData\AegisMaxRoth529' }
function Get-RothTimingPrivateRoot { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth529' }

function Get-RothTimingArguments($Check) {
    Assert-AegisTransport ($Check.pin -is [string] -and $Check.pin -cmatch '\A[a-f0-9]{64}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "'+(Get-RothTimingProgram)+'\worker.ps1" -TimingPin '+$Check.pin
}

function Assert-RothTimingAbsent($Folder) {
    $label=Get-RothTimingTaskName
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object Name -eq $label).Count -eq 0)
}

function New-RothTimingDefinition($Scheduler,$Check) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Held Roth directory comparison $($Check.build) $($Check.run)"
    $def.Principal.UserId=$Check.sid
    $def.Principal.LogonType=1
    $def.Principal.RunLevel=0
    $s=$def.Settings
    $s.Enabled=$false
    $s.AllowDemandStart=$true
    $s.MultipleInstances=2
    $s.StartWhenAvailable=$false
    $s.DisallowStartIfOnBatteries=$false
    $s.StopIfGoingOnBatteries=$false
    $s.ExecutionTimeLimit='PT1M40S'
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory=Get-RothTimingProgram
    $action.Arguments=Get-RothTimingArguments $Check
    return $def
}

function Assert-RothTimingDefinition($Def,$Check,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Held Roth directory comparison $($Check.build) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Triggers.Count -eq 0 -and
        $Def.Actions.Count -eq 1 -and [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 100)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq (Get-RothTimingProgram) -and
        $action.Arguments.Equals((Get-RothTimingArguments $Check),[StringComparison]::Ordinal))
}

function Get-RothTimingJob($Folder,$Check) {
    $name=Get-RothTimingTaskName
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$name))
    Assert-RothTimingDefinition $job.Definition $Check $job.Enabled
    return $job
}

function Register-RothTimingJob($Scheduler,$Folder,$Check,$Credential) {
    $user="$env:COMPUTERNAME\AegisSvc"
    Assert-AegisTransport ($Credential -and $Credential.UserName -ieq $user -and $Credential.Password.Length -gt 0)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    Assert-RothTimingAbsent $Folder
    $def=New-RothTimingDefinition $Scheduler $Check
    Assert-RothTimingDefinition $def $Check $false
    $null=$Folder.RegisterTaskDefinition((Get-RothTimingTaskName),$def,(2 -bor 16 -bor 32),
        $user,$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job=Get-RothTimingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $Check.registered=$true
    $Check.retireTime=$job.LastRunTime
    $Check.retireResult=$job.LastTaskResult
}

function Assert-RothTimingWindow([long]$Now,[long]$Margin) {
    # December 31 after the independent close, ending at midnight Pacific.
    $from=[datetimeoffset]::Parse('2026-12-31T21:47:00Z').ToUnixTimeMilliseconds()
    $close=[datetimeoffset]::Parse('2027-01-01T08:00:00Z').ToUnixTimeMilliseconds()
    Assert-AegisTransport ($Margin -ge 0 -and $Now -ge $from -and $Now+$Margin -lt $close)
}

function Test-RothTimingSlot($Folder,$Check,$Session,[long]$Now,[long]$Minimum) {
    if (!(Test-RothFundingInterval $Session $Now $Minimum)) { return $false }
    $build='698a09879769dff2d45e26c62bd887c09c031582'
    foreach ($role in 'Market','Backup') {
        $job=Get-RothSupportJob $Folder $role $Check.sid $build $true
        Assert-AegisTransport ($job.State -in 2,3,4)
        $next=[datetimeoffset]::new($job.NextRunTime.ToUniversalTime()).ToUnixTimeMilliseconds()
        if ($job.State -ne 3 -or $job.GetInstances(0).Count -or $next-$Now -lt $Minimum) { return $false }
    }
    return $true
}

function Wait-RothTimingSlot($Folder,$Check) {
    $watch=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        # The initial wait is read-only and precedes the full owner verification.
        $session=if ($Check.ContainsKey('observer')) { Get-RothOpsJob $Folder $Check.observer $true }
            else { $Folder.GetTask((Get-RothReaderName session)) }
        $now=Get-RothReaderClock
        Assert-RothTimingWindow $now 145000
        Assert-AegisTransport ($watch.Elapsed.TotalSeconds -lt 360)
        if (Test-RothTimingSlot $Folder $Check $session $now 145000) { return }
        Assert-AegisTransport ($session.State -ne 3 -or $session.LastTaskResult -eq 0)
        Start-Sleep -Seconds 2
    }
}

function Assert-RothTimingLaunch($Folder,$Check,[switch]$BeforeStage) {
    $session=Get-RothOpsJob $Folder $Check.observer $true
    $now=Get-RothReaderClock
    $minimum=if ($BeforeStage) { 130000 } else { 120000 }
    Assert-RothTimingWindow $now $minimum
    Assert-RothFundingAbsent $Folder
    Assert-AegisTransport ($Check.sessionTime -eq $session.LastRunTime -and
        (Test-RothTimingSlot $Folder $Check $session $now $minimum))
}

function Start-RothTimingJob($Folder,$Check) {
    Assert-AegisTransport (!$Check.ContainsKey('started'))
    $job=Get-RothTimingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $prior=$job.LastRunTime
    Assert-AegisTransport ($prior -eq $Check.retireTime -and $job.LastTaskResult -eq $Check.retireResult)
    try {
        $job.Enabled=$true
        $job=Get-RothTimingJob $Folder $Check
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.LastRunTime -eq $prior)
        Assert-RothTimingLaunch $Folder $Check
        $Check.started=Get-RothReaderClock
        Assert-RothTimingWindow $Check.started 120000
        $watch=[Diagnostics.Stopwatch]::StartNew()
        # Until a fresh, completed run is established, an uncertain launch stays disabled for review.
        $Check.Remove('retireTime')
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 1
            $job=Get-RothTimingJob $Folder $Check
            Assert-AegisTransport ($job.Enabled -and $watch.Elapsed.TotalSeconds -lt 110)
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $watch.Elapsed.TotalSeconds)
        $Check.stamp=$job.LastRunTime
        $when=[datetimeoffset]::new($Check.stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $Check.stamp -gt $prior -and $when -ge $Check.started-2000 -and $when -le (Get-RothReaderClock) -and
            $job.LastTaskResult -in 0,529) # Only the two known worker exits.
        $Check.retireTime=$Check.stamp
        $Check.retireResult=$job.LastTaskResult
        Assert-AegisTransport ($job.LastTaskResult -eq 0)
    } finally {
        # Never stop a running worker or modify an unrecognized replacement.
        $job=Get-RothTimingJob $Folder $Check
        if ($job.Enabled) { $job.Enabled=$false }
        $job=Get-RothTimingJob $Folder $Check
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    }
}

function Remove-RothTimingJob($Folder,$Check) {
    $job=Get-RothTimingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count -and
        $Check.ContainsKey('retireTime') -and $job.LastRunTime -eq $Check.retireTime -and
        $job.LastTaskResult -eq $Check.retireResult)
    $Folder.DeleteTask((Get-RothTimingTaskName),0)
    Assert-RothTimingAbsent $Folder
}
