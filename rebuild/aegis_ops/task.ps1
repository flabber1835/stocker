#requires -Version 5.1
function Get-RothOpsProgram($Check) {
    if ($Check.ContainsKey('previous')) { return 'C:\ProgramData\AegisMaxRoth515' }
    return 'C:\ProgramData\AegisMaxRoth511'
}

function Get-RothOpsArgs($Check) {
    Assert-AegisTransport ($Check.pin -is [string] -and $Check.pin -cmatch '\A[a-f0-9]{64}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "'+(Get-RothOpsProgram $Check)+'\worker.ps1" -OpsPin '+$Check.pin
}

function New-RothOpsDefinition($Scheduler,$Check) {
    $def=New-RothReaderDefinition $Scheduler $Check session
    $def.RegistrationInfo.Description="Held Roth observations $($Check.build511) $($Check.run)"
    $def.Settings.ExecutionTimeLimit='PT4M'
    $action=$def.Actions.Item(1)
    $action.Arguments=Get-RothOpsArgs $Check
    $action.WorkingDirectory=Get-RothOpsProgram $Check
    return $def
}

function Assert-RothOpsDefinition($Def,$Check,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Held Roth observations $($Check.build511) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Actions.Count -eq 1 -and
        [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 240)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq (Get-RothOpsProgram $Check) -and
        $action.Arguments.Equals((Get-RothOpsArgs $Check),[StringComparison]::Ordinal))
    Assert-AegisTransport ($Def.Triggers.Count -eq 2)
    $seen=@()
    foreach ($n in 1,2) {
        $t=$Def.Triggers.Item($n)
        Assert-AegisTransport ($t.Enabled -and $t.Type -notin $seen -and !$t.EndBoundary -and !$t.ExecutionTimeLimit -and
            !$t.Repetition.Duration -and !$t.Repetition.StopAtDurationEnd)
        if ($t.Type -eq 8) {
            Assert-AegisTransport (!$t.StartBoundary -and !$t.Delay -and !$t.Repetition.Interval)
        } else {
            Assert-AegisTransport ($t.Type -eq 1 -and !$t.RandomDelay -and $t.StartBoundary -ceq '2026-12-29T00:00:00' -and
                [Xml.XmlConvert]::ToTimeSpan($t.Repetition.Interval).TotalSeconds -eq 300)
        }
        $seen+=$t.Type
    }
}

function Get-RothOpsJob($Folder,$Check,[bool]$Upgraded) {
    Assert-RothReaderAbsent $Folder opening
    if (!$Upgraded) {
        Assert-AegisTransport ($Check.ContainsKey('previous') -and !$Check.previous.ContainsKey('previous') -and
            $Check.previous.run -ceq $Check.run -and $Check.previous.sid -ceq $Check.sid -and
            $Check.previous.pin -cne $Check.pin -and $Check.previous.build511 -cne $Check.build511)
        return Get-RothOpsJob $Folder $Check.previous $true
    }
    $name=Get-RothReaderName session
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$name))
    Assert-RothOpsDefinition $job.Definition $Check $job.Enabled
    return $job
}

function Suspend-RothOpsJob($Folder,$Check,[bool]$Upgraded) {
    $job=Get-RothOpsJob $Folder $Check $Upgraded
    if ($job.Enabled) { $job.Enabled=$false }
    $watch=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $job=Get-RothOpsJob $Folder $Check $Upgraded
        Assert-AegisTransport (!$job.Enabled -and $watch.Elapsed.TotalSeconds -lt 255)
        if ($job.State -eq 1 -and !$job.GetInstances(0).Count) { return }
        Start-Sleep -Seconds 2
    }
}

function Set-RothOpsJob($Scheduler,$Folder,$Check,$Credential,[bool]$Upgrade) {
    $account="$env:COMPUTERNAME\AegisSvc"
    Assert-AegisTransport ($Credential -and $Credential.UserName -ieq $account -and $Credential.Password.Length -gt 0)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    $target=if ($Upgrade) { $Check } else { $Check.previous }
    $def=New-RothOpsDefinition $Scheduler $target
    Assert-RothOpsDefinition $def $target $false
    $original=Get-RothOpsJob $Folder $Check (!$Upgrade)
    Assert-AegisTransport (!$original.Enabled -and $original.State -eq 1 -and !$original.GetInstances(0).Count)
    # Update only, suppress principal ACE and registration triggers. Never
    # delete, recreate or repair an unexpected task.
    $null=$Folder.RegisterTaskDefinition((Get-RothReaderName session),$def,(4 -bor 16 -bor 32),
        $account,$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job=Get-RothOpsJob $Folder $Check $Upgrade
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
}

function Enable-RothOpsJob($Folder,$Check,[bool]$Upgraded) {
    $job=Get-RothOpsJob $Folder $Check $Upgraded
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $before=$job.LastRunTime
    $start=[datetime]::Now.AddSeconds(-2)
    $job.Enabled=$true
    $job=Get-RothOpsJob $Folder $Check $Upgraded
    Assert-AegisTransport $job.Enabled
    return @{before=$before;started=$start}
}

function Wait-RothOpsJob($Folder,$Check,$Launch) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Seconds 3
        $job=Get-RothOpsJob $Folder $Check $true
        Assert-AegisTransport ($job.Enabled -and $timer.Elapsed.TotalSeconds -lt 565)
    } while ($job.State -ne 3 -or $job.GetInstances(0).Count -or $job.LastRunTime -le $Launch.before)
    Assert-AegisTransport ($job.LastRunTime -ge $Launch.started)
    return $job.LastRunTime
}

function Restore-RothOpsJob($Scheduler,$Folder,$Check,$Credential) {
    $job=$Folder.GetTask((Get-RothReaderName session))
    $current=$job.Definition.Actions.Item(1).Arguments
    if ($current.Equals((Get-RothOpsArgs $Check),[StringComparison]::Ordinal)) {
        Suspend-RothOpsJob $Folder $Check $true
        Set-RothOpsJob $Scheduler $Folder $Check $Credential $false
    }
    $original=Get-RothOpsJob $Folder $Check $false
    if (!$original.Enabled) {
        Suspend-RothOpsJob $Folder $Check $false
        $null=Enable-RothOpsJob $Folder $Check $false
    }
    Assert-AegisTransport ((Get-RothOpsJob $Folder $Check $false).Enabled)
}
