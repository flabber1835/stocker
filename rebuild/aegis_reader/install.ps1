#requires -Version 5.1
# Dot-source from the protected, independently hash-verified owner stage.
function Assert-RothReaderPins($Build59,$Build55,$Proof54,$Step59) {
    Assert-AegisTransport ($Build59 -is [string] -and $Build59 -cmatch '\A[a-f0-9]{40}\z' -and
        $Build55 -is [string] -and $Build55 -cmatch '\A[a-f0-9]{40}\z' -and $Build59 -cne $Build55 -and
        $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z' -and
        $Step59 -is [string] -and $Step59 -cin 'Check','Install','Verify','Disable','DisableTask')
}

function Get-RothReaderSources {
    $pins=[ordered]@{}
    foreach ($leaf in Get-RothReaderFiles) {
        $source=Join-Path $PSScriptRoot $leaf
        Assert-AegisRegular $source $false
        Assert-AegisTransport ([IO.FileInfo]::new($source).Length -gt 0)
        $pins[$leaf]=(Get-FileHash -LiteralPath $source).Hash
    }
    return $pins
}

function New-RothReaderBinding($Check) {
    Add-Type -AssemblyName System.Security
    $label='RothAccountNumber'
    $prompt='Confirm your Roth IRA number from the statement or account page in the Password box. Keep leading zeros. Allows one opening illustration and five-minute performance reads. No trades.'
    $credential=Get-Credential -UserName $label -Message $prompt
    try {
        Assert-AegisTransport ($credential -and $credential.UserName -ceq $label -and
            $credential.Password.Length -ge 6 -and $credential.Password.Length -le 32)
        $number=$credential.GetNetworkCredential().Password
        Assert-AegisTransport ([regex]::IsMatch($number,'\A[A-Za-z0-9]{6,32}\z'))
        $input59=[ordered]@{run=$Check.run;sid=$Check.sid;market=$Check.market;account_number=$number}
        $bytes=[Text.Encoding]::ASCII.GetBytes(($input59|ConvertTo-Json -Compress))
        try {
            return ,([Security.Cryptography.ProtectedData]::Protect($bytes,
                [Text.Encoding]::ASCII.GetBytes("AegisMaxRoth59:$($Check.run)"),
                [Security.Cryptography.DataProtectionScope]::LocalMachine))
        } finally { [array]::Clear($bytes,0,$bytes.Length) }
    } finally { if ($credential) { $credential.Password.Dispose() } }
}

function Confirm-RothReaderPackage($Path,$Check,[bool]$Qualified) {
    $record=Read-RothReaderRelease $Path $Check.sid $Qualified
    foreach ($key in 'sid','build','support','engine','market') {
        Assert-AegisTransport ($record.$key -ceq $Check.$key)
    }
    foreach ($leaf in Get-RothReaderFiles) { Assert-AegisTransport ($record.hashes.$leaf -ceq $Check.files[$leaf]) }
    if ($Check.run) { Assert-AegisTransport ($record.run -ceq $Check.run) }
    return $record
}

function Publish-RothReaderPackage($Check,[byte[]]$Sealed) {
    Assert-AegisTransport ($Sealed -and $Sealed.Length -gt 0 -and $Sealed.Length -le 16384)
    # The shared 5.5 owner-only helper binds its create-new writes to this local root.
    $qualificationRoot=Join-Path $Check.parent ('AegisMaxRoth59.stage-'+$Check.run)
    foreach ($path in $qualificationRoot,$Check.root) {
        Assert-AegisTransport ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($path)) -ceq $Check.parent)
    }
    New-AegisQualificationFolder $Check.sid
    $pins=[ordered]@{}
    foreach ($leaf in Get-RothReaderFiles) {
        Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $leaf)))
        $pins[$leaf]=$Check.files[$leaf]
    }
    Write-AegisQualificationFile 'HOLD' ([Text.Encoding]::ASCII.GetBytes('HELD'))
    Write-AegisQualificationFile 'binding.bin' $sealed
    $stream=[IO.MemoryStream]::new($sealed)
    try { $pins['binding.bin']=(Get-AegisHash $stream).ToUpperInvariant() }
    finally { $stream.Dispose() }
    $issued=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    $record=[ordered]@{run=$Check.run;sid=$Check.sid;build=$Check.build;support=$Check.support
        engine=$Check.engine;market=$Check.market;issued=$issued;hashes=$pins}
    Write-AegisQualificationFile 'release.json' ([Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Depth 4 -Compress)))
    $null=Confirm-RothReaderPackage $qualificationRoot $Check $false
    [IO.Directory]::Move($qualificationRoot,$Check.root)
    $null=Confirm-RothReaderPackage $Check.root $Check $false
}

