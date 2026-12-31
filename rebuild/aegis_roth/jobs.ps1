#requires -Version 5.1
# Dot-source after service_account.ps1. Only the installer may enable a job.
function Get-RothSupportZone { return [TimeZoneInfo]::Local.Id }

function Get-RothSupportSchedule($Role,$Sid,$BuildId) {
    Assert-AegisTransport ($Role -is [string] -and $Role -cin 'Display','Observe','Market','Backup','Drill' -and
        $Sid -is [string] -and $Sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $BuildId -is [string] -and $BuildId -cmatch '\A[a-f0-9]{40}\z')
    $plan=@{limit='PT50M';retry='';times=@()}
    switch ($Role) {
        Display { $plan.limit='PT0S'; $plan.retry='PT2M' }
        Observe { $plan.limit='PT1M30S'; $plan.retry='PT1M' }
        Market { $plan.times=@('10:47','11:20','13:47','14:20','16:20','18:20','20:20') }
        Backup { $plan.times=@('08:20','17:10') }
    }
    return $plan
}

function Get-RothSupportArguments($Role) {
    return '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth55\worker.ps1" -Role '+$Role
}

function New-RothSupportDefinition($Scheduler,$Role,$Sid,$BuildId) {
    $plan=Get-RothSupportSchedule $Role $Sid $BuildId
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Aegis 5.5 Roth $Role $BuildId"
    $def.Principal.UserId=$Sid
    $def.Principal.LogonType=1
    $def.Principal.RunLevel=0
    $settings=$def.Settings
    $settings.Enabled=$false
    $settings.AllowDemandStart=$true
    $settings.MultipleInstances=2
    $settings.StartWhenAvailable=$false
    $settings.DisallowStartIfOnBatteries=$false
    $settings.StopIfGoingOnBatteries=$false
    $settings.ExecutionTimeLimit=$plan.limit
    if ($plan.retry) {
        $null=$def.Triggers.Create(8)
        $timer=$def.Triggers.Create(1)
        $timer.StartBoundary='2026-12-29T00:00:00'
        $timer.Repetition.Interval=$plan.retry
    }
    foreach ($time in $plan.times) {
        $weekly=$def.Triggers.Create(3)
        $weekly.StartBoundary='2026-12-29T'+$time+':00'
        $weekly.WeeksInterval=1
        $weekly.DaysOfWeek=62 # Monday through Friday
    }
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory='C:\ProgramData\AegisMaxRoth55'
    $action.Arguments=Get-RothSupportArguments $Role
    return $def
}

function Assert-RothSupportDefinition($Def,$Role,$Sid,$BuildId,[bool]$Enabled) {
    $plan=Get-RothSupportSchedule $Role $Sid $BuildId
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $settings=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Aegis 5.5 Roth $Role $BuildId" -and
        $user -ceq $Sid -and $Def.Principal.LogonType -eq 1 -and $Def.Principal.RunLevel -eq 0 -and
        !$Def.Principal.GroupId -and $settings.Enabled -eq $Enabled -and
        $settings.AllowDemandStart -and $settings.MultipleInstances -eq 2 -and
        !$settings.DisallowStartIfOnBatteries -and !$settings.StopIfGoingOnBatteries -and
        !$settings.StartWhenAvailable -and !$settings.RunOnlyIfIdle -and !$settings.RunOnlyIfNetworkAvailable -and
        $settings.RestartCount -eq 0 -and !$settings.DeleteExpiredTaskAfter -and
        [Xml.XmlConvert]::ToTimeSpan($settings.ExecutionTimeLimit) -eq [Xml.XmlConvert]::ToTimeSpan($plan.limit) -and
        $Def.Actions.Count -eq 1)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth55' -and
        $action.Arguments -ceq (Get-RothSupportArguments $Role))

    # Task Scheduler may reorder triggers. Match every expected slot exactly once.
    $count=if ($plan.retry) { 2 } else { $plan.times.Count }
    Assert-AegisTransport ($Def.Triggers.Count -eq $count)
    $seen=@{}
    for ($i=1;$i -le $count;$i++) {
        $trigger=$Def.Triggers.Item($i)
        Assert-AegisTransport ($trigger.Enabled -and !$trigger.EndBoundary -and !$trigger.ExecutionTimeLimit -and
            !$trigger.Repetition.Duration -and !$trigger.Repetition.StopAtDurationEnd)
        if ($plan.retry) {
            Assert-AegisTransport (!$seen.ContainsKey($trigger.Type))
            $seen[$trigger.Type]=$true
            if ($trigger.Type -eq 8) {
                Assert-AegisTransport (!$trigger.Delay -and !$trigger.StartBoundary -and !$trigger.Repetition.Interval)
            } else {
                Assert-AegisTransport ($trigger.Type -eq 1 -and !$trigger.RandomDelay -and
                    $trigger.StartBoundary -ceq '2026-12-29T00:00:00' -and $trigger.Repetition.Interval -ceq $plan.retry)
            }
        } else {
            $start=$trigger.StartBoundary
            Assert-AegisTransport ($trigger.Type -eq 3 -and !$trigger.RandomDelay -and !$trigger.Repetition.Interval -and
                $trigger.WeeksInterval -eq 1 -and $trigger.DaysOfWeek -eq 62 -and
                $start -cmatch '\A2026-12-29T\d\d:\d\d:00\z' -and $start.Substring(11,5) -cin $plan.times -and
                !$seen.ContainsKey($start))
            $seen[$start]=$true
        }
    }
}

function Get-RothSupportJob($Folder,$Role,$Sid,$BuildId,[bool]$Enabled) {
    $null=Get-RothSupportSchedule $Role $Sid $BuildId
    $name="Aegis 5.5 Roth $Role"
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq "\$name" -and $job.Enabled -eq $Enabled)
    Assert-RothSupportDefinition $job.Definition $Role $Sid $BuildId $Enabled
    return $job
}

function Register-RothSupportJobs($Scheduler,$Folder,$Sid,$BuildId) {
    Assert-AegisTransport ((Get-RothSupportZone) -ceq 'Pacific Standard Time')
    $definitions=[ordered]@{}
    foreach ($role in 'Display','Observe','Market','Backup','Drill') {
        $def=New-RothSupportDefinition $Scheduler $role $Sid $BuildId
        Assert-RothSupportDefinition $def $role $Sid $BuildId $false
        $definitions[$role]=$def
    }
    $names=$definitions.Keys | ForEach-Object { "Aegis 5.5 Roth $_" }
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object { $_.Name -in $names }).Count -eq 0)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Sid
    $account="$env:COMPUTERNAME\AegisSvc"
    $cred=Get-Credential -UserName $account -Message 'Existing local AegisSvc password for held Roth support'
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ieq $account -and $cred.Password.Length -gt 0)
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Sid
        foreach ($role in $definitions.Keys) {
            # Create only, no principal ACE, ignore registration triggers.
            $null=$Folder.RegisterTaskDefinition("Aegis 5.5 Roth $role",$definitions[$role],(2 -bor 16 -bor 32),
                $account,$cred.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
            $job=Get-RothSupportJob $Folder $role $Sid $BuildId $false
            Assert-AegisTransport ($job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
        }
    } finally { if ($cred) { $cred.Password.Dispose() } }
}
