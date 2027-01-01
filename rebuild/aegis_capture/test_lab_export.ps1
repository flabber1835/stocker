#requires -Version 5.1
# Disposable files only. No elevation, service, scheduler, network or user data.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\split_smb.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_funding\install.ps1"
. "$PSScriptRoot\..\aegis_timing\install.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\rate_install.ps1"
. "$PSScriptRoot\rate_worker.ps1"
. "$PSScriptRoot\inventory_protocol.ps1"
. "$PSScriptRoot\lab_export.ps1"

function Expect-Lab([bool]$Value) {
    if (!$Value) { throw "Lab assertion failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Lab([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Unexpected lab acceptance at line $($MyInvocation.ScriptLineNumber)"
}

# Check actual security descriptors in memory. Emulate only the privileged
# operations and host clock on the disposable copy path below.
$reader='S-1-5-21-1-2-3-1001'
foreach ($access in $null,$reader) {
    $acl=New-RothLabAccess $access
    $sidType=[Security.Principal.SecurityIdentifier]
    $rules=$acl.GetAccessRules($true,$true,$sidType)
    Expect-Lab ($acl.AreAccessRulesProtected -and $acl.GetOwner($sidType).Value -ceq 'S-1-5-32-544' -and
        $rules.Count -eq (2+[int][bool]$access))
    foreach ($rule in $rules) {
        Expect-Lab ($rule.AccessControlType -eq 'Allow' -and $rule.InheritanceFlags -eq 'None')
        if ($rule.IdentityReference.Value -ceq $reader) {
            Expect-Lab ($access -and $rule.FileSystemRights -eq 'ReadAndExecute, Synchronize')
        } else {
            Expect-Lab ($rule.IdentityReference.Value -cin 'S-1-5-18','S-1-5-32-544' -and $rule.FileSystemRights -eq 'FullControl')
        }
    }
}

$child=New-RothLabAccess -File
Expect-Lab ($child.AreAccessRulesProtected -and $child.GetOwner($sidType).Value -ceq 'S-1-5-32-544' -and
    $child.GetAccessRules($true,$true,$sidType).Count -eq 2)
function Get-RothLabAdmin {
    return [IO.Directory]::GetAccessControl($sandbox).GetOwner([Security.Principal.SecurityIdentifier])
}
function Assert-RothReaderPrivate($Path,$Directory,$Sid) {
    Expect-Lab ($Sid -ceq 'S-1-5-21-1-2-3-1002')
    Assert-AegisRegular $Path $Directory
}
function Get-RothCaptureClock { return $trace.now }
function Get-RothLabRoot($Check,$OwnerSid) { return $destination }
$grantLab=${function:Grant-RothLabRead}
function Grant-RothLabRead($Root,$OwnerSid,$Names) {
    $trace.grants++
    Expect-Lab ($OwnerSid -ceq $reader -and $Root -ceq $destination -and $trace.calls -eq 2)
    & $grantLab $Root $OwnerSid $Names
}
function Write-LabFile($Path,$Text) { [IO.File]::WriteAllText($Path,$Text,[Text.Encoding]::ASCII) }

function Test-LabRoute {
    # The installer imports scheduler functions. A local alias takes priority
    # so this exercise cannot reach the real scheduler, task or desktop.
    $calls=@{lab=0;normal=0}
    function Get-LabFixtureScheduler { return 'synthetic' }
    function Invoke-LabFixtureStep($Scheduler,$Check,$OwnerSid) {
        $calls.lab++
        Expect-Lab ($Scheduler -ceq 'synthetic' -and $OwnerSid -ceq $reader -and
            $Check.private -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth565' -and
            $Check.duplicateProgram -ceq 'C:\ProgramData\AegisMaxRoth564' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.65 Roth Identity Inventory' -and
            $Check.spinManifest -ceq (Get-RothInventoryPins).spin -and !$Check.ContainsKey('spin'))
        return 'e'*64
    }
    Set-Alias -Name Get-AegisRecoveryScheduler -Value Get-LabFixtureScheduler -Scope Local
    Set-Alias -Name Invoke-RothLabStep -Value Invoke-LabFixtureStep -Scope Local
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        $calls.normal++
        Expect-Lab ($CheckOnly -and $Scheduler -ceq 'synthetic')
        return 'checked'
    }
    $params=@{SignedBuild='a'*40;sid59='S-1-5-21-1-2-3-1002';anchor59='b'*64
        CompletedManifest='638d8a64dad5c9df3af435e6a2659dcae2a221f391260b78d2067262303bcdbc'
        NoticeManifest='9ba3b2edbdd244b88e6e5b84dd13518b7a005428cab94aa8ec41f04a75ef1a41'
        SpinManifest=(Get-RothInventoryPins).spin}
    Expect-Lab ((Invoke-RothLabExport @params -InteractiveSid $reader) -ceq ('e'*64))
    Expect-Lab ((Invoke-RothInventoryInstall @params -CheckOnly) -ceq 'checked')
    Reject-Lab { Invoke-RothLabExport @params -InteractiveSid $params.sid59 }
    Reject-Lab { Invoke-RothLabExport @params -InteractiveSid $reader -CheckOnly }
    Reject-Lab { Invoke-RothRateInstall @params -Replay -Inventory -PrepareMarketLab -CheckOnly -InteractiveSid $reader }
    Reject-Lab { Invoke-RothRateInstall @params -Replay -Inventory -Watch -PrepareMarketLab -InteractiveSid $reader }
    Reject-Lab { Invoke-RothRateInstall @params -Replay -PrepareMarketLab -InteractiveSid $reader }
    Reject-Lab { Invoke-RothRateInstall @params -Replay -Inventory -InteractiveSid $reader }
    Reject-Lab { Invoke-RothRateInstall @params -Replay -Inventory -PrepareMarketLab }
    Expect-Lab ($calls.lab -eq 1 -and $calls.normal -eq 1)
}

