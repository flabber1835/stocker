#requires -Version 5.1
# Run only from the reviewed release. Never change the 5.4 registration or the old schedules.
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Stage','Drill','Enroll','Start','Verify')][string]$SupportStep,
      [string]$SupportRevision,[string]$EngineProofHash)
. "$PSScriptRoot\..\aegis_backup\roth_install.ps1"
. "$PSScriptRoot\jobs.ps1"
. "$PSScriptRoot\handoff.ps1"

function Get-RothSupportSettings($Proof,$Registration,$Build,$Destination,$View) {
    Assert-AegisTransport ($Build -cmatch '\A[a-f0-9]{40}\z' -and $Destination.share -ieq '\\kingdom\home\AegisMaxBackup' -and
        $Destination.principal -cmatch '\A[0-9a-f]{64}\z' -and $Registration -cmatch '\A\{[0-9a-fA-F-]{36}\}\z')
    $login=[regex]::Matches($View,'(?m)^STOCKER_MOBILE_LOGIN=([''"]?)([^''"\s]+)\1\r?$')
    $origin=[regex]::Matches($View,'(?m)^STOCKER_MOBILE_ORIGIN=([''"]?)(https://[a-z0-9.-]+\.ts\.net):8444\1\r?$')
    Assert-AegisTransport ($login.Count -eq 1 -and $origin.Count -eq 1 -and
        $login[0].Groups[2].Value -cmatch '\A[A-Za-z0-9._@+-]{1,254}\z')
    return [ordered]@{sid=$Proof.sid;build=$Build;guid=$Registration;engine=$Proof.build;image=$Proof.image
        share=$Destination.share;principal=$Destination.principal;origin=$origin[0].Groups[2].Value+':8444'
        login=$login[0].Groups[2].Value
        seed=[ordered]@{close=$Proof.close;lineage=$Proof.lineage;shared_sha256=$Proof.shared_sha256}}
}

function Get-RothSupportFiles {
    $files=[ordered]@{}
    foreach ($name in 'worker.ps1','display.mjs','service.mjs','store.mjs','pipe.mjs',
                      'guest.py','advance.py','collect.py','provider.py','retention.mjs') {
        $files[$name]=Join-Path $PSScriptRoot $name
    }
    $files['network.mjs']=[IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_watch\network.mjs")
    return $files
}

function Confirm-RothSupportBytes($Root,$Sid,$Build) {
    Assert-AegisRegular $Root $true
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $Root) $Sid
    $files=Get-RothSupportFiles
    foreach ($leaf in $files.Keys) {
        $path=Join-Path $Root $leaf
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Sid
        Assert-AegisTransport ((Get-FileHash -LiteralPath $path).Hash -ceq (Get-FileHash -LiteralPath $files[$leaf]).Hash)
    }
    $path=Join-Path $Root 'settings.json'
    Assert-AegisRegular $path $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Sid
    $config=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    Assert-AegisTransport ($config.sid -ceq $Sid -and $config.build -ceq $Build)
    return $config
}

function Invoke-RothSupportDrill($Folder,$Sid,$Build) {
    $job=Get-RothSupportJob $Folder Drill $Sid $Build $false
    Assert-AegisTransport ($job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
    $last=$job.LastRunTime
    $elapsed=[Diagnostics.Stopwatch]::StartNew()
    try {
        $job.Enabled=$true
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 3
            Assert-AegisTransport ($elapsed.Elapsed.TotalMinutes -lt 50)
        } while ($job.LastRunTime -le $last -or $job.State -in 2,4)
        Assert-AegisTransport ($job.State -eq 3 -and $job.LastTaskResult -eq 0 -and $job.GetInstances(0).Count -eq 0)
    } finally { $job.Enabled=$false }
}

