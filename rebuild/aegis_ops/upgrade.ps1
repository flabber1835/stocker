#requires -Version 5.1
# Owner-only 5.11 -> 5.15 upgrade from an independently verified stage.
function Get-RothOpsCheckpoint($Old) {
    $root=$Old.private511
    Assert-RothReaderPrivate $root $true $Old.sid
    $pin=Read-RothOpsPrivate "$root\archive.json" $Old.sid
    Assert-AegisSplitKeys $pin @('sha')
    Assert-AegisTransport ($pin.sha -is [string] -and $pin.sha -cmatch '\A[a-f0-9]{64}\z')
    $marker="$root\sent-$($pin.sha)"
    Assert-RothReaderPrivate $marker $false $Old.sid
    $path="$root\receipt-$($pin.sha).json"
    Assert-RothReaderPrivate $path $false $Old.sid
    Assert-AegisTransport ([IO.FileInfo]::new($marker).Length -eq 0 -and
        [IO.FileInfo]::new($path).Length -gt 0 -and [IO.FileInfo]::new($path).Length -le 4096 -and
        (Get-FileHash -LiteralPath $path).Hash -ieq $pin.sha)
    return $pin.sha
}

function Confirm-RothOpsPrior($Folder,$Check) {
    # Verify that a working, previously qualified original can be restored.
    # Do not reuse its quote-era observations or witness as 5.15 evidence.
    $old=$Check.previous
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        $job=Get-RothOpsJob $Folder $Check $false
        Assert-AegisTransport ($job.Enabled -and $timer.Elapsed.TotalSeconds -lt 255)
        if ($job.State -eq 3 -and !$job.GetInstances(0).Count) { break }
        Start-Sleep -Seconds 2
    } while ($true)
    Assert-AegisTransport ($job.LastTaskResult -eq 0)
    $stamp=$job.LastRunTime
    $null=Read-RothReaderReceipt $old session $stamp
    $receipt=Read-RothOpsPrivate "$($old.private511)\completion.json" $old.sid
    $when=[datetimeoffset]::new($stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
    Assert-RothOpsTimes $old $receipt $when (Get-RothReaderClock)
    $path="$($old.service)\ops.json"
    $status=Read-RothOpsPrivate $path $old.sid
    Assert-RothOpsFlags $status
    Assert-AegisTransport ($status.boot -eq $old.boot -and $status.observed -eq $receipt.observed -and
        $status.session -ceq $receipt.session -and $status.archive -ceq 'verified' -and
        $status.drill.issue -ceq 'none' -and $status.drill.checked -ge $old.boot -and
        (Get-FileHash -LiteralPath $path).Hash -ieq $receipt.sha256 -and
        (Get-FileHash -LiteralPath "$($old.service)\session.json").Hash -ieq $receipt.session -and
        (Get-RothOpsCheckpoint $old) -ceq $Check.checkpoint)
    $again=Get-RothOpsJob $Folder $Check $false
    Assert-AegisTransport ($again.Enabled -and $again.State -eq 3 -and !$again.GetInstances(0).Count -and
        $again.LastTaskResult -eq 0 -and $again.LastRunTime -eq $stamp)
}

function Sync-RothOpsStop($Check) {
    # A secondary stop cannot disappear on rollback even if an operator
    # placed it in the new package instead of using the shared Stop action.
    $prior=$Check.previous.bases.ops
    if (Get-RothOpsStop $Check.bases.ops $Check.sid $prior) {
        $null=Set-RothOpsStop $prior $Check.sid
    }
}

