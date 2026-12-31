#requires -Version 5.1
# Dot-source only from the independently reviewed administrator stage.
function Get-RothOpsManifest($Check) {
    $imports=Get-RothOpsImports
    $pins=[ordered]@{}
    foreach ($area in $imports.Keys) {
        foreach ($leaf in $imports[$area]) {
            $source=Join-Path $Check.bases[$area] $leaf
            if ($area -ceq 'ops') { $source=Join-Path $PSScriptRoot $leaf }
            Assert-AegisRegular $source $false
            Assert-AegisTransport ([IO.FileInfo]::new($source).Length -gt 0)
            $hash=(Get-FileHash -LiteralPath $source).Hash
            if ($area -ceq 'engine' -and $leaf -ne 'proof.json') {
                Assert-AegisTransport ($hash -ceq (Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_backup\$leaf").Hash)
            }
            $pins["$area-$leaf"]=$hash
        }
    }
    $record=[ordered]@{version=1;build=$Check.build511;sid=$Check.sid;run=$Check.run;reader=$Check.build
        support=$Check.support;engine=$Check.engine;files=$pins}
    $raw=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Depth 4 -Compress))
    $stream=[IO.MemoryStream]::new($raw)
    try { $pin=Get-AegisHash $stream } finally { $stream.Dispose() }
    Assert-AegisTransport (!$Check.pin -or $Check.pin -ceq $pin)
    $Check.pin=$pin
    return ,$raw
}

function Confirm-RothOpsPackage($Check,$Root) {
    $bases=$Check.bases.Clone()
    $bases.ops=$Root
    $record=Read-RothOpsPin $bases $Check.pin
    Assert-RothOpsAccess $bases $record $Check.sid
}

function Publish-RothOpsPackage($Check,$Raw) {
    $qualificationRoot=Join-Path $Check.parent ('AegisMaxRoth511.stage-'+[guid]::NewGuid().ToString('N'))
    $root=$Check.bases.ops
    Assert-AegisTransport ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($root)) -ceq $Check.parent -and
        !(Test-Path -LiteralPath $root -ErrorAction Stop))
    New-AegisQualificationFolder $Check.sid
    foreach ($leaf in Get-RothOpsFiles) {
        Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $leaf)))
    }
    Write-AegisQualificationFile 'release.json' $Raw
    Write-AegisQualificationFile 'HOLD' ([Text.Encoding]::ASCII.GetBytes('HELD'))
    Write-AegisQualificationFile 'install.lock' ([byte[]]::new(0))
    Confirm-RothOpsPackage $Check $qualificationRoot
    [IO.Directory]::Move($qualificationRoot,$root)
    Confirm-RothOpsPackage $Check $root
}

function Set-RothOpsStop($Root,$Sid) {
    Assert-RothReaderAccess $Root $true $Sid
    $qualificationRoot=$Root
    $path="$Root\STOP"
    if (!(Test-Path -LiteralPath $path -ErrorAction Stop)) {
        Write-AegisQualificationFile 'STOP' ([Text.Encoding]::ASCII.GetBytes('STOP'))
        $handle=[IO.File]::Open($path,'Open','Write','Read')
        try { $handle.Flush($true) } finally { $handle.Dispose() }
    }
    Assert-RothReaderText $path 'STOP' $Sid
    return [ordered]@{held=$true;trading=$false;stop=$true}
}

function Confirm-RothOpsHost($Check) {
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    Confirm-RothReaderHost $Check
    $reader=Confirm-RothReaderPackage $Check.root $Check $true
    $Check.run=$reader.run
    Assert-RothReaderPrivate $Check.private $true $Check.sid
    Assert-AegisTransport (!(Test-Path -LiteralPath "$($Check.private)\identity.hold" -ErrorAction Stop))
    return ,(Get-RothOpsManifest $Check)
}

function Read-RothOpsPrivate($Path,$Sid) {
    Assert-RothReaderPrivate $Path $false $Sid
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 8192)
    $text=[IO.File]::ReadAllText($Path)
    $row=$text|ConvertFrom-Json
    Assert-AegisTransport ($text.Equals(($row|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal))
    return $row
}

