#requires -Version 5.1
# Dot-source after service_account.ps1 from the elevated, verified installer.

function Get-AegisRecoveryScheduler {
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent()
    Assert-AegisTransport ([Environment]::UserInteractive -and [Environment]::Is64BitProcess -and
        $PSVersionTable.PSVersion.Major -eq 5 -and
        [Security.Principal.WindowsPrincipal]::new($owner).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator))
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    return $scheduler
}

function New-AegisRecoveryDefinition($Scheduler,[string]$Sid,[string]$Tag) {
    $def = $Scheduler.NewTask(0)
    $def.RegistrationInfo.Description = $Tag
    $def.Principal.UserId = $Sid
    $def.Principal.LogonType = 1
    $def.Principal.RunLevel = 0
    $def.Settings.Enabled = $false
    $def.Settings.DisallowStartIfOnBatteries = $true
    $def.Settings.StopIfGoingOnBatteries = $true
    $def.Settings.AllowDemandStart = $true
    $def.Settings.MultipleInstances = 2
    $def.Settings.ExecutionTimeLimit = 'PT1H'
    $exec = $def.Actions.Create(0)
    $exec.Path = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $exec.WorkingDirectory = 'C:\ProgramData\AegisMaxRecovery52'
    $exec.Arguments = '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRecovery52\rehearsal_worker.ps1"'
    return $def
}

function Assert-AegisRecoveryDefinition($Def,[string]$Sid,[string]$Tag) {
    $user = $Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user = [Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $settings = $Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq $Tag -and $user -ceq $Sid -and
        $Def.Principal.LogonType -eq 1 -and $Def.Principal.RunLevel -eq 0 -and
        $settings.DisallowStartIfOnBatteries -and $settings.StopIfGoingOnBatteries -and
        $settings.AllowDemandStart -and $settings.MultipleInstances -eq 2 -and $settings.RestartCount -eq 0 -and
        [Xml.XmlConvert]::ToTimeSpan($settings.ExecutionTimeLimit).TotalSeconds -eq 3600 -and
        $Def.Triggers.Count -eq 0 -and $Def.Actions.Count -eq 1)
    $exec = $Def.Actions.Item(1)
    Assert-AegisTransport ($exec.Type -eq 0 -and
        $exec.Path -ieq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $exec.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRecovery52' -and
        $exec.Arguments -ceq '-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRecovery52\rehearsal_worker.ps1"')
}

function Get-AegisIdleRecoveryJob($Folder,[string]$Sid,[string]$Tag,[bool]$Enabled) {
    $job = $Folder.GetTask('Aegis Max recovery 5.2')
    Assert-AegisRecoveryDefinition $job.Definition $Sid $Tag
    $state = if ($Enabled) { 3 } else { 1 }
    Assert-AegisTransport ($job.Path -ceq '\Aegis Max recovery 5.2' -and $job.Enabled -eq $Enabled -and
        $job.State -eq $state -and $job.GetInstances(0).Count -eq 0)
    return $job
}

function Test-AegisRecoveryPending([int]$State,[bool]$Fresh,[double]$Seconds) {
    Assert-AegisTransport ($State -in 2,3,4 -and $Seconds -lt 3600)
    if ($State -in 2,4) { return $true }
    Assert-AegisTransport ($Fresh -or $Seconds -lt 30)
    return !$Fresh
}

function Invoke-AegisRecoveryTask([string]$Sid) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    $phase = 'preflight'
    try {
        $scheduler = Get-AegisRecoveryScheduler
        $folder = $scheduler.GetFolder('\')
        $name = 'Aegis Max recovery 5.2'
        Assert-AegisTransport (@($folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Sid
        $tag = 'Aegis 5.2 isolated recovery ' + [guid]::NewGuid().ToString('N')
        $def = New-AegisRecoveryDefinition $scheduler $Sid $tag
        Assert-AegisRecoveryDefinition $def $Sid $tag
        Assert-AegisTransport (!$def.Settings.Enabled)
        $phase = 'registration'
        $account = "$env:COMPUTERNAME\AegisSvc"
        $cred = Get-Credential -UserName $account -Message 'Enter the existing local AegisSvc password for the isolated recovery test.'
        try {
            Assert-AegisTransport ($cred -and $cred.UserName -ieq $account -and $cred.Password.Length -gt 0)
            Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Sid
            # Create only. No task permissions for the worker and no registration triggers.
            $null = $folder.RegisterTaskDefinition($name,$def,(2 -bor 16 -bor 32),$account,
                $cred.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
        } finally {
            if ($cred) { $cred.Password.Dispose() }
        }
        $phase = 'start'
        $job = Get-AegisIdleRecoveryJob $folder $Sid $tag $false
        $job.Enabled = $true
        $job = Get-AegisIdleRecoveryJob $folder $Sid $tag $true
        $prior = $job.LastRunTime
        $start = [datetime]::Now.AddSeconds(-2)
        $null = $job.Run($null)
        $phase = 'waiting'
        $elapsed = [Diagnostics.Stopwatch]::StartNew()
        do {
            Start-Sleep -Seconds 3
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $elapsed.Elapsed.TotalSeconds)

        # Never remove a replacement, a stale result, or a task whose exit is uncertain.
        $phase = 'exit'
        $job = Get-AegisIdleRecoveryJob $folder $Sid $tag $true
        $stamp = $job.LastRunTime
        $code = $job.LastTaskResult
        Assert-AegisTransport ($stamp -gt $prior -and $stamp -ge $start -and $code -is [int])
        $phase = 'cleanup'
        $job.Enabled = $false
        $job = Get-AegisIdleRecoveryJob $folder $Sid $tag $false
        Assert-AegisTransport ($job.LastRunTime -eq $stamp -and $job.LastTaskResult -eq $code)
        $folder.DeleteTask($name,0)
        Assert-AegisTransport (@($folder.GetTasks(1) | Where-Object Name -eq $name).Count -eq 0)
    } catch { throw "Aegis isolated recovery blocked during $phase" }
    if ($code -ne 0) { throw "Aegis isolated recovery worker exited with code $code" }
    return 0
}