function Invoke-RothOpsUpgrade($Step515,$Build515,$Build511,$Build59,$Build55,$Proof54) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $opsCheck=@{phase='preflight';failure=0;run='';pin='';boot=0;market='';build=$Build59;support=$Build55;engine=$Proof54
        build511=$Build511;parent='C:\ProgramData';private='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth59'
        private511='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth511';service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
    try {
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\task.ps1"
        . "$PSScriptRoot\..\aegis_reader\worker.ps1"
        . "$PSScriptRoot\install.ps1"
        . "$PSScriptRoot\task.ps1"
        . "$PSScriptRoot\worker.ps1"
        . "$PSScriptRoot\alerts.ps1"
        Assert-AegisTransport ($Step515 -is [string] -and $Step515 -cin 'Check','Install','Verify','Recover','Stop','Retry' -and
            $Build511 -is [string] -and $Build511 -cmatch '\A[a-f0-9]{40}\z' -and $Build511 -cnotin $Build59,$Build55 -and
            $Build515 -is [string] -and $Build515 -cmatch '\A[a-f0-9]{40}\z' -and $Build515 -cnotin $Build59,$Build55,$Build511)
        Assert-RothReaderPins $Build59 $Build55 $Proof54 Verify
        $opsCheck.bases=Get-RothOpsBases
        $opsCheck.root=$opsCheck.bases.reader
        $opsCheck.sid=(Get-LocalUser -Name AegisSvc).SID.Value
        Assert-AegisRegular $opsCheck.parent $true
        if ($Step515 -ceq 'Stop') { return Set-RothOpsStop $opsCheck.bases.ops $opsCheck.sid }
        $scheduler515=Get-AegisRecoveryScheduler
        $folder515=$scheduler515.GetFolder('\')
        $opsCheck.files=Get-RothReaderSources
        # Recompute both manifests independently. Only reviewed prior bytes
        # are used as references. Never import code from the prior stage.
        $oldCheck=$opsCheck.Clone()
        $oldCheck.priorStage=[IO.Path]::GetFullPath("$PSScriptRoot\..\prior-ops")
        Assert-AegisRegular $oldCheck.priorStage $true
        $opsCheck.previous=$oldCheck
        $opsCheck.bases=Get-RothOpsBases -Upgrade
        $opsCheck.build511=$Build515
        $opsCheck.private511='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth515'
        $raw515=Confirm-RothOpsHost $opsCheck
        $root515=$opsCheck.bases.ops
        if ($Step515 -cin 'Check','Install') {
            $opsCheck.phase='original 5.11 Session'
            Confirm-RothOpsPrior $folder515 $opsCheck
            Assert-AegisTransport (!(Test-Path -LiteralPath $root515 -ErrorAction Stop) -and
                !(Test-Path -LiteralPath $opsCheck.private511 -ErrorAction Stop))
            if ($Step515 -ceq 'Check') { return [ordered]@{ready=$true;held=$true;trading=$false} }
        } else {
            $opsCheck.phase='installed 5.15 package'
            Confirm-RothOpsPackage $opsCheck $root515
            if ($Step515 -ceq 'Verify') { return Confirm-RothOpsTimer $folder515 $opsCheck }
            if ($Step515 -ceq 'Retry') { Assert-RothOpsRetry $folder515 $opsCheck }
        }
        $opsCheck.phase='local service prompt'
        $account515="$env:COMPUTERNAME\AegisSvc"
        $cred515=Get-Credential -UserName $account515 -Message 'Existing AegisSvc password to update the held read-only Roth Session task. No trading.'
        try {
            Assert-AegisTransport ($cred515 -and $cred515.UserName -ieq $account515 -and $cred515.Password.Length -gt 0)
            $opsCheck.phase='post-prompt verification'
            $lock515=[IO.File]::Open("$($oldCheck.bases.ops)\install.lock",'Open','ReadWrite','Read')
            try {
                $null=Confirm-RothOpsHost $opsCheck
                if ($Step515 -ceq 'Install') {
                    Confirm-RothOpsPrior $folder515 $opsCheck
                    Assert-AegisTransport (!(Test-Path -LiteralPath $opsCheck.private511 -ErrorAction Stop))
                    $opsCheck.phase='protected stage'
                    Publish-RothOpsPackage $opsCheck $raw515
                }
                Confirm-RothOpsPackage $opsCheck $root515
                if ($Step515 -ceq 'Recover') {
                    $opsCheck.phase='restore 5.11 Session'
                    Sync-RothOpsStop $opsCheck
                    Restore-RothOpsJob $scheduler515 $folder515 $opsCheck $cred515
                    return [ordered]@{held=$true;trading=$false;original=$true}
                }
                if ($Step515 -ceq 'Retry') { New-RothOpsRetry $folder515 $opsCheck }
                return Install-RothOpsTask $scheduler515 $folder515 $opsCheck $cred515
            } finally { $lock515.Dispose() }
        } finally { if ($cred515) { $cred515.Password.Dispose() } }
    } catch {
        $suffix=if ($opsCheck.failure) { " worker $($opsCheck.failure)" } else { '' }
        throw "Held upgrade blocked during $($opsCheck.phase)$suffix"
    }
}
