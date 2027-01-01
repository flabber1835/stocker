#requires -Version 5.1
# Called by the reviewed administrator launcher. No routine or retry trigger.
function Get-WatchPromotionPaths {
    $program='C:\ProgramData\AegisMaxRoth'
    $local='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth'
    return @{files=$program+'568';base=$program+'54';support=$program+'55';overlay=$program+'55\watch568'
        proof=$program+'567';review=$local+'567';storage=$local+'55';output=$local+'568'}
}

function Assert-WatchPromotionWindow($C,[switch]$Completed) {
    $now=Get-PromotionClock
    $deadline=$C.latest+2700000L
    Assert-AegisTransport ($now -lt $deadline -and ($Completed -or $now -lt $C.latest))
    $anchor=foreach ($role in 'Market','Backup') {
        $job=Get-RothSupportJob $C.folder $role $C.sid '698a09879769dff2d45e26c62bd887c09c031582' $true
        $next=[datetimeoffset]::new($job.NextRunTime.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and $next -ge $deadline)
        $next
        $job.LastRunTime.Ticks
        $job.LastTaskResult
    }
    $stamp=$anchor -join '|'
    if ($C.ContainsKey('writers')) { Assert-AegisTransport ($C.writers -ceq $stamp) }
    else { $C.writers=$stamp }
}

function Read-WatchPromotionSeed($C) {
    $p=$C.paths
    $manifest=Read-WatchBytes "$($p.proof)\release.json" $C.sid 'b83252c7bb460d87e0a5d5cc08eed7495213f1e2882ac5b218b750081dbbe326' 8192
    $old=[Text.Encoding]::ASCII.GetString($manifest) | ConvertFrom-Json
    Assert-RothReaderAccess $p.proof $true $C.sid
    Assert-RothReaderPrivate $p.review $true $C.sid
    $path="$($p.review)\watch.code"
    Assert-RothReaderPrivate $path $false $C.sid
    $bytes=Read-WatchBytes $path $null '1c648c093db3ba0d121f1d70020e527216f473e86d08b37b09cd3fcf32c0e305' 1024
    $proof=[Text.Encoding]::ASCII.GetString($bytes) | ConvertFrom-Json
    Assert-AegisTransport ($old.sid -ceq $C.sid -and $old.run -cne $C.run -and $old.engine -ceq $C.anchor.run -and
        $old.boot -eq $C.anchor.boot -and $proof.result -ceq 'R567|WATCH|63|60' -and
        $proof.prior_shared -ceq $C.seed.shared_sha256 -and $proof.previous -ceq $C.seed.lineage)
    return $proof
}

function Confirm-WatchPromotionHost($C,[switch]$Completed) {
    $runtime=Assert-RothWatchRuntime $C.sid $C.runtime
    Assert-AegisTransport ($runtime.build -ceq $C.build -and $runtime.selection -ceq $C.selection)
    $ops=Read-RothOpsPin $C.base $runtime.ops
    $job=Get-RothOpsJob $C.folder (Get-WatchTaskSpec $ops $runtime.ops) $true
    Assert-AegisTransport $job.Enabled
    $C.engine=$ops.engine
    $config=Read-WatchBytes "$($C.paths.support)\settings.json" $C.sid $runtime.settings 65536
    $C.seed=([Text.Encoding]::UTF8.GetString($config)|ConvertFrom-Json).seed
    $C.record=$runtime
    Assert-WatchHost $C -Switching:(!$Completed)
    $C.witness=Read-WatchPromotionSeed $C
    if (!$Completed) { Assert-AegisTransport (!(Test-Path -LiteralPath $C.paths.output -ErrorAction Stop)) }
    Assert-WatchPromotionWindow $C -Completed:$Completed
    return $ops
}

function Publish-WatchPromotionPackage($C,$Source,$Ops) {
    Assert-AegisRegular $Source $true
    $qualificationRoot=$C.paths.files
    $files=[ordered]@{}
    $bodies=[ordered]@{}
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $Source -Force).Count -eq 2 -and
        !(Test-Path -LiteralPath $qualificationRoot -ErrorAction Stop))
    foreach ($name in 'promotion.ps1','promotion.mjs') {
        $bodies[$name]=Read-WatchBytes "$Source\$name" $null $C.pins[$name]
        $files[$name]=Get-WatchBytesHash $bodies[$name]
    }
    $base=[ordered]@{}
    foreach ($name in 'backup.ps1','smb.ps1','split_smb.ps1','publish.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        $base[$name]=$Ops.files."engine-$name".ToLowerInvariant()
    }
    $overlay=[ordered]@{}
    foreach ($leaf in Get-WatchModules) { $overlay[$leaf]=$C.record.source.$leaf }
    $support=[ordered]@{'worker.ps1'=$Ops.files.'support-worker.ps1'.ToLowerInvariant()
        'service.mjs'=$C.record.source.'service.mjs';'settings.json'=$C.record.settings}
    $manifest=[ordered]@{version=1;build=$C.build;sid=$C.sid;run=$C.run;boot=[long]$C.anchor.boot
        engine=$C.anchor.run;latest=$C.latest;selection=$C.selection;files=$files;support=$support;overlay=$overlay;base=$base}
    $bodies['release.json']=Get-WatchJson $manifest
    $C.pin=Get-WatchBytesHash $bodies['release.json']
    New-AegisQualificationFolder $C.sid
    foreach ($leaf in $bodies.Keys) {
        Write-AegisQualificationFile $leaf $bodies[$leaf]
        $file=[IO.File]::Open("$qualificationRoot\$leaf",'Open','Write','None')
        try { $file.Flush($true) } finally { $file.Dispose() }
    }
    $null=Read-PromotionPackage $C.paths $C.pin -CheckAcl
}

