#requires -Version 5.1
# Restricted to private local fixtures. No service account, task, SMB or elevation.
[CmdletBinding()]
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\unattended.ps1"
. "$PSScriptRoot\bridge.ps1"
. "$PSScriptRoot\support_files.ps1"

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Support storage regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Expect-Blocked([scriptblock]$Body) {
    try { $null=& $Body } catch {
        if ($_.Exception.Message -cnotin @('Aegis backup transport check failed','Unexpected Aegis task definition')) {
            throw
        }
        return
    }
    throw "Unexpected storage acceptance at line $($MyInvocation.ScriptLineNumber)"
}

function Test-SupportAccess {
    $svc='S-1-5-21-123-234-345-1002'
    $owner='S-1-5-21-123-234-345-1001'
    foreach ($leg in 'Transfer','Inbox','Outbox') {
        $acl=New-AegisSupportAcl $svc $owner $leg
        $writer=@{Transfer='';Inbox=$svc;Outbox=$owner}[$leg]
        Assert-AegisTransferAcl $acl $svc $owner $writer $false
        Add-AegisAccess $acl 'S-1-1-0' Read
        Expect-Blocked { Assert-AegisTransferAcl $acl $svc $owner $writer $false }
    }
    $app=New-AegisSupportAcl $svc $owner 'Application'
    Assert-AegisSupportPrivacy $app $svc
    Expect-Blocked { Assert-AegisSupportPrivacy $app $owner }
    $state=New-AegisSupportAcl $svc $owner 'State'
    Expect-Blocked { Assert-AegisSupportPrivacy $state $svc }
    $type=[Security.Principal.SecurityIdentifier]
    $writers=@($state.GetAccessRules($true,$true,$type) | Where-Object { $_.IdentityReference.Value -in $svc,$owner })
    Expect ($writers.Count -eq 2)
    foreach ($ace in $writers) {
        Expect ($ace.FileSystemRights -eq [Security.AccessControl.FileSystemRights]'Modify,Synchronize')
    }
    Expect-Blocked { New-AegisSupportAcl $svc $svc 'Application' }
    Expect-Blocked { New-AegisSupportAcl 'S-1-1-0' $owner 'Application' }
    Expect-Blocked { New-AegisSupportAcl $svc $owner 'Wrong' }
}

function Test-DirectoryCreation($Parent) {
    # Exercise the native create and postcondition with a caller-owned ACL.
    function New-AegisSupportAcl($Service,$Owner,$Kind) { return Get-Acl -LiteralPath $Parent }
    $context=@{sid='test';owner='fixture'}
    New-AegisSupportDirectory "$Parent\created" $context 'Application'
    Assert-AegisPrivate "$Parent\created"
    Expect-Blocked { New-AegisSupportDirectory "$Parent\created" $context 'Application' }
}

function Test-ServiceView($A,$B) {
    $tail='\AegisMax\state\view.json'
    foreach ($quote in '',"'",'"') {
        $config="OTHER=x"+[char]13+[char]10+"STOCKER_MOBILE_VIEW=$quote$A$tail$quote"+[char]13+[char]10+"END=ok"
        Expect ((ConvertTo-AegisServiceView $config $A $B) -ceq $config.Replace($A,$B))
    }
    Expect-Blocked { ConvertTo-AegisServiceView ("STOCKER_MOBILE_VIEW='$A$tail") $A $B }
    Expect-Blocked { ConvertTo-AegisServiceView ($config+[char]10+'STOCKER_MOBILE_VIEW=other') $A $B }
    Expect-Blocked { ConvertTo-AegisServiceView ("STOCKER_MOBILE_VIEW='$B$tail'") $A $B }
}

function Write-Fixture($Path,$Text) {
    [IO.File]::WriteAllText($Path,$Text,[Text.UTF8Encoding]::new($false))
}

function Test-ReparseGuard {
    function Get-Item($LiteralPath,[switch]$Force,$ErrorAction) {
        return @{PSIsContainer=$true;Attributes=[IO.FileAttributes]::ReparsePoint;LinkType='Junction'}
    }
    Expect-Blocked { Assert-AegisSupportFolder 'C:\synthetic\folder' }
}

