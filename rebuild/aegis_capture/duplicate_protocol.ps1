#requires -Version 5.1
# Fixed ASCII only. The authenticated Node verifier binds the six input
# digests to the private frame. No different JSON spelling is accepted.
function Confirm-DuplicateCode($Code) {
    Assert-AegisTransport ($args.Count -eq 0 -and $Code -is [string] -and
        $Code.Length -le 1024 -and $Code -cmatch '\A[!-~]+\z')
    if ($Code -cmatch '\A(?:R564\|OTHER|C564\.[1-4][0-9])\z') { return $Code }
    $pin='(?!0{64})[0-9a-f]{64}'
    $shape='\A\{"admitted":false,"books":63,"close":"2026-12-31","format":"aegis-held-review/1",' +
        '"frame":"'+$pin+'","held":true,"lineage":"(?<lineage>'+$pin+')","observation":"'+$pin+'",' +
        '"previous":"(?<previous>'+$pin+')","prior_shared":"(?<prior>'+$pin+')","receipt":"'+$pin+'",' +
        '"result":"R564\|DUPLICATE\|63\|60","reviews":"'+$pin+'","shared_sha256":"(?<shared>'+$pin+')",' +
        '"supplement":"'+$pin+'","trading":false,"voters":60\}\z'
    $match=[regex]::Match($Code,$shape)
    Assert-AegisTransport ($match.Success -and $match.Groups['lineage'].Value -cne $match.Groups['previous'].Value -and
        $match.Groups['shared'].Value -cne $match.Groups['prior'].Value)
    return $Code
}
