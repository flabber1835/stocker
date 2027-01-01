#requires -Version 5.1
# Load only inside Invoke-RothRateInstall. Reuse the demand job verifier,
# registration, exclusive start and retirement with a distinct name and path.
. "$PSScriptRoot\task.ps1"
function Get-RothCaptureTaskName { return 'Aegis 5.40 Roth Rate Review' }
function Get-RothCaptureProgram { return 'C:\ProgramData\AegisMaxRoth540' }
function Get-RothCapturePrivateRoot { return 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth540' }
function Get-RothCaptureFailure { return 540 }
function Assert-PreviousCaptureAbsent($Folder) {
    Assert-AegisTransport (@($Folder.GetTasks(1) | Where-Object {
        $_.Name -in 'Aegis 5.32 Roth Capture','Aegis 5.33 Roth Capture'
    }).Count -eq 0)
}
function Assert-RothCaptureSlot($Folder,$Check=$null,[switch]$Completed) {
    Assert-RothWriterWindow $Folder $Check -Completed:$Completed -Rate
}