function Test-LabInventory {
    # Authenticate a complete disposable package and read the actual two-file
    # private-result protocol. Only the production paths and digest are replaced.
    $pkgRoot="$sandbox\pkg"
    $claimRoot="$sandbox\claim"
    $null=[IO.Directory]::CreateDirectory($pkgRoot)
    $null=[IO.Directory]::CreateDirectory($claimRoot)
    function Get-RothCaptureProgram { return $pkgRoot }
    function Get-RothCapturePrivateRoot { return $claimRoot }
    function Get-RothCaptureTaskName { return 'Aegis 5.65 Roth Identity Inventory' }
    function Get-RateAdvanceSource { return "$PSScriptRoot\..\aegis_roth\advance.py" }
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Lab ($Path.StartsWith(($sandbox+'\'),[StringComparison]::Ordinal))
        Assert-AegisRegular $Path $Directory
    }
    $prior=Get-RateDuplicatePredecessor
    $job=@{build='f5d457ef105ea9ec30be1e938ca2352e09c287c7';sid='S-1-5-21-1-2-3-1002';private=$claimRoot
        run='0'*32;prior='1'*32;engine='2'*32;claim='3'*32;boot=638000000000000000L;latest=1798828800000L
        modules=[ordered]@{'pipe.mjs'='D'*64};selection='1'*64;receipt='2'*64;capture='3'*64;ops='4'*64
        review='5'*64;reviewRun='4'*32;replay='6'*64;replayRun='5'*32;diagnostic='7'*64;diagnosticRun='6'*32
        paired='8'*64;pairedRun='7'*32;historicalSelection='9'*64;notice='a'*64;noticeRun='8'*32
        noticeSelection='b'*64;spin=(Get-RothInventoryPins).spin;spinRun='9'*32;spinSelection='c'*64
        spinCompletion=$prior.spinCompletion;result=$prior.result;reviewProgram='fixture';duplicateProgram='fixture'
        completedManifest='8'*64;noticeManifest='a'*64;spinManifest=(Get-RothInventoryPins).spin}
    $payload=New-RothRatePackage $job
    foreach ($name in $payload.Keys) { [IO.File]::WriteAllBytes("$pkgRoot\$name",$payload[$name]) }
    $claimPath="$claimRoot\inventory.claim"
    $codePath="$claimRoot\inventory.code"
    $code565='R565|23|00100000011000000001000000000000'
    Write-LabFile $claimPath $job.run
    Write-LabFile $codePath $code565
    $fresh=$job.Clone()
    $fresh.run='a'*32
    $fresh.build='f'*40
    $fresh.latest+=600000L
    $fresh.selection='d'*64
    function Get-RothLabInventoryPin { return $job.pin }
    function Assert-NoticesSlots($Check,$Historical,$Notice) {
        Expect-Lab ($Historical -ceq $job.historicalSelection -and $Notice.selection -ceq $job.selection -and
            $Check.selection -ceq $fresh.selection -and $Notice.latest -eq $job.latest)
    }
    Confirm-RothLabInventory $fresh
    Expect-Lab ($fresh.run -ceq ('a'*32) -and $fresh.selection -cne $job.selection)
    foreach ($field in 'spin','spinManifest','receipt','boot','latest','engine','sid','historicalSelection','result') {
        $bad=$fresh.Clone()
        if ($field -eq 'latest') { $bad.latest=$job.latest-1 }
        elseif ($field -eq 'boot') { $bad.boot++ }
        else { $bad[$field]+='x' }
        Reject-Lab { Confirm-RothLabInventory $bad }
    }
    foreach ($path in $claimPath,$codePath,"$pkgRoot\release.json","$pkgRoot\inventory.mjs") {
        $originalBytes=[IO.File]::ReadAllBytes($path)
        if ($path -ceq $claimPath) { Write-LabFile $claimPath $fresh.run }
        elseif ($path -ceq $codePath) { Write-LabFile $codePath ($code565.Substring(0,39)+'1') }
        else { [IO.File]::AppendAllText($path,'x') }
        Reject-Lab { Confirm-RothLabInventory $fresh }
        [IO.File]::WriteAllBytes($path,$originalBytes)
    }
    $probe=[pscustomobject]@{}
    $probe|Add-Member -MemberType ScriptMethod -Name GetFolder -Value { param($Path) return 'fixture' }
    function Assert-RothCaptureAbsent($Folder) {
        $audit.absent++
        Assert-AegisTransport ($Folder -ceq 'fixture' -and !($fault -ceq 'task' -and $audit.absent -eq 4))
    }
    function Confirm-RothRateHost($Folder,$Check) {
        $audit.host++
        Assert-AegisTransport ($Folder -ceq 'fixture' -and $Check.run -ceq $fresh.run)
    }
    function Export-RothMarketLab($Check,$OwnerSid,$Verify) {
        Expect-Lab (& $Verify $Check)
        if ($fault -ceq 'inventory') { Write-LabFile $codePath 'C565.22' }
        Expect-Lab (& $Verify $Check)
        return 'd'*64
    }
    foreach ($fault in 'ok','task','inventory') {
        $audit=@{absent=0;host=0}
        if ($fault -ceq 'ok') {
            Expect-Lab ((Invoke-RothLabStep $probe $fresh $reader) -ceq ('d'*64) -and $audit.absent -eq 4)
        } else { Reject-Lab { Invoke-RothLabStep $probe $fresh $reader } }
        Expect-Lab ($audit.host -eq 2)
    }
}

function Test-LabScenario($Scenario) {
    $private="$sandbox\$Scenario"
    $service="$private\s"
    $evidence="$private\e"
    $destination="$private\l"
    $null=[IO.Directory]::CreateDirectory("$service\shared")
    $null=[IO.Directory]::CreateDirectory($evidence)
    $trace=@{now=100L;calls=0;grants=0}
    if ($Scenario -eq 'existing') {
        $null=[IO.Directory]::CreateDirectory($destination)
        Reject-Lab { New-RothLabRoot $destination }
    }
    $key=Get-RateDigest 'synthetic'
    $seed=[ordered]@{close='2026-12-30';lineage='1'*64;shared_sha256=$key}
    $objects=foreach ($name in 'aegis-archive.role','2026-12-30.sha256',"$key.aegis","$key.verified.json") {
        $body=if ($name -ceq 'aegis-archive.role') { 'aegis-archive/1 shared'+[char]10 } else { 'synthetic' }
        Write-LabFile "$service\shared\$name" $body
        [ordered]@{name=$name;size=$body.Length;sha=(Get-RateDigest $body)}
    }
    $result=[ordered]@{books=63;close=$seed.close;lineage=$seed.lineage;shared_sha256=$key;next='2026-12-31'
        status='verified';recovery_hold=$true;trading_enabled=$false;target=0.54;voters=60
        deadline=[datetimeoffset]::Parse('2026-12-31T21:45:00Z').ToUnixTimeMilliseconds()}
    $row=[ordered]@{source='seed';objects=$objects;previous=$null;result=$result}
    $wire='fixture-wire'
    $receipt=[ordered]@{sha256=(Get-RateDigest $wire);claim='2'*32
        report='Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate';held=$true;trading=$false
        admitted=$false;selected=$seed;captured='2026-12-31';digest='3'*64}
    Write-LabFile "$service\private" 'never export'
    Write-LabFile "$service\shared\2026-01-01.sha256" 'unselected'
    switch ($Scenario) {
        'extra' { $result.other='unapproved' }
        'duplicate' { $row.objects+=$objects[0] }
        'missing' { $row.objects=$objects[0..2] }
        'role' { $objects[0].sha=$key }
        'path' { $objects[1].name='..\private' }
        'date' { $objects[1].name='2026-12-31.sha256' }
        'name' { $objects[2].name=('a'*64)+'.aegis' }
        'size' { $objects[1].size++ }
        'bytes' { Write-LabFile "$service\shared\2026-12-30.sha256" 'different' }
        'link' { $null=New-Item -ItemType HardLink -Path "$private\alias" -Value "$service\shared\$key.aegis" }
        'books' { $result.books=64 }
        'trading' { $result.trading_enabled=$true }
        'prior' { $row.previous=$seed }
        'capture' { $receipt.extra=$true }
        'wire' { $wire+='!' }
    }
    $current=$row|ConvertTo-Json -Compress -Depth 4
    $raw=$receipt|ConvertTo-Json -Compress -Depth 4
    Write-LabFile "$service\current.json" $current
    Write-LabFile "$evidence\review.bin" $wire
    Write-LabFile "$evidence\review.json" $raw
    $plan=@{service=$service;evidence=$evidence;sid='S-1-5-21-1-2-3-1002';seed=$seed;claim=$receipt.claim
        engine='4'*32;boot=1L;writers='fixed';latest=300L;anchor=$current+'|published|job'
        selection=(Get-RateDigest ($current+'|published'));receipt=(Get-RateDigest $raw)
        duplicateProgram='C:\ProgramData\AegisMaxRoth564';spin=(Get-RothInventoryPins).spin
        result='R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000'}
    if ($Scenario -eq 'selection') { $plan.selection='5'*64 }
    if ($Scenario -eq 'refusal') { $plan.result='C564.32' }
    $verify={
        param($State)
        $trace.calls++
        if ($trace.calls -eq 1) { return ($Scenario -ne 'preflight') }
        switch ($Scenario) {
            'postflight' { return $false }
            'mixed' { $State.receipt='6'*64 }
            'late' { $trace.now=300L }
            'substitute' { Write-LabFile "$destination\shared\$key.aegis" 'different' }
            'replace' { Write-LabFile "$service\shared\$key.aegis" 'different' }
            'excess' { Write-LabFile "$destination\extra" 'unknown' }
            'manifest' { Write-LabFile "$destination\lab.json" '{}' }
        }
        return $true
    }
    if ($Scenario -ne 'valid') {
        Reject-Lab { Export-RothMarketLab $plan $reader $verify }
        Expect-Lab ($trace.grants -eq 0)
        return
    }
    $digest=Export-RothMarketLab $plan $reader $verify
    foreach ($file in Get-ChildItem -LiteralPath $destination -Force -Recurse) {
        $acl=Get-Acl -LiteralPath $file.FullName
        $read=@($acl.GetAccessRules($true,$true,$sidType)|Where-Object { $_.IdentityReference.Value -ceq $reader })
        Expect-Lab ($acl.GetOwner($sidType).Value -ceq (Get-RothLabAdmin).Value)
        Expect-Lab ($read.Count -eq 1)
        $rights=if ($file.PSIsContainer) { 'ReadAndExecute, Synchronize' } else { 'Read, Synchronize' }
        Expect-Lab ($acl.AreAccessRulesProtected -and !$read[0].IsInherited -and $read[0].FileSystemRights -eq $rights)
    }
    $manifest='{"version":1,"current":"'+(Get-RateDigest $current)+'","receipt":"'+$plan.receipt+'","wire":"'+$receipt.sha256+'"}'
    Expect-Lab ($trace.calls -eq 2 -and $trace.grants -eq 1 -and $digest -is [string] -and
        $digest -ceq (Get-RateDigest $manifest) -and [IO.File]::ReadAllText("$destination\lab.json") -ceq $manifest -and
        [IO.Directory]::GetFileSystemEntries($destination).Length -eq 5 -and
        [IO.Directory]::GetFileSystemEntries("$destination\shared").Length -eq 4 -and
        [IO.File]::ReadAllText("$destination\review.bin") -ceq $wire -and
        [IO.File]::ReadAllText("$destination\shared\$key.aegis") -ceq 'synthetic' -and
        [IO.File]::ReadAllText("$service\private") -ceq 'never export')
}

$parentLab=[IO.DirectoryInfo]::new($TemporaryRoot).FullName.TrimEnd('\')
$sandbox=$parentLab+'\lab564-'+[guid]::NewGuid().ToString('N').Substring(0,16)
Assert-AegisTransport (![IO.Directory]::Exists($sandbox))
$null=[IO.Directory]::CreateDirectory($sandbox)
try {
    Test-LabRoute
    Test-LabInventory
    foreach ($scenario in 'valid','existing','extra','duplicate','missing','role','path','date','name','size',
        'bytes','link','books','trading','prior','capture','wire','selection','refusal','preflight','postflight',
        'mixed','late','substitute','replace','excess','manifest') {
        Test-LabScenario $scenario
    }
} finally {
    $full=[IO.Path]::GetFullPath($sandbox)
    if ($full -ceq $sandbox -and [IO.Path]::GetDirectoryName($full) -ceq $parentLab -and
        [IO.Path]::GetFileName($full) -cmatch '\Alab564-[a-f0-9]{16}\z' -and
        !((Get-Item -LiteralPath $full).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}
'PASS offline market lab membership, receipt, substitution, release and readback checks'
