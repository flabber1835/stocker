#requires -Version 5.1
# Synthetic bytes, identities and dispatch only. No services, real jobs or listeners.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_roth\worker.ps1"
. "$PSScriptRoot\run.ps1"
. "$PSScriptRoot\install.ps1"

function Expect-Corona([bool]$Condition) {
    if (!$Condition) { throw "Corona regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Corona([scriptblock]$Test) {
    try { $null=& $Test } catch { return }
    throw "Invalid display accepted at line $($MyInvocation.ScriptLineNumber)"
}

$sid58='S-1-5-21-11-22-33-1001'
$boot58=1785000000000
$program58='C:\ProgramData\AegisMaxRoth55'
$private58='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'
$web=Get-CoronaStartInfo $boot58 $false
$project=Get-CoronaStartInfo $boot58 $true
foreach ($info in $web,$project) {
    Expect-Corona ($info.FileName -ceq 'C:\Program Files\nodejs\node.exe' -and
        $info.WorkingDirectory -ceq "$program58\corona" -and !$info.UseShellExecute -and $info.CreateNoWindow -and
        !$info.EnvironmentVariables.ContainsKey('NODE_OPTIONS') -and !$info.EnvironmentVariables.ContainsKey('PATH'))
}
$reads=@("$program58\corona","$program58\display.mjs","$program58\settings.json",
    "$private58\status.json","$private58\portrait.json","$private58\published.json","$private58\session.json","$private58\monitor.json")
$extra=" --allow-fs-read=$private58\session.json --allow-fs-read=$private58\monitor.json"
Expect-Corona ((Get-CoronaArguments $boot58 $false $true) -ceq $web.Arguments.Replace($extra,''))
Expect-Corona (!$web.Arguments.Contains("opening.json"))
Expect-Corona ($web.Arguments -ceq ('--no-warnings --permission --allow-fs-read='+($reads -join ' --allow-fs-read=')+
    " $program58\corona\serve.mjs $boot58"))
Expect-Corona ($project.Arguments -ceq "--no-warnings $program58\corona\project.mjs $boot58")
Reject-Corona { Get-CoronaArguments 0 $false }
Reject-Corona { Read-CoronaResponse 'http://invalid.example' '/' 'x' }

function Test-CoronaIdentity {
    $ctx=@{root=$program58;boot=$boot58;sid=$sid58}
    $node=$web.FileName
    $shell='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $started=[datetime]::UtcNow
    $listener=@{SessionId=0;ExecutablePath=$node;CommandLine='"'+$node+'" '+$web.Arguments
        ParentProcessId=100;CreationDate=$started;owner=$sid58}
    $launcher=@{SessionId=0;ExecutablePath=$shell;CommandLine='"'+$shell+'" '+(Get-RothSupportArguments Display)
        CreationDate=$started.AddSeconds(-2);owner=$sid58}
    $child=@{Id=101;HasExited=$false;StartTime=$started.AddTicks(6)}
    function Get-CoronaListenerId { return 101 }
    function Get-CimInstance($ClassName,$Filter) {
        if ($Filter -ceq 'ProcessId=101') { return $listener }
        if ($Filter -ceq 'ProcessId=100') { return $launcher }
        throw 'Unexpected process'
    }
    function Invoke-CimMethod($InputObject,$MethodName) { return @{Sid=$InputObject.owner} }
    $ctx.previous=$true
    Reject-Corona { Assert-CoronaListener $ctx $true $child $true }
    $listener.CommandLine='"'+$node+'" '+(Get-CoronaArguments $boot58 $false $true)
    Assert-CoronaListener $ctx $true $child $true
    $ctx.previous=$false
    Reject-Corona { Assert-CoronaListener $ctx $true $child $true }
    $listener.CommandLine='"'+$node+'" '+$web.Arguments
    Assert-CoronaListener $ctx $true $child $true
    Reject-Corona { Assert-CoronaListener $ctx $false $child $true }
    foreach ($sample in $listener,$launcher) {
        foreach ($key in 'SessionId','ExecutablePath','CommandLine','owner') {
            $save=$sample[$key]
            $sample[$key]=if ($key -ceq 'SessionId') { 1 } else { $save+'X' }
            Reject-Corona { Assert-CoronaListener $ctx $true $child $true }
            $sample[$key]=$save
        }
    }
    $child.StartTime=$started.AddSeconds(-1)
    Reject-Corona { Assert-CoronaListener $ctx $true $child $false }
    $child.StartTime=$started
    $listener.CommandLine='"'+$node+'" '+(Get-CoronaListenerArgs $ctx $false)
    Assert-CoronaListener $ctx $false $child $true
    $listener.CommandLine+=' --extra'
    Reject-Corona { Assert-CoronaListener $ctx $false $child $true }
    # Falsifier. The wrong command must slip through without the command check.
    Reject-Corona {
        function Test-RothSupportCommand { return $true }
        Reject-Corona { Assert-CoronaListener $ctx $false $child $true }
    }
}
Test-CoronaIdentity

function Test-CoronaHealth {
    $ctx=@{boot=$boot58;origin='https://test.ts.net:8444';previous=$true}
    $html58='<html data-corona="58">'
    $row=@{version=1;boot=$boot58;observed=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds();nonce='a'*32
        held=$true;bound=$false;trading=$false;close='2026-09-11';due='2026-09-11'}
    $body='{"version":1,"observed":'+$row.observed+',"nonce":"'+$row.nonce+'"}'
    function Read-RothRetirementRecord { return $row }
    function Read-CoronaResponse($Origin,$Leaf,$Type) {
        if ($Leaf -ceq '/') { return $html58 }
        return $body
    }
    Confirm-CoronaPage $ctx $true
    $ctx.previous=$false
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $html58='<html data-corona="58" data-reels="59">'
    Confirm-CoronaPage $ctx $true
    $ctx.previous=$true
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.previous=$false
    Reject-Corona { Confirm-CoronaPage $ctx $false }
    $row.trading=$true
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $row.trading=$null
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $row.trading=$false
    $body+=' '
    Reject-Corona { Confirm-CoronaPage $ctx $true }
}
Test-CoronaHealth

$base58=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('corona-'+[guid]::NewGuid().ToString('N'))
$root58=Join-Path $base58 'fixture'
$state58=@{fault='';running=$true;new=$false;stops=0;starts=0;verified=0}
function New-AegisQualificationFolder($Sid) {
    Expect-Corona ($Sid -ceq $sid58 -and [IO.Path]::GetDirectoryName($qualificationRoot) -ceq $root58)
    $null=New-Item -ItemType Directory -Path $qualificationRoot
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    Expect-Corona ($qualificationRoot -ceq $root58 -or [IO.Path]::GetDirectoryName($qualificationRoot) -ceq $root58)
    if ($state58.fault -ceq 'interrupt' -and $qualificationRoot -ceq $root58 -and
        [Text.Encoding]::ASCII.GetString($Bytes) -ceq 'new-worker.ps1') { throw 'Simulated interruption' }
    [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
}
function Get-Acl($LiteralPath) {
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $admin=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $reader=[Security.Principal.SecurityIdentifier]::new($sid58)
    $acl.SetOwner($admin)
    $acl.SetAccessRuleProtection(($state58.fault -ne 'inherited'),$false)
    foreach ($id in $admin,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
    }
    $rights='ReadAndExecute'
    if ($LiteralPath.EndsWith('serve.mjs')) {
        if ($state58.fault -ceq 'owner') { $acl.SetOwner($reader) }
        if ($state58.fault -ceq 'write') { $rights='Modify' }
        if ($state58.fault -ceq 'unreadable') { $rights='ListDirectory' }
    }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,$rights,'Allow'))
    return $acl
}
function Stop-CoronaDisplay($C,$New) {
    Expect-Corona ($state58.running -and $New -eq $state58.new)
    $state58.running=$false
    $state58.stops++
}
function Start-CoronaJob($C,$Set) {
    Expect-Corona (!$state58.running)
    Assert-CoronaDispatch $C $Set
    $state58.running=$true
    $state58.new=($Set -eq $C.package.new)
    $state58.starts++
}
function Suspend-CoronaRetry($C,$New) {
    if ($state58.running) { Stop-CoronaDisplay $C $New }
}
function Wait-CoronaHealthy($C,$New) {
    Expect-Corona ($state58.running -and $New -eq $state58.new)
    if ($state58.fault -ceq 'health' -and $New) { throw 'Synthetic check failed' }
    $state58.verified++
}
function Test-CoronaSources($Ctx) {
    function Invoke-RothSetup($StepName,$Build,$Expected) {
        $paths=Get-RothSupportFiles
        Expect-Corona ($StepName -ceq 'Verify' -and $paths.Count -eq 10)
        foreach ($leaf in 'worker.ps1','display.mjs') {
            Expect-Corona ($paths[$leaf] -ceq "$base58\original\$leaf")
        }
    }
    Confirm-CoronaHost $Ctx $false
}

