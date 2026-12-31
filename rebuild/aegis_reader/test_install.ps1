#requires -Version 5.1
# Synthetic identities, task definitions and bytes. No installed paths, account
# access, provider, credential store, network or scheduler calls.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\task.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-Reader([bool]$Condition) {
    if (!$Condition) { throw "Reader regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Reader([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$now59=1800000000000
$ctx59=@{sid='S-1-5-21-11-22-33-1002';run='1'*32;build='a'*40;support='b'*40;engine='c'*64;
    market='d'*64;boot=$now59-300000;issued=$now59-90000;failure=0;phase='';files=[ordered]@{}}
Assert-RothReaderPins $ctx59.build $ctx59.support $ctx59.engine Install
Reject-Reader { Assert-RothReaderPins $ctx59.build $ctx59.support $ctx59.engine Enable }
Reject-Reader { Assert-RothReaderPins ($ctx59.build+' ') $ctx59.support $ctx59.engine Install }
Reject-Reader { Assert-RothReaderWindow opening ('2'*32) $ctx59 $now59 }
Reject-Reader { Assert-RothReaderWindow opening $ctx59.run $ctx59 ($now59+30001) }
Reject-Reader { Assert-RothReaderWindow opening $ctx59.run $ctx59 ($now59-90001) }
Assert-RothReaderWindow opening $ctx59.run $ctx59 $now59
Assert-RothReaderWindow session $ctx59.run $ctx59 ($now59+86400000)
$intent=[pscustomobject]@{run=$ctx59.run;sid=$ctx59.sid;market=$ctx59.market;account_number='000000'}
Assert-RothReaderInput $intent $ctx59
foreach ($k in 'run','sid','market','account_number') {
    $saved=$intent.$k
    $intent.$k=$saved+'!'
    Reject-Reader { Assert-RothReaderInput $intent $ctx59 }
    $intent.$k=$saved
}
$info=Get-RothReaderStartInfo
Expect-Reader (!$info.UseShellExecute -and $info.CreateNoWindow -and $info.RedirectStandardInput -and
    $info.RedirectStandardOutput -and $info.RedirectStandardError -and $info.EnvironmentVariables.Count -eq 2 -and
    $info.EnvironmentVariables['WSL_UTF8'] -ceq '1' -and $info.EnvironmentVariables['SystemRoot'] -ceq 'C:\Windows' -and
    $info.FileName -ceq 'C:\Program Files\nodejs\node.exe' -and
    $info.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth59\reader.mjs"')

$opening59='{"version":1,"held":true,"trading":false,"bound":false,"mode":"opening","identity":true,"result":"illustrated"}'
$session59='{"version":1,"held":true,"trading":false,"bound":false,"mode":"session","identity":false,"result":"unavailable"}'
$null=ConvertFrom-RothReaderOutput $opening59 opening
$null=ConvertFrom-RothReaderOutput $session59 session
$null=ConvertFrom-RothReaderOutput ($session59.Replace('unavailable','available').Replace('identity":false','identity":true')) session
Reject-Reader { ConvertFrom-RothReaderOutput $opening59 session }
foreach ($bad in @($opening59.Replace('true','false'),$opening59.Replace('false','true'),
    $opening59.Replace('identity":true','identity":false'),$opening59.Replace('1,','1,"cash":1,'),
    $opening59.Replace('1,','1,"held":false,'),$opening59.Replace('illustrated','available'))) {
    Reject-Reader { ConvertFrom-RothReaderOutput $bad opening }
}
Reject-Reader { ConvertFrom-RothReaderOutput ($session59.Replace('unavailable','available')) session }
$receipt59=[ordered]@{run=$ctx59.run;boot=$ctx59.boot;observed=$now59;sha256='f'*64;report=($opening59|ConvertFrom-Json)}
function Read-SyntheticReceipt {
    return ConvertFrom-RothReaderReceipt ($receipt59|ConvertTo-Json -Depth 4 -Compress) $ctx59 opening ($now59-10000) $now59 ('f'*64)
}
Expect-Reader ((Read-SyntheticReceipt) -ceq 'illustrated')
$receipt59.sha256='e'*64
Reject-Reader { Read-SyntheticReceipt }
$receipt59.sha256='f'*64
foreach ($key in 'observed','boot','run') {
    $saved=$receipt59[$key]
    $receipt59[$key]=if ($key -eq 'run') { '2'*32 } else { $saved-20000 }
    Reject-Reader { Read-SyntheticReceipt }
    $receipt59[$key]=$saved
}
$receipt59.report.result='blocked'
Expect-Reader ((Read-SyntheticReceipt) -ceq 'blocked')
$receipt59.report.identity=$false
Reject-Reader { Read-SyntheticReceipt }

$fake=[pscustomobject]@{}
$fake | Add-Member ScriptMethod NewTask {
    Expect-Reader ($args[0] -eq 0)
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create {
        Expect-Reader ($args[0] -eq 0)
        $this.Count++
        return $this.Entry
    }
    $actions | Add-Member ScriptMethod Item { Expect-Reader ($args[0] -eq 1); return $this.Entry }
    $triggers=[pscustomobject]@{Count=0;Entries=@()}
    $triggers | Add-Member ScriptMethod Create {
        $entry=[pscustomobject]@{Type=$args[0];Enabled=$true;StartBoundary='';EndBoundary='';ExecutionTimeLimit=''
            Delay='';RandomDelay='';Repetition=@{Duration='';StopAtDurationEnd=$false;Interval=''}}
        $this.Count++
        $this.Entries+=$entry
        return $entry
    }
    $triggers | Add-Member ScriptMethod Item { return $this.Entries[$args[0]-1] }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=$triggers;Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
Reject-Reader { Get-RothReaderArgs $ctx59 'opening -mode sell' }
foreach ($kind59 in 'session','opening') {
    $d=New-RothReaderDefinition $fake $ctx59 $kind59
    Assert-RothReaderDefinition $d $ctx59 $kind59 $false
    $args59='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth59\worker.ps1" -ReaderMode '+$kind59+' -ReaderRun '+$ctx59.run
    Expect-Reader ($d.Actions.Entry.Arguments -ceq $args59)
    $mutations=@(
        { $d.Settings.Enabled=$true }, { $d.Settings.MultipleInstances=1 }, { $d.Settings.RestartCount=1 },
        { $d.Settings.ExecutionTimeLimit='PT0S' }, { $d.Principal.LogonType=2 }, { $d.Principal.RunLevel=1 },
        { $d.Principal.UserId+='9' }, { $d.Actions.Entry.Arguments+=' -x' }, { $d.Actions.Count++ },
        { $d.Actions.Entry.Path='other.exe' }, { $d.Actions.Entry.WorkingDirectory+='x' },
        { $d.RegistrationInfo.Description+='x' }, { $d.Triggers.Count++ }
    )
    if ($kind59 -ceq 'session') {
        Expect-Reader ($d.Triggers.Count -eq 2 -and $d.Triggers.Entries[0].Type -eq 8 -and
            $d.Triggers.Entries[1].Repetition.Interval -ceq 'PT5M')
        $mutations+=@(
            { $d.Triggers.Entries[0].Type=1 }, { $d.Triggers.Entries[1].Enabled=$false },
            { $d.Triggers.Entries[1].Repetition.Interval='PT1M' }, { $d.Triggers.Entries[0].Delay='PT1M' },
            { $d.Triggers.Entries[1].Repetition.Duration='PT1H' },
            { $d.Actions.Entry.Arguments=$d.Actions.Entry.Arguments.Replace('session','opening') }
        )
    } else { Expect-Reader ($d.Triggers.Count -eq 0) }
    foreach ($mutation in $mutations) {
        $d=New-RothReaderDefinition $fake $ctx59 $kind59
        & $mutation
        Reject-Reader { Assert-RothReaderDefinition $d $ctx59 $kind59 $false }
    }
}

function Test-ReaderOneTime($Fault) {
    $tracker=@{runs=0;deleted=0;fault=$Fault}
    $name=Get-RothReaderName opening
    $task59=[pscustomobject]@{Name=$name;Path='\'+$name;Definition=(New-RothReaderDefinition $fake $ctx59 opening)
        LastRunTime=[datetime]::MinValue;LastTaskResult=0}
    $task59 | Add-Member ScriptProperty Enabled { return $this.Definition.Settings.Enabled } {
        $this.Definition.Settings.Enabled=[bool]$args[0]
    }
    $task59 | Add-Member ScriptProperty State { if ($this.Enabled) { return 3 }; return 1 }
    $task59 | Add-Member ScriptMethod GetInstances { return @{Count=[int]($tracker.runs -and $tracker.fault -ceq 'active')} }
    $task59 | Add-Member ScriptMethod Run {
        $tracker.runs++
        $this.LastRunTime=[datetime]::Now
        if ($tracker.fault -ceq 'failed') { $this.LastTaskResult=59 }
        if ($tracker.fault -ceq 'stale') { $this.LastRunTime=[datetime]::Now.AddHours(-1) }
    }
    $folder59=[pscustomobject]@{}
    $folder59 | Add-Member ScriptMethod GetTask { return $task59 }
    $folder59 | Add-Member ScriptMethod DeleteTask {
        Expect-Reader (!$task59.Enabled -and $args[0] -ceq $task59.Name -and $args[1] -eq 0)
        $tracker.deleted++
    }
    $folder59 | Add-Member ScriptMethod GetTasks { if (!$tracker.deleted) { return $task59 } }
    function Get-LocalUser { return $ctx59.sid }
    function Assert-AegisServiceUser {}
    function Start-Sleep {}
    if ($Fault) { Reject-Reader { Invoke-RothReaderOpening $folder59 $ctx59 } }
    else { $null=Invoke-RothReaderOpening $folder59 $ctx59 }
    Expect-Reader (!$task59.Enabled -and $tracker.runs -eq 1 -and $tracker.deleted -eq [int]($Fault -notin 'active','stale'))
}
foreach ($fault59 in '','failed','stale','active') { Test-ReaderOneTime $fault59 }

function Test-ReaderRegistration($Collision) {
    $calls=@{jobs=@{};prompts=0}
    $fakeFolder=[pscustomobject]@{}
    $fakeFolder | Add-Member ScriptMethod GetTasks {
        if ($Collision) { return @{Name='Aegis 5.10 Roth Opening'} }
        return $calls.jobs.Values
    }
    $fakeFolder | Add-Member ScriptMethod GetTask { return $calls.jobs[$args[0]] }
    $fakeFolder | Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Reader ($args[2] -eq 50 -and $args[3] -ceq "$env:COMPUTERNAME\AegisSvc" -and
            $args[4] -ceq 'synthetic' -and $args[5] -eq 1 -and $args[6] -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
        $item=[pscustomobject]@{Name=$args[0];Path='\'+$args[0];Definition=$args[1];Enabled=$false;State=1}
        $item | Add-Member ScriptMethod GetInstances { return @{Count=0} }
        $calls.jobs.Add($args[0],$item)
    }
    function Get-LocalUser { return $ctx59.sid }
    function Assert-AegisServiceUser {}
    function Get-Credential($UserName,$Message) {
        $calls.prompts++
        $fakeSecret=ConvertTo-SecureString 'synthetic' -AsPlainText -Force
        return [Management.Automation.PSCredential]::new($UserName,$fakeSecret)
    }
    if ($Collision) { Reject-Reader { Register-RothReaderJobs $fake $fakeFolder $ctx59 } }
    else { Register-RothReaderJobs $fake $fakeFolder $ctx59 }
    Expect-Reader ($calls.prompts -eq 1 -and $calls.jobs.Count -eq $(if ($Collision) { 0 } else { 2 }))
}
Test-ReaderRegistration $false
Test-ReaderRegistration $true

function Test-ReaderEmergencyDisable {
    $check=$ctx59.Clone()
    $name=Get-RothReaderName session
    $task=[pscustomobject]@{Path='\'+$name;Definition=(New-RothReaderDefinition $fake $check session)}
    $task | Add-Member ScriptProperty Enabled { return $this.Definition.Settings.Enabled } {
        $this.Definition.Settings.Enabled=[bool]$args[0]
    }
    $task.Enabled=$true
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTask { Expect-Reader ($args[0] -ceq $name); return $task }
    function Read-RothReaderRelease { throw 'Synthetic damaged package' }
    Reject-Reader { Disable-RothReaderPinnedTask $folder $check ($ctx59.sid+'9') $ctx59.run }
    Reject-Reader { Disable-RothReaderPinnedTask $folder $check $ctx59.sid ('2'*32) }
    $task.Definition.Actions.Entry.Arguments+=' -x'
    Reject-Reader { Disable-RothReaderPinnedTask $folder $check $ctx59.sid $ctx59.run }
    Expect-Reader $task.Enabled
    $task.Definition.Actions.Entry.Arguments=Get-RothReaderArgs $ctx59 session
    $null=Disable-RothReaderPinnedTask $folder $check $ctx59.sid $ctx59.run
    Expect-Reader (!$task.Enabled)
}
Test-ReaderEmergencyDisable

Expect-Reader (((Get-RothReaderFiles) -join ',') -ceq ('worker.ps1,protected.ps1,reader.mjs,runner.mjs,entry.py,'+
    'observer.py,projection.py,sizing.py,guard.py,opening.py,session.py,store.mjs,pipe.mjs,guest.py,bells.mjs,calendar.json'))

function Test-ReaderPackage($Base) {
    $sim59=@{fault='';sessionAttempts=0;stops=0}
    function Get-RothReaderFiles { return 'worker.ps1','install.ps1','task.ps1' }
    function New-RothReaderBinding { return ,([Text.Encoding]::ASCII.GetBytes('synthetic')) }
    function New-AegisQualificationFolder {
        Expect-Reader ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $Base)
        $null=New-Item -ItemType Directory -Path $qualificationRoot
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        Expect-Reader ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $Base)
        [IO.File]::WriteAllBytes((Join-Path $qualificationRoot $Leaf),$Bytes)
    }
    function Get-Acl($LiteralPath) {
        $acl=[Security.AccessControl.DirectorySecurity]::new()
        $admin=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
        $reader=[Security.Principal.SecurityIdentifier]::new($ctx59.sid)
        $acl.SetOwner($admin)
        $acl.SetAccessRuleProtection(($sim59.fault -ne 'inherited'),$false)
        foreach ($id in $admin,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
        }
        $rights='ReadAndExecute'
        if ($LiteralPath.EndsWith('binding.bin')) {
            if ($sim59.fault -ceq 'owner') { $acl.SetOwner($reader) }
            if ($sim59.fault -ceq 'write') { $rights='Modify' }
            if ($sim59.fault -ceq 'unreadable') { $rights='ListDirectory' }
        }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,$rights,'Allow'))
        return $acl
    }
    $ctx59.parent=$Base
    $ctx59.root=Join-Path $Base 'fixture'
    $ctx59.files=Get-RothReaderSources
    Publish-RothReaderPackage $ctx59 (New-RothReaderBinding $ctx59)
    $root=$ctx59.root
    $null=Confirm-RothReaderPackage $root $ctx59 $false
    Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $true }
    New-RothOpeningClaim $Base
    Reject-Reader { New-RothOpeningClaim $Base }
    # Falsifier. The same second attempt is accepted without the exclusive claim.
    Reject-Reader {
        function New-RothOpeningClaim {}
        Reject-Reader { New-RothOpeningClaim $Base }
    }
    foreach ($fault in 'owner','inherited','write','unreadable') {
        $sim59.fault=$fault
        Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $false }
    }
    $sim59.fault=''
    [IO.File]::WriteAllText("$root\HOLD",'OPEN')
    Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $false }
    [IO.File]::WriteAllText("$root\HOLD",'HELD')
    [IO.File]::WriteAllText("$root\binding.bin",'different')
    Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $false }
    [IO.File]::WriteAllText("$root\binding.bin",'synthetic')
    [IO.File]::WriteAllText("$root\extra",'unknown')
    Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $false }
    [IO.File]::Delete("$root\extra")
    $null=Confirm-RothReaderPackage $root $ctx59 $false

    function Register-RothReaderJobs {}
    function Publish-RothReaderPackage {}
    function Invoke-RothReaderOpening { return [datetime]::Now }
    function Read-RothReaderReceipt($Check,$Kind,$Stamp) {
        if ($Kind -ceq 'opening') {
            if ($sim59.fault -ceq 'identity') { throw 'No verified identity' }
            return 'blocked'
        }
        if ($sim59.fault -ceq 'unverified') { throw 'Interrupted before first session proof' }
        return 'unavailable'
    }
    function Confirm-RothReaderHost {}
    function Enable-RothReaderSession($Folder,$Check) {
        $null=Confirm-RothReaderPackage $Check.root $Check $true
        $sim59.sessionAttempts++
        if ($sim59.fault -ceq 'session') { throw 'Session failed' }
    }
    function Disable-RothReaderJob { $sim59.stops++ }
    function Assert-RothReaderAbsent {}
    function Get-RothReaderJob { return @{Enabled=$true} }
    & {
        $attempts=@{registrations=0;prompts=0}
        function New-RothReaderBinding { $attempts.prompts++; throw 'Cancelled account prompt' }
        function Register-RothReaderJobs { $attempts.registrations++ }
        Reject-Reader { Install-RothReader $null $null $ctx59 }
        Expect-Reader ($attempts.prompts -eq 1 -and $attempts.registrations -eq 0 -and $ctx59.phase -ceq 'account confirmation')
    }
    $sim59.fault='identity'
    Reject-Reader { Install-RothReader $null $null $ctx59 }
    $sim59.fault='unverified'
    Reject-Reader { Install-RothReader $null $null $ctx59 }
    Expect-Reader ($sim59.sessionAttempts -eq 0 -and !(Test-Path -LiteralPath "$root\session-only.txt"))
    $sim59.fault='session'
    Reject-Reader { Install-RothReader $null $null $ctx59 }
    Expect-Reader ($sim59.sessionAttempts -eq 1 -and $sim59.stops -eq 1)
    [IO.File]::Delete("$root\session-only.txt")
    $sim59.fault=''
    $result=Install-RothReader $null $null $ctx59
    Expect-Reader ($result.scheduled -and $result.session -ceq 'unavailable' -and $result.opening -ceq 'blocked')
    Reject-Reader { Confirm-RothReaderPackage $root $ctx59 $false }
}

