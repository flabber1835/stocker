#requires -Version 5.1
# Owner-side retirement check. Never copied into the service package.
function Get-RothPreviousUnits {
    foreach ($job in 'aegis-max-backup-bridge','aegis-max-display-paper','aegis-max-display',
                     'aegis-max-notifications','aegis-max-daily','aegis-max-paper-open',
                     'aegis-max-paper-preflight','aegis-max-paper-recover',
                     'stocker-rc1-inventory','stocker-rc1-capture','testudo-repair','testudo-check') {
        "$job.timer"
        "$job.service"
    }
    'testudo-close.service'
    'testudo-backup.service'
}

function Assert-RothDrained([string[]]$Lines) {
    $names=@(Get-RothPreviousUnits)
    $seen=@{}
    foreach ($entry in (($Lines -join [char]10).Trim() -split '\n\n')) {
        $unit=ConvertFrom-StringData $entry
        Assert-AegisTransport ($unit.Id -cin $names -and !$seen.ContainsKey($unit.Id) -and
            $unit.LoadState -ceq 'loaded' -and $unit.ActiveState -ceq 'inactive' -and
            $unit.SubState -ceq 'dead' -and $unit.Job -ceq '')
        if ($unit.Id.EndsWith('.timer')) {
            Assert-AegisTransport ($unit.UnitFileState -ceq 'disabled')
        } else {
            Assert-AegisTransport ($unit.UnitFileState -ceq 'static' -and $unit.MainPID -ceq '0')
        }
        $seen.Add($unit.Id,$true)
    }
    Assert-AegisTransport ($seen.Count -eq $names.Count)
}

function Read-RothPreviousStatus {
    $wsl='C:\Windows\System32\wsl.exe'
    $running=@(& $wsl --list --quiet --running | ForEach-Object { ($_ -replace '\x00','').Trim() })
    Assert-AegisTransport ($LASTEXITCODE -eq 0 -and $running -ccontains 'Ubuntu')
    $names=@(Get-RothPreviousUnits)
    $options=@('-d','Ubuntu','--cd','/','-u','stocker-testudo','--exec','/usr/bin/env','-i',
        'HOME=/home/stocker-testudo','PATH=/usr/bin:/bin','LANG=C.UTF-8','XDG_RUNTIME_DIR=/run/user/1002',
        '/usr/bin/systemctl','--user','show','--property=Id,LoadState,ActiveState,SubState,UnitFileState,Job,MainPID')
    $lines=@(& $wsl @options @names)
    Assert-AegisTransport ($LASTEXITCODE -eq 0)
    Assert-RothDrained $lines
}

function Read-RothRetirementRecord($Path) {
    Assert-AegisRegular $Path $false
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 65536)
    return [IO.File]::ReadAllText($Path) | ConvertFrom-Json
}

function Get-RothFinalBackup {
    $base='C:\Users\AegisSvc\AppData\Local\AegisMaxBackup'
    Assert-AegisRegular $base $true
    Assert-AegisRegular "$base\receipts" $true
    $status=Read-RothRetirementRecord "$base\status.json"
    Assert-AegisTransport ($status.name -is [string] -and
        $status.name -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\.aegis\z')
    $prefix="$base\receipts\$($status.name)"
    $split=Read-RothRetirementRecord "$prefix.split.json"
    $full=Read-RothRetirementRecord "$prefix.verified.json"
    # Both restores enforce the journal's reconciliation and no pending approval.
    $null=Get-AegisProofInput (Read-RothRetirementRecord "$base\destination.json") $status (
        Read-RothRetirementRecord "$prefix.json") $full $split
    Assert-AegisTransport ($full.opening -ceq $full.close -and $full.opening -ceq $status.opening)
    return $split
}

function Assert-RothHandoff($Engine,$Final,$Selection,$Drill,[long]$Now) {
    $when=[datetimeoffset]::Parse($Final.completed_utc).ToUnixTimeMilliseconds()
    $boot=[datetimeoffset]::new([datetime]::new([long]$Engine.boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    Assert-AegisTransport ($when -ge $boot -and $when -le $Now -and
        $Final.source_sha256 -cmatch '\A[a-f0-9]{64}\z' -and
        $Selection.source -ceq 'seed' -and $Drill.source -ceq 'seed' -and $Drill.run -ceq $Engine.run -and
        $Selection.result.deadline -is [long] -and $Selection.result.deadline -gt ($Now+120000) -and
        $Selection.result.next -cgt $Engine.close)
    foreach ($item in $Final,$Selection.result,$Drill) {
        foreach ($key in 'close','shared_sha256','lineage') {
            Assert-AegisTransport ($item.$key -is [string] -and $item.$key -ceq $Engine.$key)
        }
    }
}

function Confirm-RothHandoff($Engine,$Drill) {
    $root='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'
    $path="$root\current.json"
    $seal="$root\$($Engine.shared_sha256).seal"
    Assert-AegisRegular $seal $false
    $selection=Read-RothRetirementRecord $path
    Assert-AegisTransport ((Get-FileHash -LiteralPath $path).Hash -ieq [IO.File]::ReadAllText($seal))
    $final=Get-RothFinalBackup
    Read-RothPreviousStatus
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    Assert-RothHandoff $Engine $final $selection $Drill $now
    return [ordered]@{checked=$now;run=$Engine.run;close=$Engine.close;shared_sha256=$Engine.shared_sha256
        lineage=$Engine.lineage;full_sha256=$final.source_sha256;drained=$true}
}
