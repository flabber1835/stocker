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