function Test-StagedFiles($A,$B) {
    function Get-AegisSupportCodeRoot { return "$A\source\aegis_backup" }
    $context=@{local=$A;service=$B;sid=(Get-AegisSupportUser $B);build='a'*40;display='app-'+('b'*40)
        proof=@{share='\\test.invalid\home\AegisMaxBackup';principal='d'*64}}
    foreach ($group in (Get-AegisSupportPrograms $context.build)) {
        $null=[IO.Directory]::CreateDirectory($group.source)
        New-AegisSupportChild $B $group.target
        foreach ($file in $group.files) {
            Write-Fixture "$($group.source)\$file" $file
            Copy-AegisSupportData "$($group.source)\$file" "$B\$($group.target)\$file"
        }
    }
    $release="AegisMax\$($context.display)"
    $module="$release\rebuild\aegis_display\node_modules"
    New-AegisSupportChild $A "$module\.bin"
    New-AegisSupportChild $A "$module\dep\.github"
    Write-Fixture "$A\$module\.bin\tool" 'tool'
    Write-Fixture "$A\$module\dep\.github\test" 'static'
    Expect-Blocked { New-AegisSupportChild $A ".github" }
    Expect-Blocked { New-AegisSupportChild $A "$module\.other" }
    Copy-AegisDisplayPackage "$A\$release" "$B\$release"
    Write-Fixture "$A\AegisMax\display.env" "STOCKER_MOBILE_VIEW='$A\AegisMax\state\view.json'"
    foreach ($side in $A,$B) { Write-Fixture "$side\AegisMax\push\sender.env" 'SYNTHETIC=1' }
    $settings=Get-AegisSupportSettings $context
    foreach ($leaf in $settings.Keys) { Write-AegisSupportData "$B\$leaf" $settings[$leaf] -Refresh }
    Assert-AegisStagedFiles $context
    foreach ($leaf in @("AegisMaxBackup\app-$($context.build)\rebuild\aegis_backup\bridge.ps1",
        "AegisMaxWatch\app-$($context.build)\watch.mjs","$module\dep\.github\test",
        'AegisMax\display.env','AegisMax\push\sender.env','AegisMaxWatch\settings.json','AegisMaxBackup\destination.json')) {
        $path="$B\$leaf"
        $before=[IO.File]::ReadAllBytes($path)
        Write-Fixture $path ('x'*$before.Length)
        Expect-Blocked { Assert-AegisStagedFiles $context }
        Expect ([IO.File]::ReadAllText($path) -ceq ('x'*$before.Length))
        [IO.File]::WriteAllBytes($path,$before)
    }
    Write-Fixture "$B\$module\.bin\extra" 'unexpected'
    Expect-Blocked { Assert-AegisStagedFiles $context }
}

function Test-Records($A,$B) {
    $history='AegisMaxBackup\receipts'
    $status='AegisMaxBackup\status.json'
    $watch='AegisMaxWatch\state\report.json'
    $binding='AegisMaxBackup\destination.json'
    $v1='{"utc":"2026-12-29T16:20:00.0000001Z","status":"verified"}'
    $v2='{"utc":"2026-12-29T16:20:00.0000002Z","status":"verified"}'
    $morning='{"start":1800000000000,"outcome":"success"}'
    $evening='{"start":1800000010000,"outcome":"fail"}'
    $report='{"checkedAt":1800000020000,"lastHeartbeat":1800000015000,"morning":'+$morning+',"evening":'+$evening+'}'
    $new=$report.Replace('1800000020000','1800000030000')
    Write-Fixture "$A\$history\a.json" 'one'
    Write-Fixture "$A\$status" $v1
    Write-Fixture "$A\$watch" $report
    Write-Fixture "$A\$binding" 'owner'
    Write-Fixture "$B\$binding" 'service'
    Write-Fixture "$A\AegisMaxWatch\settings.json" '{"installedAt":123}'
    Write-Fixture "$B\AegisMaxWatch\settings.json" '{"installedAt":124}'
    Expect-Blocked { Copy-AegisSupportRecords $A $B }
    Write-Fixture "$B\AegisMaxWatch\settings.json" '{"installedAt":123}'
    Write-Fixture "$B\$history\other.json" 'other'
    Copy-AegisSupportRecords $A $B
    Copy-AegisSupportRecords $A $B
    Expect ([IO.File]::ReadAllText("$B\$history\a.json") -ceq 'one' -and
        [IO.File]::ReadAllText("$B\$history\other.json") -ceq 'other' -and
        [IO.File]::ReadAllText("$B\$status") -ceq $v1 -and [IO.File]::ReadAllText("$B\$watch") -ceq $report)
    Write-Fixture "$B\$history\a.json" 'conflict'
    Expect-Blocked { Copy-AegisSupportRecords $A $B }
    Write-Fixture "$B\$history\a.json" 'one'
    Write-Fixture "$A\$status" ($v1.Replace('verified','other'))
    Expect-Blocked { Copy-AegisSupportRecords $A $B }
    Write-Fixture "$A\$status" $v2
    foreach ($bad in @(
        $report.Replace('1800000020000','1800000019000'),
        $report.Replace('1800000015000','1800000016000'),
        $new.Replace('1800000015000','1800000014000'),
        $new.Replace('1800000015000','"1800000015000"'),
        $new.Replace('1800000000000','1700000000000'),
        $new.Replace('success','fail'),
        $new.Replace($evening,'null')
    )) {
        Write-Fixture "$A\$watch" $bad
        Expect-Blocked { Copy-AegisSupportRecords $A $B }
        Expect ([IO.File]::ReadAllText("$B\$watch") -ceq $report -and [IO.File]::ReadAllText("$B\$status") -ceq $v1)
    }
    Write-Fixture "$A\$watch" $new
    Copy-AegisSupportRecords $A $B
    Expect ([IO.File]::ReadAllText("$B\$status") -ceq $v2 -and [IO.File]::ReadAllText("$B\$watch") -ceq $new)
    Write-Fixture "$A\$status" $v1
    Expect-Blocked { Copy-AegisSupportRecords $A $B }
    Write-Fixture "$B\$history\b.split.json" 'two'
    Copy-AegisSupportRecords $B $A
    Expect ([IO.File]::ReadAllText("$A\$history\b.split.json") -ceq 'two' -and
        [IO.File]::ReadAllText("$A\$binding") -ceq 'owner' -and [IO.File]::ReadAllText("$B\$binding") -ceq 'service')
}

