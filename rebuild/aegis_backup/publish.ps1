#requires -Version 5.1
# Loaded by backup.ps1. Calls run under its exclusive operation lock.

function New-AegisSplitStage([string]$Base) {
    $stage = "$Base\stage\r5-" + [guid]::NewGuid().ToString('N')
    Assert-AegisTransport (!(Test-Path -LiteralPath $stage))
    New-AegisPrivateDirectory $stage
    return $stage
}

function Invoke-AegisDailySplit($Base, $Unc, $Principal, $Copy, $Full, [switch]$MarketOnly, [switch]$Commission) {
    $sha = $Full.sha256
    $lineage = $Full.lineage
    $name = $Full.name
    $receipt = if ($Commission) { 'commission-' + [guid]::NewGuid().ToString('N') } else { $name }
    Assert-AegisTransport ($sha -cmatch '\A[a-f0-9]{64}\z' -and $lineage -cmatch '\A[a-f0-9]{64}\z' -and
        $name -cmatch '\Aaegis-\d{8}T\d{6}Z-[a-f0-9]{16,64}\.aegis\z' -and
        (Assert-AegisLocalArchive $Copy $sha) -eq $Full.bytes)
    $stage = New-AegisSplitStage $Base
    $action = if ($MarketOnly) { 'prepare-market' } else { 'prepare' }
    $plan = Invoke-AegisWorker 'publish.py' @($action, (ConvertTo-AegisLinuxPath $stage),
        (ConvertTo-AegisLinuxPath $Copy), $sha, $lineage)
    Assert-AegisTransport ($plan.source_sha256 -ceq $sha -and $plan.lineage -ceq $lineage -and
        $plan.close -ceq $Full.close -and $plan.shared_sha256 -cmatch '\A[a-f0-9]{64}\z' -and
        $plan.attention -is [bool] -and $plan.attention -eq ($plan.status -cne 'verified') -and
        (!$MarketOnly -or $plan.status -ceq 'market'))
    if ($plan.status -cne 'market') {
        Assert-AegisTransport ($plan.account_sha256 -cmatch '\A[a-f0-9]{64}\z' -and
            $plan.status -ceq $Full.status -and $plan.held_at_capture -eq $Full.held -and
            $plan.stale_at_capture -eq $Full.stale -and !$Full.newer_evidence)
    }
    $null = Publish-AegisSplitFiles $Unc $Principal $stage $plan
    $proof = [ordered]@{status=$plan.status; name=$name; source_sha256=$sha; shared_sha256=$plan.shared_sha256
        account_sha256=$plan.account_sha256; lineage=$lineage; close=$plan.close
        recovery_hold=$true; trading_enabled=$false}
    if ($plan.status -ceq 'market') {
        # The full backup and shared market data remain available. Do not
        # acknowledge an account recovery or allow a successful slot signal.
        Write-AegisLocal "$Base\receipts\$receipt.market.json" $proof
        throw 'Market only'
    }
    $readback = New-AegisSplitStage $Base
    $null = Get-AegisSplitFiles $Unc $Principal $readback $plan
    $result = Invoke-AegisWorker 'publish.py' @('verify', (ConvertTo-AegisLinuxPath $readback),
        $sha, $lineage, $plan.shared_sha256, $plan.account_sha256)
    Assert-AegisTransport ($result.status -ceq 'verified' -and $result.source_sha256 -ceq $sha -and
        $result.attention -is [bool] -and $result.attention -eq $plan.attention -and
        $result.shared_sha256 -ceq $plan.shared_sha256 -and $result.account_sha256 -ceq $plan.account_sha256 -and
        $result.lineage -ceq $lineage -and $result.close -ceq $Full.close -and
        $result.recovery_hold -is [bool] -and $result.recovery_hold)
    $proof.completed_utc = [datetime]::UtcNow.ToString('o')
    Write-AegisLocal "$Base\receipts\$receipt.split.json" $proof
    Remove-AegisSplitStage $readback $plan
    Remove-AegisSplitStage $stage $plan
    return $proof
}

function Invoke-AegisHistory($Base, $Unc, $Principal) {
    $stage = New-AegisSplitStage $Base
    $plan = Invoke-AegisWorker 'publish.py' @('historical', (ConvertTo-AegisLinuxPath $stage))
    Assert-AegisTransport ($plan.status -ceq 'verified' -and $plan.files.Count -eq 1 -and
        $plan.files[0].area -ceq 'Historical')
    $item = $plan.files[0]
    $sha = $item.sha256
    Assert-AegisTransport ($sha -cmatch '\A[0-9a-f]{64}\z' -and $item.name -ceq "$sha.aegis")
    $null = Publish-AegisSplitFiles $Unc $Principal $stage $plan
    $readback = New-AegisSplitStage $Base
    $null = Get-AegisSplitFiles $Unc $Principal $readback $plan
    $file = "$readback\Historical\$sha.aegis"
    $fetch = "$Base\stage\fetch-" + [guid]::NewGuid().ToString('N') + '.aegis'
    Assert-AegisStage $fetch $false
    Assert-AegisReadback $file $item.bytes $sha
    [IO.File]::Move($file, $fetch)
    try {
        $result = Invoke-AegisWorker 'publish.py' @('verify-history', (ConvertTo-AegisLinuxPath $fetch), $sha)
        Assert-AegisTransport ($result.status -ceq 'verified' -and $result.sha256 -ceq $sha)
    } finally {
        Assert-AegisReadback $fetch $item.bytes $sha
        [IO.File]::Move($fetch, $file)
    }
    $receipt = [ordered]@{status='verified'; area='Historical'; sha256=$sha; bytes=$item.bytes
        trading_enabled=$false; verified_utc=[datetime]::UtcNow.ToString('o')}
    $id = [guid]::NewGuid().ToString('N')
    Write-AegisLocal "$Base\receipts\historical-$id.json" $receipt
    Remove-AegisSplitStage $readback $plan
    Remove-AegisSplitStage $stage $plan
    return $receipt
}
