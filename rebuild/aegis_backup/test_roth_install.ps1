#requires -Version 5.1
# All interfaces below are in-memory fixtures. No user, task, WSL or network access.
. "$PSScriptRoot\roth_install.ps1"

function Expect-Roth($Ok) {
    if (!$Ok) { throw "Roth installation regression at $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Roth([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at $($MyInvocation.ScriptLineNumber)"
}

$pin=@{sid='S-1-5-21-101-202-303-1004';build='a'*40}
$fake=[pscustomobject]@{}
$fake | Add-Member ScriptMethod NewTask {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create { $this.Count++; return $this.Entry }
    $actions | Add-Member ScriptMethod Item { return $this.Entry }
    $triggers=[pscustomobject]@{Count=0;Entries=@()}
    $triggers | Add-Member ScriptMethod Create {
        $entry=[pscustomobject]@{Type=$args[0];Enabled=$true;EndBoundary='';StartBoundary=''
            RandomDelay='';Delay='';ExecutionTimeLimit='';Repetition=@{Duration='';StopAtDurationEnd=$false;Interval=''}}
        $this.Entries+=$entry
        $this.Count++
        return $entry
    }
    $triggers | Add-Member ScriptMethod Item { return $this.Entries[$args[0]-1] }
    return [pscustomobject]@{
        RegistrationInfo=@{};Principal=@{GroupId=''};Actions=$actions;Triggers=$triggers
        Settings=@{RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;RestartCount=0;DeleteExpiredTaskAfter=''}
    }
}
foreach ($role in 'Initialize','Engine') {
    $def=New-AegisRothDefinition $fake $role $pin
    Assert-AegisRothDefinition $def $role $pin $false
    Reject-Roth { Assert-AegisRothDefinition $def $role $pin $true }
    foreach ($mutation in @(
        { $d.Principal.UserId='S-1-5-21-101-202-303-1005' },
        { $d.Principal.LogonType=2 },{ $d.Principal.RunLevel=1 },
        { $d.Settings.MultipleInstances=0 },{ $d.Settings.StartWhenAvailable=$true },
        { $d.Actions.Entry.Arguments+=' -Extra' },{ $d.Actions.Count=2 },
        { $null=$d.Triggers.Create(8) }
    )) {
        $d=New-AegisRothDefinition $fake $role $pin
        & $mutation
        Reject-Roth { Assert-AegisRothDefinition $d $role $pin $false }
    }
}
Reject-Roth { New-AegisRothDefinition $fake 'Trade' $pin }
foreach ($mutation in @(
    { $d.Triggers.Entries[0].Type=1 },
    { $d.Triggers.Entries[0].Enabled=$false },
    { $d.Triggers.Entries[1].Repetition.Interval='PT1M' },
    { $d.Triggers.Entries[1].Repetition.Duration='PT1H' },
    { $d.Settings.ExecutionTimeLimit='PT1H' }
)) {
    $d=New-AegisRothDefinition $fake Engine $pin
    & $mutation
    Reject-Roth { Assert-AegisRothDefinition $d Engine $pin $false }
}

$boot=[datetime]::UtcNow.AddHours(-1)
$run=$boot.AddMinutes(2)
$now=$run.AddMinutes(1)
$first=@{guid='guest';run='initial';verified=$boot.AddHours(-1).Ticks}
$next=@{guid='guest';run='current';verified=$run.AddSeconds(30).Ticks;started=$run.AddSeconds(1).Ticks;boot=$boot.Ticks}
Assert-AegisRothFresh $first $next $boot $run $now $true
foreach ($mutation in @(
    { $candidate.guid='another' },{ $candidate.run='initial' },
    { $candidate.verified=$now.AddHours(1).Ticks },
    { $candidate.boot=$boot.AddMinutes(-1).Ticks },
    { $candidate.started=$run.AddMinutes(-1).Ticks }
)) {
    $candidate=$next.Clone()
    & $mutation
    Reject-Roth { Assert-AegisRothFresh $first $candidate $boot $run $now $true }
}
$first.verified=$boot.AddMinutes(1).Ticks
Assert-AegisRothFresh $first $next $boot $run $now $false
Reject-Roth { Assert-AegisRothFresh $first $next $boot $run $now $true }

function Test-RothOrder([string]$Fault) {
    $trace=[Collections.Generic.List[string]]::new()
    $scheduler=[pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod GetFolder { return $this }
    $scheduler | Add-Member ScriptMethod GetTasks {
        if ($Fault -eq 'collision') { [pscustomobject]@{Name='Aegis 5.4 Roth Engine'} }
    }
    function Get-AegisRecoveryScheduler { return $scheduler }
    function New-AegisRothDefinition { return 'fixture' }
    function Assert-AegisRothDefinition { if ($Fault -eq 'invalid') { throw 'Invalid definition' } }
    function Get-AegisQualificationJob {
        $probe=[pscustomobject]@{State=1;LastTaskResult=0}
        $probe | Add-Member ScriptMethod GetInstances { return @{Count=0} }
        return $probe
    }
    function Get-LocalUser { return @{SID=@{Value='expected'}} }
    function Assert-AegisServiceUser {}
    function Get-AegisRothProof { return $pin }
    function Copy-AegisRothPackage { $trace.Add('package') }
    function Register-AegisRothJobs { $trace.Add('register') }
    function Start-AegisRothInitialization {
        $trace.Add('initialize')
        if ($Fault -eq 'uncertain') { throw 'interrupted' }
    }
    function Start-AegisRothEngineJob { $trace.Add('engine') }
    function Assert-AegisRothEngine { $trace.Add('inspect') }
    if ($Fault) {
        Reject-Roth { Invoke-AegisRothInstall Install a b c }
        if ($Fault -in 'collision','invalid') { Expect-Roth ($trace.Count -eq 0) }
        else { Expect-Roth (($trace -join ',') -ceq 'package,register,initialize') }
    } else {
        Invoke-AegisRothInstall AfterReboot a b c
        Invoke-AegisRothInstall Install a b c
        Expect-Roth (($trace -join ',') -ceq 'inspect,package,register,initialize,engine')
    }
}
Test-RothOrder ''
Test-RothOrder collision
Test-RothOrder uncertain
Test-RothOrder invalid
'Roth installer, boot and restart checks passed'
