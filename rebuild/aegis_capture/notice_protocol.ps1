#requires -Version 5.1
# This parser accepts no arbitrary provider strings, identifiers or position amounts.
function Assert-NoticeDate([string]$Value) {
    $date=[datetime]::MinValue
    Assert-AegisTransport ($Value -cmatch '\A(?:19|20)[0-9]{2}-[0-9]{2}-[0-9]{2}\z' -and
        [datetime]::TryParseExact($Value,'yyyy-MM-dd',[Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::None,[ref]$date))
}

function Assert-NoticeField([string]$Field,[string]$Value) {
    $dates='process_date','ex_date','payable_date','record_date','effective_date'
    $rates='rate','old_rate','new_rate'
    Assert-AegisTransport ($Field -cin $dates -or $Field -cin $rates -or $Field -cin 'special','foreign','currency')
    if ($Value -cin 'X','N') { return }
    if ($Field -cin $dates) { Assert-NoticeDate $Value }
    elseif ($Field -cin $rates) {
        Assert-AegisTransport ($Value -cmatch '\A(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,18})?\z')
    } elseif ($Field -ceq 'currency') { Assert-AegisTransport ($Value -cmatch '\A[A-Z]{3}\z') }
    else { Assert-AegisTransport ($Value -cin 'T','F') }
}

function Confirm-NoticeCode($Code) {
    Assert-AegisTransport ($Code -is [string] -and $Code.Length -le 8192 -and $Code -cmatch '\A[!-~]+\z')
    if ($Code -cmatch '\AC553\.[12][0-9]\z') { return $Code }
    $rows=$Code.Split('|')
    $count=$rows.Count-1
    if ($rows[-1] -ceq 'MORE') { $count-- }
    Assert-AegisTransport ($rows[0] -ceq 'R553' -and $count -ge 1 -and $count -le 32)
    $families='capital_gains_distributions','cash_dividends','forward_splits','stock_dividends','reverse_splits',
        'spin_offs','rights_distributions','unit_splits','cash_mergers','stock_mergers','stock_and_cash_mergers',
        'reorganizations','redemptions','partial_calls','worthless_removals','name_changes'
    $allowed='rate','special','foreign','process_date','ex_date','payable_date','record_date','effective_date',
        'currency','symbol','cusip','old_rate','new_rate','other'
    $families+='unknown'
    for ($i=1;$i -le $count;$i++) {
        $parts=$rows[$i].Split(':')
        Assert-AegisTransport ($parts.Count -eq 7 -and $parts[0] -cmatch '\A[A-Z][A-Z0-9.-]{0,14}\z' -and
            $parts[1] -cin $families -and $parts[3] -cin 'P','C','B' -and
            $parts[4] -cin 'CHANGED','MISSING','FILTERED','CARRIED' -and
            $parts[5] -cmatch '\A(?:[01]{4}|[?]{4})\z')
        Assert-NoticeDate $parts[2]
        Assert-AegisTransport ([string]::CompareOrdinal($parts[2],'2026-12-30') -gt 0)
        if ($parts[6] -ceq 'none') { continue }
        $previous=''
        foreach ($term in $parts[6].Split(',')) {
            $chunk=$term.Split('=')
            $field=$chunk[0]
            Assert-AegisTransport ($field -cin $allowed -and [string]::CompareOrdinal($previous,$field) -lt 0 -and
                $chunk.Count -le 2)
            $previous=$field
            if ($chunk.Count -eq 2) {
                $values=$chunk[1].Split('>')
                Assert-AegisTransport ($values.Count -eq 2)
                foreach ($value in $values) { Assert-NoticeField $field $value }
            }
        }
    }
    return $Code
}
