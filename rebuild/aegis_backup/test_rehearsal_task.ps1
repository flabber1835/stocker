#requires -Version 5.1
# The scheduler, account checks and local prompt are all synthetic.
. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\rehearsal_task.ps1"

function Assert-Rehearsal([bool]$Ok) {
    if (!$Ok) { throw "Recovery task regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Assert-RehearsalBlocked([scriptblock]$Body) {
    try { $null = & $Body } catch { return }
    throw "Expected refusal at line $($MyInvocation.ScriptLineNumber)"
}

function Test-RehearsalCase([string]$Case) {
    $known = 'S-1-5-21-101-202-303-1004'
    $name = 'Aegis Max recovery 5.2'
    $sim = @{registered=0; prompts=0; disposed=0; started=0; removed=0; checked=0; slept=0}
    $exec = [pscustomobject]@{Type=0; Path=''; Arguments=''; WorkingDirectory=''}
    $actions = [pscustomobject]@{Count=0}
    $actions | Add-Member ScriptMethod Create {
        if ($args[0] -ne 0) { throw 'Action' }
        $this.Count++
        return $exec
    }
    $actions | Add-Member ScriptMethod Item {
        if ($args[0] -ne 1) { throw 'Action index' }
        return $exec
    }
    $def = [pscustomobject]@{
        RegistrationInfo=@{Description=''}
        Actions=$actions
        Triggers=@{Count=0}
        Principal=@{UserId=''; LogonType=0; RunLevel=1}
        Settings=@{RestartCount=0}
    }
    $job = [pscustomobject]@{Definition=$def;Path="\$name";Enabled=$false;LastRunTime=[datetime]::MinValue;LastTaskResult=0}
    $job | Add-Member ScriptProperty State {
        if (!$this.Enabled) { return 1 }
        if ($sim.started -and !$sim.slept) { return 4 }
        return 3
    }
    $job | Add-Member ScriptMethod GetInstances {
        return @{Count=[int]($Case -eq 'still-running' -and $sim.started)}
    }
    $job | Add-Member ScriptMethod Run {
        $sim.started++
        $this.LastRunTime = [datetime]::Now
        switch ($Case) {
            'replacement' { $this.Definition.RegistrationInfo.Description = 'other' }
            'failed' { $this.LastTaskResult = 41 }
            'old' { $this.LastRunTime = [datetime]::Now.AddMinutes(-5) }
        }
    }
    $folder = [pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        if ($args[0] -ne 1) { throw 'Hidden tasks missing' }
        if ($Case -eq 'collision' -or ($sim.registered -and !$sim.removed)) { return @{Name=$name} }
    }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        if ($args[0] -cne $name -or $args[1].Settings.Enabled -or $args[2] -ne 50 -or
                $args[3] -ine "$env:COMPUTERNAME\AegisSvc" -or $args[5] -ne 1 -or
                $args[6] -cne 'D:P(A;;GA;;;SY)(A;;GA;;;BA)') { throw 'Registration' }
        $sim.registered++
        switch ($Case) {
            'race' { throw 'Task collision' }
            'trigger' { $def.Triggers.Count = 1 }
            'admin' { $def.Principal.RunLevel = 1 }
            's4u' { $def.Principal.LogonType = 2 }
            'principal' { $def.Principal.UserId = $known+'1' }
            'action' { $exec.Arguments = '-File other.ps1' }
            'restart' { $def.Settings.RestartCount = 1 }
            'unbounded' { $def.Settings.ExecutionTimeLimit = 'PT0S' }
        }
    }
    $folder | Add-Member ScriptMethod GetTask {
        if ($args[0] -cne $name) { throw 'Name' }
        return $job
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        if ($args[0] -cne $name -or $args[1] -ne 0 -or $job.Enabled) { throw 'Removal' }
        $sim.removed++
    }
    $scheduler = [pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod GetFolder { return $folder }
    $scheduler | Add-Member ScriptMethod NewTask { return $def }
    function Get-AegisRecoveryScheduler { return $scheduler }
    function Get-LocalUser($Name) { return $Name }
    function Assert-AegisServiceUser($Account,$Pinned) {
        if ($Account -cne 'AegisSvc' -or $Pinned -cne $known) { throw 'User' }
        $sim.checked++
        if ($Case -eq 'identity' -and $sim.checked -eq 2) { throw 'Identity changed' }
    }
    function Get-Credential($UserName,$Message) {
        $sim.prompts++
        if ($Case -eq 'cancel') { return }
        if ($Case -eq 'wrong-user') { $UserName = 'other' }
        $dummy = [pscustomobject]@{Length=1}
        $dummy | Add-Member ScriptMethod Dispose { $sim.disposed++ }
        $mock = [pscustomobject]@{UserName=$UserName; Password=$dummy}
        $mock | Add-Member ScriptMethod GetNetworkCredential { return @{Password=$null} }
        return $mock
    }
    function Start-Sleep($Seconds) {
        $sim.slept++
        if ($sim.slept -gt 1) { throw 'Unexpected wait' }
    }
    $message = ''
    try { $result = Invoke-AegisRecoveryTask $known } catch { $message = $_.Exception.Message }
    if ($Case -eq 'ok') {
        Assert-Rehearsal (!$message -and $result -is [int] -and $result -eq 0 -and $sim.checked -eq 2)
    } elseif ($Case -eq 'failed') {
        Assert-Rehearsal ($message -ceq 'Aegis isolated recovery worker exited with code 41')
    } else { Assert-Rehearsal ($message -clike 'Aegis isolated recovery blocked during *') }
    Assert-Rehearsal ($sim.prompts -eq [int]($Case -ne 'collision'))
    Assert-Rehearsal ($sim.disposed -eq [int]($Case -notin 'collision','cancel'))
    Assert-Rehearsal ($sim.registered -eq [int]($Case -notin 'collision','cancel','wrong-user','identity'))
    Assert-Rehearsal ($sim.started -eq [int]($Case -in 'ok','failed','old','replacement','still-running'))
    Assert-Rehearsal ($sim.removed -eq [int]($Case -in 'ok','failed'))
}

foreach ($scenario in 'ok','failed','collision','identity','race','cancel','wrong-user','trigger','admin','s4u',
        'principal','action','restart','unbounded','replacement','old','still-running') {
    Test-RehearsalCase $scenario
}
foreach ($state in 2,4) {
    Assert-Rehearsal (Test-AegisRecoveryPending $state $true 3599)
    Assert-RehearsalBlocked { Test-AegisRecoveryPending $state $true 3600 }
}
Assert-RehearsalBlocked { Test-AegisRecoveryPending 3 $false 30 }
Assert-RehearsalBlocked { Test-AegisRecoveryPending 0 $true 5 }
Assert-RehearsalBlocked {
    function Assert-AegisRecoveryDefinition {}
    Test-RehearsalCase 'trigger'
}
Write-Output 'PASS isolated task, identity, exit and cleanup guards'