function Get-WatchPromotionArguments($C) {
    return '-NoLogo -NonInteractive -NoProfile -File "'+$C.paths.files+'\promotion.ps1" -PromotionPin '+$C.pin
}

function New-WatchPromotionDefinition($Scheduler,$C) {
    $def=$Scheduler.NewTask(0)
    $def.RegistrationInfo.Description="Held Roth publication $($C.build) $($C.run)"
    $def.Principal.UserId=$C.sid
    $def.Principal.LogonType=1
    $def.Principal.RunLevel=0
    $s=$def.Settings
    $s.Enabled=$false
    $s.AllowDemandStart=$true
    $s.MultipleInstances=2
    $s.StartWhenAvailable=$false
    $s.DisallowStartIfOnBatteries=$false
    $s.StopIfGoingOnBatteries=$false
    $s.ExecutionTimeLimit='PT44M'
    $action=$def.Actions.Create(0)
    $action.Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.WorkingDirectory=$C.paths.files
    $action.Arguments=Get-WatchPromotionArguments $C
    return $def
}

function Assert-WatchPromotionDefinition($Def,$C,[bool]$Enabled) {
    $user=$Def.Principal.UserId
    if ($user -notlike 'S-1-*') {
        $user=[Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $s=$Def.Settings
    Assert-AegisTransport ($Def.RegistrationInfo.Description -ceq "Held Roth publication $($C.build) $($C.run)" -and
        $user -ceq $C.sid -and $Def.Principal.LogonType -eq 1 -and !$Def.Principal.GroupId -and
        $Def.Principal.RunLevel -eq 0 -and $s.Enabled -eq $Enabled -and $s.AllowDemandStart -and
        $s.MultipleInstances -eq 2 -and !$s.StartWhenAvailable -and !$s.RunOnlyIfIdle -and
        !$s.RunOnlyIfNetworkAvailable -and !$s.DisallowStartIfOnBatteries -and !$s.StopIfGoingOnBatteries -and
        $s.RestartCount -eq 0 -and !$s.DeleteExpiredTaskAfter -and $Def.Triggers.Count -eq 0 -and
        $Def.Actions.Count -eq 1 -and [Xml.XmlConvert]::ToTimeSpan($s.ExecutionTimeLimit).TotalSeconds -eq 2640)
    $action=$Def.Actions.Item(1)
    Assert-AegisTransport ($action.Type -eq 0 -and $action.WorkingDirectory -ceq $C.paths.files -and
        $action.Path -ceq 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -and
        $action.Arguments.Equals((Get-WatchPromotionArguments $C),[StringComparison]::Ordinal))
}

function Get-WatchPromotionJob($C) {
    $job=$C.folder.GetTask($C.name)
    Assert-AegisTransport ($job.Path -ceq ('\'+$C.name))
    Assert-WatchPromotionDefinition $job.Definition $C $job.Enabled
    return $job
}

function Assert-WatchPromotionAbsent($C) {
    Assert-AegisTransport (@($C.folder.GetTasks(1) | Where-Object Name -eq $C.name).Count -eq 0)
}

function Read-WatchPromotionReceipt($C) {
    $out=$C.paths.output
    Assert-RothReaderPrivate $out $true $C.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $out -Force).Count -eq 2)
    Assert-RothReaderPrivate "$out\promotion.claim" $false $C.sid
    $null=Read-WatchBytes "$out\promotion.claim" $null (Get-PromotionTextHash $C.run) 32
    Assert-RothReaderPrivate "$out\promotion.json" $false $C.sid
    $receipt=Read-WatchBytes "$out\promotion.json" $null '' 1024
    $witness=$C.witness
    $checkpoint="$($C.storage)\$($witness.shared_sha256).checkpoint.json"
    $published="$($C.storage)\published.json"
    Assert-RothReaderPrivate $checkpoint $false $C.sid
    Assert-RothReaderPrivate $published $false $C.sid
    $expected=[ordered]@{version=1;run=$C.run;held=$true;trading=$false;close='2026-12-31'
        lineage=$witness.lineage;shared_sha256=$witness.shared_sha256
        checkpoint_sha256=Get-WatchBytesHash (Read-WatchBytes $checkpoint $null '' 8192)
        publication_sha256=Get-WatchBytesHash (Read-WatchBytes $published $null '' 8192)}
    Assert-AegisTransport ((Get-WatchBytesHash (Get-WatchJson $expected)) -ceq (Get-WatchBytesHash $receipt))
    return [ordered]@{held=$true;trading=$false;bound=$false;release=$C.pin;lineage=$expected.lineage
        shared_sha256=$expected.shared_sha256;checkpoint_sha256=$expected.checkpoint_sha256
        publication_sha256=$expected.publication_sha256}
}

function Start-WatchPromotion($Scheduler,$C,$Credential) {
    $def=New-WatchPromotionDefinition $Scheduler $C
    Assert-WatchPromotionDefinition $def $C $false
    Assert-WatchPromotionAbsent $C
    $null=$C.folder.RegisterTaskDefinition($C.name,$def,(2 -bor 16 -bor 32),
        "$env:COMPUTERNAME\AegisSvc",$Credential.GetNetworkCredential().Password,1,'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $job=Get-WatchPromotionJob $C
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count)
    $prior=$job.LastRunTime
    $previous=$job.LastTaskResult
    try {
        $job.Enabled=$true
        $null=Confirm-WatchPromotionHost $C
        $null=Read-PromotionPackage $C.paths $C.pin -CheckAcl
        $job=Get-WatchPromotionJob $C
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.LastRunTime -eq $prior -and $job.LastTaskResult -eq $previous)
        Assert-WatchPromotionWindow $C
        $start=Get-PromotionClock
        Assert-AegisTransport ($start -lt $C.latest)
        $watch=[Diagnostics.Stopwatch]::StartNew()
        $null=$job.Run($null)
        do {
            Start-Sleep -Seconds 2
            $job=Get-WatchPromotionJob $C
            Assert-AegisTransport ($job.Enabled -and $watch.Elapsed.TotalSeconds -lt 2660 -and
                (Get-PromotionClock) -lt ($start+2700000L))
        } while (Test-AegisRecoveryPending $job.State ($job.LastRunTime -gt $prior) $watch.Elapsed.TotalSeconds)
        $stamp=$job.LastRunTime
        $when=[datetimeoffset]::new($stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and $stamp -gt $prior -and
            $when -ge $start-2000 -and $when -le (Get-PromotionClock) -and $when -lt $C.latest)
        if ($job.LastTaskResult -in (56810..56819)) { throw "Held publication stopped $($job.LastTaskResult)" }
        Assert-AegisTransport ($job.LastTaskResult -eq 0)
    } finally {
        # Leave unknown results disabled for inspection. Never stop an active worker.
        $job=Get-WatchPromotionJob $C
        if ($job.Enabled) { $job.Enabled=$false }
    }
    $null=Confirm-WatchPromotionHost $C -Completed
    $null=Read-PromotionPackage $C.paths $C.pin -CheckAcl
    $result=Read-WatchPromotionReceipt $C
    $job=Get-WatchPromotionJob $C
    Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1 -and !$job.GetInstances(0).Count -and
        $job.LastRunTime -eq $stamp -and $job.LastTaskResult -eq 0 -and
        $watch.Elapsed.TotalSeconds -lt 2700 -and (Get-PromotionClock) -lt ($start+2700000L))
    $C.folder.DeleteTask($C.name,0)
    Assert-WatchPromotionAbsent $C
    return $result
}

