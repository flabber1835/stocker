#requires -Version 5.1
# Pure receipt and definition checks. The scheduler is used as an in-memory XML builder only.
. "$PSScriptRoot\service_account.ps1"

function Assert-Qualification([bool]$Ok) {
    if (!$Ok) { throw "Service account regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Assert-Blocked([scriptblock]$Body) {
    try { $null = & $Body } catch { return }
    throw "Expected refusal at line $($MyInvocation.ScriptLineNumber)"
}

$sid = 'S-1-5-21-101-202-303-1004'

function Test-AegisFreshAccount([string]$Case) {
    # No real user, native process, password, scheduler registration or prompt.
    $known = 'S-1-5-21-101-202-303-1004'
    $identity = [pscustomobject]@{Value=$known}
    $identity | Add-Member ScriptMethod Translate { return @{Value="$env:COMPUTERNAME\AegisSvc"} }
    $account = [pscustomobject]@{Name='AegisSvc';SID=$identity;Enabled=$false;PasswordRequired=($Case -eq 'required')}
    $sim = @{created=0;writes=0;enabled=0;disabled=0;registered=0;case=$Case;member=($Case -notin @('fresh','missing'))}
    $owner = @{User=@{Value='S-1-5-21-101-202-303-1001'}}
    $cred = [pscustomobject]@{UserName="$env:COMPUTERNAME\AegisSvc";Password=$null}
    $cred | Add-Member ScriptMethod GetNetworkCredential { return @{Password=$null} }
    $folder = [pscustomobject]@{State=$sim}
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        if ($args[0] -cne 'Aegis Max qualification' -or $args[1].Settings.Enabled -or
                $args[2] -ne 50 -or $args[5] -ne 1) { throw 'Unexpected task' }
        $this.State.registered++
        if ($this.State.case -eq 'registration') { throw 'Registration failed' }
    }
    function Confirm-AegisNewIdentity { if ($Case -eq 'collision') { throw 'Existing user' } }
    function New-LocalUser($Name,[switch]$Disabled,$Password,$Description) {
        Assert-Qualification ($Name -ceq 'AegisSvc' -and $Disabled)
        $sim.created++
        return $account
    }
    function Get-LocalUser($Name) {
        Assert-Qualification ($Name -ceq 'AegisSvc')
        if ($Case -eq 'replacement') { $account.SID.Value = $known+'1' }
        return $account
    }
    function Get-LocalGroupMember($SID) {
        if (($SID -eq 'S-1-5-32-545' -and $sim.member) -or $Case -eq 'admin') { return $account }
        return [pscustomobject]@{SID=$owner.User}
    }
    function Add-LocalGroupMember($SID,$Member) {
        Assert-Qualification ($SID -ceq 'S-1-5-32-545' -and $Member.SID.Value -ceq $known -and !$sim.member)
        $sim.member = $Case -ne 'missing'
    }
    function Set-AegisPasswordRequirement {
        Assert-Qualification (!$account.Enabled)
        $sim.writes++
        if ($Case -ne 'unchanged') { $account.PasswordRequired = $true }
        if ($Case -eq 'changed') { $account.SID.Value = $known+'1' }
        if ($Case -eq 'native') { return 1 }
        return 0
    }
    function Enable-LocalUser($SID) {
        Assert-Qualification ($SID -ceq $known -and !$account.Enabled -and $account.PasswordRequired)
        $sim.enabled++
        $account.Enabled = $true
        if ($Case -eq 'interrupted') { throw 'Interrupted' }
    }
    function Disable-LocalUser($SID) {
        Assert-Qualification ($SID -ceq $known)
        $sim.disabled++
        $account.Enabled = $false
    }
    if ($Case -in @('collision','admin','replacement','native','unchanged','changed','missing')) {
        Assert-Blocked { New-AegisQualificationUser $cred }
        Assert-Qualification ($sim.created -eq [int]($Case -ne 'collision') -and !$account.Enabled -and
            $sim.writes -eq [int]($Case -in @('native','unchanged','changed','missing')) -and !$sim.enabled)
        return
    }
    $pin = New-AegisQualificationUser $cred
    Assert-Qualification ($pin -ceq $known -and !$account.Enabled -and $account.PasswordRequired -and
        $sim.created -eq 1 -and $sim.writes -eq [int]($Case -ne 'required'))
    if ($Case -eq 'lost') {
        $sim.member = $false
        Assert-Blocked { Register-AegisQualificationJob $folder $scheduler $owner $cred $pin }
        Assert-Qualification (!$account.Enabled -and !$sim.enabled -and !$sim.registered)
    } elseif ($Case -in @('registration','interrupted')) {
        Assert-Blocked { Register-AegisQualificationJob $folder $scheduler $owner $cred $pin }
        Assert-Qualification ($sim.enabled -eq 1 -and $sim.disabled -eq 1 -and !$account.Enabled -and
            $sim.registered -eq [int]($Case -eq 'registration'))
    } else {
        Register-AegisQualificationJob $folder $scheduler $owner $cred $pin
        Assert-Qualification ($account.Enabled -and $sim.enabled -eq 1 -and !$sim.disabled -and $sim.registered -eq 1)
    }
}

