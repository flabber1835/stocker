#requires -Version 5.1
# Dot-source unattended.ps1 and service_account.ps1 first. The elevated caller
# owns the credential, the original task snapshot, enablement and rollback.

function Get-AegisSupportZone { return [TimeZoneInfo]::Local.Id }

function Get-AegisSupportName([string]$Role) {
    Assert-AegisSchedule ($Role -cin 'Display','Watch','Backup','Check')
    return "Aegis 5.3 $Role"
}

function Get-AegisSupportAction([string]$Role,[string]$Revision,$Originals) {
    Assert-AegisSchedule ($Revision -cmatch '\A[a-f0-9]{40}\z')
    $root = 'C:\Users\AegisSvc\AppData\Local'
    if ($Role -cin 'Backup','Check') {
        $file = if ($Role -ceq 'Check') { 'support_check.ps1' } else { 'bridge.ps1' }
        $runner = "$root\AegisMaxBackup\app-$Revision\rebuild\aegis_backup\$file"
        return @{
            Command='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
            Arguments='-NoProfile -NonInteractive -File "' + $runner + '"'
            Directory=''
        }
    }
    $local = Get-AegisLocalRoot
    $exec = $Originals[$Role].Task.Actions.Exec
    # Reuse the exact allowlist of environment files, scripts and writable paths.
    $prior = Assert-AegisAction $exec $Role $local
    $from = "$local\AegisMax"
    $to = "$root\AegisMax"
    $arguments = $exec.Arguments.Replace($from,$to)
    $directory = $exec.WorkingDirectory.Replace($from,$to)
    if ($Role -ceq 'Watch') {
        $arguments = $arguments.Replace("\$prior", "\app-$Revision")
        $directory = $directory.Replace("\$prior", "\app-$Revision")
    }
    Assert-AegisSchedule ($directory.StartsWith($to,[StringComparison]::Ordinal) -and !$arguments.Contains($from))
    return @{Command=$exec.Command;Arguments=$arguments;Directory=$directory}
}

