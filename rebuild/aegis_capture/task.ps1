#requires -Version 5.1
# One demand-only, non-administrator job. No update, startup, retry or Opening path.
function Get-RothCaptureTaskName { return 'Aegis 5.33 Roth Capture' }
function Get-RothCaptureProgram { return 'C:\ProgramData\AegisMaxRoth533' }
function Get-RothCapturePrivateRoot { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth533' }
function Get-RothCaptureFailure { return 533 }

function Get-RothCaptureArguments($Check) {
    Assert-AegisTransport ($Check.build -is [string] -and $Check.build -cmatch '\A[a-f0-9]{40}\z' -and
        $Check.run -is [string] -and $Check.run -cmatch '\A[a-f0-9]{32}\z' -and
        $Check.sid -is [string] -and $Check.sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $Check.pin -is [string] -and $Check.pin -cmatch '\A[a-f0-9]{64}\z')
    return '-NoLogo -NonInteractive -NoProfile -File "'+(Get-RothCaptureProgram)+'\worker.ps1" -CapturePin '+$Check.pin
}

function Assert-PreviousCaptureAbsent($Folder) {
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object Name -eq 'Aegis 5.32 Roth Capture').Count -eq 0)
}

function Assert-RothCaptureAbsent($Folder) {
    Assert-PreviousCaptureAbsent $Folder
    $label=Get-RothCaptureTaskName
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object Name -eq $label).Count -eq 0)
}

function New-RothCaptureDefinition($Scheduler,$Check) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Held Roth capture evidence $($Check.build) $($Check.run)"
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
    $s.ExecutionTimeLimit='PT22M'
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory=Get-RothCaptureProgram
    $action.Arguments=Get-RothCaptureArguments $Check
    return $def
}

function Assert-RothCaptureDefinition($Def,$Check,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Held Roth capture evidence $($Check.build) $($Check.run)" -and
        $user -ceq $Check.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Triggers.Count -eq 0 -and
        $Def.Actions.Count -eq 1 -and [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 1320)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.WorkingDirectory -ceq (Get-RothCaptureProgram) -and
        $action.Arguments.Equals((Get-RothCaptureArguments $Check),[StringComparison]::Ordinal))
}

function Get-RothCaptureJob($Folder,$Check) {
    $name=Get-RothCaptureTaskName
    $job=$Folder.GetTask($name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$name))
    Assert-RothCaptureDefinition $job.Definition $Check $job.Enabled
    return $job
}