function Test-ReaderPromotion($Base) {
    $service59=Join-Path $Base 'service'
    $private59=Join-Path $Base 'private'
    $null=New-Item -ItemType Directory -Path $service59,$private59
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    $state=@{fault='';calls=0;summary=0;frame=''}
    $context=@{tag=$ctx59.run;service=$service59;private=$private59;market="$Base\protected.fixture";base=$Base;engine='running'
        release=@{sid=$ctx59.sid;run=$ctx59.run;issued=$now;market=''}}
    $input59=@{mode='session';boot=$now-300000}
    [IO.File]::WriteAllText($context.market,'fixture')
    $context.release.market=(Get-FileHash -LiteralPath $context.market).Hash
    [IO.File]::WriteAllText("$service59\writer.lock",'')
    [IO.File]::WriteAllText("$service59\session.json",'previous')
    $tip=[ordered]@{close='2026-12-30';source='seed';lineage='f'*64;shared_sha256='b'*64;held=$true;trading=$false}
    $current=[ordered]@{source='seed';result=@{close=$tip.close;next='2026-12-31';lineage=$tip.lineage;shared_sha256=$tip.shared_sha256
        recovery_hold=$true;trading_enabled=$false;books=63;voters=60;target=0.5;deadline=$now+3600000}}
    $status=[ordered]@{close=$tip.close;due=$tip.close;source='seed';boot=$input59.boot;observed=$now
        held=$true;bound=$false;trading=$false;target=0.5;books=63;voters=60}
    foreach ($leaf in 'current','published','status') {
        $data=switch ($leaf) { current {$current} published {$tip} status {$status} }
        [IO.File]::WriteAllText("$service59\$leaf.json",($data|ConvertTo-Json -Compress))
    }
    function Assert-AegisPrivate {}
    # Even while the old file is open the publisher can write and replace it.
    foreach ($leaf in 'status','current','published') {
        $path="$service59\$leaf.json"
        $stream=Open-RothReaderData $path
        try {
            [IO.File]::Open($path,'Open','Write','ReadWrite').Dispose()
            [IO.File]::Copy($path,"$service59\replacement.tmp")
            [IO.File]::Replace("$service59\replacement.tmp",$path,[NullString]::Value)
        } finally { $stream.Dispose() }
    }
    function Assert-RothReaderText {
        if ($state.fault -eq 'hold') { throw 'Changed hold' }
        if ($state.fault -eq 'changed') { [IO.File]::AppendAllText("$service59\current.json",' ') }
    }
    function Test-RothSupportEngine {
        if ($state.fault -eq 'engine') { return @{run='different'} }
        return @{run='running'}
    }
    function Write-AegisLocal($Path,$Record) {
        $published="$service59\$($Record.report.mode).json"
        Expect-Reader ((Get-FileHash -LiteralPath $published).Hash -ieq $Record.sha256 -and
            [IO.File]::ReadAllText($published) -ceq $state.frame)
        if ($state.fault -eq 'receipt') { throw 'Receipt failed' }
        $state.summary++
    }
    function Invoke-RothReaderNode($Payload) {
        $state.calls++
        $mode=$Payload.mode
        Expect-Reader ([IO.File]::ReadAllText("$private59\pending-$mode.json") -ceq 'null' -and
            [IO.File]::ReadAllText("$service59\$mode.json") -ceq 'null')
        Reject-Reader { [IO.File]::OpenRead("$private59\reader.lock").Dispose() }
        if ($state.fault -ne 'busy') { [IO.File]::OpenRead("$service59\writer.lock").Dispose() }
        $checked=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
        $frame59=[ordered]@{held=$true;trading=$false;bound=$false;version=1;boot=$Payload.boot;checked=$checked;
            close=$tip.close;lineage=$tip.lineage;shared_sha256=$tip.shared_sha256;source=$tip.source}
        if ($mode -eq 'session') {
            $summary59=$session59|ConvertFrom-Json
            if ($state.fault -eq 'issue') { $frame59.issue='history' }
            elseif ($state.fault -eq 'mismatch') { $frame59.issue='identity' }
            else {
                $frame59.value=@{date=$tip.close;timestamp=$checked-1000;kind='close';cents=1234}
                $summary59.result='available'
                $summary59.identity=$true
            }
        } else {
            $summary59=$opening59|ConvertFrom-Json
            $frame59.report=$summary59
            $frame59.next='2026-12-31'
        }
        if ($state.fault -eq 'generation') { $frame59.lineage='a'*64 }
        if ($state.fault -eq 'old') { $frame59.checked=$Payload.boot }
        if ($state.fault -eq 'boot') { $frame59.boot++ }
        if ($state.fault -eq 'unexpected') { $frame59.extra='not allowed' }
        $state.frame=$frame59|ConvertTo-Json -Depth 4 -Compress
        [IO.File]::WriteAllText("$private59\pending-$mode.json",$state.frame)
        if ($state.fault -eq 'child') { throw 'Failed worker' }
        return $summary59
    }
    foreach ($failure in 'child','engine','hold','old','boot','generation','unexpected','receipt') {
        $state.fault=$failure
        Reject-Reader { Publish-RothReaderResult $context $input59 @{} }
        Expect-Reader ($state.summary -eq 0 -and [IO.File]::ReadAllText("$service59\session.json") -ceq 'null')
    }
    $state.fault='changed'
    Reject-Reader { Publish-RothReaderResult $context $input59 @{} }
    Expect-Reader ($state.summary -eq 0 -and [IO.File]::ReadAllText("$service59\session.json") -ceq 'null')
    & {
        # A fresh observer tick after the first file read is admissible.
        $clock=@{time=$now;reads=0}
        function Get-RothReaderClock { return $clock.time }
        function Read-RothReaderData($Path,$Limit) {
            if ($Path.EndsWith('status.json')) {
                $clock.reads++
                if ($clock.reads -eq 1) { throw [IO.IOException]::new('Retry atomic read') }
                $clock.time=$now+1
                $status.observed=$now+1
                return ($status|ConvertTo-Json -Compress)
            }
            return [IO.File]::ReadAllText($Path)
        }
        Assert-RothOpeningReady $service59 $input59.boot
        Expect-Reader ($clock.reads -eq 2)
        function Get-RothReaderClock { return $now }
        Reject-Reader { Assert-RothOpeningReady $service59 $input59.boot }
    }
    $input59.mode='opening'
    $current.result.deadline=$now+1500000
    [IO.File]::WriteAllText("$service59\current.json",($current|ConvertTo-Json -Compress))
    Reject-Reader { Publish-RothReaderResult $context $input59 @{} }
    Expect-Reader (!(Test-Path -LiteralPath "$private59\opening.claim"))
    $current.result.deadline=$now+3600000
    [IO.File]::WriteAllText("$service59\current.json",($current|ConvertTo-Json -Compress))
    $input59.mode='session'
    foreach ($fault in 'busy','issue','','opening') {
        $state.fault=$fault
        if ($fault -eq 'opening') { $input59.mode='opening' }
        $lock=$null
        if ($fault -eq 'busy') { $lock=[IO.File]::Open("$service59\writer.lock",'Open','ReadWrite','None') }
        try { Invoke-RothReaderCheck $context $input59 @{} }
        finally { if ($lock) { $lock.Dispose() } }
        Expect-Reader ([IO.File]::ReadAllText("$service59\session.json") -ceq $state.frame -and
            [IO.File]::ReadAllText("$private59\pending-$($input59.mode).json") -ceq 'null')
    }
    Reject-Reader { Publish-RothReaderResult $context $input59 @{} }
    Expect-Reader ($state.calls -eq 14 -and $state.summary -eq 5 -and
        ([IO.File]::ReadAllText("$service59\opening.json")|ConvertFrom-Json).report.identity)
    $input59.mode='session'
    $state.fault='mismatch'
    Reject-Reader { Invoke-RothReaderCheck $context $input59 @{} }
    Expect-Reader ((Test-Path -LiteralPath "$private59\identity.hold") -and
        [IO.File]::ReadAllText("$service59\session.json") -ceq 'null')
    $state.fault=''
    Reject-Reader { Invoke-RothReaderCheck $context $input59 @{} }
    Expect-Reader ($state.calls -eq 15 -and $state.summary -eq 5)
    Reject-Reader { Assert-RothReaderExit 59 $Base }
    Expect-Reader (!(Test-Path -LiteralPath "$Base\identity.hold"))
    Reject-Reader { Assert-RothReaderExit 61 $Base }
    Expect-Reader (Test-Path -LiteralPath "$Base\identity.hold")
}

