#requires -Version 5.1
# One demand-only, non-administrator job. No update, startup, retry or Opening path.
function Get-RothFundingTaskName { return 'Aegis 5.20 Roth Funding' }
function Get-RothFundingProgram { return 'C:\ProgramData\AegisMaxRoth520' }

function Get-RothFundingArguments($Check) {
    Assert-AegisTransport ($Check.pin -is [string] -and $Check.pin -cmatch '\A[a-f0-9]{64}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "'+(Get-RothFundingProgram)+'\worker.ps1" -FundingPin '+$Check.pin
}

function Assert-RothFundingAbsent($Folder) {
    $label=Get-RothFundingTaskName
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object Name -eq $label).Count -eq 0)
}

function New-RothFundingDefinition($Scheduler,$Check) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Held Roth funding $($Check.build) $($Check.run)"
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
    $s.ExecutionTimeLimit='PT3M30S'
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory=Get-RothFundingProgram
    $action.Arguments=Get-RothFundingArguments $Check
    return $def
}

function Assert-RothFundingDefinition($Def,$Check,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Held Roth funding $($Check.build) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Triggers.Count -eq 0 -and
        $Def.Actions.Count -eq 1 -and [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 210)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq (Get-RothFundingProgram) -and
        $action.Arguments.Equals((Get-RothFundingArguments $Check),[StringComparison]::Ordinal))
}

function Get-RothFundingJob($Folder,$Check) {
    $name=Get-RothFundingTaskName
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$name))
    Assert-RothFundingDefinition $job.Definition $Check $job.Enabled
    return $job
}

function Register-RothFundingJob($Scheduler,$Folder,$Check,$Credential) {
    $user="$env:COMPUTERNAME\AegisSvc"
    Assert-AegisTransport ($Credential -and $Credential.UserName -ieq $user -and $Credential.Password.Length -gt 0)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    Assert-RothFundingAbsent $Folder
    $def=New-RothFundingDefinition $Scheduler $Check
    Assert-RothFundingDefinition $def $Check $false
    $null=$Folder.RegisterTaskDefinition((Get-RothFundingTaskName),$def,(2 -bor 16 -bor 32),
        $user,$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job=Get-RothFundingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
}

function Test-RothFundingInterval($Session,[long]$Now,[long]$Minimum) {
    Assert-AegisTransport ($Session.Enabled -and $Session.State -in 2,3,4)
    $scheduled=$Session.NextRunTime
    $stamp=$Session.LastRunTime
    if ($Session.State -ne 3 -or $Session.GetInstances(0).Count -or $Session.LastTaskResult -ne 0) { return $false }
    $next=[datetimeoffset]::new($scheduled.ToUniversalTime()).ToUnixTimeMilliseconds()
    $last=[datetimeoffset]::new($stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
    # A new NextRunTime can be visible before the new Session starts.
    return $next-$Now -ge $Minimum -and $next-$Now -le 301000 -and
        $last -ge $next-300000 -and $last -le $Now -and
        $Session.Enabled -and $Session.State -eq 3 -and !$Session.GetInstances(0).Count -and
        $Session.LastTaskResult -eq 0 -and $Session.LastRunTime -eq $stamp -and $Session.NextRunTime -eq $scheduled
}

function Assert-RothFundingLaunch($Folder,$Check,[switch]$BeforeStage) {
    $publication=Assert-FundingCustody $Check.service $Check.sid $Check.proof568
    Assert-AegisTransport ($publication -ceq $Check.publication)
    Assert-FundingWriters $Folder $Check.sid $Check.service $publication -ReserveRun
    $session=Get-RothOpsJob $Folder $Check.observer $true
    $now=Get-RothReaderClock
    $start=Get-RothAlertStart $Check.next
    $minimum=if ($BeforeStage) { 235000 } else { 225000 }
    Assert-AegisTransport ($Check.confirmed -le $now -and $now-$Check.confirmed+$minimum -lt 300000 -and
        ($now+$minimum -lt $start-120000 -or
            ($Check.confirmed -ge $start -and $now+$minimum -lt $start+780000)) -and
        $Check.sessionTime -eq $session.LastRunTime -and
        (Test-RothFundingInterval $session $now $minimum))
}

function Start-RothFundingJob($Folder,$Check) {
    Assert-AegisTransport (!$Check.ContainsKey('started'))
    $job=Get-RothFundingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $prior=$job.LastRunTime
    try {
        $job.Enabled=$true
        $job=Get-RothFundingJob $Folder $Check
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.LastRunTime -eq $prior)
        Assert-RothFundingLaunch $Folder $Check
        $Check.started=Get-RothReaderClock
        $watch=[Diagnostics.Stopwatch]::StartNew()
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 1
            $job=Get-RothFundingJob $Folder $Check
            Assert-AegisTransport ($job.Enabled -and $watch.Elapsed.TotalSeconds -lt 220)
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $watch.Elapsed.TotalSeconds)
        $Check.stamp=$job.LastRunTime
        $when=[datetimeoffset]::new($Check.stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $Check.stamp -gt $prior -and $when -ge $Check.started-2000 -and $when -le (Get-RothReaderClock) -and
            $job.LastTaskResult -eq 0)
    } finally {
        # Never stop a running worker or modify an unrecognized replacement.
        $job=Get-RothFundingJob $Folder $Check
        if ($job.Enabled) { $job.Enabled=$false }
        $job=Get-RothFundingJob $Folder $Check
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    }
}

function Remove-RothFundingJob($Folder,$Check) {
    $job=Get-RothFundingJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count -and
        $job.LastRunTime -eq $Check.stamp -and $job.LastTaskResult -eq 0)
    $Folder.DeleteTask((Get-RothFundingTaskName),0)
    Assert-RothFundingAbsent $Folder
}
