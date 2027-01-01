#requires -Version 5.1
# Load only inside Invoke-RothRateInstall. Reuse the demand job verifier,
# registration, exclusive start and retirement with a distinct name and path.
param([switch]$Replay)
. "$PSScriptRoot\task.ps1"
if ($Replay) {
    function Get-RothCaptureTaskName { return 'Aegis 5.48 Roth Paired Replay' }
    function Get-RothCaptureFailure { return 548 }
} else {
    function Get-RothCaptureTaskName { return 'Aegis 5.40 Roth Rate Review' }
    function Get-RothCaptureFailure { return 540 }
}
function Get-RothCaptureProgram { return 'C:\ProgramData\AegisMaxRoth'+(Get-RothCaptureFailure) }
function Get-RothCapturePrivateRoot { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth'+(Get-RothCaptureFailure) }
function Assert-PreviousCaptureAbsent($Folder) {
    $other=if ((Get-RothCaptureFailure) -eq 548) { 'Aegis 5.40 Roth Rate Review' } else { 'Aegis 5.48 Roth Paired Replay' }
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object {
        $_.Name -in 'Aegis 5.32 Roth Capture','Aegis 5.33 Roth Capture','Aegis 5.44 Roth Rate Replay','Aegis 5.46 Roth Replay Diagnostic',$other
    }).Count -eq 0)
}
function Assert-RothCaptureSlot($Folder,$Check=$null,[switch]$Completed) {
    Assert-RothWriterWindow $Folder $Check -Completed:$Completed -Rate
}
