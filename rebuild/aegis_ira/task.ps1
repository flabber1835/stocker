#requires -Version 5.1
# One operator-initiated read. Do not modify any existing task.

function Get-RothObservationArguments($Tag) {
    Assert-AegisTransport ($Tag -is [string] -and $Tag -cmatch '\A[0-9a-f]{32}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth56\worker.ps1" -RunTag '+$Tag
}

function New-RothObservationDefinition($Scheduler,$Check) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Aegis 5.6 Roth Observe $($Check.build) $($Check.run)"
    $def.Principal.UserId=$Check.sid
    $def.Principal.LogonType=1
    $def.Principal.RunLevel=0
    $def.Settings.Enabled=$false
    $def.Settings.AllowDemandStart=$true
    $def.Settings.MultipleInstances=2
    $def.Settings.StartWhenAvailable=$false
    $def.Settings.DisallowStartIfOnBatteries=$true
    $def.Settings.StopIfGoingOnBatteries=$true
    $def.Settings.ExecutionTimeLimit='PT40M'
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory='C:\ProgramData\AegisMaxRoth56'
    $action.Arguments=Get-RothObservationArguments $Check.run
    return $def
}

function Assert-RothObservationDefinition($Def,$Check,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Aegis 5.6 Roth Observe $($Check.build) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and $Def.Principal.RunLevel -eq 0 -and
        !$Def.Principal.GroupId -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and $s.DisallowStartIfOnBatteries -and $s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and
        [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 2400 -and
        $Def.Triggers.Count -eq 0 -and $Def.Actions.Count -eq 1)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth56' -and
        $action.Arguments.Equals((Get-RothObservationArguments $Check.run),[StringComparison]::Ordinal))
}

function Get-RothObservationJob($Folder,$Check) {
    $job=$Folder.GetTask('Aegis 5.6 Roth Observe')
    Assert-AegisTransport ($job.Path -ceq '\Aegis 5.6 Roth Observe')
    Assert-RothObservationDefinition $job.Definition $Check $job.Enabled
    return $job
}

function Start-RothObservationJob($Folder,$Check,$Progress) {
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    $job=Get-RothObservationJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
    $job.Enabled=$true
    $job=Get-RothObservationJob $Folder $Check
    Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and $job.GetInstances(0).Count -eq 0)
    $prior=$job.LastRunTime
    $start=[datetime]::Now.AddSeconds(-2)
    $elapsed=[Diagnostics.Stopwatch]::StartNew()
    $Progress.attempted=$true
    $null=$job.Run($null)
    do {
        Start-Sleep -Seconds 2
        Assert-AegisTransport ($elapsed.Elapsed.TotalSeconds -lt 2400)
    } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $elapsed.Elapsed.TotalSeconds)
    $job=Get-RothObservationJob $Folder $Check
    Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and $job.GetInstances(0).Count -eq 0 -and
        $job.LastRunTime -gt $prior -and $job.LastRunTime -ge $start -and $job.LastRunTime -le [datetime]::Now)
    $Progress.stamp=$job.LastRunTime
    $Progress.code=$job.LastTaskResult
    if ($Progress.code -is [int] -and ($Progress.code -eq 56 -or ($Progress.code -gt 56000 -and $Progress.code -lt 57000))) {
        $Check.failure=$Progress.code
    }
    Assert-AegisTransport ($Progress.code -is [int] -and $Progress.code -eq 0)
}

function Invoke-RothObservationTask($Scheduler,$Check) {
    $folder=$Scheduler.GetFolder('\')
    $name='Aegis 5.6 Roth Observe'
    Assert-AegisTransport (@($folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    $def=New-RothObservationDefinition $Scheduler $Check
    Assert-RothObservationDefinition $def $Check $false
    $account="$env:COMPUTERNAME\AegisSvc"
    $cred=Get-Credential -UserName $account -Message 'Existing local AegisSvc password for one held Roth read. No trade or account change.'
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ieq $account -and $cred.Password.Length -gt 0)
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
        # Create only, omit the principal ACE and ignore registration triggers.
        $null=$folder.RegisterTaskDefinition($name,$def,(2 -bor 16 -bor 32),$account,
            $cred.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    } finally { if ($cred) { $cred.Password.Dispose() } }
    $progress=@{attempted=$false;stamp=$null;code=$null}
    try {
        $job=Get-RothObservationJob $folder $Check
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
        return Invoke-RothObservationRequest $folder $Check $progress
    } finally {
        # Never disable a replacement or delete a task whose exit is uncertain.
        $job=Get-RothObservationJob $folder $Check
        if ($job.Enabled) { $job.Enabled=$false }
        $job=Get-RothObservationJob $folder $Check
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and $job.GetInstances(0).Count -eq 0 -and
            (!$progress.attempted -or ($progress.stamp -and $job.LastRunTime -eq $progress.stamp -and
                $job.LastTaskResult -eq $progress.code)))
        $folder.DeleteTask($name,0)
        Assert-AegisTransport (@($folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
    }
}
