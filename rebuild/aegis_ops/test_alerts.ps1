#requires -Version 5.1
# In-memory receipts and marker. No real file checks, writes or network.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\split_smb.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\alerts.ps1"

function Assert-AegisTransport([bool]$Condition) {
    if (!$Condition) { throw "Operator alert regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Alert([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Invalid alert accepted at line $($MyInvocation.ScriptLineNumber)"
}
$privatePath=Join-Path $PSScriptRoot 'fake'
$marker=Join-Path $privatePath 'alert.json'
$fake=@{text=$null;writes=0;privileged=0}
function Test-Path($LiteralPath,$ErrorAction) {
    Assert-AegisTransport ($LiteralPath -ceq $marker -and $ErrorAction -ceq 'Stop')
    return $null -ne $fake.text
}
function Read-RothReaderData($Path,$Limit) {
    Assert-AegisTransport ($Path -ceq $marker -and $Limit -eq 8192)
    return $fake.text
}
function Read-RothOpsPrivate($Path,$Sid) {
    Assert-AegisTransport ($Path -ceq $marker -and $Sid -ceq 'synthetic')
    $fake.privileged++
    return $fake.text|ConvertFrom-Json
}
function Write-RothReaderData($Path,$Text) {
    Assert-AegisTransport ($Path -ceq $marker -and $Text.Length -lt 8192)
    $fake.text=$Text
    $fake.writes++
}

$start=[DateTimeOffset]::Parse('2026-12-31T14:32:00Z').ToUnixTimeMilliseconds()
$boot=$start-7200000
$hash='a'*64
function New-Status([long]$At=$start) {
    $e=[pscustomobject]@{version=1;held=$true;trading=$false;bound=$false;checked=$At
        issue='none';identity=$true;roth='owner';assets=21;positions=0;orders=0;activities=0
        missing=0;obligations='clear';funding='observed';clock='opening';marks=21;detail='none'}
    $d=[pscustomobject]@{version=1;held=$true;trading=$false;bound=$false;checked=$At;issue='none';scenarios=1}
    return [pscustomobject]@{version=1;held=$true;trading=$false;bound=$false;boot=$boot;observed=$At
        next='2026-12-31';generation='b'*64;session=$hash;stop=$false;evidence=$e;drill=$d;archive='verified'}
}
function Alert-For($Record,[long]$Now=$Record.observed,$Sid=$null) {
    return Get-RothOpsAlert $Record $Now $Record.boot $hash $privatePath $Sid
}

Assert-AegisTransport ((Get-RothAlertStart '2026-07-01') -eq [DateTimeOffset]::Parse('2026-07-01T13:32:00Z').ToUnixTimeMilliseconds())
Assert-AegisTransport ((Get-RothAlertStart '2026-12-31') -eq $start)
Reject-Alert { Get-RothAlertStart '2027-01-02' }
Reject-Alert { Get-RothAlertStart '2026-11-31' }
Reject-Alert { Alert-For $null $start }
Reject-Alert { Alert-For (New-Status) ($start+480000) }
Reject-Alert { Alert-For (New-Status) ($start-1) }
Reject-Alert { Get-RothOpsAlert (New-Status) $start ($boot-1) $hash $privatePath }
Reject-Alert { $s=New-Status; $s.session='c'*64; Alert-For $s }
Reject-Alert { $s=New-Status; $s.bound=$true; Alert-For $s }
Reject-Alert { $s=New-Status; $s.evidence.trading=$true; Alert-For $s }
Reject-Alert { $s=New-Status; $s.drill.checked=$boot-1; Alert-For $s }
Reject-Alert { $s=New-Status; $s.evidence.checked=$start-480000; Alert-For $s }
Assert-AegisTransport ((Alert-For (New-Status) ($start+479999)).opening -ceq 'observed')
Assert-AegisTransport ((Alert-For (New-Status ($start-1))).opening -ceq 'pending')
Assert-AegisTransport ((Alert-For (New-Status ($start+779999))).opening -ceq 'observed')
$missed=Alert-For (New-Status ($start+780000))
Assert-AegisTransport ($missed.opening -ceq 'missed' -and $missed.actions -match 'Do not retry late')
foreach ($mutate in @(
    { $s.stop=$true }, { $s.drill.issue='blocked' }, { $s.evidence.funding='empty' },
    { $s.evidence.identity=$false }, { $s.evidence.marks-- }, { $s.evidence.obligations='unknown' },
    { $s.evidence.orders++ }, { $s.evidence.positions++ }, { $s.evidence.activities++ },
    { $s.evidence.issue='marks' }, { $s.evidence.detail='history_flow' }, { $s.evidence.clock='outside' },
    { $s.evidence.missing=31 }, { $s.drill.checked=$start-1 }
)) {
    $s=New-Status
    & $mutate
    Assert-AegisTransport ((Alert-For $s).opening -ceq 'due')
}
$s=New-Status ($start+70001)
$s.drill.checked=$start
Assert-AegisTransport ((Alert-For $s).opening -ceq 'due')
$s=New-Status
$s.stop=$true
$s.archive='missing'
$s.evidence.issue='obligations'
$s.evidence.detail='transfer_visibility'
$a=Alert-For $s
Assert-AegisTransport ($a.actions.Count -eq 4 -and $a.actions[0] -ceq 'Trading suspended. Contact Mipsu.' -and
    $a.actions[1] -match 'NAS' -and $a.actions[2] -match 'settlement' -and $a.actions[3] -match 'Session')
$s.evidence.issue='private raw message'
$s.evidence.detail='private raw message'
Assert-AegisTransport (((Alert-For $s)|ConvertTo-Json -Compress) -cnotmatch 'private raw message|'+$hash)

$s=New-Status
$s.evidence.obligations='unknown'
$s.evidence.issue='obligations'
$s.evidence.funding='unknown'
foreach ($mask in 0..31) {
    $s.evidence.missing=$mask
    $a=Alert-For $s
    $expected=@(
        if ($mask -band 1) { 'accrued_fees' }
        if ($mask -band 2) { 'pending_transfer_in' }
        if ($mask -band 4) { 'pending_transfer_out' }
        if ($mask -band 8) { 'pending_reg_taf_fees' }
        if ($mask -band 16) { 'intraday_adjustments' }
    )
    Assert-AegisTransport (($a.missing -join ',') -ceq ($expected -join ',') -and $a.opening -ceq 'due' -and
        (($mask -eq 0 -and $a.funding -ceq 'unverified') -or ($mask -gt 0 -and $a.funding -ceq 'missing_fields')))
}
$s.evidence.missing=6
$s.evidence.orders=1
$s.evidence.activities=2
$s.evidence.positions=3
$s.evidence.obligations='present'
$s.evidence.funding='discrepancy'
$s.archive='missing'
$s.stop=$true
$a=Alert-For $s
Assert-AegisTransport ($a.funding -ceq 'obligations' -and !$a.trading -and !$a.bound -and
    ($a.missing -join ',') -ceq 'pending_transfer_in,pending_transfer_out')
foreach ($reason in 'reported_obligations','open_orders','existing_positions','operator_stop','archive_unverified',
    'unreconciled_activities','cash_buying_power_discrepancy','missing_obligation_fields','funding_unverified') {
    Assert-AegisTransport ($reason -cin $a.blockers)
}
$s.evidence.missing=-1
$s.evidence.obligations='unknown'
$s.evidence.funding='unknown'
$s.evidence.orders=-1
$a=Alert-For $s
Assert-AegisTransport ($a.funding -ceq 'unverified' -and !$a.missing.Count -and
    'orders_unverified' -cin $a.blockers -and 'obligations_unverified' -cin $a.blockers)
$s.evidence.missing=32
Reject-Alert { Alert-For $s }

$a=Alert-For (New-Status)
Assert-AegisTransport ($a.held -and !$a.trading -and !$a.bound -and $a.opening -ceq 'observed' -and !$a.actions.Count)
Assert-AegisTransport ($a.basis -ceq 'prior-close-v1' -and $a.funding -ceq 'observed_only' -and !$a.missing.Count)
foreach ($reason in 'read_only_role','live_execution_not_authorized','settlement_unverified',
    'posted_proceeds_permission_unverified','independent_close_unverified','account_unbound','capital_mandate_absent',
    'exclusive_control_unverified','live_journal_recovery_unverified','owner_release_required') {
    Assert-AegisTransport ($reason -cin $a.blockers)
}
Write-RothOpsAlert $a $privatePath
$saved=$fake.text
$fake.text=$saved.Replace('prior-close-v1','legacy')
Reject-Alert { Alert-For (New-Status) }
$fake.text=$saved
$s=New-Status ($start+780000)
$s.evidence.clock='outside'
$s.evidence.issue='window'
$b=Alert-For $s
Write-RothOpsAlert $b $privatePath
Assert-AegisTransport ($fake.writes -eq 1 -and $b.witnessed -eq $start -and $b.opening -ceq 'observed')
$s.boot=$start+1000
$s.drill.checked=$s.boot
Assert-AegisTransport ((Alert-For $s $s.observed 'synthetic').opening -ceq 'observed' -and $fake.privileged -eq 1)
$s.generation='d'*64
Assert-AegisTransport ((Alert-For $s).opening -ceq 'missed')
$s.generation='b'*64
$s.next='2027-01-04'
Assert-AegisTransport ((Alert-For $s).opening -ceq 'pending')
$s.next='2026-12-31'
$s.archive='missing'
Write-RothOpsAlert (Alert-For $s) $privatePath
Assert-AegisTransport ($fake.writes -eq 2)
$fake.text=$fake.text.Replace([string]$start,[string]($start-1))
Reject-Alert { Alert-For $s }
$fake.text='{}'
Reject-Alert { Alert-For $s }
'Roth held operator alert checks passed'