function Test-Queue($A,$B) {
    $leaf='AegisMax\push\queue\aegis.sqlite'
    $src="$A\$leaf"
    $dst="$B\$leaf"
    $time=[datetime]::UtcNow.AddHours(-2)
    Write-Fixture $src 'synthetic subscriptions'
    [IO.File]::SetLastWriteTimeUtc($src,$time)
    $open=[IO.File]::Open($src,'Open','Read','Read')
    try {
        try { Copy-AegisStoppedQueue $A $B; throw 'Copied open queue' }
        catch [IO.IOException] { Expect (![IO.File]::Exists($dst)) }
    } finally { $open.Dispose() }
    Copy-AegisStoppedQueue $A $B
    Copy-AegisStoppedQueue $A $B
    Expect ([IO.File]::GetLastWriteTimeUtc($dst) -eq $time -and [IO.File]::ReadAllText($dst) -ceq 'synthetic subscriptions')
    Write-Fixture $dst 'other subscriptions'
    [IO.File]::SetLastWriteTimeUtc($dst,$time)
    Expect-Blocked { Copy-AegisStoppedQueue $A $B }
    [IO.File]::SetLastWriteTimeUtc($dst,$time.AddMinutes(1))
    Expect-Blocked { Copy-AegisStoppedQueue $A $B }
    $open=[IO.File]::Open($src,'Open','Read','Read')
    try {
        try { Copy-AegisStoppedQueue $B $A; throw 'Replaced open queue' }
        catch [IO.IOException] { Expect ([IO.File]::ReadAllText($src) -ceq 'synthetic subscriptions') }
    } finally { $open.Dispose() }
    Copy-AegisStoppedQueue $B $A
    Expect ([IO.File]::GetLastWriteTimeUtc($src) -eq $time.AddMinutes(1) -and
        [IO.File]::ReadAllText($src) -ceq 'other subscriptions')
    Write-Fixture "$src-wal" 'pending'
    Expect-Blocked { Copy-AegisStoppedQueue $A $B }
    Expect-Blocked { Copy-AegisStoppedQueue $B $A }
}

Test-SupportAccess
$parent=[IO.Path]::GetFullPath($TemporaryRoot)
Expect ($parent -cmatch '\A[A-Za-z]:\\' -and [IO.Directory]::Exists($parent) -and
    [IO.DriveInfo]::new($parent.Substring(0,3)).DriveType -eq 'Fixed')
$token='storage-'+[guid]::NewGuid().ToString('N')
$fixture=[IO.Path]::Combine($parent,$token)
Expect (!(Test-Path -LiteralPath $fixture))
New-AegisPrivateDirectory $fixture
try {
    $first="$fixture\one"
    $second="$fixture\two"
    foreach ($side in $first,$second) {
        New-AegisPrivateDirectory $side
        foreach ($dir in 'AegisMax\push\queue','AegisMaxBackup\receipts','AegisMaxWatch\state') {
            New-AegisSupportChild $side $dir
        }
    }
    Test-ServiceView $first $second
    Test-DirectoryCreation $first
    New-AegisSupportChild $first 'app\rebuild\display'
    Write-Fixture "$first\app\rebuild\display\server.mjs" 'fixture'
    Copy-AegisDisplayPackage "$first\app" "$second\app"
    Expect ([IO.File]::ReadAllText("$second\app\rebuild\display\server.mjs") -ceq 'fixture')
    Expect-Blocked { Copy-AegisDisplayPackage "$first\app" "$second\app" }
    Expect-Blocked { Copy-AegisSupportData "$first\app\rebuild\display\server.mjs" "$second\app\rebuild\display\server.mjs" }
    Expect-Blocked { Assert-AegisSupportFolder "$first\app\..\app" }
    Test-ReparseGuard
    Test-Records $first $second
    Test-Queue $first $second
    Test-StagedFiles $first $second
    Expect (@(Get-ChildItem -LiteralPath $fixture -Filter '*.tmp' -Recurse -Force).Count -eq 0)
} finally {
    $actual=(Get-Item -LiteralPath $fixture -Force).FullName
    Expect ($token -cmatch '\Astorage-[a-f0-9]{32}\z' -and $actual -ceq [IO.Path]::Combine($parent,$token))
    Assert-AegisRegular $actual $true
    Remove-Item -LiteralPath $actual -Recurse -Force
}
Write-Output 'Aegis offline support storage tests passed.'