function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
    Assert-AegisRegular $Path $Directory
    $acl=Get-Acl -LiteralPath $Path
    $type=[Security.Principal.SecurityIdentifier]
    Assert-AegisTransport ($acl.GetOwner($type).Value -ceq $Sid -and (!$Directory -or $acl.AreAccessRulesProtected))
    foreach ($entry in $acl.GetAccessRules($true,$true,$type)) {
        Assert-AegisTransport ($entry.IdentityReference.Value -cin $Sid,'S-1-5-18','S-1-5-32-544')
    }
}

function ConvertFrom-RothReaderReceipt([string]$Text,$Check,$Kind,[long]$Earliest,[long]$Now,$Digest59) {
    $receipt=$Text | ConvertFrom-Json
    Assert-AegisSplitKeys $receipt @('run','boot','observed','sha256','report')
    Assert-AegisTransport ($Text.Equals(($receipt|ConvertTo-Json -Compress -Depth 4),[StringComparison]::Ordinal) -and
        $receipt.run -is [string] -and $receipt.run -ceq $Check.run -and
        $receipt.sha256 -is [string] -and $receipt.sha256 -cmatch '\A[a-f0-9]{64}\z' -and $receipt.sha256 -ceq $Digest59 -and
        $receipt.boot -is [long] -and $receipt.boot -eq $Check.boot -and
        $receipt.observed -is [long] -and $receipt.observed -ge $receipt.boot -and
        $receipt.observed -ge $Earliest -and $receipt.observed -le $Now -and $Now-$receipt.observed -le 480000)
    Assert-RothReaderReport $receipt.report $Kind
    if ($Kind -ceq 'opening') { Assert-AegisTransport $receipt.report.identity }
    return $receipt.report.result
}

function Read-RothReaderReceipt($Check,$Kind,[datetime]$Stamp) {
    Assert-AegisTransport ($Kind -cin 'opening','session' -and
        !(Test-Path -LiteralPath "$($Check.private)\identity.hold" -ErrorAction Stop))
    $path=Join-Path $Check.private "$Kind.json"
    Assert-RothReaderPrivate $Check.private $true $Check.sid
    Assert-RothReaderPrivate $path $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 2048)
    $target=Join-Path $Check.service "$Kind.json"
    Assert-RothReaderPrivate $Check.service $true $Check.sid
    Assert-RothReaderPrivate $target $false $Check.sid
    Assert-AegisTransport ([IO.FileInfo]::new($target).Length -le 16384)
    $digest59=(Get-FileHash -LiteralPath $target).Hash.ToLowerInvariant()
    $first=[datetimeoffset]::new($Stamp.ToUniversalTime().AddSeconds(-2)).ToUnixTimeMilliseconds()
    return ConvertFrom-RothReaderReceipt ([IO.File]::ReadAllText($path)) $Check $Kind $first (
        [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()) $digest59
}

function Confirm-RothReaderHost($Check) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        try { $null=Invoke-RothSetup Verify $Check.support $Check.engine; break }
        catch {
            if ($timer.Elapsed.TotalSeconds -ge 15) { throw }
            Start-Sleep -Seconds 1
        }
    }
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText('C:\ProgramData\AegisMaxRoth54\proof.json'))
    $engine=Read-AegisRothServiceRecord $proof Engine
    $boot=([datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc))).ToUnixTimeMilliseconds()
    $market='C:\ProgramData\AegisMaxRoth55\market.bin'
    Assert-RothReaderAccess $market $false $Check.sid
    $digest=(Get-FileHash -LiteralPath $market).Hash.ToLowerInvariant()
    Assert-AegisTransport ($proof.sid -ceq $Check.sid -and (!$Check.boot -or
        ($Check.boot -eq $boot -and $Check.market -ceq $digest)))
    $Check.boot=$boot
    $Check.market=$digest
}