function Protect-RothInput($Name,$InputRecord) {
    Add-Type -AssemblyName System.Security
    Assert-AegisTransport ($Name -cin 'market.bin','checks.bin')
    $raw=[Text.Encoding]::ASCII.GetBytes(($InputRecord|ConvertTo-Json -Compress))
    try {
        $sealed=[Security.Cryptography.ProtectedData]::Protect($raw,[Text.Encoding]::ASCII.GetBytes($Name),
            [Security.Cryptography.DataProtectionScope]::LocalMachine)
        Write-AegisQualificationFile $Name $sealed
    } finally { [array]::Clear($raw,0,$raw.Length) }
}

function Add-RothMarketInput($Root) {
    # Never read either old broker binding, or use an inherited environment for provider access.
    if (!(Test-Path -LiteralPath "$Root\market.bin")) {
        $credentials=Get-Credential -Message 'Roth LIVE Alpaca key ID and secret for stock listings and market data only. Trading remains disabled.'
        try {
            Assert-AegisTransport ($credentials -and $credentials.UserName -cmatch '\A[A-Za-z0-9]{8,128}\z' -and
                $credentials.Password.Length -ge 8 -and $credentials.GetNetworkCredential().Password -cmatch '\A[!-~]{8,256}\z')
            Protect-RothInput market.bin ([ordered]@{key=$credentials.UserName;secret=$credentials.GetNetworkCredential().Password})
        } finally { if ($credentials) { $credentials.Password.Dispose() } }
    }
}

function Add-RothInputs($Root) {
    Add-RothMarketInput $Root
    if (Test-Path -LiteralPath "$Root\checks.bin") { return }
    $existing=[IO.File]::ReadAllText('C:\Users\AegisSvc\AppData\Local\AegisMaxWatch\settings.json')|ConvertFrom-Json
    $seen=@()
    $checks=[ordered]@{}
    foreach ($key in 'heartbeat','morning','evening') {
        $id=$existing.$key
        Assert-AegisTransport ($id -is [string] -and
            $id -cmatch '\A[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\z' -and $id -notin $seen)
        $seen+=$id
        $checks[$key]=$id
    }
    Protect-RothInput checks.bin $checks
}

