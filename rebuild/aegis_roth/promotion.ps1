#requires -Version 5.1
[CmdletBinding(PositionalBinding=$false)]
param([string]$PromotionPin)

# Bootstrap only from the administrator-pinned map. No file or directory
# supplied by a manifest can select a command, path or script.
function Assert-PromotionFile($Path,$Hash,[long]$Limit=1MB) {
    $item=Get-Item -LiteralPath $Path -Force
    if ($Hash -isnot [string] -or $Hash -cnotmatch '\A[0-9a-f]{64}\z' -or
        $item.PSIsContainer -or $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -le 0 -or $item.Length -gt $Limit -or
        (Get-FileHash -LiteralPath $Path).Hash.ToLowerInvariant() -cne $Hash) { throw 'Pin' }
}

function Read-PromotionPackage($Folders,$Pin,[switch]$CheckAcl) {
    $path="$($Folders.files)\release.json"
    Assert-PromotionFile $path $Pin 8192
    $text=[IO.File]::ReadAllText($path)
    $pkg=$text|ConvertFrom-Json
    if (!$text.Equals(($pkg|ConvertTo-Json -Depth 4 -Compress),[StringComparison]::Ordinal) -or
        ($pkg.PSObject.Properties.Name -join ' ') -cne 'version build sid run boot engine latest selection files support overlay base' -or
        $pkg.version -isnot [int] -or $pkg.version -ne 1 -or $pkg.boot -isnot [long] -or $pkg.latest -isnot [long] -or
        $pkg.sid -isnot [string] -or $pkg.sid -cnotmatch '\AS-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}\z' -or
        $pkg.build -isnot [string] -or $pkg.build -cnotmatch '\A[0-9a-f]{40}\z' -or
        $pkg.selection -isnot [string] -or $pkg.selection -cnotmatch '\A[0-9a-f]{64}\z' -or
        $pkg.engine -isnot [string] -or $pkg.engine -cnotmatch '\A[0-9a-f]{32}\z' -or
        $pkg.run -isnot [string] -or $pkg.run -cnotmatch '\A[0-9a-f]{32}\z') { throw 'Manifest' }
    $roles=@{
        files='promotion.ps1','promotion.mjs'
        base='backup.ps1','smb.ps1','split_smb.ps1','publish.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1'
        support='worker.ps1','service.mjs','settings.json'
        overlay='store.mjs','pipe.mjs','guest.py','retention.mjs','advance.py','collect.py','provider.py','watch568.bin'
    }
    if ($CheckAcl) { Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $pkg.sid }
    foreach ($role in $roles.Keys) {
        $folder=$Folders[$role]
        $item=Get-Item -LiteralPath $folder -Force
        if (!$item.PSIsContainer -or $item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            @($pkg.$role.PSObject.Properties).Count -ne $roles[$role].Count) { throw 'Folder' }
        if ($role -cin 'files','overlay') {
            $names=$roles[$role]+'release.json'
            # The launcher checks the upgrade manifest and rollback set.
            if ($role -ceq 'overlay') { $names+='prior-service.mjs','prior-ops.mjs','prior-release.json' }
            $items=@(Get-ChildItem -LiteralPath $folder -Force)
            if ($items.Count -ne $names.Count -or @($items | Where-Object { $_.Name -cnotin $names }).Count) {
                throw 'Files'
            }
        }
        if ($CheckAcl) { Assert-AegisProbeAcl (Get-Acl -LiteralPath $folder) $pkg.sid }
        foreach ($leaf in $roles[$role]) {
            $max=if ($leaf -ceq 'watch568.bin') { 64MB } else { 1MB }
            Assert-PromotionFile "$folder\$leaf" $pkg.$role.$leaf $max
            if ($CheckAcl) { Assert-AegisProbeAcl (Get-Acl -LiteralPath "$folder\$leaf") $pkg.sid }
        }
    }
    return $pkg
}