$null=New-Item -ItemType Directory -Path $base58
try {
    foreach ($dir in $root58,"$base58\original","$base58\rebuild\aegis_corona","$base58\rebuild\aegis_roth") {
        $null=New-Item -ItemType Directory -Path $dir
    }
    $files58=[ordered]@{}
    foreach ($name in Get-CoronaAssets) { $files58["rebuild/aegis_corona/$name"]=$name }
    foreach ($name in 'display.mjs','worker.ps1') {
        $files58["original/$name"]="old-$name"
        $files58["rebuild/aegis_roth/$name"]="new-$name"
        [IO.File]::WriteAllText("$root58\$name","old-$name")
    }
    $hashes58=[ordered]@{}
    foreach ($relative in $files58.Keys) {
        $fixture=Join-Path $base58 $relative
        [IO.File]::WriteAllText($fixture,$files58[$relative])
        $hashes58[$relative]=(Get-FileHash -LiteralPath $fixture).Hash
    }
    $pins58=$hashes58 | ConvertTo-Json | ConvertFrom-Json
    $pkg58=Get-CoronaPayload $base58 $pins58 ('c'*40)
    $ctx58=@{root=$root58;sid=$sid58;package=$pkg58;reviewed=$base58;others=@{};proof='a'*64;build='b'*40}
    Test-CoronaSources $ctx58
    Expect-Corona ($pkg58.assets.Count -eq 20 -and 'install.ps1' -cnotin $pkg58.assets.Keys)
    $pins58.'original/worker.ps1'='0'*64
    Reject-Corona { Get-CoronaPayload $base58 $pins58 ('c'*40) }
    Publish-CoronaDirectory $root58 corona-rollback $pkg58.old $sid58
    Publish-CoronaDirectory $root58 corona $pkg58.assets $sid58
    foreach ($fault in 'owner','write','inherited','unreadable') {
        $state58.fault=$fault
        Reject-Corona { Switch-CoronaDisplay $ctx58 $true }
    }
    $state58.fault=''
    $active=[IO.File]::OpenRead("$root58\corona\revision.txt")
    try { Reject-Corona { Switch-CoronaDisplay $ctx58 $true } } finally { $active.Dispose() }
    [IO.File]::WriteAllText("$root58\corona\extra.txt",'preserve')
    Reject-Corona { Switch-CoronaDisplay $ctx58 $true }
    [IO.File]::Delete("$root58\corona\extra.txt")
    [IO.File]::WriteAllText("$root58\corona\serve.mjs",'other.mjs')
    Reject-Corona { Switch-CoronaDisplay $ctx58 $true }
    [IO.File]::WriteAllText("$root58\corona\serve.mjs",'serve.mjs')
    [IO.File]::WriteAllText("$root58\worker.ps1",'new-worker.ps1')
    Reject-Corona { Switch-CoronaDisplay $ctx58 $true }
    [IO.File]::WriteAllText("$root58\worker.ps1",'old-worker.ps1')
    Expect-Corona ($state58.stops -eq 0)
    foreach ($fault in 'interrupt','health') {
        $state58.fault=$fault
        Reject-Corona { Switch-CoronaDisplay $ctx58 $true }
        Assert-CoronaDispatch $ctx58 $pkg58.old
        Expect-Corona ($state58.running -and !$state58.new)
    }
    $state58.fault=''
    Switch-CoronaDisplay $ctx58 $true
    Assert-CoronaDispatch $ctx58 $pkg58.new
    Switch-CoronaDisplay $ctx58 $false
    Assert-CoronaDispatch $ctx58 $pkg58.old
    Expect-Corona ($state58.verified -eq 4 -and $state58.stops -eq 5 -and $state58.starts -eq 5)
    Switch-CoronaDisplay $ctx58 $true
    function Get-CoronaListenerId { return 0 }
    function Get-CoronaJob($C,$Enabled) {
        $mock=[pscustomobject]@{Enabled=$state58.running}
        Add-Member -InputObject $mock -MemberType ScriptMethod -Name GetInstances -Value { return [pscustomobject]@{Count=0} }
        return $mock
    }
    function Wait-CoronaHealthy($C,$New) {
        Expect-Corona ($state58.running -and $state58.new -and $New)
        if ($state58.fault -ceq 'health' -and !$C.previous) { throw 'Reject new version' }
    }
    $ctx58.previous=$true
    $older=[ordered]@{}
    foreach ($key in $pkg58.assets.Keys) { $older[$key]=$pkg58.assets[$key] }
    $pkg58.assets['revision.txt']=[Text.Encoding]::ASCII.GetBytes('d'*40)
    $pkg58.assets['run.ps1']=[Text.Encoding]::ASCII.GetBytes('new version')
    Publish-CoronaDirectory $root58 corona-59 $pkg58.assets $sid58
    $state58.fault='health'
    try {
        Switch-CoronaVersion $ctx58 $older $true
        throw 'Accepted unhealthy display'
    } catch {
        if ($_.Exception.Message -cne 'Dashboard upgrade failed. Original version restored.') { throw }
    }
    Assert-CoronaDirectory "$root58\corona" $older $sid58
    Expect-Corona ($state58.running -and $ctx58.previous)
    $state58.fault=''
    Switch-CoronaVersion $ctx58 $older $true
    Assert-CoronaDirectory "$root58\corona" $pkg58.assets $sid58
    Assert-CoronaDirectory "$root58\corona-58" $older $sid58
    Expect-Corona ($state58.running -and !$ctx58.previous)
    Switch-CoronaVersion $ctx58 $older $false
    Assert-CoronaDirectory "$root58\corona" $older $sid58
    Expect-Corona ($state58.running -and $ctx58.previous)
    # The installer can die between a destructive step and its journal update.
    # Reconstruct from the real pinned directories, never from a guessed process.
    function Get-CoronaCurrentJob($C) {
        $result=[pscustomobject]@{State=1}
        $result | Add-Member ScriptProperty Enabled {
            return $state58.running -and $state58.fault -cne 'disabled'
        } {
            Expect-Corona ($state58.running -and $args[0])
            $state58.fault=''
        }
        $result | Add-Member ScriptMethod GetInstances { return @{Count=[int]$state58.running} }
        return $result
    }
    function Get-CoronaHandle($C,$New) {
        Expect-Corona ($state58.running -and $New -and $C.previous)
        $handle=[pscustomobject]@{HasExited=$false}
        $handle | Add-Member ScriptMethod Dispose {}
        return $handle
    }
    $journal="$root58\corona-transition.json"
    foreach ($pause in 'disabled','drained','saved','promoted','started','verified') {
        $ctx58.transition='Upgrade'
        Set-CoronaPhase $ctx58 prepared
        Reject-Corona { Set-CoronaPhase $ctx58 prepared }
        if ($pause -ceq 'disabled') { $state58.fault='disabled' }
        else {
            Stop-CoronaDisplay $ctx58 $true
            if ($pause -ne 'drained') {
                Set-CoronaPhase $ctx58 drained
                [IO.Directory]::Move("$root58\corona","$root58\corona-58")
                if ($pause -ne 'saved') {
                    Set-CoronaPhase $ctx58 saved
                    [IO.Directory]::Move("$root58\corona-59","$root58\corona")
                    if ($pause -cin 'started','verified') {
                        Set-CoronaPhase $ctx58 promoted
                        $state58.running=$true
                        if ($pause -ceq 'verified') { Set-CoronaPhase $ctx58 verified }
                    }
                }
            }
        }
        $ctx58.Remove('transition')
        if ($pause -ceq 'saved') {
            $record=[IO.File]::ReadAllText($journal)
            [IO.File]::WriteAllText($journal,$record.Replace($sid58,'unexpected'))
            Reject-Corona { Invoke-CoronaTransition $ctx58 $older Recover }
            [IO.File]::WriteAllText($journal,$record)
            [IO.File]::WriteAllText("$root58\corona-59\extra",'unknown')
            Reject-Corona { Invoke-CoronaTransition $ctx58 $older Recover }
            Expect-Corona (!$state58.running -and !(Test-Path -LiteralPath "$root58\corona"))
            [IO.File]::Delete("$root58\corona-59\extra")
        }
        Invoke-CoronaTransition $ctx58 $older Recover
        Expect-Corona ($state58.running -and !(Test-Path -LiteralPath $journal))
        if ($pause -cin 'started','verified') {
            Expect-Corona (!$ctx58.previous)
            Invoke-CoronaTransition $ctx58 $older Backout
        }
        Assert-CoronaDirectory "$root58\corona" $older $sid58
        Expect-Corona ($state58.running -and $ctx58.previous)
    }
    Invoke-CoronaTransition $ctx58 $older Upgrade
    Expect-Corona ($state58.running -and !$ctx58.previous -and !(Test-Path -LiteralPath $journal))
    # An interrupted dispatch rollback with only one old file must restore both.
    $ctx58.transition='Rollback'
    Set-CoronaPhase $ctx58 prepared
    Stop-CoronaDisplay $ctx58 $true
    Set-CoronaDispatch $ctx58 'display.mjs' $pkg58.new $pkg58.old
    $ctx58.Remove('transition')
    Invoke-CoronaTransition $ctx58 $null Recover
    Assert-CoronaDispatch $ctx58 $pkg58.new
    Expect-Corona ($state58.running -and !(Test-Path -LiteralPath $journal))
} finally {
    $absolute=[IO.Path]::GetFullPath((Resolve-Path -LiteralPath $base58).ProviderPath)
    Expect-Corona ($absolute -ceq $base58 -and [IO.Path]::GetFileName($absolute) -cmatch '\Acorona-[a-f0-9]{32}\z')
    Assert-AegisRegular $absolute $true
    Remove-Item -LiteralPath $absolute -Recurse -Force
}
Write-Output 'PASS held display permission boundary, identity, command falsifier, health, staging, interruption and rollback'