$pin = @{share='\\nas.invalid\home\AegisMaxBackup';principal='7'*64}
$sealed = @{status='sealed';name='aegis-20261229T224001Z-1234567890123456.aegis';sha256='5'*64
    bytes=34567;lineage='b'*64;held=$false;close='2026-12-29'}
$full = $sealed.Clone()
$full.status = 'verified'
$full += @{comparison='offline';mode='Backup';stale=$false;newer_evidence=$false;trading_enabled=$false}
$split = @{status='verified';name=$sealed.name;source_sha256=$sealed.sha256;lineage=$sealed.lineage
    close=$sealed.close;account_sha256='d'*64;shared_sha256='e'*64;recovery_hold=$true;trading_enabled=$false}
$status = $full.Clone()
$status += @{phase='complete';split=$split.Clone()}

function Test-Proof {
    $data = Get-AegisProofInput $pin $status $sealed $full $split
    $data['sid'] = $sid
    $result = ConvertFrom-AegisProbeText ($data | ConvertTo-Json -Compress)
    Assert-Qualification ($result.sid -ceq $sid -and $result.name -ceq $sealed.name -and
        $result.principal -ceq $pin.principal -and $result.sha256 -ceq $sealed.sha256)
}

function Test-QualificationMapping {
    $source = Get-AegisProofInput $pin $status $sealed $full $split
    $original = $source | ConvertTo-Json -Compress
    $identity = [pscustomobject]@{Value="$env:COMPUTERNAME\AegisSvc"; Account=$sid}
    $identity | Add-Member ScriptMethod Translate { return @{Value=$this.Account} }
    function Resolve-AegisWorkerAccount([string]$Pinned) {
        Assert-Qualification ($Pinned -ceq $sid)
        return $identity
    }
    $normal = ConvertFrom-AegisProbeText (New-AegisProbeProof $source $sid $false)
    $local = ConvertFrom-AegisProbeText (New-AegisProbeProof $source $sid $true)
    $stream = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($identity.Value))
    try { $expected = Get-AegisHash $stream } finally { $stream.Dispose() }
    Assert-Qualification ($normal.principal -ceq $pin.principal -and $local.principal -cne $normal.principal -and
        $local.principal -ceq $expected -and $local.sid -ceq $sid -and ($source | ConvertTo-Json -Compress) -ceq $original)
    foreach ($key in 'name','sha256','share','bytes','sid') {
        Assert-Qualification ($local.$key -ceq $normal.$key)
    }
    $identity.Account = $sid+'1'
    Assert-Blocked { New-AegisProbeProof $source $sid $true }
    $identity.Account = $sid
    $identity.Value = 'OTHER\AegisSvc'
    Assert-Blocked { New-AegisProbeProof $source $sid $true }
}
Test-QualificationMapping
Assert-Blocked {
    function Get-AegisHash { return $pin.principal }
    Test-QualificationMapping
}
Test-Proof
foreach ($change in @(
        @($pin,'share','\\nas.invalid\home\other'),@($pin,'principal',''),
        @($sealed,'sha256','2'*64),@($sealed,'held',$true),@($status,'phase','split'),
        @($full,'newer_evidence',$true),@($full,'trading_enabled',$true),@($full,'stale',$true),
        @($full,'name','other'),@($split,'recovery_hold',$false),@($split,'source_sha256','9'*64),
        @($split,'account_sha256','8'*64),@($split,'lineage','c'*64),@($status,'name','..\copy'))) {
    $row,$key,$value = $change
    $saved = $row[$key]
    $row[$key] = $value
    Assert-Blocked { Test-Proof }
    $row[$key] = $saved
}
Test-Proof