function Get-PromotionClock { return [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds() }

function Get-PromotionTextHash([string]$Text) {
    $stream=[IO.MemoryStream]::new([Text.Encoding]::ASCII.GetBytes($Text),$false)
    try { return Get-AegisHash $stream } finally { $stream.Dispose() }
}

function Read-PromotionEvidence($Folders,$Package) {
    $root=$Folders.proof
    Assert-AegisRegular $root $true
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $root) $Package.sid
    $path="$root\release.json"
    Assert-PromotionFile $path 'b83252c7bb460d87e0a5d5cc08eed7495213f1e2882ac5b218b750081dbbe326' 8192
    Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Package.sid
    $old=[IO.File]::ReadAllText($path)|ConvertFrom-Json
    Assert-AegisTransport ($old.sid -ceq $Package.sid -and $old.engine -ceq $Package.engine -and
        $old.boot -eq $Package.boot -and $old.run -cne $Package.run -and $old.claim -cne $Package.run)
    $review=$Folders.review
    $capture=$Folders.capture
    foreach ($folder in $review,$capture) {
        Assert-AegisRegular $folder $true
        Assert-AegisPrivate $folder
    }
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $review -Force).Count -eq 2 -and
        @(Get-ChildItem -LiteralPath $capture -Force).Count -eq 4 -and
        (Get-RothPrivateDigest "$review\watch.claim" 32) -ceq (Get-PromotionTextHash $old.run) -and
        (Get-RothPrivateDigest "$review\watch.code" 1024) -ceq '1c648c093db3ba0d121f1d70020e527216f473e86d08b37b09cd3fcf32c0e305' -and
        (Get-RothPrivateDigest "$capture\capture.claim" 32) -ceq (Get-PromotionTextHash $old.claim) -and
        (Get-RothPrivateDigest "$capture\review.json" 4096) -ceq $old.receipt)
    $receipt=[IO.File]::ReadAllText("$capture\review.json")|ConvertFrom-Json
    $witness=[IO.File]::ReadAllText("$review\watch.code")|ConvertFrom-Json
    Assert-AegisTransport ((Get-RothPrivateDigest "$capture\review.bin" 384MB) -ceq $receipt.sha256 -and
        (Get-RothPrivateDigest "$capture\capture.code" 1280) -ceq (Get-PromotionTextHash $receipt.report) -and
        $witness.result -ceq 'R567|WATCH|63|60' -and $receipt.digest -ceq $witness.frame)
    return $witness
}

function Assert-PromotionClaim($OutputDir,$Package) {
    Assert-AegisRegular $OutputDir $true
    Assert-AegisPrivate $OutputDir
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $OutputDir -Force).Count -eq 1 -and
        (Get-RothPrivateDigest "$OutputDir\promotion.claim" 32) -ceq (Get-PromotionTextHash $Package.run))
}

function Assert-PromotionState($Package,$Witness,[switch]$Selected) {
    $key=if ($Selected) { $Witness.shared_sha256 } else { $Witness.prior_shared }
    $current=Get-RothPrivateDigest "$storage\current.json" 1MB
    $row=Read-RothSelection $key
    Assert-AegisTransport ($current -ceq (Get-RothPrivateDigest "$storage\$key.selection.json" 1MB) -and
        $row.result.recovery_hold -eq $true -and $row.result.trading_enabled -eq $false -and
        $row.result.books -eq 63 -and $row.result.voters -eq 60 -and
        @(Get-ChildItem -LiteralPath $storage -Force | Where-Object { $_.Name -match '\.(pending|ahead)\z' }).Count -eq 0)
    if ($Selected) {
        Assert-AegisTransport ($row.source -ceq 'independent' -and $row.result.close -ceq '2026-12-31' -and
            $row.result.next -ceq '2027-01-04' -and $row.result.lineage -ceq $Witness.lineage -and
            $row.previous.shared_sha256 -ceq $Witness.prior_shared -and $row.previous.lineage -ceq $Witness.previous -and
            $row.previous.close -ceq '2026-12-30' -and
            (Get-RothPrivateDigest "$storage\shared\2026-12-31.sha256" 65) -ceq (Get-PromotionTextHash ($Witness.frame+[char]10)))
        return
    }
    $published=Get-RothPrivateDigest "$storage\published.json"
    $previous=[IO.File]::ReadAllText("$storage\published.json")|ConvertFrom-Json
    Assert-AegisTransport ((Get-PromotionTextHash ($current+'|'+$published)) -ceq $Package.selection -and
        $row.source -ceq 'seed' -and $row.result.close -ceq '2026-12-30' -and $row.result.next -ceq '2026-12-31' -and
        $row.result.lineage -ceq $Witness.previous -and $previous.source -ceq 'seed' -and
        $previous.shared_sha256 -ceq $key -and $previous.lineage -ceq $Witness.previous -and
        $previous.checkpoint_sha256 -is [string] -and $previous.checkpoint_sha256 -cmatch '\A[a-f0-9]{64}\z' -and
        !(Test-Path -LiteralPath "$storage\shared\2026-12-31.sha256" -ErrorAction Stop))
}

