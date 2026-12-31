#requires -Version 5.1
# Dedicated replacement only. No migration fallback, account reader or trading operation.
[CmdletBinding(PositionalBinding=$false)]
param([ValidateSet('Engine','Stage','Enroll','Drill','StartSupport','Verify')][string]$FreshStep,
      [string]$PlanHash)
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\fresh_anchor.ps1"

function Assert-RothFreshPlan($Plan,[string]$Machine) {
    Assert-AegisSplitKeys $Plan @('mode','computer','sid','build','image','pins_sha256','recovery_checkpoint',
        'share','principal','login','origin','fenced','held','trading')
    foreach ($key in 'mode','computer','sid','build','image','pins_sha256','recovery_checkpoint',
             'share','principal','login','origin') {
        Assert-AegisTransport ($Plan.$key -is [string] -and $Plan.$key -cmatch '\A[!-~]+\z')
    }
    foreach ($key in 'image','pins_sha256','recovery_checkpoint','principal') {
        Assert-AegisTransport ($Plan.$key -cmatch '\A[a-f0-9]{64}\z')
    }
    Assert-AegisTransport ($Plan.mode -ceq 'shared-only-v1' -and $Plan.computer -ceq $Machine -and
        $Plan.sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $Plan.build -cmatch '\A[a-f0-9]{40}\z' -and $Plan.share -ceq '\\kingdom\home\AegisMaxBackup' -and
        $Plan.login -cmatch '\A[A-Za-z0-9._@+-]{1,254}\z' -and
        $Plan.origin -cmatch '\Ahttps://[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net:8444\z' -and
        $Plan.fenced -is [bool] -and $Plan.fenced -and $Plan.held -is [bool] -and $Plan.held -and
        $Plan.trading -is [bool] -and !$Plan.trading)
}

function Assert-RothFreshInventory($Folder,$Step) {
    $expected=@()
    if ($Step -cne 'Engine') { $expected+='Aegis 5.4 Roth Initialize','Aegis 5.4 Roth Engine' }
    if ($Step -cnotin 'Engine','Stage') {
        foreach ($role in 'Display','Observe','Market','Backup','Drill') { $expected+="Aegis 5.5 Roth $role" }
    }
    $known=@($Folder.GetTasks(1) | Where-Object { $_.Name -match '^(Aegis|Sentinel|Stocker|Testudo)' })
    Assert-AegisTransport ($known.Count -eq $expected.Count)
    foreach ($task in $known) { Assert-AegisTransport ($task.Name -cin $expected) }
}

function Get-RothFreshProof($Plan,$Pin) {
    $proof=Get-AegisRothProof $Plan.sid $Plan.build $Plan.image $Plan.pins_sha256
    $proof | Add-Member -NotePropertyName fresh -NotePropertyValue $Plan.mode
    $proof | Add-Member -NotePropertyName plan_sha256 -NotePropertyValue $Pin
    $proof | Add-Member -NotePropertyName recovery_checkpoint -NotePropertyValue $Plan.recovery_checkpoint
    return ConvertFrom-AegisRothProof ($proof | ConvertTo-Json -Compress)
}

function Install-RothFreshEngine($Scheduler,$Folder,$Proof) {
    foreach ($role in 'Initialize','Engine') {
        $def=New-AegisRothDefinition $Scheduler $role $Proof
        Assert-AegisRothDefinition $def $role $Proof $false
    }
    Copy-AegisRothPackage $Proof
    Register-AegisRothJobs $Scheduler $Folder $Proof
    Start-AegisRothInitialization $Folder $Proof
    return Start-AegisRothEngineJob $Folder $Proof
}

function Get-RothFreshSettings($Plan,$Proof,$Registration) {
    $view="STOCKER_MOBILE_LOGIN=$($Plan.login)"+[char]10+"STOCKER_MOBILE_ORIGIN=$($Plan.origin)"
    $settings=Get-RothSupportSettings $Proof $Registration $Plan.build $Plan $view
    $settings['recovery_checkpoint']=$Plan.recovery_checkpoint
    return $settings
}

function Install-RothFreshFiles($Settings,$AnchorPath) {
    $files=Get-RothSupportFiles
    $files['fresh_anchor.ps1']="$PSScriptRoot\fresh_anchor.ps1"
    $files['fresh-anchor.json']=$AnchorPath
    New-AegisQualificationFolder $Settings.sid
    foreach ($leaf in $files.Keys) {
        Write-AegisQualificationFile $leaf ([IO.File]::ReadAllBytes($files[$leaf]))
    }
    $json=$Settings | ConvertTo-Json -Depth 4 -Compress
    Write-AegisQualificationFile 'settings.json' ([Text.Encoding]::UTF8.GetBytes($json))
}

