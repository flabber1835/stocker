#requires -Version 5.1
# The pinned owner launcher supplies both images, the original inventory and
# the verified watch and funding helpers. No jobs are started by this code.

function Assert-ProjectorSample($C,$Status,$Monitor,[long]$After) {
    Assert-CoronaObservation $Status $C.boot
    Assert-CoronaObservation $Monitor $C.boot
    Assert-AegisTransport ($After -ge 0 -and $Status.observed -gt $After -and
        $Status.held -is [bool] -and $Status.held -and
        $Status.bound -is [bool] -and !$Status.bound -and
        $Status.trading -is [bool] -and !$Status.trading -and
        $Status.close -ceq $C.close -and $Status.due -is [string] -and $Status.due -ceq $C.close -and
        $Monitor.observed -eq $Status.observed -and $Monitor.nonce -ceq $Status.nonce -and
        $Monitor.close -ceq $C.close -and $Monitor.lineage -is [string] -and
        $Monitor.shared_sha256 -is [string] -and $Monitor.lineage -ceq $C.proof.lineage -and
        $Monitor.shared_sha256 -ceq $C.proof.shared_sha256 -and
        $Monitor.active -is [bool] -and $Monitor.active -and
        $Monitor.reader -is [string] -and $Monitor.reader -cin 'available','unavailable' -and
        $Monitor.capacity -is [int] -and $Monitor.capacity -ge 0 -and $Monitor.capacity -lt 70 -and
        $Monitor.modelRequired -is [bool] -and $Monitor.modelRequired -and
        $Monitor.modelReady -is [bool] -and $Monitor.modelReady -eq ($After -gt 0) -and
        $Monitor.blocked -is [bool] -and $Monitor.blocked -eq ($After -eq 0))
}

function Assert-ProjectorState($C,[long]$After) {
    $ctx=@{sid=$C.sid;worker=$false}
    $status=(Read-FundingText $ctx "$($C.service)\status.json" '' 4096) | ConvertFrom-Json
    $monitor=(Read-FundingText $ctx "$($C.service)\monitor.json" '' 4096) | ConvertFrom-Json
    Assert-ProjectorSample $C $status $monitor $After
    if ($After -gt 0) {
        # Observe invokes the full validPortrait schema and the HTTPS probe
        # before sending the heartbeat. Match the actual completed invocation.
        $job=Get-RothSupportJob $C.folder Observe $C.sid $C.build $true
        $stamp=$job.LastRunTime
        $started=[datetimeoffset]::new($stamp.ToUniversalTime()).ToUnixTimeMilliseconds()
        Assert-AegisTransport ($job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.LastTaskResult -eq 0 -and $started -gt $After -and
            $started -le $monitor.observed+2000 -and $monitor.observed-$started -lt 90000 -and
            $monitor.lastModel -eq $monitor.observed)
        $model=(Read-FundingText $ctx "$($C.service)\portrait.json" '' 65536) | ConvertFrom-Json
        Assert-AegisTransport ($model.version -eq 1 -and $model.boot -eq $C.boot -and
            $model.lineage -ceq $C.proof.lineage -and $model.shared_sha256 -ceq $C.proof.shared_sha256 -and
            $model.close -ceq $C.close -and $model.slots.Count -eq 20 -and $model.days.Count -eq 16 -and
            $model.deadline -gt [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds())
        $again=Get-RothSupportJob $C.folder Observe $C.sid $C.build $true
        Assert-AegisTransport ($again.State -eq 3 -and !$again.GetInstances(0).Count -and
            $again.LastRunTime -eq $stamp -and $again.LastTaskResult -eq 0)
    }
}

function Assert-ProjectorHost($C) {
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $C.sid
    $display=Get-RothSupportJob $C.folder Display $C.sid $C.build $true
    Assert-AegisTransport ($display.State -eq 4 -and $display.GetInstances(0).Count -eq 1 -and
        $C.base.support -ceq 'C:\ProgramData\AegisMaxRoth55' -and
        $C.path -ceq "$($C.base.support)\corona" -and $C.pair.path -ceq "$($C.path)\project.mjs" -and
        $C.service -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55' -and
        $C.folder.GetTask((Get-RothReaderName session)).Xml -ceq $C.sessionXml -and
        (Get-Checks59) -ceq $C.baseline)
    $publication=Assert-FundingCustody $C.service $C.sid $C.proof
    Assert-AegisTransport ($publication -ceq $C.publication)
    Assert-FundingWriters $C.folder $C.sid $C.service $publication
}

function Open-ProjectorGate($C) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $path=Join-Path $C.path 'revision.txt'
    do {
        Assert-CoronaAccess $C.path $true $C.sid
        Assert-CoronaAccess $path $false $C.sid
        try { return [IO.File]::Open($path,'Open','Read','None') }
        catch [IO.IOException] {
            if (($_.Exception.HResult -band 65535) -ne 32 -or $timer.Elapsed.TotalSeconds -ge 1120) { throw }
            Start-Sleep -Seconds 1
        }
    } while ($true)
}

function Set-ProjectorVersion($C,$Target) {
    Assert-AegisTransport ($Target -cin 'updated','old')
    $prior=if ($Target -ceq 'updated') { 'old' } else { 'updated' }
    $gate=Open-ProjectorGate $C
    try {
        Assert-ProjectorHost $C
        Assert-CoronaDirectory $C.path $C[$prior] $C.sid $gate
        if ($Target -ceq 'updated') {
            Assert-ProjectorState $C 0
            foreach ($role in 'Market','Backup') {
                $writer=Get-RothSupportJob $C.folder $role $C.sid $C.build $true
                Assert-AegisTransport ($writer.NextRunTime.ToUniversalTime() -gt [datetime]::UtcNow.AddMinutes(45))
            }
        }
        try {
            Switch-WatchFile $C $C.pair $Target
            Assert-CoronaDirectory $C.path $C[$Target] $C.sid $gate
        } catch {
            # Never roll an attempted backout forward or overwrite unknown bytes.
            if ($Target -ceq 'updated' -and (Get-WatchImage $C $C.pair) -ceq 'updated') {
                Switch-WatchFile $C $C.pair old
                Assert-CoronaDirectory $C.path $C.old $C.sid $gate
            }
            throw
        }
    } finally { $gate.Dispose() }
}

function Wait-ProjectorProof($C,[long]$After) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        try { Assert-ProjectorState $C $After }
        catch {
            if ($timer.Elapsed.TotalSeconds -ge 1200) { throw }
            Start-Sleep -Seconds 5
            continue
        }
        Assert-ProjectorHost $C
        Assert-CoronaDirectory $C.path $C.updated $C.sid
        try { Assert-ProjectorState $C $After; return $true }
        catch {
            if ($timer.Elapsed.TotalSeconds -ge 1200) { throw }
            Start-Sleep -Seconds 5
        }
    }
}

function Invoke-ProjectorRepair($C) {
    Set-ProjectorVersion $C updated
    try {
        $after=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
        Assert-AegisTransport ((Wait-ProjectorProof $C $after) -eq $true)
    } catch {
        Set-ProjectorVersion $C old
        throw
    }
}
