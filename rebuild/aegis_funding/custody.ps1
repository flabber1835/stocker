#requires -Version 5.1
# Read-only. The caller pins this file and watch_upgrade.ps1 before import.
function Assert-FundingProof($Proof) {
    $names='watch','ops','shared_sha256','lineage','checkpoint_sha256','publication_sha256'
    Assert-AegisSplitKeys $Proof $names
    foreach ($name in $names) {
        Assert-AegisTransport ($Proof.$name -is [string] -and $Proof.$name -cmatch '\A[a-f0-9]{64}\z' -and
            $Proof.$name -cne ('0'*64))
    }
}

function Assert-FundingPrivate($Ctx,$Path,[bool]$Directory) {
    if ($Ctx.worker) {
        Assert-AegisRegular $Path $Directory
        Assert-AegisPrivate $Path
    } else { Assert-RothReaderPrivate $Path $Directory $Ctx.sid }
}

function Read-FundingText($Ctx,$Path,$Hash='',[int]$Limit=8192) {
    Assert-FundingPrivate $Ctx $Path $false
    return [Text.UTF8Encoding]::new($false,$true).GetString((Read-WatchBytes $Path $null $Hash $Limit))
}

function ConvertTo-FundingUtc($Text) {
    Assert-AegisTransport ($Text -is [string] -and $Text -cmatch '\A[0-9T:.-]{27}Z\z')
    $utc=[datetime]::ParseExact($Text,'o',[cultureinfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)
    Assert-AegisTransport ($utc.Kind -eq [DateTimeKind]::Utc -and $utc.ToString('o') -ceq $Text)
    return $utc
}

function Read-FundingHistory($Ctx) {
    # The Jan 1 morning Backup preceded promotion. The evening Backup is the
    # only later scheduled restore before Monday 06:45 Pacific. No weekend run.
    $morning=[datetime]::new(2027,1,1,16,20,0,[DateTimeKind]::Utc)
    $evening=[datetime]::new(2027,1,2,1,10,0,[DateTimeKind]::Utc)
    $now=[datetimeoffset]::FromUnixTimeMilliseconds((Get-RothReaderClock)).UtcDateTime
    Assert-AegisTransport ($now -ge $morning -and $now -lt [datetime]::new(2027,1,4,14,45,0,[DateTimeKind]::Utc))
    $files=Get-ChildItem -LiteralPath $Ctx.dir -Force -ErrorAction Stop
    Assert-AegisTransport (@($files | Where-Object { $_.Name -match '\.(pending|ahead)\z|^return\.json$' }).Count -eq 0)
    $receipts=@($files | Where-Object { $_.Name -match '\A(manual|close|morning|evening)-.*\.json\z' })
    Assert-AegisTransport ($receipts.Count -ge 2 -and $receipts.Count -le 256)
    $seen=@{}
    foreach ($file in $receipts) {
        $raw=Read-FundingText $Ctx $file.FullName
        $row=$raw|ConvertFrom-Json
        $start=ConvertTo-FundingUtc $row.started
        $end=ConvertTo-FundingUtc $row.verified
        if ($start -lt $morning -and $end -lt $morning -and $file.LastWriteTimeUtc -lt $morning) { continue }
        $slot=$row.slot
        Assert-AegisTransport ($slot -is [string] -and $slot -cin 'morning','close','evening' -and
            !$seen.ContainsKey($slot) -and $file.Name -cmatch ('\A'+$slot+'-[a-f0-9]{32}\.json\z') -and
            $start -lt $end -and $end -le $now -and $file.LastWriteTimeUtc -ge $end.AddSeconds(-3) -and
            $file.LastWriteTimeUtc -le $now.AddSeconds(3))
        $due=$null
        if ($slot -ceq 'close') {
            Assert-AegisTransport ($end -lt $evening -and $end -lt $start.AddMinutes(45) -and
                $file.LastWriteTimeUtc -lt $evening -and $file.LastWriteTimeUtc -lt $start.AddMinutes(45))
        } else {
            $due=if ($slot -ceq 'morning') { $morning } else { $evening }
            Assert-AegisTransport ($start -ge $due -and $start -lt $due.AddMinutes(5) -and
                $end -lt $due.AddMinutes(25) -and $file.LastWriteTimeUtc -lt $due.AddMinutes(25))
        }
        $seen[$slot]=@{row=$row;due=$due;start=$start;end=$end;hash=Get-WatchBytesHash ([Text.Encoding]::UTF8.GetBytes($raw))}
    }
    Assert-AegisTransport ($seen.ContainsKey('close') -and $seen.ContainsKey('morning') -and
        $seen.morning.end -lt $seen.close.start -and $seen.ContainsKey('evening') -eq ($now -ge $evening))
    $seen.backup=if ($now -ge $evening) { $seen.evening } else { $seen.morning }
    $seen.active=if ($now -ge $evening) { $seen.evening.hash } else { $seen.close.hash }
    $null=Read-FundingText $Ctx "$($Ctx.dir)\published.json" $seen.active
    return $seen
}

function Assert-FundingTargets($Verified,$Selected) {
    # Windows PowerShell 5.1 reads ordinary JSON fractions as Decimal.
    foreach ($number in $Verified,$Selected) {
        Assert-AegisTransport (($number -is [int] -or $number -is [decimal] -or $number -is [double]) -and
            $number -ge 0 -and $number -le 1)
    }
    # Python can write 1.0 for the same number that JSON.stringify renders as 1.
    Assert-AegisTransport ([double]$Verified -eq [double]$Selected)
    if ($Verified -isnot [decimal] -and $Selected -isnot [decimal]) { return }
    # An exponent can decode as Double. Check its round-trip form as well:
    # distinct decimal fractions can collapse to one Double.
    $culture=[cultureinfo]::InvariantCulture
    $pair=foreach ($number in $Verified,$Selected) {
        if ($number -is [double]) {
            [decimal]::Parse($number.ToString('R',$culture),[Globalization.NumberStyles]::Float,$culture)
        } else { [decimal]$number }
    }
    Assert-AegisTransport ($pair[0] -eq $pair[1])
}

function Assert-FundingMarket($Ctx,$Seed,$Proof) {
    $dir=$Ctx.dir
    $key=$Proof.shared_sha256
    $old=$Seed.shared_sha256
    $prior=Read-FundingText $Ctx "$dir\$old.checkpoint.json"
    $link=Get-WatchBytesHash ([Text.Encoding]::UTF8.GetBytes($prior))
    $original=$prior|ConvertFrom-Json
    $cp=(Read-FundingText $Ctx "$dir\$key.checkpoint.json" $Proof.checkpoint_sha256)|ConvertFrom-Json
    $seal=Read-FundingText $Ctx "$dir\$key.seal" '' 64
    Assert-AegisTransport ($seal -cmatch '\A[a-f0-9]{64}\z')
    $null=Read-FundingText $Ctx "$dir\$key.selection.json" $seal 1MB
    $selection=(Read-FundingText $Ctx "$dir\current.json" $seal 1MB)|ConvertFrom-Json
    Assert-AegisSplitKeys $selection @('previous','objects','result','source')
    Assert-AegisSplitKeys $selection.previous @('close','lineage','shared_sha256')
    foreach ($field in 'close','lineage','shared_sha256') {
        Assert-AegisTransport ($selection.previous.$field -is [string] -and
            $selection.previous.$field -ceq $Seed.$field -and $original.$field -ceq $Seed.$field)
    }
    Assert-AegisTransport ($selection.source -is [string] -and $selection.source -ceq 'independent' -and
        $selection.objects -is [array] -and $selection.objects.Count -ge 4 -and $selection.objects.Count -le 5000 -and
        $key -cne $old -and $Proof.lineage -cne $Seed.lineage -and
        $cp.version -eq 1 -and $cp.legacy -is [bool] -and !$cp.legacy -and $cp.seed -ceq $old -and
        $cp.seed_close -ceq $Seed.close -and $cp.seed_lineage -ceq $Seed.lineage -and
        $cp.previous_shared_sha256 -ceq $old -and $cp.previous_checkpoint_sha256 -ceq $link -and
        $cp.shared_sha256 -ceq $key -and $cp.lineage -ceq $Proof.lineage -and $cp.close -ceq '2026-12-31')
    foreach ($entry in $original,$cp) {
        Assert-AegisTransport ($entry.held -is [bool] -and $entry.held -and $entry.trading -is [bool] -and !$entry.trading)
    }
    $result=$selection.result
    $fields='status','close','lineage','shared_sha256','recovery_hold','trading_enabled','books','voters','target'
    Assert-AegisSplitKeys $result ($fields+'next'+'deadline')
    Assert-AegisTransport ($result.next -is [string] -and $result.next -ceq '2027-01-04' -and
        $result.deadline -is [long] -and $result.deadline -eq [datetimeoffset]::new(2027,1,4,21,45,0,[timespan]::Zero).ToUnixTimeMilliseconds())
    Assert-FundingPrivate $Ctx "$dir\shared" $true
    $verified=(Read-FundingText $Ctx "$dir\shared\$key.verified.json" $cp.verification_sha256)|ConvertFrom-Json
    Assert-AegisSplitKeys $verified $fields
    Assert-AegisTransport ($verified.status -ceq 'verified' -and $verified.close -ceq $cp.close -and
        $verified.shared_sha256 -ceq $key -and $verified.lineage -ceq $Proof.lineage -and
        $verified.recovery_hold -and !$verified.trading_enabled -and $verified.books -eq 63 -and $verified.voters -eq 60)
    Assert-FundingTargets $verified.target $result.target
    foreach ($field in $fields) {
        if ($field -cne 'target') { Assert-AegisTransport ($verified.$field.Equals($result.$field)) }
    }
    # Verify the local manifest and the close metadata before consuming the
    # claim. The guest still hashes every frame and reconstructs the full tip.
    foreach ($leaf in "$key.aegis","$key.verified.json",'2026-12-31.sha256','aegis-archive.role') {
        $item=@($selection.objects | Where-Object name -CEQ $leaf)
        $path="$dir\shared\$leaf"
        Assert-AegisTransport ($item.Count -eq 1 -and $item[0].sha -is [string] -and $item[0].sha -cmatch '\A[a-f0-9]{64}\z' -and
            $item[0].size -is [int] -and $item[0].size -gt 0 -and $item[0].size -le 384MB)
        $sha=$item[0].sha
        if ($leaf -ceq "$key.aegis") { Assert-AegisTransport ($sha -ceq $key) }
        if ($leaf -ceq "$key.verified.json") { Assert-AegisTransport ($sha -ceq $cp.verification_sha256) }
        Assert-FundingPrivate $Ctx $path $false
        $stream=[IO.File]::OpenRead($path)
        try { Assert-AegisTransport ($stream.Length -eq $item[0].size -and (Get-AegisHash $stream) -ceq $sha) }
        finally { $stream.Dispose() }
    }
    return $link
}

function Assert-FundingCustody($Service,$Sid,$Proof,[switch]$Worker) {
    Assert-FundingProof $Proof
    $watch=Assert-RothWatchRuntime $Sid $Proof.watch
    Assert-AegisTransport ($watch.build -ceq 'b002864067a10759e00ad21753698ceb9fede5d3' -and $watch.ops -ceq $Proof.ops)
    $ctx=@{dir=$Service;sid=$Sid;worker=$Worker.IsPresent}
    Assert-FundingPrivate $ctx $Service $true
    $base=Get-RothOpsBases -Upgrade
    $seed=ConvertFrom-AegisRothProof ([Text.Encoding]::ASCII.GetString((Read-WatchBytes "$($base.engine)\proof.json" $Sid '' 4096)))
    Assert-AegisTransport ($seed.sid -ceq $Sid -and $seed.close -ceq '2026-12-30')
    $engineDir=Join-Path ([IO.Path]::GetDirectoryName($Service)) 'AegisMaxRoth54'
    Assert-FundingPrivate $ctx $engineDir $true
    $engine=ConvertFrom-AegisRothReceipt (Read-FundingText $ctx "$engineDir\engine.json") $seed Engine
    $link=Assert-FundingMarket $ctx $seed $Proof
    $chain=Read-FundingHistory $ctx
    $previous=Read-FundingText $ctx "$Service\$($seed.shared_sha256).selection.json" '' 1MB
    $pin=Get-WatchBytesHash ([Text.Encoding]::UTF8.GetBytes($previous))
    $before=Get-WatchBytesHash ([Text.Encoding]::ASCII.GetBytes($pin+'|'+$chain.morning.hash))
    Assert-AegisTransport ($watch.selection -ceq $before -and $chain.close.hash -ceq $Proof.publication_sha256)
    foreach ($slot in 'morning','close','evening') {
        if (!$chain.ContainsKey($slot)) { continue }
        $entry=$chain[$slot]
        $expected=[ordered]@{slot=$slot;started=$entry.row.started;run=$engine.run;verified=$entry.row.verified
            close='2026-12-31';source='independent';probe=$false;shared_sha256=$Proof.shared_sha256;lineage=$Proof.lineage
            held=$true;trading=$false;checkpoint_sha256=$Proof.checkpoint_sha256}
        if ($slot -ceq 'morning') {
            $expected.close=$seed.close
            $expected.source='seed'
            $expected.shared_sha256=$seed.shared_sha256
            $expected.lineage=$seed.lineage
            $expected.checkpoint_sha256=$link
        }
        Assert-AegisTransport ($entry.hash -ceq (Get-WatchBytesHash (Get-WatchJson $expected)))
    }
    return $chain.active
}

# Administrator only. A successful restore writes published.json before
# checking the task deadline and delivering the scheduled backup heartbeat.
function Assert-FundingWriters($Folder,$Sid,$Service,$Publication,[switch]$ReserveRun) {
    Assert-AegisTransport ((Get-RothSupportZone) -ceq 'Pacific Standard Time')
    $ctx=@{dir=$Service;sid=$Sid;worker=$false}
    Assert-FundingPrivate $ctx $Service $true
    $chain=Read-FundingHistory $ctx
    Assert-AegisTransport ($Publication -is [string] -and $chain.active -ceq $Publication)
    $clearance=if ($ReserveRun) { 510 } else { 255 }
    foreach ($role in 'Market','Backup') {
        $job=Get-RothSupportJob $Folder $role $Sid '698a09879769dff2d45e26c62bd887c09c031582' $true
        $now=[datetimeoffset]::FromUnixTimeMilliseconds((Get-RothReaderClock)).UtcDateTime
        Assert-AegisTransport ($job.Enabled -and $job.State -eq 3 -and !$job.GetInstances(0).Count -and
            $job.NextRunTime.ToUniversalTime() -gt $now.AddSeconds($clearance))
        if ($role -ceq 'Backup') {
            $ran=$job.LastRunTime.ToUniversalTime()
            Assert-AegisTransport ($job.LastTaskResult -eq 0 -and $ran -ge $chain.backup.due -and
                $ran -lt $chain.backup.due.AddMinutes(5) -and $ran -le $chain.backup.start.AddSeconds(3) -and
                $ran.AddMinutes(2) -ge $chain.backup.start -and $ran -lt $chain.backup.end)
        }
    }
}