function Assert-RothFreshFiles($Root,$Expected) {
    $null=Confirm-RothSupportBytes $Root $Expected.sid $Expected.build
    Assert-AegisTransport ([IO.File]::ReadAllText("$Root\settings.json") -ceq
        ($Expected | ConvertTo-Json -Depth 4 -Compress))
    foreach ($name in 'fresh_anchor.ps1','fresh-anchor.json') {
        Assert-AegisRegular "$Root\$name" $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath "$Root\$name") $Expected.sid
    }
    Assert-AegisTransport ((Get-FileHash -LiteralPath "$Root\fresh_anchor.ps1").Hash -ceq
        (Get-FileHash -LiteralPath "$PSScriptRoot\fresh_anchor.ps1").Hash -and
        (Get-FileHash -LiteralPath "$Root\fresh-anchor.json").Hash -ieq $Expected.recovery_checkpoint)
}

function Add-RothFreshInputs($Root) {
    foreach ($leaf in 'market.bin','checks.bin') { Assert-AegisTransport (!(Test-Path -LiteralPath "$Root\$leaf")) }
    $checks=[ordered]@{}
    foreach ($key in 'heartbeat','morning','evening') {
        $credential=Get-Credential -UserName $key -Message "Enter only the $key Healthchecks UUID in the password field"
        try {
            Assert-AegisTransport ($credential -and $credential.UserName -ceq $key)
            $id=$credential.GetNetworkCredential().Password
            Assert-AegisTransport ($id -cmatch '\A[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\z' -and
                $id -cnotin $checks.Values)
            $checks[$key]=$id
        } finally { if ($credential) { $credential.Password.Dispose() } }
    }
    Add-RothMarketInput $Root
    Protect-RothInput checks.bin $checks
}

function Confirm-RothFreshEnrollment($Root,$Proof,[bool]$New) {
    $record=[ordered]@{plan=$Proof.plan_sha256}
    foreach ($leaf in 'market.bin','checks.bin') {
        $path="$Root\$leaf"
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Proof.sid
        $size=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($size -gt 0 -and $size -le 16384)
        $record[$leaf]=(Get-FileHash -LiteralPath $path).Hash
    }
    $body=$record | ConvertTo-Json -Compress
    if ($New) { Write-AegisQualificationFile 'fresh-ready.json' ([Text.Encoding]::ASCII.GetBytes($body)) }
    $ready="$Root\fresh-ready.json"
    Assert-AegisRegular $ready $false
    Assert-AegisTransport ([IO.FileInfo]::new($ready).Length -eq $body.Length -and
        [IO.File]::ReadAllText($ready) -ceq $body)
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $ready) $Proof.sid
}

function Assert-RothFreshDrill($Engine,$Anchor,$Row,$Receipt,$Proof,$Drill,[datetimeoffset]$Now) {
    Assert-RothFreshSelection $Row $Anchor
    $start=$Drill.LastRunTime.ToUniversalTime()
    $verified=[datetimeoffset]::Parse($Receipt.verified)
    Assert-AegisTransport ($Drill.State -eq 1 -and $Drill.LastTaskResult -eq 0 -and
        $start.Ticks -ge [long]$Engine.verified -and $start -le $Now.UtcDateTime -and
        $start -gt $Now.UtcDateTime.AddHours(-1) -and $verified -le $Now -and
        $verified.UtcDateTime -ge $start.AddSeconds(-3) -and
        $Receipt.slot -ceq 'manual' -and $Receipt.run -ceq $Engine.run -and $Receipt.source -ceq 'seed' -and
        $Receipt.probe -is [bool] -and $Receipt.probe -and $Receipt.held -is [bool] -and $Receipt.held -and
        $Receipt.trading -is [bool] -and !$Receipt.trading -and
        $Receipt.checkpoint_sha256 -ceq $Proof.recovery_checkpoint -and $Row.result.books -eq $Engine.books -and
        $Row.result.deadline -is [long] -and $Row.result.deadline -gt ($Now.ToUnixTimeMilliseconds()+120000) -and
        $Row.result.next -cgt $Proof.close)
    foreach ($field in 'close','lineage','shared_sha256') {
        Assert-AegisTransport ($Receipt.$field -ceq $Proof.$field -and $Engine.$field -ceq $Proof.$field)
    }
}

function Confirm-RothFreshReadback($Storage,$Proof,$Anchor,$Engine,$Drill) {
    $key=$Proof.shared_sha256
    Assert-AegisRegular $Storage $true
    foreach ($file in 'current.json',"$key.selection.json","$key.seal","$key.checkpoint.json") {
        Assert-AegisRegular "$Storage\$file" $false
    }
    Assert-AegisTransport ([IO.FileInfo]::new("$Storage\$key.seal").Length -eq 64 -and
        (Get-FileHash -LiteralPath "$Storage\$key.checkpoint.json").Hash -ieq $Proof.recovery_checkpoint)
    $seal=[IO.File]::ReadAllText("$Storage\$key.seal")
    Assert-AegisTransport ($seal -cmatch '\A[a-f0-9]{64}\z' -and
        [IO.FileInfo]::new("$Storage\current.json").Length -le 1MB -and
        (Get-FileHash -LiteralPath "$Storage\$key.selection.json").Hash -ieq $seal -and
        (Get-FileHash -LiteralPath "$Storage\current.json").Hash -ieq $seal)
    $row=[IO.File]::ReadAllText("$Storage\current.json") | ConvertFrom-Json
    $receipt=Read-RothRetirementRecord "$Storage\published.json"
    Assert-RothFreshDrill $Engine $Anchor $row $receipt $Proof $Drill ([datetimeoffset]::UtcNow)
}