function Assert-RothOpsTimes($Check,$Receipt,[long]$Stamp,[long]$Now) {
    Assert-AegisSplitKeys $Receipt @('pin','boot','started','observed','session','sha256')
    Assert-AegisTransport ($Receipt.pin -is [string] -and $Receipt.pin -ceq $Check.pin -and
        $Receipt.boot -is [long] -and $Receipt.boot -eq $Check.boot -and $Stamp -ge $Check.boot -and
        $Stamp -le $Now -and $Now-$Stamp -lt 480000 -and
        $Receipt.started -is [long] -and $Receipt.started -ge $Stamp-2000 -and $Receipt.started -ge $Check.boot -and
        $Receipt.observed -is [long] -and $Receipt.observed -ge $Receipt.started -and
        $Receipt.observed -lt $Stamp+240000 -and $Receipt.observed -le $Now -and
        $Receipt.session -is [string] -and $Receipt.session -cmatch '\A[a-f0-9]{64}\z' -and
        $Receipt.sha256 -is [string] -and $Receipt.sha256 -cmatch '\A[a-f0-9]{64}\z')
}

function Read-RothOpsStatus($Check,[datetime]$Stamp) {
    $session=Read-RothReaderReceipt $Check session $Stamp
    Assert-RothReaderPrivate $Check.private511 $true $Check.sid
    $receipt=Read-RothOpsPrivate "$($Check.private511)\completion.json" $Check.sid
    $when=[datetimeoffset]::new($Stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
    Assert-RothOpsTimes $Check $receipt $when (Get-RothReaderClock)
    $path="$($Check.service)\ops.json"
    $status=Read-RothOpsPrivate $path $Check.sid
    Assert-AegisSplitKeys $status @('version','held','trading','bound','boot','next','generation','observed','stop','session','evidence','drill','archive')
    Assert-RothOpsFlags $status
    Assert-AegisTransport ($status.stop -is [bool] -and $status.stop -eq (Get-RothOpsStop $Check.bases.ops $Check.sid) -and
        $status.archive -is [string] -and $status.archive -cin 'missing','verified' -and
        $status.boot -is [long] -and $status.boot -eq $receipt.boot -and
        $status.session -is [string] -and $status.session -ceq $receipt.session -and
        $status.observed -is [long] -and $status.observed -eq $receipt.observed -and
        $status.drill.checked -ge $receipt.boot -and
        (Get-FileHash -LiteralPath $path).Hash -ieq $receipt.sha256 -and
        (Get-FileHash -LiteralPath "$($Check.service)\session.json").Hash -ieq $receipt.session)
    $reading=Read-RothOpsPrivate "$($Check.private)\session.json" $Check.sid
    $report=[pscustomobject]@{session=$reading.report;evidence=$status.evidence;drill=$status.drill}
    Assert-RothOpsReport $report $receipt.started $receipt.observed
    Assert-AegisTransport ($report.session.result -ceq $session -and $reading.sha256 -ceq $receipt.session -and
        $report.evidence.issue -cne 'identity' -and $report.evidence.detail -cne 'identity')
    $selected="$($Check.service)\current.json"
    Assert-RothReaderPrivate $selected $false $Check.sid
    $source=[IO.File]::Open($selected,'Open','Read',[IO.FileShare]'ReadWrite, Delete')
    try {
        Assert-AegisTransport ($source.Length -gt 0 -and $source.Length -le 1MB)
        $reader=[IO.StreamReader]::new($source)
        try { $selection=$reader.ReadToEnd()|ConvertFrom-Json } finally { $reader.Dispose() }
    } finally { $source.Dispose() }
    $frame=Read-RothOpsPrivate "$($Check.service)\session.json" $Check.sid
    Assert-AegisTransport ($status.next -is [string] -and $status.next -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and
        $status.generation -is [string] -and $status.generation -ceq $frame.shared_sha256 -and
        $status.next -ceq $selection.result.next -and $selection.result.shared_sha256 -ceq $frame.shared_sha256 -and
        $selection.result.close -ceq $frame.close -and $selection.result.lineage -ceq $frame.lineage)
    $alert=Get-RothOpsAlert $status (Get-RothReaderClock) $receipt.boot $receipt.session $Check.private511 $Check.sid
    return [ordered]@{held=$true;trading=$false;bound=$false;stop=$status.stop;scheduled=$true;alert=$alert
        session=$session;observed=$status.observed;evidence=$status.evidence;drill=$status.drill;archive=$status.archive}
}

function Confirm-RothOpsTimer($Folder,$Check,$Stamp=$null) {
    $job=Get-RothOpsJob $Folder $Check $true
    Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
        (!$Stamp -or $Stamp -eq $job.LastRunTime))
    if ($job.LastTaskResult -ne 0) {
        if ($job.LastTaskResult -is [int] -and ($job.LastTaskResult -eq 511 -or
            ($job.LastTaskResult -gt 511000 -and $job.LastTaskResult -lt 513000))) { $Check.failure=$job.LastTaskResult }
        throw 'Failed task'
    }
    $status=Read-RothOpsStatus $Check $job.LastRunTime
    $again=Get-RothOpsJob $Folder $Check $true
    Assert-AegisTransport ($again.Enabled -and $again.State -eq 3 -and !$again.GetInstances(0).Count -and
        $again.LastTaskResult -eq 0 -and $again.LastRunTime -eq $job.LastRunTime)
    return $status
}

