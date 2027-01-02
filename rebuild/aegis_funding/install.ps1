#requires -Version 5.1
# Dot-source only from the independently hash-verified owner stage.
function Test-RothFundingFields($Number,$Cash,$Settled,$Clear) {
    return $Number -is [string] -and $Number -cmatch '\A[A-Za-z0-9]{6,32}\z' -and
        $Cash -is [string] -and $Cash -cmatch '\A(?:0|[1-9][0-9]{0,15})\.[0-9]{2}\z' -and
        $Cash -cne '0.00' -and $Settled -is [bool] -and $Settled -and $Clear -is [bool] -and $Clear
}

function Protect-RothFundingBytes([byte[]]$Bytes,$Run) {
    Add-Type -AssemblyName System.Security
    return ,([Security.Cryptography.ProtectedData]::Protect($Bytes,
        [Text.Encoding]::ASCII.GetBytes("AegisMaxRoth520:$Run"),[Security.Cryptography.DataProtectionScope]::LocalMachine))
}

function New-RothFundingEnvelope($Check,$Number,$Cash,$Settled,$Clear) {
    Assert-AegisTransport (Test-RothFundingFields $Number $Cash $Settled $Clear)
    $Check.confirmed=Get-RothReaderClock
    $intent=[ordered]@{account_number=$Number;cash=$Cash;settled=$Settled;clear=$Clear;confirmed=$Check.confirmed
        close=$Check.close;next=$Check.next;shared_sha256=$Check.shared_sha256;lineage=$Check.lineage}
    $bytes=[Text.Encoding]::ASCII.GetBytes(($intent|ConvertTo-Json -Compress))
    try { return ,(Protect-RothFundingBytes $bytes $Check.run) }
    finally { [array]::Clear($bytes,0,$bytes.Length) }
}

function Test-FundingFormSlot($Folder,$Check,[double]$Elapsed) {
    Assert-AegisTransport ($Elapsed -ge 0 -and $Elapsed -lt 360)
    $session=Get-RothOpsJob $Folder $Check.observer $true
    Assert-AegisTransport ($session.State -ne 3 -or $session.LastTaskResult -eq 0)
    return Test-RothFundingInterval $session (Get-RothReaderClock) 255000
}

function Show-RothFundingForm($Check,$Folder) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $form=[Windows.Forms.Form]::new()
    $timer520=[Windows.Forms.Timer]::new()
    try {
        $form.Text='Aegis Max | Held Roth funding rehearsal'
        $form.FormBorderStyle='FixedDialog'
        $form.StartPosition='CenterScreen'
        $form.MinimizeBox=$false
        $form.MaximizeBox=$false
        $form.AutoSize=$true
        $form.AutoSizeMode='GrowAndShrink'
        $form.Padding=[Windows.Forms.Padding]::new(16)
        $panel=[Windows.Forms.FlowLayoutPanel]::new()
        $panel.FlowDirection='TopDown'
        $panel.AutoSize=$true
        $panel.WrapContents=$false
        $form.Controls.Add($panel)
        function Add-FundingControl($Type,$Text) {
            $control=New-Object -TypeName ("System.Windows.Forms."+$Type)
            $control.Text=$Text
            $control.AutoSize=$true
            $control.Margin=[Windows.Forms.Padding]::new(4,6,4,4)
            $panel.Controls.Add($control)
            return $control
        }
        $null=Add-FundingControl Label "Model close $($Check.close)     Opening $($Check.next)     Read only. Trading stays disabled."
        $null=Add-FundingControl Label 'Roth account number from Alpaca. Include leading zeros.'
        $number=Add-FundingControl TextBox ''
        $null=Add-FundingControl Label 'Settled cash in USD. Include two decimal places and omit commas and the dollar sign.'
        $cash=Add-FundingControl TextBox ''
        foreach ($box in $number,$cash) {
            $box.UseSystemPasswordChar=$true
            $box.Width=360
        }
        $settled=Add-FundingControl CheckBox 'I verified this cash is settled in this Roth IRA.'
        $clear=Add-FundingControl CheckBox 'There are no planned or pending transfers, fees or other outstanding debits.'
        $hint520=Add-FundingControl Label 'Checking the Session schedule...'
        $submit=Add-FundingControl Button 'Run one held rehearsal'
        $cancel=Add-FundingControl Button 'Cancel'
        $submit.DialogResult='OK'
        $submit.Enabled=$false
        $cancel.DialogResult='Cancel'
        $form.AcceptButton=$cancel
        $form.CancelButton=$cancel
        $slot520=@{ready=$false;clock=[Diagnostics.Stopwatch]::StartNew()}
        $changed={
            $submit.Enabled=$slot520.ready -and (Test-RothFundingFields $number.Text $cash.Text $settled.Checked $clear.Checked)
        }
        $number.Add_TextChanged($changed)
        $cash.Add_TextChanged($changed)
        $settled.Add_CheckedChanged($changed)
        $clear.Add_CheckedChanged($changed)
        $timer520.Interval=1000
        $timer520.Add_Tick({
            try {
                $slot520.ready=Test-FundingFormSlot $Folder $Check $slot520.clock.Elapsed.TotalSeconds
                $hint520.Text=if ($slot520.ready) { 'Ready for confirmation. Trading remains disabled.' }
                    else { 'Waiting for the next Session interval. Leave this window open.' }
                & $changed
            } catch {
                $submit.Enabled=$false
                $form.DialogResult=[Windows.Forms.DialogResult]::Cancel
            }
        })
        $timer520.Start()
        try {
            if ($form.ShowDialog() -ne [Windows.Forms.DialogResult]::OK) { throw 'Cancelled' }
            Assert-AegisTransport (Test-FundingFormSlot $Folder $Check $slot520.clock.Elapsed.TotalSeconds)
            return ,(New-RothFundingEnvelope $Check $number.Text $cash.Text $settled.Checked $clear.Checked)
        } finally { $timer520.Stop(); $number.Clear(); $cash.Clear() }
    } finally {
        $timer520.Dispose()
        $form.Dispose()
    }
}