$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
foreach ($case in 'fresh','required','collision','admin','replacement','native','unchanged','changed','missing','lost','registration','interrupted') {
    Test-AegisFreshAccount $case
}
Assert-Blocked {
    function Assert-AegisServiceIdentity {}
    Test-AegisFreshAccount 'unchanged'
}
$definition = New-AegisQualificationDefinition $scheduler $sid
Assert-Qualification (!$definition.Settings.Enabled)
Assert-AegisQualificationDefinition $definition $sid
Assert-Blocked { Assert-AegisQualificationDefinition $definition 'S-1-5-21-101-202-303-1005' }
foreach ($change in @(
        @($definition.Principal,'RunLevel',1),@($definition.Principal,'LogonType',2),
        @($definition.Settings,'MultipleInstances',0),@($definition.Settings,'ExecutionTimeLimit','PT0S'),
        @($definition.Settings,'AllowDemandStart',$false),@($definition.Triggers.Item(1),'Enabled',$false),
        @($definition.Actions.Item(1),'Arguments','-File other.ps1'),
        @($definition.Actions.Item(1),'Path','other.exe'),@($definition.Triggers.Item(1),'Delay','PT5M'))) {
    $obj,$key,$value = $change
    $saved = $obj.$key
    $obj.$key = $value
    Assert-Blocked { Assert-AegisQualificationDefinition $definition $sid }
    $obj.$key = $saved
    Assert-AegisQualificationDefinition $definition $sid
}
$null = $definition.Actions.Create(0)
Assert-Blocked { Assert-AegisQualificationDefinition $definition $sid }

function Test-AegisNoStart {
    Assert-Qualification (Test-AegisQualificationPending 3 $false 29.9)
    Assert-Blocked { Test-AegisQualificationPending 3 $false 30 }
    Assert-Qualification (!(Test-AegisQualificationPending 3 $true 30))
    foreach ($state in 2,4) {
        Assert-Qualification (Test-AegisQualificationPending $state $false 31)
        Assert-Qualification (Test-AegisQualificationPending $state $true 359.9)
        Assert-Blocked { Test-AegisQualificationPending $state $true 360 }
    }
}
Test-AegisNoStart
Assert-Blocked {
    function Test-AegisQualificationPending { return $true }
    Test-AegisNoStart
}

function Start-AegisQualificationJob($Job) {
    Assert-Qualification $Job.Enabled
    if ($simulated -eq 30) { throw 'Simulated launch failure' }
    return $simulated
}
$fakeJob = [pscustomobject]@{Enabled=$false}
foreach ($simulated in 0,33,34,30) {
    if ($simulated -eq 30) { Assert-Blocked { Test-AegisQualificationJob $fakeJob } }
    else { Assert-Qualification ((Test-AegisQualificationJob $fakeJob) -eq $simulated) }
    Assert-Qualification ($fakeJob.Enabled -eq ($simulated -eq 0))
}

# Prove these regression cases detect removal of the guards.
Assert-Blocked {
    function Assert-AegisQualificationDefinition {}
    Assert-Blocked { Assert-AegisQualificationDefinition $definition $sid }
}
Assert-Blocked {
    function Assert-AegisTransport {}
    $split.recovery_hold = $false
    Assert-Blocked { Test-Proof }
}
Write-Output 'PASS account evidence, scheduler definitions and safety mutations'