function Invoke-PromotionNode($Folder,$Pin) {
    $ms=Get-RothRemaining
    $response=@(& 'C:\Program Files\nodejs\node.exe' --no-warnings "$Folder\promotion.mjs" $Pin $ms)
    Assert-AegisTransport ($LASTEXITCODE -eq 0 -and !$response.Count)
}

function Confirm-PromotionEngine($Config,$Package) {
    $engine=Test-RothSupportEngine $Config
    Assert-AegisTransport ($engine.run -ceq $Package.engine -and [long]$engine.boot -eq $Package.boot -and
        $engine.recovery_hold -and !$engine.trading_enabled -and !$engine.account_bound)
    return $engine
}

function Invoke-PromotionLocked($Folders,$Package,$Pin,$State,[datetime]$Started) {
    $storage=$Folders.storage
    $config=[IO.File]::ReadAllText("$($Folders.support)\settings.json")|ConvertFrom-Json
    $engine=Confirm-PromotionEngine $config $Package
    $witness=Read-PromotionEvidence $Folders $Package
    Assert-AegisTransport ($config.sid -ceq $Package.sid -and $config.seed.close -ceq '2026-12-30' -and
        $config.seed.shared_sha256 -ceq $witness.prior_shared -and $config.seed.lineage -ceq $witness.previous)
    Assert-PromotionState $Package $witness
    $State.stage=56814
    $out=$Folders.output
    Assert-AegisTransport (!(Test-Path -LiteralPath $out -ErrorAction Stop) -and (Get-PromotionClock) -lt $Package.latest)
    New-AegisPrivateDirectory $out
    $claim=[IO.File]::Open("$out\promotion.claim",'CreateNew','Write','None')
    try {
        $claim.Write([Text.Encoding]::ASCII.GetBytes($Package.run),0,32)
        $claim.Flush($true)
    } finally { $claim.Dispose() }
    Assert-PromotionClaim $out $Package
    $State.stage=56815
    $target=Get-RothPublicationSite $config
    $prior=Confirm-RothPublished $target $config close ''
    Assert-AegisTransport ($prior.shared_sha256 -ceq $witness.prior_shared -and
        (Get-PromotionClock) -lt $Package.latest)
    $State.stage=56816
    Invoke-PromotionNode $Folders.files $Pin
    $null=Get-RothRemaining
    Assert-PromotionClaim $out $Package
    Assert-PromotionState $Package $witness -Selected
    $null=Confirm-PromotionEngine $config $Package
    $State.stage=56817
    Publish-RothGenerations $config $engine close $Started $false
    $State.stage=56818
    $published=Confirm-RothPublished $target $config close ''
    $key=$witness.shared_sha256
    $checkpoint=Get-RothPrivateDigest "$storage\$key.checkpoint.json"
    $link=[IO.File]::ReadAllText("$storage\$key.checkpoint.json")|ConvertFrom-Json
    Assert-AegisTransport ($published.slot -ceq 'close' -and $published.source -ceq 'independent' -and
        $published.run -ceq $Package.engine -and $published.started -ceq $Started.ToUniversalTime().ToString('o') -and
        $published.probe -eq $false -and $published.shared_sha256 -ceq $key -and
        $published.checkpoint_sha256 -ceq $checkpoint -and $link.previous_checkpoint_sha256 -ceq $prior.checkpoint_sha256 -and
        $link.previous_shared_sha256 -ceq $witness.prior_shared -and $link.shared_sha256 -ceq $key -and
        $link.lineage -ceq $witness.lineage -and $link.held -and !$link.trading -and !$link.legacy)
    $null=Read-PromotionPackage $Folders $Pin -CheckAcl
    $null=Read-PromotionEvidence $Folders $Package
    $null=Confirm-PromotionEngine $config $Package
    Assert-PromotionClaim $out $Package
    Assert-PromotionState $Package $witness -Selected
    $State.stage=56819
    $record=[ordered]@{version=1;run=$Package.run;held=$true;trading=$false;close='2026-12-31'
        lineage=$witness.lineage;shared_sha256=$key;checkpoint_sha256=$checkpoint
        publication_sha256=Get-RothPrivateDigest "$storage\published.json"}
    $null=Get-RothRemaining
    Assert-AegisTransport ((Get-PromotionClock) -lt ($Package.latest+2700000))
    Write-AegisLocal "$out\promotion.json" $record
    Assert-AegisTransport ((Get-RothPrivateDigest "$out\promotion.json") -ceq (Get-PromotionTextHash ($record|ConvertTo-Json -Compress)))
    $null=Get-RothRemaining
}

