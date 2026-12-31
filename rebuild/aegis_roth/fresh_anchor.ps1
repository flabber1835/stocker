#requires -Version 5.1
# Shared by the explicit replacement installer and first held Drill only.
function Read-RothFreshJson($Path,[string]$Digest) {
    Assert-AegisRegular $Path $false
    Assert-AegisTransport ($Digest -cmatch '\A[0-9a-f]{64}\z')
    $stream=[IO.File]::OpenRead($Path)
    try {
        Assert-AegisTransport ($stream.Length -gt 0 -and $stream.Length -le 8192 -and
            (Get-AegisHash $stream) -ceq $Digest)
        $stream.Position=0
        $reader=[IO.StreamReader]::new($stream,[Text.UTF8Encoding]::new($false,$true),$false)
        try { $text=$reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally { $stream.Dispose() }
    $row=$text | ConvertFrom-Json
    Assert-AegisTransport ($text -ceq ($row | ConvertTo-Json -Compress))
    return $row
}

function Assert-RothFreshCheckpoint($Record,$Seed) {
    Assert-AegisSplitKeys $Record @('version','seed','seed_close','seed_lineage','close','lineage','shared_sha256',
        'verification_sha256','verified','legacy','previous_shared_sha256','previous_checkpoint_sha256','held','trading')
    Assert-AegisTransport (($Record.version -is [int] -or $Record.version -is [long]) -and $Record.version -eq 1 -and
        $Record.held -is [bool] -and $Record.held -and $Record.trading -is [bool] -and !$Record.trading -and
        $Record.legacy -is [bool] -and $Record.verified -is [string] -and
        $Record.verified -cmatch '\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{7}Z\z' -and
        [datetimeoffset]::Parse($Record.verified) -le [datetimeoffset]::UtcNow)
    foreach ($key in 'seed','seed_lineage','shared_sha256','lineage','verification_sha256') {
        Assert-AegisTransport ($Record.$key -is [string] -and $Record.$key -cmatch '\A[0-9a-f]{64}\z')
    }
    foreach ($key in 'previous_shared_sha256','previous_checkpoint_sha256') {
        Assert-AegisTransport ($Record.$key -is [string] -and $Record.$key -cmatch '\A(?:[0-9a-f]{64})?\z')
    }
    Assert-AegisDate $Record.close
    Assert-AegisDate $Record.seed_close
    foreach ($key in 'close','lineage','shared_sha256') { Assert-AegisTransport ($Record.$key -ceq $Seed.$key) }
    # Historical seed belongs to the old chain. The local replacement starts at the saved tip.
    if ($Record.previous_shared_sha256) {
        Assert-AegisTransport ($Record.previous_shared_sha256 -cne $Record.shared_sha256 -and
            $Record.seed_close -clt $Record.close -and $Record.seed -cne $Record.shared_sha256 -and
            $Record.legacy -eq (!$Record.previous_checkpoint_sha256))
    } else {
        Assert-AegisTransport (!$Record.previous_checkpoint_sha256 -and $Record.seed_close -ceq $Record.close -and
            $Record.seed -ceq $Record.shared_sha256 -and $Record.seed_lineage -ceq $Record.lineage)
    }
}

function Assert-RothFreshSelection($Row,$Record) {
    $key=$Record.shared_sha256
    $verified=@($Row.objects | Where-Object { $_.name -ceq "$key.verified.json" })
    Assert-AegisTransport ($Row.source -ceq 'seed' -and $null -eq $Row.previous -and
        $verified.Count -eq 1 -and $verified[0].sha -ceq $Record.verification_sha256 -and
        $Row.result.recovery_hold -is [bool] -and $Row.result.recovery_hold -and
        $Row.result.trading_enabled -is [bool] -and !$Row.result.trading_enabled -and
        $Row.result.status -ceq 'verified' -and $Row.result.voters -eq 60)
    foreach ($field in 'shared_sha256','lineage','close') {
        Assert-AegisTransport ($Row.result.$field -ceq $Record.$field)
    }
}

function Confirm-RothFreshAnchor($Target,$Config,$Next) {
    $pin=$Config.recovery_checkpoint
    $path="$PSScriptRoot\fresh-anchor.json"
    $record=Read-RothFreshJson $path $pin
    Assert-RothFreshCheckpoint $record $Config.seed
    Assert-AegisTransport ($Next -ceq $record.shared_sha256)
    Assert-RothFreshSelection (Read-RothSelection $Next) $record
    Assert-AegisRegular $Target.shared $true
    Assert-AegisRegular $Target.proofs $true
    Assert-AegisReadback "$($Target.proofs)\$Next.json" ([IO.FileInfo]::new($path).Length) $pin $Target.site $Target.session
    $local="$storage\$Next.checkpoint.json"
    if (!(Test-Path -LiteralPath $local)) { Write-AegisLocal $local $record }
    Assert-AegisTransport ((Get-RothPrivateDigest $local) -ceq $pin)
    # Enforce the repeat path. Every object must already exist and pass independent restore.
    # Only the publisher can acknowledge this generation after its full readback.
    return @{shared_sha256=$Next;checkpoint_sha256=$pin}
}