function Assert-PreviousSupportStopped($Folder) {
    $names=@('Aegis Max external watch','Aegis Max invested backup','Aegis-Max-Display',
        'Aegis 5.3 Display','Aegis 5.3 Watch','Aegis 5.3 Backup')
    foreach ($task in $Folder.GetTasks(1)) {
        if ($task.Name -in $names) {
            Assert-AegisTransport (!$task.Enabled -and $task.State -eq 1 -and $task.GetInstances(0).Count -eq 0)
        }
    }
    Assert-AegisTransport (@([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object Port -eq 8186).Count -eq 0)
}

function Invoke-RothSetup($StepName,$Build,$Expected) {
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $sid=(Get-LocalUser -Name AegisSvc).SID.Value
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $sid
    $qualificationRoot='C:\ProgramData\AegisMaxRoth55'
    $pin='C:\ProgramData\AegisMaxRoth54\proof.json'
    Assert-AegisTransport ((Get-RothSupportZone) -ceq 'Pacific Standard Time' -and
        $StepName -cin 'Stage','Drill','Enroll','Start','Verify' -and $Build -cmatch '\A[0-9a-f]{40}\z' -and
        $Expected -cmatch '\A[0-9a-f]{64}\z' -and (Get-FileHash -LiteralPath $pin).Hash -ieq $Expected)
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($pin))
    Assert-AegisTransport ($proof.sid -ceq $sid)
    $null=Assert-AegisRothEngine $folder $proof $true
    $engine=Read-AegisRothServiceRecord $proof Engine
    if ($StepName -ceq 'Stage') {
        $service='C:\Users\AegisSvc\AppData\Local'
        Assert-AegisTransport (!(Test-Path -LiteralPath "$service\AegisMaxRoth55") -and
            !(Test-Path -LiteralPath $qualificationRoot) -and [IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 34GB)
        $dest=[IO.File]::ReadAllText("$service\AegisMaxBackup\destination.json")|ConvertFrom-Json
        $view=[IO.File]::ReadAllText("$service\AegisMax\display.env")
        $config=Get-RothSupportSettings $proof $engine.guid $Build $dest $view
        New-AegisQualificationFolder $sid
        $files=Get-RothSupportFiles
        foreach ($leaf in $files.Keys) {
            Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes($files[$leaf]))
        }
        Write-AegisQualificationFile 'settings.json' ([Text.Encoding]::UTF8.GetBytes(($config|ConvertTo-Json -Depth 4 -Compress)))
    }
    $saved=Confirm-RothSupportBytes $qualificationRoot $sid $Build
    Assert-AegisTransport ($saved.guid -ceq $engine.guid -and $saved.image -ceq $proof.image -and
        $saved.engine -ceq $proof.build -and $saved.seed.shared_sha256 -ceq $proof.shared_sha256)
    if ($StepName -ceq 'Stage') { Register-RothSupportJobs $scheduler $folder $sid $Build; return }
    $jobs=@()
    foreach ($role in 'Display','Observe','Market','Backup') {
        $jobs+=Get-RothSupportJob $folder $role $sid $Build ($StepName -ceq 'Verify')
    }
    $drill=Get-RothSupportJob $folder Drill $sid $Build $false
    if ($StepName -ceq 'Drill') { Invoke-RothSupportDrill $folder $sid $Build; return }
    if ($StepName -in 'Enroll','Start') {
        Assert-AegisTransport ($drill.LastTaskResult -eq 0 -and $drill.LastRunTime -gt [datetime]::Now.AddDays(-1) -and
            $drill.LastRunTime -le [datetime]::Now)
    }
    if ($StepName -ceq 'Enroll') { Add-RothInputs $qualificationRoot; return }
    foreach ($name in 'market.bin','checks.bin') {
        Assert-AegisRegular "$qualificationRoot\$name" $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath "$qualificationRoot\$name") $sid
    }
    if ($StepName -ceq 'Start') {
        $path='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55\published.json'
        Assert-AegisRegular $path $false
        $qualified=[IO.File]::ReadAllText($path)|ConvertFrom-Json
        Assert-AegisTransport ($qualified.slot -ceq 'manual' -and $qualified.run -ceq $engine.run -and
            $qualified.probe -is [bool] -and $qualified.probe -and $qualified.held -and !$qualified.trading -and
            [datetimeoffset]::Parse($qualified.verified).UtcDateTime -ge $drill.LastRunTime.ToUniversalTime().AddSeconds(-3))
        Assert-PreviousSupportStopped $folder
        $receipt=Confirm-RothHandoff $engine $qualified
        Assert-PreviousSupportStopped $folder
        $checked=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
        Assert-AegisTransport ($checked -ge $receipt.checked -and $checked-$receipt.checked -lt 30000)
        foreach ($job in $jobs) { Assert-AegisTransport ($job.GetInstances(0).Count -eq 0) }
        try {
            foreach ($job in $jobs) { $job.Enabled=$true }
        } catch {
            foreach ($job in $jobs) { $job.Enabled=$false }
            throw
        }
        return $receipt
    }
    $sample=Read-RothRetirementRecord 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55\status.json'
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    $boot=[datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($sample.boot -eq $boot -and $sample.observed -le $now -and
        $sample.observed -gt ($now-150000) -and $sample.held -and !$sample.trading -and !$sample.bound -and
        $sample.close -ceq $sample.due -and $sample.close -cge $engine.close)
    Assert-AegisTransport ($jobs[0].State -eq 4 -and $jobs[0].GetInstances(0).Count -eq 1 -and
        $jobs[1].LastTaskResult -eq 0 -and $jobs[1].LastRunTime -gt [datetime]::Now.AddSeconds(-150))
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-RothSetup $SupportStep $SupportRevision $EngineProofHash
    Write-Output 'Roth support step completed. Trading remains disabled.'
}
