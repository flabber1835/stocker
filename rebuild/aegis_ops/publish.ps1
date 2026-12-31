#requires -Version 5.1
# Private redacted receipt transport. There is no account snapshot authority
# or broker journal in an unbound deployment.
function Read-RothOpsReceipt($Path,$Expected,$Service,[long]$Now) {
    Assert-AegisTransport ($Expected -is [string] -and $Expected -cmatch '\A[a-f0-9]{64}\z')
    $text=Read-RothReaderData $Path 4096
    $row=$text|ConvertFrom-Json
    Assert-AegisSplitKeys $row @('version','held','trading','bound','kind','close','shared_sha256','lineage','checked','scenarios')
    Assert-RothOpsFlags $row
    Assert-AegisTransport ($row.kind -is [string] -and $row.kind -ceq 'operations' -and
        $row.close -is [string] -and $row.close -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and
        $row.shared_sha256 -is [string] -and $row.shared_sha256 -cmatch '\A[a-f0-9]{64}\z' -and
        $row.lineage -is [string] -and $row.lineage -cmatch '\A[a-f0-9]{64}\z' -and
        $row.checked -is [long] -and $row.checked -gt 0 -and $row.checked -le $Now -and
        $row.scenarios -is [int] -and $row.scenarios -gt 0 -and $row.scenarios -le 100000 -and
        $text.Equals(($row|ConvertTo-Json -Compress),[StringComparison]::Ordinal))
    $bytes=[Text.Encoding]::ASCII.GetBytes($text)
    $stream=[IO.MemoryStream]::new($bytes)
    try { Assert-AegisTransport ((Get-AegisHash $stream) -ceq $Expected) } finally { $stream.Dispose() }
    # The verified 5.5 reader resolves the selection and seal under this root.
    $storage=$Service
    $selection=Read-RothSelection $row.shared_sha256
    Assert-AegisTransport ($selection.result.lineage -ceq $row.lineage -and $selection.result.close -ceq $row.close -and
        $selection.result.shared_sha256 -ceq $row.shared_sha256)
    return @{sha=$Expected;size=$bytes.Length;checked=$row.checked;shared=$row.shared_sha256;path=$Path}
}

function Send-RothOpsReceipt($Site,$Directory,$Item,[bool]$Prior) {
    $remote=Join-Path $Directory ('receipt-'+$Item.sha+'.json')
    Assert-AegisRegular $Directory $true
    Assert-AegisSession $Site.site $Site.session
    if (!(Test-Path -LiteralPath $remote -ErrorAction Stop)) {
        Assert-AegisTransport (!$Prior)
        $null=Copy-AegisObject $Item.path $remote $Item.sha $true $Site.site $Site.session $Item.size $true
    }
    Assert-AegisReadback $remote $Item.size $Item.sha $Site.site $Site.session
    Assert-AegisSession $Site.site $Site.session
}

function Get-RothOpsPreviousReceipt($Prior,$Service,$Now) {
    $root=$Prior.private
    Assert-AegisRegular $root $true
    Assert-AegisPrivate $root
    $pin=Read-RothReaderData "$root\archive.json" 256 | ConvertFrom-Json
    Assert-AegisSplitKeys $pin @('sha')
    Assert-AegisTransport ($pin.sha -is [string] -and $pin.sha -cmatch '\A[a-f0-9]{64}\z' -and
        $pin.sha -ceq $Prior.sha)
    $marker="$root\sent-$($pin.sha)"
    Assert-AegisRegular $marker $false
    Assert-AegisPrivate $marker
    Assert-AegisTransport ([IO.FileInfo]::new($marker).Length -eq 0)
    return Read-RothOpsReceipt "$root\receipt-$($pin.sha).json" $pin.sha $Service $Now
}

function Publish-RothOpsArchive($PrivateDir,$Service,$Config,$Shared,$Prior) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $latest="$PrivateDir\archive.json"
    $previous=$null
    $now=Get-RothReaderClock
    $hashes=@{}
    $pending=@()
    # Fail on any account archive under this unbound installation. A future
    # bound uploader requires its own reviewed authorization and framing.
    foreach ($item in Get-ChildItem -LiteralPath $PrivateDir -Force) {
        if ($item.Name -like '*.aegis' -or $item.Name -like 'account-*') { throw 'Unbound account archive' }
        if ($item.Name -notlike 'receipt-*') { continue }
        Assert-AegisTransport ($item.Name -cmatch '\Areceipt-([a-f0-9]{64})\.json\z')
        $sha=$Matches[1]
        $hashes[$sha]=$true
        $marker="$PrivateDir\sent-$sha"
        if (Test-Path -LiteralPath $marker -ErrorAction Stop) {
            Assert-AegisRegular $marker $false
            Assert-AegisPrivate $marker
            Assert-AegisTransport ([IO.FileInfo]::new($marker).Length -eq 0)
            continue
        }
        $pending+=Read-RothOpsReceipt $item.FullName $sha $Service $now
    }
    if (Test-Path -LiteralPath $latest -ErrorAction Stop) {
        $pin=Read-RothReaderData $latest 256 | ConvertFrom-Json
        Assert-AegisSplitKeys $pin @('sha')
        Assert-AegisTransport ($pin.sha -is [string] -and $pin.sha -cmatch '\A[a-f0-9]{64}\z' -and $hashes[$pin.sha])
        $previous=Read-RothOpsReceipt "$PrivateDir\receipt-$($pin.sha).json" $pin.sha $Service $now
    } else { Assert-AegisTransport ($pending.Count -eq $hashes.Count) }
    if (!$previous -and !$pending.Count) { return 'missing' }
    if ($pending.Count) {
        $target=Get-RothPublicationSite $Config
        $folder=Join-Path $target.site.Path 'RothExecution'
        Assert-AegisSession $target.site $target.session
        # The first 5.15 write must continue an existing, independently read
        # lineage. Never create a new NAS folder over a missing prior one.
        if (!$previous) {
            $previous=Get-RothOpsPreviousReceipt $Prior $Service $now
            foreach ($item in $pending) {
                Assert-AegisTransport ($item.checked -gt $previous.checked -and $item.sha -cne $previous.sha)
            }
        }
        Send-RothOpsReceipt $target $folder $previous $true
        foreach ($item in $pending|Sort-Object checked,sha) {
            Assert-AegisTransport ($timer.Elapsed.TotalSeconds -lt 25)
            Send-RothOpsReceipt $target $folder $item $false
            if (!$previous -or $item.checked -ge $previous.checked) {
                Write-AegisLocal $latest ([ordered]@{sha=$item.sha}) $true
                $previous=$item
            }
            $mark=[IO.File]::Open("$PrivateDir\sent-$($item.sha)",'CreateNew','Write','None')
            try { $mark.Flush($true) } finally { $mark.Dispose() }
        }
    }
    Assert-AegisTransport ($timer.Elapsed.TotalSeconds -lt 30)
    if ($previous.shared -ceq $Shared) { return 'verified' }
    return 'missing'
}
