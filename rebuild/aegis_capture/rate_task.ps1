#requires -Version 5.1
# Load only inside Invoke-RothRateInstall. Reuse the demand job verifier,
# registration, exclusive start and retirement with a distinct name and path.
param([switch]$Replay,[switch]$Notices,[switch]$Spin,[switch]$Duplicate,[switch]$Inventory,[switch]$Watch)
. "$PSScriptRoot\task.ps1"
if ($Watch) {
    if (!$Replay -or !$Notices -or !$Spin -or !$Duplicate -or !$Inventory) { throw 'Invalid watch mode' }
    function Get-RothCaptureTaskName { return 'Aegis 5.67 Roth Watch Review' }
    function Get-RothCaptureFailure { return 567 }
} elseif ($Inventory) {
    if (!$Replay -or !$Notices -or !$Spin -or !$Duplicate) { throw 'Invalid inventory mode' }
    function Get-RothCaptureTaskName { return 'Aegis 5.65 Roth Identity Inventory' }
    function Get-RothCaptureFailure { return 565 }
} elseif ($Duplicate) {
    if (!$Replay -or !$Notices -or !$Spin) { throw 'Invalid duplicate mode' }
    function Get-RothCaptureTaskName { return 'Aegis 5.64 Roth Duplicate Review' }
    function Get-RothCaptureFailure { return 564 }
} elseif ($Spin) {
    if (!$Replay -or !$Notices) { throw 'Invalid spin mode' }
    function Get-RothCaptureTaskName { return 'Aegis 5.54 Roth Spin Review' }
    function Get-RothCaptureFailure { return 554 }
} elseif ($Notices) {
    function Get-RothCaptureTaskName { return 'Aegis 5.53 Roth Announcement Review' }
    function Get-RothCaptureFailure { return 553 }
} elseif ($Replay) {
    function Get-RothCaptureTaskName { return 'Aegis 5.48 Roth Paired Replay' }
    function Get-RothCaptureFailure { return 548 }
} else {
    function Get-RothCaptureTaskName { return 'Aegis 5.40 Roth Rate Review' }
    function Get-RothCaptureFailure { return 540 }
}
function Get-RothCaptureProgram { return 'C:\ProgramData\AegisMaxRoth'+(Get-RothCaptureFailure) }
function Get-RothCapturePrivateRoot { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth'+(Get-RothCaptureFailure) }
function Assert-PreviousCaptureAbsent($Folder) {
    $all='Aegis 5.32 Roth Capture','Aegis 5.33 Roth Capture','Aegis 5.40 Roth Rate Review',
        'Aegis 5.44 Roth Rate Replay','Aegis 5.46 Roth Replay Diagnostic','Aegis 5.48 Roth Paired Replay',
        'Aegis 5.53 Roth Announcement Review','Aegis 5.54 Roth Spin Review','Aegis 5.64 Roth Duplicate Review',
        'Aegis 5.65 Roth Identity Inventory','Aegis 5.67 Roth Watch Review'
    $self=Get-RothCaptureTaskName
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object {
        $_.Name -in $all -and $_.Name -ne $self
    }).Count -eq 0)
}
function Assert-RothCaptureSlot($Folder,$Check=$null,[switch]$Completed) {
    Assert-RothWriterWindow $Folder $Check -Completed:$Completed -Rate
}
