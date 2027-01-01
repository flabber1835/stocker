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
    $ctx.pricing=$true
    Assert-CoronaListener $ctx $true $child $true
    $ctx.previous=$false
    Assert-CoronaListener $ctx $true $child $true
    $ctx.pricing=$false
    $ctx.previous=$true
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

function Test-CoronaHeldHealth {
    $ctx=$ctx.Clone()
    $ctx.overdue=$true
    $ctx.sid=$sid58
    $ctx.build='a'*40
    $ctx.proof='b'*64
    $ctx.engineProof=@{sid=$sid58;image='image';build='engine';shared_sha256='c'*64}
    $ctx.folder='synthetic'
    $ctx.root=$program58
    $ctx.others=@{Observe='Observe';Backup='Backup';Market='Market';Drill='Drill'}
    $full539=$full523.Replace('523','539')
    $html58=$full539
    $trace=@{legacy=0;held=0;fault=''}
    function Invoke-RothSetup($StepName,$Build,$Expected) {
        Expect-Corona ($StepName -ceq 'Verify' -and $Build -ceq $ctx.build -and $Expected -ceq $ctx.proof)
        $trace.legacy++
    }
    function Get-RothSupportJob($Folder,$Role,$Sid,$BuildId,$Enabled) {
        Expect-Corona ($Sid -ceq $sid58 -and $BuildId -ceq $ctx.build -and $Enabled -eq ($Role -cne 'Drill'))
        if ($Role -ceq 'Observe') { return $observer }
        return @{Xml=$Role}
    }
    $observer=@{Xml='Observe';State=3;LastTaskResult=55125;LastRunTime=[datetime]::Now.AddSeconds(-10)}
    Confirm-CoronaPage $ctx $true
    Confirm-CoronaHost $ctx $true
    Expect-Corona ($trace.legacy -eq 1 -and !$ctx.heldSample)
    $row=$row.Clone()
    $ctx.boot=$row.boot=$row.observed-60000
    $row.close='2020-01-02'
    $row.due='2020-01-03'
    $monitor=@{version=1;boot=$row.boot;observed=$row.observed;nonce=$row.nonce;close=$row.close;blocked=$true}
    $engine=@{boot=[datetimeoffset]::FromUnixTimeMilliseconds($row.boot).UtcDateTime.Ticks;guid='guid';close=$row.close}
    function Read-RothRetirementRecord($Path) {
        if ($Path -ceq "$private58\monitor.json") {
            if ($trace.fault -ceq 'racing' -and $trace.reads -le 2) {
                $other=$monitor.Clone()
                $other.nonce='b'*32
                return $other
            }
            return $monitor
        }
        Expect-Corona ($Path -ceq "$private58\status.json")
        $sample=$row.Clone()
        if ($trace.fault -ceq 'racing') {
            $trace.reads++
            if ($trace.reads -le 2) { $sample.nonce='b'*32 }
        }
        return $sample
    }
    function Get-RothSupportZone { return 'Pacific Standard Time' }
    function Assert-AegisRegular {}
    function Get-FileHash { return @{Hash=$ctx.proof} }
    function Get-LocalUser { return 'test user' }
    function Assert-AegisServiceUser {}
    function Assert-AegisRothEngine { $trace.held++ }
    function Read-AegisRothServiceRecord { return $engine }
    function Confirm-RothSupportBytes {
        if ($trace.fault -ceq 'bytes') { throw 'Changed support' }
        return @{guid='guid';image='image';engine='engine';seed=@{shared_sha256='c'*64}}
    }
    function Get-Acl($LiteralPath) {
        $acl=[Security.AccessControl.DirectorySecurity]::new()
        $service=[Security.Principal.SecurityIdentifier]::new($sid58)
        $acl.SetOwner($service)
        $acl.SetAccessRuleProtection($true,$false)
        $target=$LiteralPath -ceq "$private58\monitor.json"
        if ($trace.fault -ceq 'acl' -and $target) {
            $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-18'))
        }
        if (!$target -or $trace.fault -cne 'missing') {
            $rights=if ($target -and $trace.fault -ceq 'weak') { 'ReadAttributes' } else { 'FullControl' }
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($service,$rights,'Allow'))
        }
        if ($target -and $trace.fault -ceq 'deny') {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($service,'Read','Deny'))
        }
        return $acl
    }
    function Assert-AegisProbeAcl {}
    function Get-CoronaJob {
        $display=[pscustomobject]@{State=4}
        $display | Add-Member ScriptMethod GetInstances { return @{Count=1} }
        return $display
    }
    $heldView='{"version":515,"model":null,"result":null,"sessionDate":null,"ttl":55000,"overdue":true,"pending":true,'+
        '"lines":[["Engine","Running"],["Checked","now"],["Market data","Overdue"],["Verified close","2020-01-02"],'+
        '["Required close","2020-01-03"],["Source","Initial snapshot"],["Model","Unavailable"],["NAS verified","now"],'+
        '["Reader","Waiting"],["Last account check","now"],["Issuer file","unknown"],["Near ranking cutoff",0],'+
        '["Unresolved issuers",0],["Issuer conflicts",0],["Archive capacity used","1%"],["Monitor","Review required"],'+
        '["Strategy books",60],["Voters",60]]}'
    $viewTest=$heldView
    $held539=$full539+'<section class="cp-screen" data-state="suspended" data-model="missing">'+
        '<div class="cp-grid" hidden></div><p class="rx-note">Market data overdue</p></section>'+
        '<div><dt>Monitor</dt><dd>Review required</dd></div>)('+$heldView+', art, wire)'
    foreach ($previous in $true,$false) {
        $ctx.previous=$previous
        $good=if ($previous) { $held539.Replace('539','523').Replace('suspended','stale') } else { $held539 }
        $html58=$good
        Confirm-CoronaPage $ctx $true
        Confirm-CoronaHost $ctx $true
        foreach ($bad in $good.Replace('Caesar''s Palace','Aegis Max'),$good.Replace('missing','ready'),
                    $good.Replace('data-state=','data-other='),$good.Replace(' hidden',''),$good.Replace('2020-01-02','2020-01-01'),
                    $good.Replace('<dt>Monitor</dt>',''),$good.Replace('<dd>Review required</dd>','<dd>OK</dd>'),
                    $good.Replace('["Monitor","Review required"]','["Monitor","OK"]'),
                    $good.Replace('"model":null','"model":{}'),$good.Replace('"overdue":true','"overdue":false'),
                    $good.Replace('"result":null','"result":{}'),$good.Replace('Market data overdue','')) {
            $html58=$bad
            Reject-Corona { Confirm-CoronaPage $ctx $true }
        }
        $html58=$good
        $manifestTest=$manifest519
        Reject-Corona { Confirm-CoronaPage $ctx $true }
        $manifestTest=$manifest523
    }
    Expect-Corona ($trace.legacy -eq 1 -and $trace.held -eq 2)
    foreach ($viewTest in $refresh,$heldView.Replace('"model":null','"model":{}'),
            $heldView.Replace('"result":null','"result":{}'),$heldView.Replace('"sessionDate":null','"sessionDate":"2020-01-02"'),
            $heldView.Replace('"Review required"','"OK"'),$heldView.Replace('"Monitor"','"Other"'),
            $heldView.Replace('"Review required"','["Review required"]'),$heldView.Replace('"Checked","now"','"Checked","later"'),
            $heldView.Replace('"Issuer file"','"Monitor"'),$heldView.Replace('55000','55001'),
            $heldView.Replace('2020-01-03','2020-01-04'),$heldView.Replace('55000','0')) {
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $viewTest=$heldView.Replace('55000','54990')
    Confirm-CoronaPage $ctx $true
    foreach ($sample in $row,$monitor) {
        foreach ($key in 'version','boot','observed','nonce','close') {
            $saved=$sample[$key]
            $sample[$key]=@($saved,'extra')
            Reject-Corona { Confirm-CoronaPage $ctx $true }
            if ($saved -isnot [string]) {
                $sample[$key]=[string]$saved
                Reject-Corona { Confirm-CoronaPage $ctx $true }
            }
            $sample[$key]=$saved
        }
    }
    foreach ($key in 'nonce','boot','blocked','close','observed') {
        $saved=$monitor[$key]
        $monitor[$key]=if ($key -ceq 'blocked') { $false } else { 'bad' }
        Reject-Corona { Confirm-CoronaPage $ctx $true }
        $monitor[$key]=$saved
    }
    foreach ($key in 'due','bound','held','trading','observed') {
        $saved=$row[$key]
        $row[$key]=if ($key -ceq 'due') { $row.close } elseif ($key -ceq 'observed') { $saved-150001 } else { !$saved }
        Reject-Corona { Confirm-CoronaPage $ctx $true }
        $row[$key]=$saved
    }
    foreach ($fault in 'acl','missing','deny','weak') {
        $trace.fault=$fault
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $trace.fault='racing'
    $trace.reads=0
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $trace.fault='bytes'
    Confirm-CoronaPage $ctx $true
    Reject-Corona { Confirm-CoronaHost $ctx $true }
    $trace.fault=''
    foreach ($code in 0,1,55386) {
        $observer.LastTaskResult=$code
        Reject-Corona { Confirm-CoronaHost $ctx $true }
    }
    $observer.LastTaskResult=55125
    $observer.LastRunTime=[datetime]::Now.AddSeconds(-155)
    Reject-Corona { Confirm-CoronaHost $ctx $true }
    $observer.LastRunTime=[datetime]::Now.AddSeconds(-10)
    Confirm-CoronaHost $ctx $true
    $row.nonce=$monitor.nonce='d'*32
    Reject-Corona { Confirm-CoronaHost $ctx $true }
}

function Test-CoronaHealth {
    $ctx=@{boot=$boot58;origin='https://test.ts.net:8444';previous=$true}
    $html58='<html data-corona="58">'
    $row=@{version=1;boot=$boot58;observed=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds();nonce='a'*32
        held=$true;bound=$false;trading=$false;close='2026-09-11';due='2026-09-11'}
    $body='{"version":1,"observed":'+$row.observed+',"nonce":"'+$row.nonce+'"}'
    function Read-RothRetirementRecord { return $row }
    function Read-CoronaResponse($Origin,$Leaf,$Type) {
        if ($Leaf -ceq '/palace.webmanifest') {
            Expect-Corona ($Origin -ceq $ctx.origin -and $Type -ceq 'application/manifest+json')
            return $manifestTest
        }
        if ($Leaf -ceq '/' -and $Type -ceq 'application/json') { return $viewTest }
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
    $ctx.pricing=$true
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.previous=$true
    Confirm-CoronaPage $ctx $true
    $links515='<link href="/palace-180.png"><link href="/palace-32.png"><link href="/palace.webmanifest">'
    $html58='<html data-corona="58" data-reels="515">'+$links515
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.previous=$false
    $refresh='{"version":515,"ttl":100000,"overdue":false,"pending":true}'
    $viewTest=$refresh
    Confirm-CoronaPage $ctx $true
    $full515=$html58
    foreach ($link in '/palace-180.png','/palace-32.png','/palace.webmanifest') {
        $html58=$full515.Replace($link,'')
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $html58=$full515
    foreach ($viewTest in @($refresh.Replace('515','59'),$refresh.Replace('100000','0'),
        $refresh.Replace('100000','150001'),$refresh.Replace('false','true'),'<html>')) {
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $viewTest=$refresh
    $html58='<html data-corona="58" data-reels="515" data-reels="59">'+$links515
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $full519=$full515.Replace('515','519')
    $html58=$full519
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.casino=$true
    $ctx.previous=$true
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $html58=$full515
    Confirm-CoronaPage $ctx $true
    $viewTest=$refresh.Replace('515','519')
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.previous=$false
    $viewTest=$refresh
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $html58=$full519
    Confirm-CoronaPage $ctx $true
    foreach ($bad in $full519.Replace('519','59'),$full519.Replace('/palace-180.png',''),
                      ($full519+' data-reels="515"'),($full519+' data-reels="519"')) {
        $html58=$bad
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $html58=$full519
    $viewTest=$refresh.Replace('false','true')
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $viewTest=$refresh
    $ctx.palace=$true
    $ctx.previous=$true
    $manifest519='{"name":"Aegis Max","short_name":"Aegis Max","start_url":"/","scope":"/","display":"standalone","theme_color":"#020309","background_color":"#020309","icons":[{"src":"/palace-192.png","sizes":"192x192","type":"image/png"},{"src":"/palace-512.png","sizes":"512x512","type":"image/png"}]}'
    $manifest523=$manifest519.Replace('Aegis Max',"Caesar's Palace")
    $manifestTest=$manifest519
    Confirm-CoronaPage $ctx $true
    $manifestTest=$manifest523
    Reject-Corona { Confirm-CoronaPage $ctx $true }
    $ctx.previous=$false
    $title523='<title>Caesar''s Palace</title>'
    $meta523='<meta name="apple-mobile-web-app-title" content="Caesar''s Palace">'
    $full523=$full519.Replace('519','523').Replace('><link href="/palace-180.png"', '><head><link href="/palace-180.png"')+
        $title523+$meta523+'</head><body><svg><title>Logo</title></svg></body></html>'
    $html58=$full523
    Confirm-CoronaPage $ctx $true
    foreach ($bad in $full523.Replace('523','519'),($full523+' DATA-REELS ="523"'),
            $full523.Replace($title523,''),$full523.Replace($meta523,''),
            $full523.Replace($title523,'<title>Aegis Max</title>'),$full523.Replace($meta523,$meta523+$meta523),
            $full523.Replace($title523,$title523+$title523),$full523.Replace('Caesar''s','Caesars'),
            $full523.Replace('<head>',''),$full523.Replace('</head>',''),$full523.Replace('/palace.webmanifest','')) {
        $html58=$bad
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $html58=$full523
    foreach ($manifestTest in $manifest519,'<html>',$manifest523.Replace('short_name','app'),
            $manifest523.Replace('"/"','"/old"'),$manifest523.Replace('standalone','browser'),
            $manifest523.Replace('/palace-192.png','/old.png'),$manifest523.Replace('512x512','192x192')) {
        Reject-Corona { Confirm-CoronaPage $ctx $true }
    }
    $manifestTest=$manifest523
    Confirm-CoronaPage $ctx $true
    Test-CoronaHeldHealth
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
        Expect-Corona ($StepName -ceq 'Verify' -and $paths.Count -eq 11 -and $paths.Contains('retention.mjs'))
        foreach ($leaf in 'worker.ps1','display.mjs') {
            Expect-Corona ($paths[$leaf] -ceq "$base58\original\$leaf")
        }
    }
    Confirm-CoronaHost $Ctx $false
}

function Test-CoronaSupportPins {
    $paths=[ordered]@{}
    $pins=[ordered]@{}
    $null=New-Item -ItemType Directory -Path "$base58\rebuild\aegis_watch"
    foreach ($leaf in 'worker.ps1','display.mjs','service.mjs','store.mjs','pipe.mjs',
            'guest.py','advance.py','collect.py','provider.py','network.mjs') {
        $dir=if ($leaf -ceq 'network.mjs') { 'aegis_watch' } else { 'aegis_roth' }
        $relative="rebuild/$dir/$leaf"
        $paths[$leaf]=[IO.Path]::GetFullPath((Join-Path $base58 $relative))
        [IO.File]::WriteAllText($paths[$leaf],"new-$leaf")
        $pins[$relative]=(Get-FileHash -LiteralPath $paths[$leaf]).Hash
    }
    $manifest=$pins | ConvertTo-Json | ConvertFrom-Json
    function Get-RothSupportFiles { return $paths }
    Assert-CoronaSupportPins $base58 $manifest
    $paths['retention.mjs']="$base58\extra"
    Reject-Corona { Assert-CoronaSupportPins $base58 $manifest }
    $paths.Remove('retention.mjs')
    $network=$paths['network.mjs']
    $paths['network.mjs']=$paths['service.mjs']
    Reject-Corona { Assert-CoronaSupportPins $base58 $manifest }
    $paths['network.mjs']=$network
    [IO.File]::AppendAllText($network,'changed')
    Reject-Corona { Assert-CoronaSupportPins $base58 $manifest }
}

function Test-CoronaWelcome {
    # All input is synthetic. No key generation, DPAPI, real identity or process.
    $welcome=@{fail='';created=0;reads=0;valid=$false}
    $projectionArgs=$project.Arguments
    $dir515="$base58\AegisWelcome"
    $file515="$dir515\vapid.dpapi"
    $fake=[byte[]](0..31)
    $sealed=[byte[]](128..195)
    function Get-AegisProbeIdentity { return @{Local=$base58;LocalSid=$sid58} }
    function Assert-AegisProbeIdentity($Identity,$Sid) {
        Assert-AegisTransport ($Identity.Local -ceq $base58 -and $Sid -ceq $sid58 -and $welcome.fail -ne 'identity')
    }
    function New-AegisPrivateDirectory($Path) {
        Assert-AegisTransport ($Path -ceq $dir515)
        $null=[IO.Directory]::CreateDirectory($Path)
    }
    function Assert-AegisRegular($Path,$Directory) {
        Assert-AegisTransport ($Path -cin 'C:\Users',$dir515,$file515 -and $Directory -eq ($Path -cne $file515) -and
            $welcome.fail -cne "link-$Path")
    }
    function Assert-AegisPrivate($Path) {
        Assert-AegisTransport ($Path -cin $dir515,$file515 -and $welcome.fail -cne "acl-$Path")
    }
    function New-CoronaWelcomeSeal {
        if ($welcome.fail -ceq 'create') { throw 'Synthetic key creation failure' }
        $welcome.created++
        return ,$sealed
    }
    function Unprotect-CoronaWelcomeSeal($Seal) {
        $welcome.reads++
        Assert-AegisTransport (($Seal -join ',') -ceq ($sealed -join ',') -and $welcome.fail -cne 'protection')
        $welcome.buffer=$fake.Clone()
        if ($welcome.fail -ceq 'size') { $welcome.buffer=[byte[]](0..32) }
        if ($welcome.fail -ceq 'zero') { $welcome.buffer=[byte[]]::new(32) }
        return ,$welcome.buffer
    }
    function New-CoronaProcess($Info) {
        $welcome.process=$Info
        $isWeb=$Info.Arguments -ceq $web.Arguments
        Expect-Corona ($isWeb -or $Info.Arguments -ceq $projectionArgs)
        $expected=$isWeb -and $welcome.valid
        Expect-Corona ($Info.EnvironmentVariables.ContainsKey('AEGIS_WELCOME_KEY') -eq $expected)
        if ($expected) {
            Expect-Corona ($Info.EnvironmentVariables['AEGIS_WELCOME_KEY'] -ceq [Convert]::ToBase64String($fake))
        }
        if ($welcome.fail -ceq 'start') { throw 'Synthetic launch failure' }
        return 'started'
    }
    foreach ($welcomeFailure in 'identity','create') {
        $welcome.fail=$welcomeFailure
        Expect-Corona ((Start-CoronaChild $boot58 $false) -ceq 'started')
        Expect-Corona (!(Test-Path -LiteralPath $dir515))
    }
    $welcome.fail=''
    $welcome.valid=$true
    foreach ($pass in 1,2) {
        Expect-Corona ((Start-CoronaChild $boot58 $false) -ceq 'started')
        Expect-Corona (!$welcome.process.EnvironmentVariables.ContainsKey('AEGIS_WELCOME_KEY') -and
            !($welcome.buffer -ne 0) -and $welcome.created -eq 1 -and $welcome.reads -eq $pass)
        Expect-Corona ((Start-CoronaChild $boot58 $true) -ceq 'started' -and $welcome.reads -eq $pass)
    }
    $welcome.fail='start'
    Reject-Corona { Start-CoronaChild $boot58 $false }
    Expect-Corona (!$welcome.process.EnvironmentVariables.ContainsKey('AEGIS_WELCOME_KEY'))
    $welcome.valid=$false
    foreach ($welcomeFailure in "link-$dir515","link-$file515","acl-$dir515","acl-$file515",'protection','size','zero') {
        $welcome.fail=$welcomeFailure
        Expect-Corona ((Start-CoronaChild $boot58 $false) -ceq 'started')
    }
    $welcome.fail=''
    [IO.File]::WriteAllBytes($file515,[byte[]]::new(4097))
    Expect-Corona ((Start-CoronaChild $boot58 $false) -ceq 'started')
    [IO.File]::Delete($file515)
    Expect-Corona ((Start-CoronaChild $boot58 $false) -ceq 'started' -and $welcome.created -eq 1)
}

$null=New-Item -ItemType Directory -Path $base58
try {
    Test-CoronaWelcome
    foreach ($dir in $root58,"$base58\original","$base58\rebuild\aegis_corona","$base58\rebuild\aegis_roth") {
        $null=New-Item -ItemType Directory -Path $dir
    }
    Test-CoronaSupportPins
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
        if ($state58.fault -ceq 'both') { throw 'Both versions failed' }
        if ($state58.fault -ceq 'health' -and !$C.previous) { throw 'Reject new version' }
    }
    $ctx58.previous=$true
    $older=[ordered]@{}
    foreach ($key in $pkg58.assets.Keys) { $older[$key]=$pkg58.assets[$key] }
    $pkg58.assets['revision.txt']=[Text.Encoding]::ASCII.GetBytes('fdfcbaec8467c2f06a731486dbcfddaccf8ec13a')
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
    # Upgrade only the 19-file 5.9 bundle. Keep both rollback directories
    # and the two dispatch files intact through failure, recovery and backout.
    $server515="$base58\rebuild\aegis_corona\server.mjs"
    [IO.File]::WriteAllText($server515,'new-private-server')
    $hashes58['rebuild/aegis_corona/server.mjs']=(Get-FileHash -LiteralPath $server515).Hash
    $extras515=@('palace-32.png','palace-180.png','palace-192.png','palace-512.png',
        'welcome.mjs','welcome-worker.js','enroll.mjs')
    foreach ($extra515 in $extras515) {
        $relative="rebuild/aegis_corona/$extra515"
        $fixture=Join-Path $base58 $relative
        [IO.File]::WriteAllBytes($fixture,([byte[]](137,80,78,71,0,255)+[Text.Encoding]::ASCII.GetBytes($extra515)))
        $hashes58[$relative]=(Get-FileHash -LiteralPath $fixture).Hash
    }
    $pins515=$hashes58|ConvertTo-Json|ConvertFrom-Json
    Reject-Corona { Get-CoronaPayload $base58 $pins515 ('e'*40) }
    $prior515='d65ad37f7072f6930d70a7cf7786870baaedd6e8'
    $pkg515=Get-CoronaPayload $base58 $pins515 $prior515 -Pricing
    Expect-Corona ($pkg515.assets.Count -eq 28 -and $pkg515.assets.Contains('server.mjs'))
    foreach ($extra515 in $extras515) {
        Expect-Corona ($pkg515.assets.Contains($extra515) -and !$pkg58.assets.Contains($extra515))
        $fixture=Join-Path $base58 "rebuild/aegis_corona/$extra515"
        [IO.File]::WriteAllBytes($fixture,[byte[]](137,80,78,71))
        Reject-Corona { Get-CoronaPayload $base58 $pins515 ('e'*40) -Pricing }
        [IO.File]::Delete($fixture)
        Reject-Corona { Get-CoronaPayload $base58 $pins515 ('e'*40) -Pricing }
        [IO.File]::WriteAllBytes($fixture,$pkg515.assets[$extra515])
    }
    [IO.File]::AppendAllText($server515,'mismatch')
    Reject-Corona { Get-CoronaPayload $base58 $pins515 ('e'*40) -Pricing }
    $ctx515=$ctx58.Clone()
    $ctx515.package=$pkg515
    $ctx515.previous=$true
    $ctx515.pricing=$true
    $layout515=Get-CoronaLayout $ctx515
    Expect-Corona ($layout515.prior -ceq [Text.Encoding]::ASCII.GetString($pkg58.assets['revision.txt']) -and
        $layout515.stage -ceq 'corona-515' -and $layout515.save -ceq 'corona-59')
    Reject-Corona { Get-CoronaRecord $ctx515 Rollback prepared }
    Publish-CoronaDirectory $root58 corona-515 $pkg515.assets $sid58
    $stops515=$state58.stops
    [IO.File]::WriteAllBytes("$root58\corona-515\palace-512.png",$pkg515.assets['palace-32.png'])
    Reject-Corona { Switch-CoronaVersion $ctx515 $pkg58.assets $true }
    Expect-Corona ($state58.running -and $state58.stops -eq $stops515)
    [IO.File]::WriteAllBytes("$root58\corona-515\palace-512.png",$pkg515.assets['palace-512.png'])
    $state58.fault='health'
    Reject-Corona { Invoke-CoronaTransition $ctx515 $pkg58.assets Upgrade }
    Expect-Corona ($state58.running -and $ctx515.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $pkg58.assets $sid58
    $state58.fault=''
    $ctx515.transition='Upgrade'
    Set-CoronaPhase $ctx515 prepared
    Stop-CoronaDisplay $ctx515 $true
    [IO.Directory]::Move("$root58\corona","$root58\corona-59")
    $ctx515.Remove('transition')
    Reject-Corona { Invoke-CoronaTransition $ctx58 $older Recover }
    Invoke-CoronaTransition $ctx515 $pkg58.assets Recover
    Assert-CoronaDirectory "$root58\corona" $pkg58.assets $sid58
    Invoke-CoronaTransition $ctx515 $pkg58.assets Upgrade
    Assert-CoronaDirectory "$root58\corona" $pkg515.assets $sid58
    Assert-CoronaDirectory "$root58\corona-59" $pkg58.assets $sid58

    # 5.19 keeps all 27 assets. Only presentation bytes may change.
    $null=New-Item -ItemType Directory -Path "$base58\previous"
    foreach ($leaf in Get-CoronaAssets -Pricing) {
        $assetPath=Join-Path $base58 "rebuild/aegis_corona/$leaf"
        $oldPath=Join-Path $base58 "previous/$leaf"
        [IO.File]::WriteAllBytes($assetPath,$pkg515.assets[$leaf])
        [IO.File]::WriteAllBytes($oldPath,$pkg515.assets[$leaf])
        $hashes58["previous/$leaf"]=(Get-FileHash -LiteralPath $oldPath).Hash
    }
    $ctx519=$ctx515.Clone()
    $ctx519.casino=$true
    $ctx519.previous=$true
    $layout519=Get-CoronaLayout $ctx519
    Expect-Corona ($layout519.prior -ceq $prior515 -and $layout519.save -ceq 'corona-515' -and
        $layout519.stage -ceq 'corona-519')
    Reject-Corona { Get-CoronaLayout @{casino=$true;pricing=$false} }
    $pins519=$hashes58|ConvertTo-Json|ConvertFrom-Json
    Reject-Corona { Get-CoronaPrevious $ctx519 $pins519 }
    foreach ($leaf in 'face.mjs','reels.mjs','palace-180.png') {
        $relative="rebuild/aegis_corona/$leaf"
        $assetPath=Join-Path $base58 $relative
        [IO.File]::AppendAllText($assetPath,'-519')
        $pins519.$relative=(Get-FileHash -LiteralPath $assetPath).Hash
    }
    $prior519='c6e4f27414f18ce0ad27278e4428474e695deb89'
    $pkg519=Get-CoronaPayload $base58 $pins519 $prior519 -Pricing
    $ctx519.package=$pkg519
    $old519=Get-CoronaPrevious $ctx519 $pins519
    Assert-CoronaDirectory "$root58\corona" $old519 $sid58
    Assert-CoronaVersionFolders $ctx519 $old519
    foreach ($leaf in 'server.mjs','run.ps1','welcome.mjs','welcome-worker.js','enroll.mjs','projection.py') {
        $relative="previous/$leaf"
        $oldPath=Join-Path $base58 $relative
        [IO.File]::AppendAllText($oldPath,'-changed')
        Reject-Corona { Get-CoronaPrevious $ctx519 $pins519 }
        $pins519.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
        Reject-Corona { Get-CoronaPrevious $ctx519 $pins519 }
        [IO.File]::WriteAllBytes($oldPath,$old519[$leaf])
        $pins519.$relative=$hashes58[$relative]
    }
    $stops519=$state58.stops
    Publish-CoronaDirectory $root58 corona-519 $pkg519.assets $sid58
    [IO.File]::WriteAllText("$root58\corona-519\enroll.mjs",'changed')
    Reject-Corona { Assert-CoronaVersionFolders $ctx519 $old519 }
    Reject-Corona { Switch-CoronaVersion $ctx519 $old519 $true }
    Expect-Corona ($state58.running -and $state58.stops -eq $stops519)
    [IO.File]::WriteAllBytes("$root58\corona-519\enroll.mjs",$pkg519.assets['enroll.mjs'])
    Assert-CoronaVersionFolders $ctx519 $old519
    $state58.fault='health'
    Reject-Corona { Invoke-CoronaTransition $ctx519 $old519 Upgrade }
    Expect-Corona ($state58.running -and $ctx519.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $old519 $sid58
    $state58.fault=''
    $ctx519.transition='Upgrade'
    Set-CoronaPhase $ctx519 prepared
    Reject-Corona { Assert-CoronaVersionFolders $ctx519 $old519 }
    Stop-CoronaDisplay $ctx519 $true
    [IO.Directory]::Move("$root58\corona","$root58\corona-515")
    $ctx519.Remove('transition')
    Reject-Corona { Invoke-CoronaTransition $ctx515 $pkg58.assets Recover }
    Invoke-CoronaTransition $ctx519 $old519 Recover
    Assert-CoronaDirectory "$root58\corona" $old519 $sid58
    Invoke-CoronaTransition $ctx519 $old519 Upgrade
    Expect-Corona ($state58.running -and !$ctx519.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $pkg519.assets $sid58
    Assert-CoronaVersionFolders $ctx519 $old519
    [IO.File]::WriteAllText("$root58\corona-515\palace-512.png",'wrong revision')
    Reject-Corona { Assert-CoronaVersionFolders $ctx519 $old519 }
    [IO.File]::WriteAllBytes("$root58\corona-515\palace-512.png",$old519['palace-512.png'])

    # A Palace transition may change the manifest producer, face and two style sheets only.
    $ctx523=$ctx519.Clone()
    $ctx523.palace=$true
    $ctx523.previous=$true
    $layout523=Get-CoronaLayout $ctx523
    Expect-Corona ($layout523.prior -ceq $prior519 -and $layout523.save -ceq 'corona-519' -and
        $layout523.stage -ceq 'corona-523')
    Reject-Corona { Get-CoronaLayout @{palace=$true;pricing=$true;casino=$false} }
    Reject-Corona { Get-CoronaLayout @{palace=$true;pricing=$false;casino=$true} }
    $pins523=$pins519|ConvertTo-Json|ConvertFrom-Json
    foreach ($leaf in Get-CoronaAssets -Pricing) {
        $relative="previous/$leaf"
        $oldPath=Join-Path $base58 $relative
        [IO.File]::WriteAllBytes($oldPath,$pkg519.assets[$leaf])
        $pins523.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
    }
    foreach ($leaf in 'face.mjs','serve.mjs','face.css','reels.css') {
        $relative="rebuild/aegis_corona/$leaf"
        $assetPath=Join-Path $base58 $relative
        [IO.File]::AppendAllText($assetPath,'-523')
        $pins523.$relative=(Get-FileHash -LiteralPath $assetPath).Hash
    }
    $prior523='5b87343a4140cf7bc4ba6017d6c7e222ab1556f5'
    $pkg523=Get-CoronaPayload $base58 $pins523 $prior523 -Pricing
    $ctx523.package=$pkg523
    $old523=Get-CoronaPrevious $ctx523 $pins523
    foreach ($leaf in 'face.mjs','serve.mjs','server.mjs','run.ps1','palace-180.png','reels.mjs','welcome-worker.js') {
        $relative="previous/$leaf"
        $oldPath=Join-Path $base58 $relative
        if ($leaf -cin 'face.mjs','serve.mjs') { [IO.File]::WriteAllBytes($oldPath,$pkg523.assets[$leaf]) }
        else { [IO.File]::AppendAllText($oldPath,'-changed') }
        $pins523.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
        Reject-Corona { Get-CoronaPrevious $ctx523 $pins523 }
        [IO.File]::WriteAllBytes($oldPath,$old523[$leaf])
        $pins523.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
    }
    Assert-CoronaDirectory "$root58\corona" $old523 $sid58
    Assert-CoronaVersionFolders $ctx523 $old523
    Publish-CoronaDirectory $root58 corona-523 $pkg523.assets $sid58
    $stops523=$state58.stops
    [IO.File]::AppendAllText("$root58\corona-523\serve.mjs",'-tamper')
    Reject-Corona { Assert-CoronaVersionFolders $ctx523 $old523 }
    Reject-Corona { Switch-CoronaVersion $ctx523 $old523 $true }
    Expect-Corona ($state58.running -and $state58.stops -eq $stops523)
    [IO.File]::WriteAllBytes("$root58\corona-523\serve.mjs",$pkg523.assets['serve.mjs'])
    $state58.fault='health'
    Reject-Corona { Invoke-CoronaTransition $ctx523 $old523 Upgrade }
    Expect-Corona ($state58.running -and $ctx523.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $pkg519.assets $sid58
    $state58.fault=''
    $ctx523.transition='Upgrade'
    Set-CoronaPhase $ctx523 prepared
    Stop-CoronaDisplay $ctx523 $true
    [IO.Directory]::Move("$root58\corona","$root58\corona-519")
    [IO.Directory]::Move("$root58\corona-523","$root58\corona")
    $ctx523.Remove('transition')
    Reject-Corona { Invoke-CoronaTransition $ctx519 $old519 Recover }
    Invoke-CoronaTransition $ctx523 $old523 Recover
    Assert-CoronaDirectory "$root58\corona" $pkg519.assets $sid58
    Assert-CoronaVersionFolders $ctx523 $old523
    Invoke-CoronaTransition $ctx523 $old523 Upgrade
    Expect-Corona ($state58.running -and !$ctx523.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $pkg523.assets $sid58
    Assert-CoronaVersionFolders $ctx523 $old523
    Assert-CoronaDirectory "$root58\corona-515" $pkg515.assets $sid58
    Assert-CoronaDispatch $ctx523 $pkg519.new

    # 5.39 preserves the 5.23 name, all assets except the three rendering files, and every earlier rollback.
    $ctx539=$ctx523.Clone()
    $ctx539.overdue=$true
    $ctx539.previous=$true
    $layout539=Get-CoronaLayout $ctx539
    Expect-Corona ($layout539.prior -ceq $prior523 -and $layout539.save -ceq 'corona-523' -and
        $layout539.stage -ceq 'corona-539')
    foreach ($flag in 'pricing','casino','palace') {
        $bad539=$ctx539.Clone()
        $bad539[$flag]=$false
        Reject-Corona { Get-CoronaLayout $bad539 }
    }
    $pins539=$pins523|ConvertTo-Json|ConvertFrom-Json
    foreach ($leaf in Get-CoronaAssets -Pricing) {
        $relative="previous/$leaf"
        $oldPath=Join-Path $base58 $relative
        [IO.File]::WriteAllBytes($oldPath,$pkg523.assets[$leaf])
        $pins539.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
    }
    $changed539='face.mjs','face.css','corona.mjs'
    foreach ($leaf in $changed539) {
        $relative="rebuild/aegis_corona/$leaf"
        $assetPath=Join-Path $base58 $relative
        [IO.File]::AppendAllText($assetPath,'-539')
        $pins539.$relative=(Get-FileHash -LiteralPath $assetPath).Hash
    }
    $pkg539=Get-CoronaPayload $base58 $pins539 ('e'*40) -Pricing
    $ctx539.package=$pkg539
    $old539=Get-CoronaPrevious $ctx539 $pins539
    Assert-CoronaDirectory "$root58\corona" $old539 $sid58
    foreach ($leaf in Get-CoronaAssets -Pricing) {
        $relative="previous/$leaf"
        $oldPath=Join-Path $base58 $relative
        if ($leaf -cin $changed539) { [IO.File]::WriteAllBytes($oldPath,$pkg539.assets[$leaf]) }
        else { [IO.File]::AppendAllText($oldPath,'-changed') }
        $pins539.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
        Reject-Corona { Get-CoronaPrevious $ctx539 $pins539 }
        [IO.File]::WriteAllBytes($oldPath,$old539[$leaf])
        $pins539.$relative=(Get-FileHash -LiteralPath $oldPath).Hash
    }
    Assert-CoronaVersionFolders $ctx539 $old539
    Publish-CoronaDirectory $root58 corona-539 $pkg539.assets $sid58
    $stops539=$state58.stops
    [IO.File]::AppendAllText("$root58\corona-539\face.mjs",'-tamper')
    Reject-Corona { Switch-CoronaVersion $ctx539 $old539 $true }
    Expect-Corona ($state58.running -and $state58.stops -eq $stops539)
    [IO.File]::WriteAllBytes("$root58\corona-539\face.mjs",$pkg539.assets['face.mjs'])
    $state58.fault='health'
    Reject-Corona { Invoke-CoronaTransition $ctx539 $old539 Upgrade }
    Expect-Corona ($state58.running -and $ctx539.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaDirectory "$root58\corona" $pkg523.assets $sid58
    $state58.fault='both'
    $attempts=$state58.starts
    Reject-Corona { Invoke-CoronaTransition $ctx539 $old539 Upgrade }
    Expect-Corona (!$state58.running -and $state58.starts -eq ($attempts+2) -and
        (Read-CoronaRecord $ctx539).action -ceq 'Upgrade')
    Assert-CoronaDirectory "$root58\corona" $pkg523.assets $sid58
    Assert-CoronaDirectory "$root58\corona-539" $pkg539.assets $sid58
    Reject-Corona { Invoke-CoronaTransition $ctx539 $old539 Recover }
    Expect-Corona (!$state58.running -and (Test-Path -LiteralPath $journal))
    $state58.fault=''
    Invoke-CoronaTransition $ctx539 $old539 Recover
    Expect-Corona ($state58.running -and $ctx539.previous -and !(Test-Path -LiteralPath $journal))
    Assert-CoronaVersionFolders $ctx539 $old539
    $ctx539.transition='Upgrade'
    Set-CoronaPhase $ctx539 prepared
    Stop-CoronaDisplay $ctx539 $true
    [IO.Directory]::Move("$root58\corona","$root58\corona-523")
    [IO.Directory]::Move("$root58\corona-539","$root58\corona")
    $ctx539.Remove('transition')
    Reject-Corona { Invoke-CoronaTransition $ctx523 $old523 Recover }
    Invoke-CoronaTransition $ctx539 $old539 Recover
    Assert-CoronaDirectory "$root58\corona" $pkg523.assets $sid58
    Invoke-CoronaTransition $ctx539 $old539 Upgrade
    Assert-CoronaVersionFolders $ctx539 $old539
    Assert-CoronaDirectory "$root58\corona" $pkg539.assets $sid58
    Assert-CoronaDirectory "$root58\corona-519" $pkg519.assets $sid58
    Assert-CoronaDispatch $ctx539 $pkg523.new
    Invoke-CoronaTransition $ctx539 $old539 Backout
    Assert-CoronaVersionFolders $ctx539 $old539
    Assert-CoronaDirectory "$root58\corona" $pkg523.assets $sid58
    Assert-CoronaVersionFolders $ctx523 $old523
    Invoke-CoronaTransition $ctx523 $old523 Backout
    Assert-CoronaVersionFolders $ctx523 $old523
    Assert-CoronaDirectory "$root58\corona" $pkg519.assets $sid58
    Assert-CoronaVersionFolders $ctx519 $old519

    Invoke-CoronaTransition $ctx519 $old519 Backout
    Assert-CoronaVersionFolders $ctx519 $old519
    Assert-CoronaDirectory "$root58\corona" $pkg515.assets $sid58
    Assert-CoronaDirectory "$root58\corona-59" $pkg58.assets $sid58
    Assert-CoronaDispatch $ctx519 $pkg515.new
    Invoke-CoronaTransition $ctx515 $pkg58.assets Backout
    Assert-CoronaDirectory "$root58\corona" $pkg58.assets $sid58
    Assert-CoronaDirectory "$root58\corona-515" $pkg515.assets $sid58
    Assert-CoronaDirectory "$root58\corona-58" $older $sid58
    Assert-CoronaDirectory "$root58\corona-rollback" $pkg58.old $sid58
    Assert-CoronaDispatch $ctx515 $pkg58.new
} finally {
    $absolute=[IO.Path]::GetFullPath((Resolve-Path -LiteralPath $base58).ProviderPath)
    Expect-Corona ($absolute -ceq $base58 -and [IO.Path]::GetFileName($absolute) -cmatch '\Acorona-[a-f0-9]{32}\z')
    Assert-AegisRegular $absolute $true
    Remove-Item -LiteralPath $absolute -Recurse -Force
}
Write-Output 'PASS held display permission boundary, isolated welcome, identity, command falsifier, health, staging, interruption and rollback'