function Install-RothReader($Scheduler,$Folder,$Check) {
    $Check.phase='account confirmation'
    $sealed=New-RothReaderBinding $Check
    $Check.phase='task registration'
    Register-RothReaderJobs $Scheduler $Folder $Check
    $Check.phase='post-prompt host verification'
    Confirm-RothReaderHost $Check
    $Check.phase='protected package'
    Publish-RothReaderPackage $Check $sealed
    $Check.phase='opening'
    $stamp=Invoke-RothReaderOpening $Folder $Check
    $Check.phase='opening identity'
    $opening=Read-RothReaderReceipt $Check opening $stamp
    $Check.phase='session qualification'
    $session=Read-RothReaderReceipt $Check session $stamp
    Confirm-RothReaderHost $Check
    $null=Confirm-RothReaderPackage $Check.root $Check $false
    $qualificationRoot=$Check.root
    Write-AegisQualificationFile 'session-only.txt' ([Text.Encoding]::ASCII.GetBytes($Check.run))
    $null=Confirm-RothReaderPackage $Check.root $Check $true
    $Check.phase='session'
    try {
        Enable-RothReaderSession $Folder $Check
    } catch {
        $null=Disable-RothReaderJob $Folder $Check session
        throw
    }
    return [ordered]@{held=$true;trading=$false;opening=$opening;openingTask='removed';session=$session;scheduled=$true}
}

function Invoke-RothReaderInstall($Build59,$Build55,$Proof54,$Step59,$PinnedSid=$null,$PinnedRun=$null) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $check59=@{phase='preflight';failure=0;run='';boot=0;market='';build=$Build59;support=$Build55;engine=$Proof54
        root='C:\ProgramData\AegisMaxRoth59';parent='C:\ProgramData';private='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth59'
        service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
    try {
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        . "$PSScriptRoot\task.ps1"
        . "$PSScriptRoot\worker.ps1"
        Assert-RothReaderPins $Build59 $Build55 $Proof54 $Step59
        $scheduler59=Get-AegisRecoveryScheduler
        $folder59=$scheduler59.GetFolder('\')
        $check59.sid=(Get-LocalUser -Name AegisSvc).SID.Value
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $check59.sid
        if ($Step59 -ceq 'DisableTask') {
            $stopped=Disable-RothReaderPinnedTask $folder59 $check59 $PinnedSid $PinnedRun
            return [ordered]@{held=$true;trading=$false;scheduled=$false;running=($stopped.GetInstances(0).Count -ne 0)}
        }
        Assert-AegisRegular $check59.parent $true
        if ($Step59 -ceq 'Disable') {
            $installed=Read-RothReaderRelease $check59.root $check59.sid $true
            Assert-AegisTransport ($installed.build -ceq $Build59 -and $installed.support -ceq $Build55 -and
                $installed.engine -ceq $Proof54)
            $check59.run=$installed.run
            $stopped=Disable-RothReaderJob $folder59 $check59 session
            return [ordered]@{held=$true;trading=$false;scheduled=$false;running=($stopped.GetInstances(0).Count -ne 0)}
        }
        $check59.files=Get-RothReaderSources
        Confirm-RothReaderHost $check59
        Assert-RothReaderAbsent $folder59 opening
        if ($Step59 -ceq 'Verify') {
            $check59.phase='session verification'
            $installed=Confirm-RothReaderPackage $check59.root $check59 $true
            $check59.run=$installed.run
            $session59=Get-RothReaderJob $folder59 $check59 session
            Assert-AegisTransport ($session59.Enabled -and $session59.State -eq 3 -and
                $session59.LastTaskResult -eq 0 -and !$session59.GetInstances(0).Count)
            $result59=Read-RothReaderReceipt $check59 session $session59.LastRunTime
            return [ordered]@{held=$true;trading=$false;openingTask='removed';session=$result59;scheduled=$true}
        }
        Assert-RothReaderAbsent $folder59 session
        Assert-AegisTransport (!(Test-Path -LiteralPath $check59.root) -and !(Test-Path -LiteralPath $check59.private))
        if ($Step59 -ceq 'Check') { return [ordered]@{ready=$true;held=$true;trading=$false} }
        $check59.run=[guid]::NewGuid().ToString('N')
        return Install-RothReader $scheduler59 $folder59 $check59
    } catch {
        if ($check59.failure) { throw "Held reader worker code $($check59.failure) during $($check59.phase)" }
        throw "Held reader blocked during $($check59.phase)"
    }
}