function Assert-AegisSupportDefinition($Doc,[string]$Role,[string]$Sid,[string]$Revision,$Originals,[bool]$Enabled) {
    # Optional XML fields may be absent when the scheduler writes default values.
    Set-StrictMode -Off
    $name = Get-AegisSupportName $Role
    $task = $Doc.Task
    $principal = $task.Principals.Principal
    $user = $principal.UserId
    if ($user -notlike 'S-1-*') {
        $user = [Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $expected = Get-AegisSupportAction $Role $Revision $Originals
    $exec = $task.Actions.Exec
    $limits = @{Display='PT0S';Watch='PT50S';Backup='PT45M';Check='PT6M'}
    $settings = $task.Settings
    $enabledText = if ($Enabled) { @('', 'true') } else { 'false' }
    Assert-AegisSchedule ($task.RegistrationInfo.URI -ceq "\$name" -and
        $Sid -cmatch '\AS-1-5-21-(?:\d+-){3}\d+\z' -and $task.Principals.ChildNodes.Count -eq 1 -and
        $user -ceq $Sid -and $principal.LogonType -ceq 'Password' -and
        (!$principal.RunLevel -or $principal.RunLevel -ceq 'LeastPrivilege') -and
        !$principal.RequiredPrivileges -and !$principal.GroupId -and
        $task.Actions.ChildNodes.Count -eq 1 -and $exec -and $exec.Command -ceq $expected.Command -and
        $exec.Arguments -ceq $expected.Arguments -and [string]$exec.WorkingDirectory -ceq $expected.Directory -and
        [string]$settings.Enabled -cin $enabledText -and $settings.ExecutionTimeLimit -ceq $limits[$Role] -and
        $settings.MultipleInstancesPolicy -ceq 'IgnoreNew' -and
        (!$settings.AllowStartOnDemand -or $settings.AllowStartOnDemand -ceq 'true'))
    # The installed display can also retry three times after a crash. Preserve
    # that exact policy when present, without extending it to the other jobs.
    $retry = $settings['RestartOnFailure']
    $priorRetry = if ($Role -ceq 'Display') { $Originals[$Role].Task.Settings['RestartOnFailure'] }
    if ($null -ne $retry -or $null -ne $priorRetry) {
        Assert-AegisSchedule ($Role -ceq 'Display' -and $null -ne $retry -and $null -ne $priorRetry)
        foreach ($policy in $retry,$priorRetry) {
            Assert-AegisSchedule ($policy.ChildNodes.Count -eq 2 -and $policy['Count'].InnerText -ceq '3' -and
                $policy.Interval -ceq 'PT5M')
        }
    }
    $triggers = $task.Triggers
    foreach ($trigger in $triggers.ChildNodes) {
        Assert-AegisSchedule ((!$trigger.Enabled -or $trigger.Enabled -ceq 'true') -and
            !$trigger.EndBoundary -and !$trigger.RandomDelay -and !$trigger.Delay -and !$trigger.ExecutionTimeLimit)
    }
    if ($Role -cin 'Display','Watch') {
        $timer = $triggers.TimeTrigger
        $boot = $triggers.BootTrigger
        $interval = if ($Role -ceq 'Watch') { 'PT1M' } else { 'PT2M' }
        $stop = [string]$timer.Repetition.StopAtDurationEnd
        $originalStop = [string]$Originals[$Role].Task.Triggers.TimeTrigger.Repetition.StopAtDurationEnd
        Assert-AegisSchedule (($stop -cin '','false' -and $originalStop -cin '','false') -or
            ($stop -ceq 'true' -and $originalStop -ceq 'true'))
        Assert-AegisSchedule ($triggers.ChildNodes.Count -eq 2 -and $timer -and $boot -ne $null -and
            !$boot.StartBoundary -and !$boot.Repetition -and $timer.Repetition.Interval -ceq $interval -and
            !$timer.Repetition.Duration -and $timer.StartBoundary -and
            $timer.StartBoundary -ceq $Originals[$Role].Task.Triggers.TimeTrigger.StartBoundary)
        return
    }
    Assert-AegisSchedule (!$settings.StartWhenAvailable -or $settings.StartWhenAvailable -ceq 'false')
    if ($Role -ceq 'Check') {
        Assert-AegisSchedule (!$triggers -or $triggers.ChildNodes.Count -eq 0)
        return
    }
    Assert-AegisSchedule ($triggers.ChildNodes.Count -eq 2)
    $times = foreach ($trigger in $triggers.ChildNodes) {
        $week = $trigger.ScheduleByWeek
        Assert-AegisSchedule ($trigger.LocalName -ceq 'CalendarTrigger' -and !$trigger.Repetition -and
            $week.WeeksInterval -ceq '1' -and
            ($week.DaysOfWeek.ChildNodes.LocalName -join ',') -ceq 'Monday,Tuesday,Wednesday,Thursday,Friday' -and
            $trigger.StartBoundary -cmatch '\A\d{4}-\d\d-\d\dT\d\d:\d\d:00\z')
        $trigger.StartBoundary.Substring(11,5)
    }
    Assert-AegisSchedule (($times | Sort-Object) -join ',' -ceq '08:20,17:10')
    $dates = foreach ($item in $Originals['Backup'].Task.Triggers.ChildNodes) {
        $item.StartBoundary.Substring(0,19)
    }
    $actual = $triggers.ChildNodes | ForEach-Object { $_.StartBoundary }
    Assert-AegisSchedule ((($actual | Sort-Object) -join ',') -ceq (($dates | Sort-Object) -join ','))
}

function New-AegisSupportDefinition($Scheduler,[string]$Role,[string]$Sid,[string]$Revision,$Originals) {
    Set-StrictMode -Off
    Assert-AegisSchedule $Scheduler.Connected
    $name = Get-AegisSupportName $Role
    $source = if ($Role -ceq 'Check') { 'Backup' } else { $Role }
    $doc = [xml]$Originals[$source].OuterXml
    $task = $doc.Task
    Assert-AegisSchedule ($task.RegistrationInfo.URI -ceq ('\' + (Get-AegisTaskName $source)))
    $action = Get-AegisSupportAction $Role $Revision $Originals
    $task.RegistrationInfo.URI = "\$name"
    $task.Principals.Principal.UserId = $Sid
    $task.Principals.Principal.LogonType = 'Password'
    if (!$task.Settings['Enabled']) {
        $null = $task.Settings.AppendChild($doc.CreateElement('Enabled',$task.NamespaceURI))
    }
    $task.Settings.Enabled = 'false'
    if ($Role -ceq 'Check') {
        $task.Triggers.RemoveAll()
        $task.Settings.ExecutionTimeLimit = 'PT6M'
    } elseif ($Role -ceq 'Backup') {
        foreach ($trigger in $task.Triggers.ChildNodes) {
            $trigger.StartBoundary = $trigger.StartBoundary.Substring(0,19)
        }
    } else {
        $logon = $task.Triggers['LogonTrigger']
        if ($logon) { $null = $task.Triggers.RemoveChild($logon) }
        if (!$task.Triggers['BootTrigger']) {
            $null = $task.Triggers.AppendChild($doc.CreateElement('BootTrigger',$task.NamespaceURI))
        }
        $task.Actions.Exec.WorkingDirectory = $action.Directory
    }
    $task.Actions.Exec.Command = $action.Command
    $task.Actions.Exec.Arguments = $action.Arguments
    Assert-AegisSupportDefinition $doc $Role $Sid $Revision $Originals $false
    return $doc
}

function Get-AegisSupportJob($Folder,[string]$Role,[string]$Sid,[string]$Revision,$Originals,[bool]$Enabled) {
    $name = Get-AegisSupportName $Role
    $job = $Folder.GetTask($name)
    Assert-AegisSchedule ($job.Path -ceq "\$name" -and $job.Enabled -eq $Enabled)
    Assert-AegisSupportDefinition ([xml]$job.Xml) $Role $Sid $Revision $Originals $Enabled
    return $job
}

function Register-AegisSupportJob($Scheduler,$Folder,[string]$Role,[string]$Sid,$Credential,[string]$Revision,$Originals) {
    $name = Get-AegisSupportName $Role
    $account = "$env:COMPUTERNAME\AegisSvc"
    Assert-AegisSchedule ((Get-AegisSupportZone) -ceq 'Pacific Standard Time' -and
        $Credential.UserName -ieq $account -and $Credential.Password.Length -gt 0 -and
        @($Folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
    $doc = New-AegisSupportDefinition $Scheduler $Role $Sid $Revision $Originals
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Sid
    # Create only, no principal ACE, ignore registration triggers. Caller disposes the single credential.
    $null = $Folder.RegisterTask($name,$doc.OuterXml,(2 -bor 16 -bor 32),$account,
        $Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job = Get-AegisSupportJob $Folder $Role $Sid $Revision $Originals $false
    Assert-AegisSchedule ($job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
    return $job
}