function Invoke-RothWatchTask($Build,$Sid,$Credential,$Source,$Selection,$Latest,$Runtime,$PromotionPins) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    Assert-AegisTransport ($args.Count -eq 0 -and $PSVersionTable.PSVersion.Major -eq 5 -and
        $Build -is [string] -and $Build -cmatch '\A[0-9a-f]{40}\z' -and
        $Sid -is [string] -and $Sid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
        $Credential.UserName -ieq "$env:COMPUTERNAME\AegisSvc" -and $Credential.Password.Length -gt 0 -and
        $Source -is [string] -and [IO.Path]::GetFullPath($Source) -ceq $Source -and
        $Selection -is [string] -and $Selection -cmatch '\A[0-9a-f]{64}\z' -and
        $Runtime -is [string] -and $Runtime -cmatch '\A[0-9a-f]{64}\z' -and
        $Latest -is [long] -and $Latest -gt (Get-PromotionClock) -and $Latest -lt 9999999999999L)
    $pins=ConvertTo-WatchPins $PromotionPins @('promotion.ps1','promotion.mjs')
    $scheduler=Get-AegisRecoveryScheduler
    $paths=Get-WatchPromotionPaths
    $ctx=@{name='Aegis 5.68 Roth Promotion';sid=$Sid;build=$Build;run=[guid]::NewGuid().ToString('N')
        runtime=$Runtime;selection=$Selection;latest=$Latest;folder=$scheduler.GetFolder('\');pins=$pins
        storage=$paths.storage;base=Get-RothOpsBases -Upgrade;paths=$paths}
    Assert-WatchPromotionAbsent $ctx
    $ops=Confirm-WatchPromotionHost $ctx
    Publish-WatchPromotionPackage $ctx $Source $ops
    return Start-WatchPromotion $scheduler $ctx $Credential
}
