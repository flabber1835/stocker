#requires -Version 5.1
# Fixed ASCII diagnostics only. Even MATCH is a held comparison.
function Confirm-SpinCode($Code) {
    Assert-AegisTransport ($Code -is [string] -and $Code.Length -le 128 -and $Code -cmatch '\A[!-~]+\z')
    if ($Code -cmatch '\AC554\.[1-3][0-9]\z') { return $Code }
    $parts=$Code.Split('|')
    $side='\A[MNEOFVWA][MNEOY][MNEOFVWA][MNEOY][MNEO1]{2}[MNEOD]{5}\z'
    Assert-AegisTransport ($parts.Count -eq 5 -and $parts[0] -ceq 'R554' -and
        $parts[1] -cmatch '\A(?:HELD|STEP2[0-9]|MATCH)\z' -and
        $parts[2] -cmatch $side -and $parts[3] -cmatch $side -and
        $parts[4] -cmatch '\A[01]{12}\z' -and $parts[4].Contains('1'))
    if ($parts[1] -cne 'HELD') {
        $old=$parts[2]
        $new=$parts[3]
        $mask= -join (0..10 | ForEach-Object { if ($old[$_] -ceq $new[$_]) { '0' } else { '1' } })
        Assert-AegisTransport ($old -cmatch '\AF[YEMN][WAEMN][YEMN]11DDDD[MND]\z' -and
            $new -cmatch '\AFYAY11DDDD[MND]\z' -and ($old[2] -cmatch '[AW]' -or $old[3] -ceq 'Y') -and
            $old.Substring(4) -ceq $new.Substring(4) -and $parts[4] -ceq ($mask+'0'))
    }
    return $Code
}
