#requires -Version 5.1
# Owner-side helpers. The recurring definition never accepts an opening argument.
function Get-RothReaderName($Kind) {
    Assert-AegisTransport ($Kind -is [string] -and $Kind -cin 'session','opening')
    if ($Kind -ceq 'session') { return 'Aegis 5.9 Roth Session' }
    return 'Aegis 5.10 Roth Opening'
}

function Get-RothReaderArgs($Check,$Kind) {
    $null=Get-RothReaderName $Kind
    Assert-AegisTransport ($Check.run -is [string] -and $Check.run -cmatch '\A[0-9a-f]{32}\z' -and
        $Check.build -is [string] -and $Check.build -cmatch '\A[0-9a-f]{40}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth59\worker.ps1" -ReaderMode '+
        $Kind+' -ReaderRun '+$Check.run
}

function New-RothReaderDefinition($Scheduler,$Check,$Kind) {
    $name=Get-RothReaderName $Kind
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="$name $($Check.build) $($Check.run)"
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
    if ($Kind -ceq 'session') {
        $s.ExecutionTimeLimit='PT3M'
        $null=$def.Triggers.Create(8)
        $timer=$def.Triggers.Create(1)
        $timer.StartBoundary='2026-12-29T00:00:00'
        $timer.Repetition.Interval='PT5M'
    } else { $s.ExecutionTimeLimit='PT25M' }
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory='C:\ProgramData\AegisMaxRoth59'
    $action.Arguments=Get-RothReaderArgs $Check $Kind
    return $def
}

function Assert-RothReaderDefinition($Def,$Check,$Kind,[bool]$Enabled) {
    $name=Get-RothReaderName $Kind
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    $duration=if ($Kind -ceq 'session') { 180 } else { 1500 }
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "$name $($Check.build) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Actions.Count -eq 1 -and
        [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq $duration)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth59' -and
        $action.Arguments.Equals((Get-RothReaderArgs $Check $Kind),[StringComparison]::Ordinal))
    if ($Kind -ceq 'opening') {
        Assert-AegisTransport ($Def.Triggers.Count -eq 0)
        return
    }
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

function Get-RothReaderJob($Folder,$Check,$Kind) {
    $name=Get-RothReaderName $Kind
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$name))
    Assert-RothReaderDefinition $job.Definition $Check $Kind $job.Enabled
    return $job
}

function Assert-RothReaderAbsent($Folder,$Kind) {
    $name=Get-RothReaderName $Kind
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
}

function Register-RothReaderJobs($Scheduler,$Folder,$Check) {
    $account="$env:COMPUTERNAME\AegisSvc"
    $cred=Get-Credential -UserName $account -Message 'Existing AegisSvc password for held read-only session and one opening illustration. No trades.'
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ieq $account -and $cred.Password.Length -gt 0)
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
        foreach ($kind in 'opening','session') {
            Assert-RothReaderAbsent $Folder $kind
            $def=New-RothReaderDefinition $Scheduler $Check $kind
            Assert-RothReaderDefinition $def $Check $kind $false
            # Create only, no principal ACE and no registration trigger.
            $null=$Folder.RegisterTaskDefinition((Get-RothReaderName $kind),$def,(2 -bor 16 -bor 32),
                $account,$cred.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
            $job=Get-RothReaderJob $Folder $Check $kind
            Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
        }
    } finally { if ($cred) { $cred.Password.Dispose() } }
}

function Start-RothReaderJob($Folder,$Check,$Kind,$Progress) {
    Assert-AegisTransport ($Kind -ceq 'opening')
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    $job=Get-RothReaderJob $Folder $Check $Kind
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $prior=$job.LastRunTime
    $Progress.started=[datetime]::Now.AddSeconds(-2)
    $watch=[Diagnostics.Stopwatch]::StartNew()
    $limit=1515
    $job.Enabled=$true
    $job=Get-RothReaderJob $Folder $Check $Kind
    Assert-AegisTransport ($job.Enabled)
    Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and $job.LastRunTime -eq $prior)
    $null=$job.Run($null)
    do {
        Start-Sleep -Seconds 2
        Assert-AegisTransport ($watch.Elapsed.TotalSeconds -lt $limit)
    } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $watch.Elapsed.TotalSeconds)
    $job=Get-RothReaderJob $Folder $Check $Kind
    Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
        $job.LastRunTime -gt $prior -and $job.LastRunTime -ge $Progress.started -and $job.LastRunTime -le [datetime]::Now)
    $Progress.code=$job.LastTaskResult
    if ($Progress.code -is [int] -and ($Progress.code -eq 59 -or ($Progress.code -gt 59000 -and $Progress.code -lt 60000))) {
        $Check.failure=$Progress.code
    }
    $Progress.stamp=$job.LastRunTime
    Assert-AegisTransport ($Progress.code -is [int] -and $Progress.code -eq 0)
}

function Enable-RothReaderSession($Folder,$Check) {
    Assert-RothReaderAbsent $Folder opening
    $null=Confirm-RothReaderPackage $Check.root $Check $true
    $job=Get-RothReaderJob $Folder $Check session
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $job.Enabled=$true
    Assert-AegisTransport ((Get-RothReaderJob $Folder $Check session).Enabled)
}

function Disable-RothReaderPinnedTask($Folder,$Check,$PinnedSid,$PinnedRun) {
    Assert-AegisTransport ($PinnedSid -is [string] -and $PinnedSid -ceq $Check.sid -and
        $PinnedSid -cmatch '\AS-1-5-21-(?:\d{1,10}-){3}\d{1,10}\z' -and
        $PinnedRun -is [string] -and $PinnedRun -cmatch '\A[0-9a-f]{32}\z')
    $Check.run=$PinnedRun
    return Disable-RothReaderJob $Folder $Check session
}

function Disable-RothReaderJob($Folder,$Check,$Kind) {
    $job=Get-RothReaderJob $Folder $Check $Kind
    if ($job.Enabled) { $job.Enabled=$false }
    $job=Get-RothReaderJob $Folder $Check $Kind
    Assert-AegisTransport (!$job.Enabled)
    return $job
}

function Invoke-RothReaderOpening($Folder,$Check) {
    $progress=@{stamp=$null;code=$null}
    try {
        Start-RothReaderJob $Folder $Check opening $progress
    } finally {
        $job=Disable-RothReaderJob $Folder $Check opening
        if ($progress.stamp -and $job.State -eq 1 -and !$job.GetInstances(0).Count -and
            $job.LastRunTime -eq $progress.stamp -and $job.LastTaskResult -eq $progress.code) {
            $Folder.DeleteTask((Get-RothReaderName opening),0)
        }
        Assert-RothReaderAbsent $Folder opening
    }
    return $progress.stamp
}