function Register-RothCaptureJob($Scheduler,$Folder,$Check,$Credential) {
    $user="$env:COMPUTERNAME\AegisSvc"
    Assert-AegisTransport ($Credential -and $Credential.UserName -ieq $user -and $Credential.Password.Length -gt 0)
    Assert-AegisTransport (!$Check.ContainsKey('registered') -and !$Check.ContainsKey('started'))
    Assert-RothCaptureSlot $Folder $Check
    Assert-RothCaptureAbsent $Folder
    $def=New-RothCaptureDefinition $Scheduler $Check
    Assert-RothCaptureDefinition $def $Check $false
    $null=$Folder.RegisterTaskDefinition((Get-RothCaptureTaskName),$def,(2 -bor 16 -bor 32),
        $user,$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job=Get-RothCaptureJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $Check.registered=$true
    $Check.retireTime=$job.LastRunTime
    $Check.retireResult=$job.LastTaskResult
}

function Get-RothCaptureClock {
    return [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
}

function Assert-RothCaptureSlot($Folder,$Check=$null,[switch]$Completed) {
    Assert-RothWriterWindow $Folder $Check -Completed:$Completed
}

function Assert-RothWriterWindow($Folder,$Check,[switch]$Completed,[switch]$Rate) {
    $user=Get-LocalUser -Name AegisSvc
    $sid=if ($Check) { $Check.sid } else { $user.SID.Value }
    Assert-AegisServiceUser $user $sid
    Assert-AegisTransport ((Get-RothSupportZone) -ceq 'Pacific Standard Time')
    $build='698a09879769dff2d45e26c62bd887c09c031582'
    if ($Rate) {
        # A later offline comparison, independent of the collection's midnight cutoff.
        $retry=[datetimeoffset]::Parse('2027-01-01T00:20:00Z').ToUnixTimeMilliseconds()
        $deadline=[long]::MaxValue
    } else {
        $retry=[datetimeoffset]::Parse('2026-12-31T22:20:00Z').ToUnixTimeMilliseconds()
        $deadline=[datetimeoffset]::Parse('2027-01-01T05:00:00Z').ToUnixTimeMilliseconds()
    }
    $anchor=@()
    foreach ($role in 'Market','Backup') {
        $job=Get-RothSupportJob $Folder $role $sid $build $true
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count)
        $next=[datetimeoffset]::new($job.NextRunTime.ToUniversalTime()).ToUnixTimeMilliseconds()
        $last=[datetimeoffset]::new($job.LastRunTime.ToUniversalTime()).ToUnixTimeMilliseconds()
        $deadline=[math]::Min($deadline,$next)
        $anchor+=@($last,$next,$job.LastTaskResult)
        if ($role -ceq 'Market') {
            Assert-AegisTransport ($job.LastTaskResult -eq 55386 -and $last -ge $retry)
            $failed=$last
        }
    }
    $latest=$deadline-1500000
    $now=Get-RothCaptureClock
    Assert-AegisTransport ($failed -le $now -and $now -lt $deadline)
    if ($Completed) {
        # The reservation is consumed by the observed run, never by mere registration.
        Assert-AegisTransport ($Check -and $Check.ContainsKey('writers') -and
            $Check.ContainsKey('started') -and $Check.ContainsKey('retireTime') -and
            $Check.started -lt $latest -and $Check.started -le $now -and
            $Check.retireResult -eq 0 -and $Check.stamp -eq $Check.retireTime)
    } else { Assert-AegisTransport ($now -lt $latest) }
    if ($Check) {
        $stamp=$anchor -join '|'
        if ($Check.ContainsKey('writers')) {
            Assert-AegisTransport ($Check.writers -ceq $stamp -and $Check.latest -is [long] -and
                $Check.latest -eq $latest)
        } else {
            $Check.writers=$stamp
            $Check.latest=$latest
        }
    }
}

function Start-RothCaptureJob($Folder,$Check) {
    Assert-AegisTransport ($Check.registered -and !$Check.ContainsKey('attempted') -and !$Check.ContainsKey('started'))
    $Check.attempted=$true
    Assert-RothCaptureSlot $Folder $Check
    $job=Get-RothCaptureJob $Folder $Check
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $prior=$job.LastRunTime
    Assert-AegisTransport ($prior -eq $Check.retireTime -and $job.LastTaskResult -eq $Check.retireResult)
    try {
        $job.Enabled=$true
        $job=Get-RothCaptureJob $Folder $Check
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.LastRunTime -eq $prior -and $job.LastTaskResult -eq $Check.retireResult)
        Assert-PreviousCaptureAbsent $Folder
        Assert-RothCaptureSlot $Folder $Check
        $Check.started=Get-RothCaptureClock
        Assert-AegisTransport ($Check.started -lt $Check.latest)
        $watch=[Diagnostics.Stopwatch]::StartNew()
        # Until a fresh, completed run is established, an uncertain launch stays disabled for review.
        $Check.Remove('retireTime')
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 1
            $job=Get-RothCaptureJob $Folder $Check
            Assert-AegisTransport ($job.Enabled -and $watch.Elapsed.TotalSeconds -lt 1340)
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $watch.Elapsed.TotalSeconds)
        $Check.stamp=$job.LastRunTime
        $when=[datetimeoffset]::new($Check.stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $Check.stamp -gt $prior -and $when -ge $Check.started-2000 -and $when -le (Get-RothCaptureClock) -and
            $job.LastTaskResult -in 0,(Get-RothCaptureFailure)) # Only the two known worker exits.
        $Check.retireTime=$Check.stamp
        $Check.retireResult=$job.LastTaskResult
        Assert-AegisTransport ($job.LastTaskResult -eq 0)
    } finally {
        # Never stop a running worker or modify an unrecognized replacement.
        $job=Get-RothCaptureJob $Folder $Check
        if ($job.Enabled) { $job.Enabled=$false }
        $job=Get-RothCaptureJob $Folder $Check
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    }
}

function Remove-RothCaptureJob($Folder,$Check) {
    $job=Get-RothCaptureJob $Folder $Check
    Assert-AegisTransport ($Check.registered -and !$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count -and
        $Check.ContainsKey('retireTime') -and $job.LastRunTime -eq $Check.retireTime -and
        $job.LastTaskResult -eq $Check.retireResult)
    $Folder.DeleteTask((Get-RothCaptureTaskName),0)
    Assert-RothCaptureAbsent $Folder
}