function Test-ReaderMarketScope($Folder) {
    # Reproduce the worker's nested dot-source scope with only synthetic bytes.
    foreach ($leaf in 'backup.ps1','service_probe.ps1','rehearsal_worker.ps1','roth_worker.ps1') {
        . "$PSScriptRoot\..\aegis_backup\$leaf"
    }
    . "$PSScriptRoot\..\aegis_roth\worker.ps1"
    . "$PSScriptRoot\..\aegis_ira\worker.ps1"
    $fakePath=Join-Path $Folder 'synthetic-market.bin'
    [IO.File]::WriteAllBytes($fakePath,[byte[]](4,7,3))
    $expectedHash=(Get-FileHash -LiteralPath $fakePath).Hash.ToLowerInvariant()
    $state=@{calls=0}
    function Read-RothProtectedInput($Path,$Entropy,$Sid) {
        Expect-Reader ($Path -ceq $fakePath -and $Entropy -ceq 'market.bin' -and $Sid -ceq 'fixture')
        Reject-Reader { [IO.File]::Open($Path,'Open','Write','None').Dispose() }
        $state.calls++
        return [pscustomobject]@{key='test';secret='synthetic'}
    }
    # Exercise both the production call and the original shared scope. The
    # latter fails if the handle is again assigned to the imported $File.
    $normal=Read-RothReaderMarket $fakePath $expectedHash 'fixture'
    $shared=. Read-RothReaderMarket $fakePath $expectedHash 'fixture'
    Expect-Reader ($normal.key -ceq 'test' -and $shared.key -ceq 'test' -and $state.calls -eq 2)
    Reject-Reader { Read-RothReaderMarket $fakePath ('0'*64) 'fixture' }
    Expect-Reader ($state.calls -eq 2)
    [IO.File]::Open($fakePath,'Open','ReadWrite','None').Dispose()
}

$work59=Join-Path ([IO.Path]::GetFullPath($TemporaryRoot)) ('reader-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $work59
try {
    Test-ReaderPackage $work59
    Test-ReaderPromotion $work59
    Test-ReaderMarketScope $work59
} finally {
    $absolute=[IO.Path]::GetFullPath((Resolve-Path -LiteralPath $work59).ProviderPath)
    Expect-Reader ($absolute -ceq $work59 -and [IO.Path]::GetFileName($absolute) -cmatch '\Areader-[a-f0-9]{32}\z')
    Assert-AegisRegular $absolute $true
    Remove-Item -LiteralPath $absolute -Recurse -Force
}

Write-Output 'PASS held reader scheduler, prompt cancellation, one-time claim, identity, ACL, latch and deferred publication'