function Get-RothFundingDigest([byte[]]$Bytes) {
    $stream=[IO.MemoryStream]::new($Bytes,$false)
    try { return Get-AegisHash $stream } finally { $stream.Dispose() }
}

function Get-RothFundingSource($Leaf) {
    if ($Leaf -ceq 'watch_upgrade.ps1') { return [IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_roth\$Leaf") }
    if ($Leaf -cin 'funding.py','sizing.py') { return [IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_ira\$Leaf") }
    return Join-Path $PSScriptRoot $Leaf
}

function New-RothFundingPackage($Check,[byte[]]$Sealed) {
    Assert-AegisTransport ($Sealed.Length -gt 0 -and $Sealed.Length -le 16384)
    Assert-FundingProof $Check.proof568
    Assert-AegisTransport ($Check.proof568.ops -ceq $Check.ops -and $Check.publication -is [string] -and
        $Check.publication -cmatch '\A[a-f0-9]{64}\z' -and $Check.publication -cne ('0'*64))
    $payload=[ordered]@{HOLD=[Text.Encoding]::ASCII.GetBytes('HELD');'owner.bin'=$Sealed}
    foreach ($leaf in 'worker.ps1','funding.mjs','funding.py','sizing.py','funding_entry.py','watch_upgrade.ps1','custody.ps1') {
        $path=Get-RothFundingSource $leaf
        Assert-AegisRegular $path $false
        $length=[IO.FileInfo]::new($path).Length
        Assert-AegisTransport ($length -gt 0 -and $length -le 1MB)
        $payload[$leaf]=[IO.File]::ReadAllBytes($path)
    }
    $pins=[ordered]@{}
    foreach ($leaf in $payload.Keys) { $pins[$leaf]=Get-RothFundingDigest $payload[$leaf] }
    $record=[ordered]@{version=3;build=$Check.build;sid=$Check.sid;run=$Check.run;boot=$Check.boot;ops=$Check.ops
        proof=$Check.proof568;publication=$Check.publication;files=$pins}
    $payload['release.json']=[Text.Encoding]::ASCII.GetBytes(($record|ConvertTo-Json -Compress -Depth 4))
    $Check.pin=Get-RothFundingDigest $payload['release.json']
    return $payload
}

function Assert-RothFundingPackage($Root,$Payload,$Sid) {
    Assert-RothReaderAccess $Root $true $Sid
    $items=@(Get-ChildItem -LiteralPath $Root -Force)
    Assert-AegisTransport ($items.Count -eq $Payload.Count)
    foreach ($item in $items) {
        Assert-AegisTransport ($item.Name -cin $Payload.Keys)
        Assert-RothReaderAccess $item.FullName $false $Sid
        $bytes=$Payload[$item.Name]
        Assert-AegisReadback $item.FullName $bytes.Length (Get-RothFundingDigest $bytes)
    }
}

function Publish-RothFundingPackage($Check,$Payload) {
    $target=Get-RothFundingProgram
    $parent=[IO.Path]::GetDirectoryName($target)
    Assert-AegisRegular $parent $true
    Assert-AegisTransport (!(Test-Path -LiteralPath $target -ErrorAction Stop))
    $qualificationRoot=Join-Path $parent ('AegisMaxRoth520.stage-'+$Check.run)
    New-AegisQualificationFolder $Check.sid
    foreach ($leaf in $Payload.Keys) { Write-AegisQualificationFile $leaf $Payload[$leaf] }
    Assert-RothFundingPackage $qualificationRoot $Payload $Check.sid
    [IO.Directory]::Move($qualificationRoot,$target)
    Assert-RothFundingPackage $target $Payload $Check.sid
}

function Get-RothFundingSelection($Check,$Boot) {
    # The owner must check AegisSvc ownership, not the administrator's own SID.
    $fundingSid=$Check.sid
    function Open-RothReaderData($Path) {
        Assert-RothReaderPrivate $Path $false $fundingSid
        return [IO.File]::Open($Path,'Open','Read',[IO.FileShare]'ReadWrite, Delete')
    }
    $service=$Check.service
    Assert-RothReaderPrivate $service $true $Check.sid
    $selection=Read-RothReaderData "$service\current.json" 1MB
    $market=($selection|ConvertFrom-Json).result
    $frame=@{source='independent';boot=$Boot;checked=(Get-RothReaderClock);close=$market.close;next=$market.next
        shared_sha256=$market.shared_sha256;lineage=$market.lineage}
    $same=Assert-RothReaderSelection $service $frame opening
    Assert-AegisTransport ($selection.Equals($same,[StringComparison]::Ordinal) -and
        $market.recovery_hold -is [bool] -and $market.recovery_hold -and
        $market.trading_enabled -is [bool] -and !$market.trading_enabled -and
        $market.deadline -is [long] -and $market.deadline -gt (Get-RothReaderClock))
    foreach ($key in 'close','next') {
        Assert-AegisTransport ($frame[$key] -is [string] -and $frame[$key] -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
        $null=[datetime]::ParseExact($frame[$key],'yyyy-MM-dd',[Globalization.CultureInfo]::InvariantCulture)
    }
    Assert-AegisTransport ($frame.next -cgt $frame.close -and
        (Get-RothReaderClock) -lt (Get-RothAlertStart $frame.next)+780000)
    foreach ($key in 'lineage','shared_sha256') {
        Assert-AegisTransport ($frame[$key] -is [string] -and $frame[$key] -cmatch '\A[0-9a-f]{64}\z' -and
            $frame[$key] -cne ('0'*64))
    }
    $frame.selection=Get-RothFundingDigest ([Text.Encoding]::UTF8.GetBytes($selection))
    return $frame
}

function Confirm-RothFundingHost($Folder,$Check) {
    $build515='b002864067a10759e00ad21753698ceb9fede5d3'
    $build511='b019a571c4c303666bb65fca56a32d6f24f5a3ea'
    $build59='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a'
    $build55='698a09879769dff2d45e26c62bd887c09c031582'
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $Check.sid
    $publication=Assert-FundingCustody $Check.service $Check.sid $Check.proof568
    Assert-FundingWriters $Folder $Check.sid $Check.service $publication
    Assert-AegisTransport ($Check.build -cnotin $build515,$build511,$build59,$build55,('0'*40))
    $status=Invoke-RothOpsUpgrade Verify $build515 $build511 $build59 $build55 $Check.proof
    Assert-AegisTransport ($status.held -and !$status.trading -and !$status.bound -and !$status.stop -and
        $status.scheduled -and $status.drill.issue -ceq 'none' -and $status.archive -ceq 'verified' -and
        $status.alert.basis -ceq 'prior-close-v1')
    $base=Get-RothOpsBases -Upgrade
    $job=$Folder.GetTask((Get-RothReaderName session))
    $pin=[regex]::Match($job.Definition.Actions.Item(1).Arguments,' -OpsPin ([0-9a-f]{64})\z').Groups[1].Value
    Assert-AegisTransport ($pin.Length -eq 64 -and $pin -ceq $Check.proof568.ops)
    $record=Read-RothOpsPin $base $pin
    Assert-RothOpsAccess $base $record $Check.sid
    $reviewed=Get-FileHash -LiteralPath "$PSScriptRoot\..\aegis_ops\worker.ps1"
    Assert-AegisTransport ($record.build -ceq $build515 -and $record.engine -ceq $Check.proof -and
        $record.reader -ceq $build59 -and $record.support -ceq $build55 -and
        $record.files.'ops-worker.ps1' -ceq $reviewed.Hash -and
        !(Get-RothOpsStop $base.ops $Check.sid $base.prior))
    $observer=@{sid=$Check.sid;previous=$true;build511=$build515;run=$record.run;pin=$pin}
    $current=Get-RothOpsJob $Folder $observer $true
    Assert-AegisTransport ($current.Xml -ceq $job.Xml -and $current.Enabled -and $current.State -eq 3 -and
        !$current.GetInstances(0).Count -and $current.LastTaskResult -eq 0)
    $private515='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth515'
    $receipt=Read-RothOpsPrivate "$private515\completion.json" $Check.sid
    Assert-AegisTransport ($receipt.observed -eq $status.observed -and $receipt.pin -ceq $pin -and
        $receipt.boot -is [long] -and $receipt.boot -gt 0)
    $frame=Get-RothFundingSelection $Check $receipt.boot
    Assert-AegisTransport ($frame.shared_sha256 -ceq $Check.proof568.shared_sha256 -and
        $frame.lineage -ceq $Check.proof568.lineage -and $frame.close -ceq '2026-12-31' -and $frame.next -ceq '2027-01-04')
    $opening="$($Check.service)\opening.json"
    Assert-RothReaderPrivate $opening $false $Check.sid
    $reference=[ordered]@{boot=$receipt.boot;ops=$pin;generation=$frame.selection;task=$current.Xml
        publication=$publication;opening=(Get-FileHash -LiteralPath $opening).Hash}
    $text=$reference|ConvertTo-Json -Compress
    if ($Check.ContainsKey('anchor')) {
        Assert-AegisTransport ($Check.anchor.Equals($text,[StringComparison]::Ordinal))
    } else {
        $Check.anchor=$text
        $Check.ops=$pin
        $Check.publication=$publication
        $Check.observer=$observer
        foreach ($key in 'boot','close','next','lineage','shared_sha256') { $Check[$key]=$frame[$key] }
    }
    if ($Check.ContainsKey('started')) {
        Assert-AegisTransport ($Check.sessionTime -eq $current.LastRunTime)
    } else { $Check.sessionTime=$current.LastRunTime }
}

function Wait-RothFundingSlot($Folder,$Check) {
    $watch=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $session=Get-RothOpsJob $Folder $Check.observer $true
        if (Test-RothFundingInterval $session (Get-RothReaderClock) 255000) { return }
        Assert-AegisTransport ($watch.Elapsed.TotalSeconds -lt 360)
        Start-Sleep -Seconds 2
    }
}

function Assert-RothFundingUnused($Folder,$Check) {
    Assert-RothFundingAbsent $Folder
    foreach ($path in (Get-RothFundingProgram),$Check.private) {
        Assert-AegisTransport (!(Test-Path -LiteralPath $path -ErrorAction Stop))
    }
}

function ConvertFrom-RothFundingReceipt([string]$Text,$Check,[long]$Now) {
    $receipt=$Text | ConvertFrom-Json
    Assert-AegisSplitKeys $receipt @('run','observed','report')
    Assert-AegisTransport ($receipt.report -is [pscustomobject] -and
        ($receipt.PSObject.Properties.Name -join ',') -ceq 'run,observed,report' -and
        ($receipt.report.PSObject.Properties.Name -join ',') -ceq
            'version,held,trading,bound,matched,missing,window,equities,sleeve')
    $r=ConvertFrom-FundingOutput ($receipt.report|ConvertTo-Json -Compress -Depth 4)
    Assert-AegisTransport ($Text.Equals(($receipt|ConvertTo-Json -Compress -Depth 4),[StringComparison]::Ordinal) -and
        $receipt.run -is [string] -and $receipt.run -ceq $Check.run -and
        $receipt.observed -is [long] -and $receipt.observed -ge $Check.started -and $receipt.observed -le $Now -and
        $Check.started -ge $Check.confirmed -and $Now-$Check.confirmed -lt 300000)
    $start=Get-RothAlertStart $Check.next
    Assert-AegisTransport (($r.window -ceq 'preopen' -and $Now -lt $start-120000) -or
        ($r.window -ceq 'opening' -and $Check.confirmed -ge $start -and $Now -lt $start+780000))
    return $r
}

function Read-RothFundingReceipt($Check) {
    $root=$Check.private
    Assert-RothReaderPrivate $root $true $Check.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $root -Force).Count -eq 2)
    foreach ($leaf in 'funding.claim','result.json') { Assert-RothReaderPrivate "$root\$leaf" $false $Check.sid }
    Assert-AegisTransport ([IO.FileInfo]::new("$root\funding.claim").Length -eq 32 -and
        [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes("$root\funding.claim")) -ceq $Check.run -and
        [IO.FileInfo]::new("$root\result.json").Length -le 1024)
    return ConvertFrom-RothFundingReceipt ([IO.File]::ReadAllText("$root\result.json")) $Check (Get-RothReaderClock)
}

function Invoke-RothFundingInstall($Build520,$PinnedSid,$Proof54,$MarketProof,[switch]$CheckOnly) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $stage520='verification'
    try {
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\install.ps1"
        . "$PSScriptRoot\..\aegis_reader\task.ps1"
        . "$PSScriptRoot\..\aegis_reader\worker.ps1"
        . "$PSScriptRoot\..\aegis_ops\install.ps1"
        . "$PSScriptRoot\..\aegis_ops\task.ps1"
        . "$PSScriptRoot\..\aegis_ops\worker.ps1"
        . "$PSScriptRoot\..\aegis_ops\alerts.ps1"
        . "$PSScriptRoot\..\aegis_ops\upgrade.ps1"
        . "$PSScriptRoot\..\aegis_roth\watch_upgrade.ps1"
        . "$PSScriptRoot\custody.ps1"
        . "$PSScriptRoot\worker.ps1"
        . "$PSScriptRoot\task.ps1"
        Assert-AegisTransport ($Build520 -is [string] -and $Build520 -cmatch '\A[a-f0-9]{40}\z' -and
            $PinnedSid -is [string] -and $PinnedSid -cmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -and
            $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z')
        Assert-FundingProof $MarketProof
        $scheduler520=Get-AegisRecoveryScheduler
        $folder520=$scheduler520.GetFolder('\')
        $check520=@{build=$Build520;sid=$PinnedSid;proof=$Proof54;proof568=$MarketProof;run=[guid]::NewGuid().ToString('N')
            private='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth520'
            service='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'}
        Assert-RothFundingUnused $folder520 $check520
        Confirm-RothFundingHost $folder520 $check520
        if ($CheckOnly) { return [ordered]@{held=$true;trading=$false;bound=$false;installed=$false} }
        $stage520='service approval'
        $account520="$env:COMPUTERNAME\AegisSvc"
        $credential520=Get-Credential -UserName $account520 -Message 'AegisSvc password for one held funding rehearsal. No trading.'
        try {
            Assert-AegisTransport ($credential520 -and $credential520.UserName -ieq $account520 -and
                $credential520.Password.Length -gt 0)
            $stage520='Session interval'
            Wait-RothFundingSlot $folder520 $check520
            $stage520='interval host verification'
            Confirm-RothFundingHost $folder520 $check520
            $stage520='local confirmation'
            $sealed520=Show-RothFundingForm $check520 $folder520
            $stage520='post-prompt verification'
            Confirm-RothFundingHost $folder520 $check520
            Assert-RothFundingUnused $folder520 $check520
            Assert-RothFundingLaunch $folder520 $check520 -BeforeStage
            $stage520='protected package'
            $payload520=New-RothFundingPackage $check520 $sealed520
            Publish-RothFundingPackage $check520 $payload520
            $stage520='registration'
            Register-RothFundingJob $scheduler520 $folder520 $check520 $credential520
        } finally { if ($credential520) { $credential520.Password.Dispose() } }
        $stage520='single read'
        Start-RothFundingJob $folder520 $check520
        $stage520='continuity'
        Confirm-RothFundingHost $folder520 $check520
        Assert-RothFundingPackage (Get-RothFundingProgram) $payload520 $check520.sid
        $stage520='receipt'
        $report520=Read-RothFundingReceipt $check520
        $stage520='retirement'
        Remove-RothFundingJob $folder520 $check520
        return $report520
    } catch {
        throw "Held funding rehearsal blocked during $stage520"
    }
}