function Write-RothOpsRollback($Check) {
    $qualificationRoot=$Check.bases.ops
    if (Test-Path -LiteralPath "$qualificationRoot\retry.claim" -ErrorAction Stop) { return }
    $marker=[ordered]@{pin=$Check.pin;restored=(Get-RothReaderClock)}
    $text=$marker|ConvertTo-Json -Compress
    Write-AegisQualificationFile 'rollback.json' ([Text.Encoding]::ASCII.GetBytes($text))
    Assert-RothReaderText "$qualificationRoot\rollback.json" $text $Check.sid
}

function Assert-RothOpsRetry($Folder,$Check) {
    $root=$Check.bases.ops
    Assert-AegisTransport (!(Test-Path -LiteralPath "$root\retry.claim" -ErrorAction Stop))
    $path="$root\rollback.json"
    Assert-RothReaderAccess $path $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 256)
    $text=[IO.File]::ReadAllText($path)
    $marker=$text|ConvertFrom-Json
    Assert-AegisSplitKeys $marker @('pin','restored')
    Assert-AegisTransport ($text.Equals(($marker|ConvertTo-Json -Compress),[StringComparison]::Ordinal) -and
        $marker.pin -is [string] -and $marker.pin -ceq $Check.pin -and $marker.restored -is [long] -and
        $marker.restored -gt 0 -and $marker.restored -le (Get-RothReaderClock))
    $original=Get-RothOpsJob $Folder $Check $false
    Assert-AegisTransport ($original.Enabled -and $original.State -eq 3 -and !$original.GetInstances(0).Count -and
        $original.LastTaskResult -eq 0 -and
        [datetimeoffset]::new($original.LastRunTime.ToUniversalTime()).ToUnixTimeMilliseconds() -gt $marker.restored)
    $null=Read-RothReaderReceipt $Check session $original.LastRunTime
    if (Test-Path -LiteralPath $Check.private511 -ErrorAction Stop) {
        Assert-RothReaderPrivate $Check.private511 $true $Check.sid
        foreach ($entry in Get-ChildItem -LiteralPath $Check.private511 -Force) {
            Assert-RothReaderPrivate $entry.FullName $false $Check.sid
            if ($entry.Name -ceq 'ops.lock') {
                $probe=[IO.File]::Open($entry.FullName,'Open','Read','None')
                try { Assert-AegisTransport ($probe.Length -eq 0) } finally { $probe.Dispose() }
            } else {
                Assert-AegisTransport ($entry.Name -ceq 'completion.json' -and $entry.Length -eq 4 -and
                    [IO.File]::ReadAllText($entry.FullName) -ceq 'null')
            }
        }
    }
}

function New-RothOpsRetry($Folder,$Check) {
    $qualificationRoot=$Check.bases.ops
    Assert-RothOpsRetry $Folder $Check
    Write-AegisQualificationFile 'retry.claim' ([Text.Encoding]::ASCII.GetBytes($Check.pin))
    Assert-RothReaderText "$qualificationRoot\retry.claim" $Check.pin $Check.sid
}

function Install-RothOpsTask($Scheduler,$Folder,$Check,$Credential) {
    $Check.phase='disable Session'
    $old=Get-RothOpsJob $Folder $Check $false
    Assert-AegisTransport $old.Enabled
    try {
        Suspend-RothOpsJob $Folder $Check $false
        $Check.phase='update Session'
        Set-RothOpsJob $Scheduler $Folder $Check $Credential $true
        $Check.phase='enable Session'
        Confirm-RothOpsPackage $Check $Check.bases.ops
        $launch=Enable-RothOpsJob $Folder $Check $true
        $Check.phase='natural five-minute timer'
        $stamp=Wait-RothOpsJob $Folder $Check $launch
        $Check.phase='fresh worker result'
        $null=Confirm-RothOpsHost $Check
        Confirm-RothOpsPackage $Check $Check.bases.ops
        $status=Confirm-RothOpsTimer $Folder $Check $stamp
        $Check.phase='offline qualification'
        Assert-AegisTransport ($status.drill.issue -ceq 'none' -and $status.archive -ceq 'verified' -and
            $status.drill.checked -ge [datetimeoffset]::new($stamp.ToUniversalTime().AddSeconds(-2)).ToUnixTimeMilliseconds())
        return $status
    } catch {
        $failedPhase=$Check.phase
        $Check.phase="rollback after $failedPhase (review required)"
        Restore-RothOpsJob $Scheduler $Folder $Check $Credential
        $Check.phase="$failedPhase (original Session restored)"
        Write-RothOpsRollback $Check
        throw
    }
}