function Enable-RothFreshSupport($Jobs) {
    Assert-AegisTransport ($Jobs.Count -eq 4)
    foreach ($job in $Jobs) {
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and $job.GetInstances(0).Count -eq 0)
    }
    try {
        foreach ($job in $Jobs) { $job.Enabled=$true; Assert-AegisTransport $job.Enabled }
    } catch {
        foreach ($job in $Jobs) { try { $job.Enabled=$false } catch { } }
        throw 'Fresh support was interrupted. Inspect all four task states before retrying.'
    }
}

function Invoke-RothFresh([string]$Step,[string]$Digest) {
    Assert-AegisTransport ($Step -cin 'Engine','Stage','Enroll','Drill','StartSupport','Verify' -and
        $Digest -cmatch '\A[a-f0-9]{64}\z' -and (Get-RothSupportZone) -ceq 'Pacific Standard Time')
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $stage=Join-Path (Get-AegisLocalRoot) 'AegisMaxRoth54'
    $anchorPath="$stage\fresh-anchor.json"
    $planPath="$stage\fresh-plan.json"
    Assert-AegisRecoveryPath $planPath $false
    Assert-AegisRecoveryPath $anchorPath $false
    $plan=Read-RothFreshJson $planPath $Digest
    Assert-RothFreshPlan $plan $env:COMPUTERNAME
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $plan.sid
    $proof=Get-RothFreshProof $plan $Digest
    $anchor=Read-RothFreshJson $anchorPath $plan.recovery_checkpoint
    Assert-RothFreshCheckpoint $anchor $proof
    Assert-RothFreshInventory $folder $Step
    $qualificationRoot='C:\ProgramData\AegisMaxRoth55'
    $private='C:\Users\AegisSvc\AppData\Local'
    $storage="$private\AegisMaxRoth55"
    foreach ($legacy in 'AegisMaxRecovery52','AegisMaxBackup','AegisMaxWatch','AegisMax','AegisMaxRoth59') {
        Assert-AegisTransport (!(Test-Path -LiteralPath "$private\$legacy"))
    }
    if ($Step -in 'Engine','Stage') {
        Assert-AegisTransport (!(Test-Path -LiteralPath $qualificationRoot) -and
            !(Test-Path -LiteralPath $storage) -and [IO.DriveInfo]::new('C:\').AvailableFreeSpace -ge 34GB)
        Assert-PreviousSupportStopped $folder
    }
    if ($Step -ceq 'Engine') { return Install-RothFreshEngine $scheduler $folder $proof }
    $installed='C:\ProgramData\AegisMaxRoth54\proof.json'
    Assert-AegisRegular $installed $false
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $installed) $proof.sid
    Assert-AegisTransport ([IO.FileInfo]::new($installed).Length -le 2048 -and
        [IO.File]::ReadAllText($installed) -ceq ($proof | ConvertTo-Json -Compress))
    $null=Assert-AegisRothEngine $folder $proof $true
    $engine=Read-AegisRothServiceRecord $proof Engine
    $config=Get-RothFreshSettings $plan $proof $engine.guid
    if ($Step -ceq 'Stage') { Install-RothFreshFiles $config $anchorPath }
    Assert-RothFreshFiles $qualificationRoot $config
    if ($Step -ceq 'Stage') { Register-RothSupportJobs $scheduler $folder $plan.sid $plan.build; return }
    $jobs=@()
    foreach ($role in 'Display','Observe','Backup','Market') {
        $jobs+=Get-RothSupportJob $folder $role $plan.sid $plan.build ($Step -ceq 'Verify')
    }
    $drill=Get-RothSupportJob $folder Drill $plan.sid $plan.build $false
    Assert-AegisTransport ($drill.State -eq 1 -and $drill.GetInstances(0).Count -eq 0)
    if ($Step -ceq 'Enroll') { Add-RothFreshInputs $qualificationRoot }
    Confirm-RothFreshEnrollment $qualificationRoot $proof ($Step -ceq 'Enroll')
    if ($Step -ceq 'Enroll') { return }
    if ($Step -ceq 'Drill') { Invoke-RothSupportDrill $folder $plan.sid $plan.build; return }
    if ($Step -ceq 'Verify') {
        Invoke-RothSetup Verify $plan.build ((Get-FileHash -LiteralPath $installed).Hash.ToLowerInvariant())
        return
    }
    Assert-AegisTransport ($Step -ceq 'StartSupport')
    Assert-PreviousSupportStopped $folder
    Confirm-RothFreshReadback $storage $proof $anchor $engine $drill
    Enable-RothFreshSupport $jobs
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-RothFresh $FreshStep $PlanHash
    Write-Output 'Replacement step completed. Trading remains disabled.'
}
