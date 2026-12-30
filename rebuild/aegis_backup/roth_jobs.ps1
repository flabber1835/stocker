#requires -Version 5.1
# Run from the verified installer only. Neither task launches a broker client.
function Get-AegisRothArguments($Role) {
    Assert-AegisTransport ($Role -cin 'Initialize','Engine')
    return '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth54\roth_worker.ps1" -Step '+$Role
}

function New-AegisRothDefinition($Scheduler,$Role,$Proof) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Aegis Roth cold host 5.4 $Role $($Proof.build)"
    $def.Principal.UserId=$Proof.sid
    $def.Principal.LogonType=1
    $def.Principal.RunLevel=0
    $settings=$def.Settings
    $settings.Enabled=$false
    $settings.AllowDemandStart=$true
    $settings.MultipleInstances=2
    $settings.StartWhenAvailable=$false
    $settings.DisallowStartIfOnBatteries=($Role -ceq 'Initialize')
    $settings.StopIfGoingOnBatteries=$false
    $settings.ExecutionTimeLimit='PT1H'
    if ($Role -ceq 'Engine') {
        $settings.ExecutionTimeLimit='PT0S'
        $null=$def.Triggers.Create(8)
        $retry=$def.Triggers.Create(1)
        $retry.StartBoundary='2026-12-29T00:00:00'
        $retry.Repetition.Interval='PT2M'
    }
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory='C:\ProgramData\AegisMaxRoth54'
    $action.Arguments=Get-AegisRothArguments $Role
    return $def
}

function Assert-AegisRothDefinition($Def,$Role,$Proof,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $settings=$Def.Settings
    $initial=$Role -ceq 'Initialize'
    $seconds=if ($initial) { 3600 } else { 0 }
    Assert-AegisTransport ($Proof.sid -cmatch '\AS-1-5-21-(?:\d+-){3}\d+\z' -and
        $Proof.build -cmatch '\A[a-f0-9]{40}\z' -and $user -ceq $Proof.sid -and
        $Def.RegistrationInfo.Description -ceq "Aegis Roth cold host 5.4 $Role $($Proof.build)" -and
        $Def.Principal.LogonType -eq 1 -and $Def.Principal.RunLevel -eq 0 -and !$Def.Principal.GroupId -and
        $settings.Enabled -eq $Enabled -and $settings.AllowDemandStart -and $settings.MultipleInstances -eq 2 -and
        $settings.DisallowStartIfOnBatteries -eq $initial -and !$settings.StopIfGoingOnBatteries -and
        !$settings.StartWhenAvailable -and !$settings.RunOnlyIfIdle -and !$settings.RunOnlyIfNetworkAvailable -and
        $settings.RestartCount -eq 0 -and !$settings.DeleteExpiredTaskAfter -and
        [Xml.XmlConvert]::ToTimeSpan($settings.ExecutionTimeLimit).TotalSeconds -eq $seconds -and $Def.Actions.Count -eq 1)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth54' -and
        $action.Arguments -ceq (Get-AegisRothArguments $Role))
    if ($initial) {
        Assert-AegisTransport ($Def.Triggers.Count -eq 0)
        return
    }
    Assert-AegisTransport ($Def.Triggers.Count -eq 2)
    $seen=@{}
    foreach ($i in 1,2) {
        $t=$Def.Triggers.Item($i)
        Assert-AegisTransport ($t.Enabled -and !$t.EndBoundary -and !$t.Repetition.Duration -and
            !$t.Repetition.StopAtDurationEnd -and !$t.ExecutionTimeLimit -and !$seen.ContainsKey($t.Type))
        $seen[$t.Type]=$true
        if ($t.Type -eq 8) {
            Assert-AegisTransport (!$t.Delay -and !$t.StartBoundary -and !$t.Repetition.Interval)
        } else {
            Assert-AegisTransport ($t.Type -eq 1 -and !$t.RandomDelay -and
                $t.StartBoundary -ceq '2026-12-29T00:00:00' -and $t.Repetition.Interval -ceq 'PT2M')
        }
    }
}

function Get-AegisRothJob($Folder,$Role,$Proof,[bool]$Enabled) {
    $name="Aegis 5.4 Roth $Role"
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq "\$name" -and $job.Enabled -eq $Enabled)
    Assert-AegisRothDefinition $job.Definition $Role $Proof $Enabled
    return $job
}

function Register-AegisRothJobs($Scheduler,$Folder,$Proof) {
    $account="$env:COMPUTERNAME\AegisSvc"
    $cred=Get-Credential -UserName $account -Message 'Existing local AegisSvc password for the held Roth startup jobs'
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ieq $account -and $cred.Password.Length -gt 0)
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Proof.sid
        foreach ($role in 'Initialize','Engine') {
            $name="Aegis 5.4 Roth $role"
            $def=New-AegisRothDefinition $Scheduler $role $Proof
            Assert-AegisRothDefinition $def $role $Proof $false
            # Create only, no principal ACE, ignore registration triggers.
            $null=$Folder.RegisterTaskDefinition($name,$def,(2 -bor 16 -bor 32),$account,
                $cred.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
            $job=Get-AegisRothJob $Folder $role $Proof $false
            Assert-AegisTransport ($job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
        }
    } finally { if ($cred) { $cred.Password.Dispose() } }
}

function Start-AegisRothInitialization($Folder,$Proof) {
    $job=Get-AegisRothJob $Folder Initialize $Proof $false
    $other=Get-AegisRothJob $Folder Engine $Proof $false
    Assert-AegisTransport ($job.GetInstances(0).Count -eq 0 -and $other.GetInstances(0).Count -eq 0)
    $previous=$job.LastRunTime
    $start=[datetime]::Now.AddSeconds(-2)
    $elapsed=[Diagnostics.Stopwatch]::StartNew()
    try {
        $job.Enabled=$true
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 3
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $previous) $elapsed.Elapsed.TotalSeconds)
        $job=Get-AegisRothJob $Folder Initialize $Proof $true
        Assert-AegisTransport ($job.LastRunTime -ge $start -and $job.LastRunTime -gt $previous -and
            $job.State -eq 3 -and $job.GetInstances(0).Count -eq 0)
        if ($job.LastTaskResult -ne 0) { throw "Roth initialization code $($job.LastTaskResult)" }
    } finally { $job.Enabled=$false }
    $null=Get-AegisRothJob $Folder Initialize $Proof $false
}
