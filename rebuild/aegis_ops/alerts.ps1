#requires -Version 5.1
# Read only validated operations receipts. The marker is never authority or liveness.
function Get-RothAlertStart($Next) {
    Assert-AegisTransport ($Next -is [string] -and $Next -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
    $day=[datetime]::ParseExact($Next,'yyyy-MM-dd',[Globalization.CultureInfo]::InvariantCulture)
    Assert-AegisTransport ($day.DayOfWeek -notin 'Saturday','Sunday')
    $zone=[TimeZoneInfo]::FindSystemTimeZoneById('Eastern Standard Time')
    $utc=[TimeZoneInfo]::ConvertTimeToUtc($day.AddMinutes(572),$zone)
    return [DateTimeOffset]::new($utc).ToUnixTimeMilliseconds()
}

function Read-RothAlertWitness($Private,$Sid,$Status,$Start) {
    $path=Join-Path $Private 'alert.json'
    if (!(Test-Path -LiteralPath $path -ErrorAction Stop)) { return 0 }
    if ($Sid) {
        $prior=Read-RothOpsPrivate $path $Sid
    } else {
        $text=Read-RothReaderData $path 8192
        $prior=$text|ConvertFrom-Json
        Assert-AegisTransport ($text.Equals(($prior|ConvertTo-Json -Compress -Depth 4),[StringComparison]::Ordinal))
    }
    Assert-AegisSplitKeys $prior @('version','held','trading','bound','boot','next','generation','witnessed',
        'opening','archive','actions','basis','funding','blockers','missing')
    # Windows PowerShell reads integer 1 as Int32. PowerShell 7 reads it as Int64.
    if ($prior.version -is [long] -and $prior.version -eq 1) { $prior.version=1 }
    Assert-RothOpsFlags $prior
    Assert-AegisTransport ($prior.basis -is [string] -and $prior.basis -ceq 'prior-close-v1' -and
        $prior.boot -is [long] -and $prior.boot -le $Status.boot -and
        $prior.next -is [string] -and $prior.generation -is [string] -and
        $prior.generation -cmatch '\A[a-f0-9]{64}\z' -and $prior.opening -is [string] -and
        $prior.opening -cin 'pending','due','missed','observed')
    if ($prior.next -cne $Status.next -or $prior.generation -cne $Status.generation) { return 0 }
    if ($prior.opening -cne 'observed') {
        Assert-AegisTransport (($prior.witnessed -is [int] -or $prior.witnessed -is [long]) -and $prior.witnessed -eq 0)
        return 0
    }
    Assert-AegisTransport ($prior.witnessed -is [long] -and $prior.witnessed -ge $Start -and
        $prior.witnessed -lt $Start+780000 -and $prior.witnessed -le $Status.evidence.checked)
    return $prior.witnessed
}

function Get-RothFundingDiagnosis($Status,$Opening) {
    # No amounts or account references. Each independent gate remains visible even when another fails.
    $e=$Status.evidence
    $fields='accrued_fees','pending_transfer_in','pending_transfer_out','pending_reg_taf_fees','intraday_adjustments'
    Assert-AegisTransport ($e.missing -is [int] -and $e.missing -ge -1 -and $e.missing -le 31)
    $missing=@(
        for ($i=0; $i -lt $fields.Count; $i++) {
            if ($e.missing -gt 0 -and ($e.missing -band (1 -shl $i))) { $fields[$i] }
        }
    )
    $amounts=if ($e.obligations -ceq 'present' -or $e.detail -ceq 'pending_amount') { 'obligations' }
        elseif ($e.funding -cin 'discrepancy','empty') { $e.funding }
        elseif ($missing.Count) { 'missing_fields' }
        elseif ($e.identity -and $e.issue -cin 'none','window' -and $e.obligations -ceq 'clear' -and
                $e.missing -eq 0 -and $e.funding -ceq 'observed' -and !$e.orders -and !$e.activities -and
                !$e.positions -and $e.detail -ceq 'none') { 'observed_only' }
        else { 'unverified' }
    $blockers=@(
        'read_only_role'
        'live_execution_not_authorized'
        'owner_release_required'
        'account_unbound'
        'capital_mandate_absent'
        'exclusive_control_unverified'
        'settlement_unverified'
        'posted_proceeds_permission_unverified'
        'independent_close_unverified'
        'live_journal_recovery_unverified'
        if ($Status.stop) { 'operator_stop' }
        if (!$e.identity -or $e.issue -cin 'identity','changed' -or $e.detail -ceq 'identity') { 'identity_unverified' }
        if ($e.roth -cne 'broker') { 'roth_subtype_not_reported' }
        if ($e.issue -cin 'restriction','configuration') { 'account_settings' }
        if ($e.orders -gt 0) { 'open_orders' } elseif ($e.orders -lt 0) { 'orders_unverified' }
        if ($e.positions -gt 0) { 'existing_positions' } elseif ($e.positions -lt 0) { 'positions_unverified' }
        if ($e.activities -gt 0) { 'unreconciled_activities' } elseif ($e.activities -lt 0) { 'activities_unverified' }
        if ($e.obligations -ceq 'present' -or $e.detail -ceq 'pending_amount') { 'reported_obligations' }
        if ($missing.Count) { 'missing_obligation_fields' }
        if ($e.missing -eq -1 -or $e.obligations -ceq 'unknown') { 'obligations_unverified' }
        if ($e.funding -ceq 'discrepancy') { 'cash_buying_power_discrepancy' }
        if ($e.funding -ceq 'empty') { 'insufficient_funds' }
        if ($amounts -ne 'observed_only') { 'funding_unverified' }
        if ($e.assets -le 0 -or $e.marks -ne $e.assets -or $e.issue -cin 'asset','marks') { 'prior_close_unverified' }
        if ($e.issue -cin 'clock','stale','transport','response','input') { 'observation_unverified' }
        if ($e.detail -cne 'none') { 'session_unverified' }
        if ($Opening -cne 'observed') { 'opening_unverified' }
        if ($Status.drill.issue -cne 'none') { 'drill_unverified' }
        if ($Status.archive -cne 'verified') { 'archive_unverified' }
    )
    return @{funding=$amounts;missing=$missing;blockers=$blockers}
}

function Get-RothOpsAlert($Status,[long]$Now,[long]$Boot,$SessionDigest,$Private,$Sid=$null) {
    # The worker and Verify have already checked the report schema and the current selection.
    # Refuse overdue or mismatched pairs even when the last local transition looks healthy.
    $e=$Status.evidence
    $d=$Status.drill
    foreach ($row in $Status,$e,$d) { Assert-RothOpsFlags $row }
    Assert-AegisTransport ($Status.boot -is [long] -and $Status.boot -eq $Boot -and $Boot -gt 0 -and
        $Status.session -is [string] -and $Status.session -cmatch '\A[a-f0-9]{64}\z' -and
        $Status.session -ceq $SessionDigest -and $Status.generation -is [string] -and
        $Status.generation -cmatch '\A[a-f0-9]{64}\z' -and $Status.stop -is [bool] -and
        $Status.archive -is [string] -and $Status.archive -cin 'missing','verified' -and
        $Status.observed -is [long] -and $Status.observed -le $Now -and
        $d.checked -is [long] -and $d.checked -ge $Boot -and $d.checked -le $Status.observed -and
        $e.checked -is [long] -and $e.checked -ge $Boot -and $e.checked -le $Status.observed -and
        $Now-$e.checked -lt 480000)
    $start=Get-RothAlertStart $Status.next
    $witness=Read-RothAlertWitness $Private $Sid $Status $start
    $complete=$e.issue -ceq 'none' -and $e.detail -ceq 'none' -and $e.identity -and
        $e.roth -cin 'broker','owner' -and $e.clock -ceq 'opening' -and $e.assets -gt 0 -and
        $e.assets -eq $e.marks -and !$e.orders -and !$e.positions -and !$e.activities -and
        $e.missing -eq 0 -and $e.obligations -ceq 'clear' -and $e.funding -ceq 'observed' -and
        $d.issue -ceq 'none' -and $d.scenarios -gt 0 -and !$Status.stop -and
        $d.checked -ge $start -and $d.checked -le $e.checked -and $e.checked-$d.checked -le 70000
    if (!$witness -and $complete -and $e.checked -ge $start -and $e.checked -lt $start+780000) {
        $witness=$e.checked
    }
    $opening=if ($witness) { 'observed' } elseif ($Now -lt $start) { 'pending' }
        elseif ($Now -ge $start+780000) { 'missed' } else { 'due' }
    $actions=@(
        if ($Status.stop) { 'Trading suspended. Contact Mipsu.' }
        if ($opening -ceq 'missed') { 'No complete opening observation. Review the timer and evidence. Do not retry late.' }
        if ($d.issue -cne 'none') { 'Review the isolated drill and recovery checks.' }
        if ($Status.archive -cne 'verified') { 'Check the NAS connection and held receipt readback.' }
        if ($e.issue -cin 'identity','changed' -or $e.detail -ceq 'identity') { 'Check the Roth identity and hold with Mipsu.' }
        elseif ($e.issue -cin 'positions','orders','activities') { 'Reconcile holdings, orders and activities.' }
        elseif ($e.issue -cin 'obligations','funding') { 'Check settlement, pending transfers, fees and buying power.' }
        elseif ($e.issue -cin 'clock','marks','stale','asset') { 'Check the market clock, asset identities and sealed close.' }
        elseif ($e.issue -cnotin 'none','window') { 'Review the read-only observation and account settings.' }
        if ($e.detail -cne 'none') { 'Check the Session report and cash flow evidence.' }
    )
    $review=Get-RothFundingDiagnosis $Status $opening
    return [ordered]@{version=1;held=$true;trading=$false;bound=$false;boot=$Boot;next=$Status.next
        basis='prior-close-v1';funding=$review.funding;missing=$review.missing;blockers=$review.blockers
        generation=$Status.generation;witnessed=$witness;opening=$opening;archive=$Status.archive;actions=$actions}
}

function Write-RothOpsAlert($Alert,$Private) {
    $path=Join-Path $Private 'alert.json'
    $text=$Alert|ConvertTo-Json -Depth 4 -Compress
    if ((Test-Path -LiteralPath $path -ErrorAction Stop) -and
        $text.Equals((Read-RothReaderData $path 8192),[StringComparison]::Ordinal)) { return }
    Write-RothReaderData $path $text
}