function Invoke-PromotionWorker($Pin,$State) {
    $started568=[datetime]::Now
    $workWindow=@{clock=[Diagnostics.Stopwatch]::StartNew();limit=2580000L}
    $program568='C:\ProgramData\AegisMaxRoth'
    $local568='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth'
    $folders568=@{files=$program568+'568';base=$program568+'54';support=$program568+'55'
        overlay=$program568+'55\watch568';proof=$program568+'567';review=$local568+'567'
        capture=$local568+'533';storage=$local568+'55';output=$local568+'568'}
    if ($PSScriptRoot -cne $folders568.files -or $PSVersionTable.PSVersion.Major -ne 5) { throw 'Location' }
    $pkg568=Read-PromotionPackage $folders568 $Pin
    foreach ($leaf568 in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$($folders568.base)\$leaf568"
    }
    . "$($folders568.support)\worker.ps1"
    $State.stage=56811
    Assert-AegisProbeIdentity (Get-AegisProbeIdentity) $pkg568.sid
    Assert-AegisTransport ((Get-TimeZone).Id -ceq 'Pacific Standard Time' -and (Get-PromotionClock) -lt $pkg568.latest)
    $State.stage=56812
    $null=Read-PromotionPackage $folders568 $Pin -CheckAcl
    foreach ($folder568 in $folders568.storage,"$($folders568.storage)\shared") {
        Assert-AegisRegular $folder568 $true
        Assert-AegisPrivate $folder568
    }
    $State.stage=56813
    $writer568="$($folders568.storage)\writer.lock"
    Assert-AegisRegular $writer568 $false
    Assert-AegisPrivate $writer568
    $lock568=[IO.File]::Open($writer568,'Open','ReadWrite','None')
    try { Invoke-PromotionLocked $folders568 $pkg568 $Pin $State $started568 }
    finally { $lock568.Dispose() }
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $env:NODE_OPTIONS=$null
    $env:NODE_PATH=$null
    $env:WSL_UTF8='1'
    $status568=@{stage=56810}
    try { Invoke-PromotionWorker $PromotionPin $status568 }
    catch { exit $status568.stage }
    exit 0
}