function Invoke-RothOpsInstall($Step511,$Build511,$Build59,$Build55,$Proof54) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $check511=@{phase='preflight';failure=0;run='';pin='';boot=0;market='';build=$Build59;support=$Build55;engine=$Proof54
        build511=$Build511;parent='C:\ProgramData';private='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth59'
        private511='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth511';service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
    try {
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\task.ps1"
        . "$PSScriptRoot\..\aegis_reader\worker.ps1"
        . "$PSScriptRoot\task.ps1"
        . "$PSScriptRoot\worker.ps1"
        . "$PSScriptRoot\alerts.ps1"
        Assert-AegisTransport ($Step511 -is [string] -and $Step511 -cin 'Check','Install','Verify','Recover','Stop','Retry' -and
            $Build511 -is [string] -and $Build511 -cmatch '\A[a-f0-9]{40}\z' -and $Build511 -cnotin $Build59,$Build55)
        Assert-RothReaderPins $Build59 $Build55 $Proof54 Verify
        $check511.bases=Get-RothOpsBases
        $check511.root=$check511.bases.reader
        $check511.sid=(Get-LocalUser -Name AegisSvc).SID.Value
        Assert-AegisRegular $check511.parent $true
        if ($Step511 -ceq 'Stop') { return Set-RothOpsStop $check511.bases.ops $check511.sid }
        $scheduler511=Get-AegisRecoveryScheduler
        $folder511=$scheduler511.GetFolder('\')
        $check511.files=Get-RothReaderSources
        $raw511=Confirm-RothOpsHost $check511
        $root511=$check511.bases.ops
        if ($Step511 -cin 'Check','Install') {
            $check511.phase='original Session'
            $old511=Get-RothOpsJob $folder511 $check511 $false
            Assert-AegisTransport ($old511.Enabled -and !(Test-Path -LiteralPath $root511 -ErrorAction Stop) -and
                !(Test-Path -LiteralPath $check511.private511 -ErrorAction Stop))
            if ($Step511 -ceq 'Check') { return [ordered]@{ready=$true;held=$true;trading=$false} }
        } else {
            $check511.phase='installed package'
            Confirm-RothOpsPackage $check511 $root511
            if ($Step511 -ceq 'Verify') { return Confirm-RothOpsTimer $folder511 $check511 }
            if ($Step511 -ceq 'Retry') { Assert-RothOpsRetry $folder511 $check511 }
        }
        $check511.phase='local service prompt'
        $account511="$env:COMPUTERNAME\AegisSvc"
        $cred511=Get-Credential -UserName $account511 -Message 'Existing AegisSvc password for the held read-only Session task. No trading.'
        try {
            Assert-AegisTransport ($cred511 -and $cred511.UserName -ieq $account511 -and $cred511.Password.Length -gt 0)
            $check511.phase='post-prompt verification'
            $null=Confirm-RothOpsHost $check511
            if ($Step511 -ceq 'Install') {
                Assert-AegisTransport (!(Test-Path -LiteralPath $check511.private511 -ErrorAction Stop))
                Publish-RothOpsPackage $check511 $raw511
            }
            $lock511=[IO.File]::Open("$root511\install.lock",'Open','ReadWrite','Read')
            try {
                Confirm-RothOpsPackage $check511 $root511
                if ($Step511 -ceq 'Recover') {
                    $check511.phase='restore original Session'
                    Restore-RothOpsJob $scheduler511 $folder511 $check511 $cred511
                    return [ordered]@{held=$true;trading=$false;original=$true}
                }
                if ($Step511 -ceq 'Retry') { New-RothOpsRetry $folder511 $check511 }
                return Install-RothOpsTask $scheduler511 $folder511 $check511 $cred511
            } finally { $lock511.Dispose() }
        } finally { if ($cred511) { $cred511.Password.Dispose() } }
    } catch {
        $suffix=if ($check511.failure) { " worker $($check511.failure)" } else { '' }
        throw "Held operations blocked during $($check511.phase)$suffix"
    }
}
