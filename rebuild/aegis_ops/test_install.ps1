#requires -Version 5.1
# No live paths, scheduler, broker, credentials, NAS, registry or network calls.
param([string]$TemporaryRoot=$PSScriptRoot)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_reader\install.ps1"
. "$PSScriptRoot\..\aegis_reader\task.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\upgrade.ps1"
. "$PSScriptRoot\task.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\publish.ps1"
. "$PSScriptRoot\alerts.ps1"

function Expect-Ops([bool]$Value) {
    if (!$Value) { throw "Roth operations regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Ops([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$now511=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()-2000
$checkTest=@{sid='S-1-5-21-111-222-333-1004';boot=$now511-600000;engine='a'*64;build='b'*40
    support='c'*40;build511='d'*40;run='1'*32;pin='2'*64;failure=0;phase=''}
$info511=Get-RothOpsStartInfo
Expect-Ops (!$info511.UseShellExecute -and $info511.CreateNoWindow -and $info511.RedirectStandardInput -and
    $info511.RedirectStandardOutput -and $info511.RedirectStandardError -and $info511.EnvironmentVariables.Count -eq 2 -and
    $info511.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth515' -and
    $info511.FileName -ceq 'C:\Program Files\nodejs\node.exe' -and
    $info511.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth515\ops.mjs"')
Expect-Ops (((Get-RothOpsFiles) -join ',') -ceq ('worker.ps1,publish.ps1,alerts.ps1,ops.mjs,ops_entry.py,observer.py,'+
    'session.py,evidence.py,guard.py,guard_journal.py,guard_recovery.py,sizing.py,broker.py,execution.py,'+
    'execution_recovery.py,transition.py,vault.py,qualification.py'))

function New-SyntheticDefinition {
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions|Add-Member ScriptMethod Create {
        Expect-Ops ($args[0] -eq 0)
        $this.Count++
        return $this.Entry
    }
    $actions|Add-Member ScriptMethod Item { Expect-Ops ($args[0] -eq 1); return $this.Entry }
    $triggers=[pscustomobject]@{Count=0;Entries=@()}
    $triggers|Add-Member ScriptMethod Create {
        $entry=[pscustomobject]@{Type=$args[0];Enabled=$true;StartBoundary='';EndBoundary='';ExecutionTimeLimit=''
            Delay='';RandomDelay='';Repetition=@{Duration='';StopAtDurationEnd=$false;Interval=''}}
        $this.Count++
        $this.Entries+=$entry
        return $entry
    }
    $triggers|Add-Member ScriptMethod Item { return $this.Entries[$args[0]-1] }
    return [pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=$triggers;Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
}
$machineTest=[pscustomobject]@{}
$machineTest|Add-Member ScriptMethod NewTask { Expect-Ops ($args[0] -eq 0); return New-SyntheticDefinition }
function Test-OpsDefinition {
    foreach ($change in @(
        { $def.Settings.Enabled=$true },{ $def.Settings.MultipleInstances=0 },{ $def.Settings.RestartCount=1 },
        { $def.Settings.StartWhenAvailable=$true },{ $def.Settings.ExecutionTimeLimit='PT5M' },
        { $def.Actions.Entry.Arguments+=' -Open' },{ $def.Actions.Entry.Path+='x' },{ $def.Actions.Entry.WorkingDirectory+='x' },
        { $def.Actions.Count++ },{ $def.Principal.UserId+='9' },{ $def.Principal.RunLevel=1 },
        { $def.Principal.LogonType=2 },{ $def.RegistrationInfo.Description+='x' },{ $def.Triggers.Count++ },
        { $def.Triggers.Entries[0].Enabled=$false },{ $def.Triggers.Entries[1].Repetition.Interval='PT6M' },
        { $def.Triggers.Entries[1].StartBoundary+='Z' },{ $def.Triggers.Entries[1].RandomDelay='PT1M' }
    )) {
        $def=New-RothOpsDefinition $machineTest $checkTest
        Assert-RothOpsDefinition $def $checkTest $false
        Reject-Ops { Assert-RothReaderDefinition $def $checkTest session $false }
        & $change
        Reject-Ops { Assert-RothOpsDefinition $def $checkTest $false }
    }
}
Test-OpsDefinition

function Test-OpsSwap($Fault) {
    $check=$checkTest.Clone()
    $check.bases=@{ops='synthetic'}
    $check.previous=$check.Clone()
    $check.pin='8'*64
    $check.build511='f'*40
    $state=@{updates=0;tick=0;pending=0}
    $label=Get-RothReaderName session
    $item=[pscustomobject]@{Path='\'+$label;Definition=(New-RothOpsDefinition $machineTest $check.previous)
        Name=$label;LastRunTime=[datetime]::Now.AddMinutes(-5);LastTaskResult=0}
    $item|Add-Member ScriptProperty Enabled { return $this.Definition.Settings.Enabled } {
        $this.Definition.Settings.Enabled=[bool]$args[0]
    }
    $item|Add-Member ScriptProperty State { if ($this.Enabled) {return 3}; return 1 }
    $item|Add-Member ScriptMethod GetInstances { return @{Count=$state.pending} }
    $item.Enabled=$true
    if ($Fault -ceq 'collision') { $item.Definition.Actions.Entry.Arguments+=' -Other' }
    if ($Fault -ceq 'drain') { $state.pending=1 }
    $folder=[pscustomobject]@{}
    $folder|Add-Member ScriptMethod GetTasks {
        if ($Fault -ceq 'opening') { return @{Name=(Get-RothReaderName opening)} }
        return $item
    }
    $folder|Add-Member ScriptMethod GetTask { Expect-Ops ($args[0] -ceq $label); return $item }
    $folder|Add-Member ScriptMethod RegisterTaskDefinition {
        Expect-Ops ($args[0] -ceq $label -and $args[2] -eq 52 -and $args[3] -ceq "$env:COMPUTERNAME\AegisSvc" -and
            $args[4] -ceq 'fixture' -and $args[5] -eq 1 -and $args[6] -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)' -and
            !$this.GetTask($label).Enabled -and !$args[1].Settings.Enabled -and !$state.pending)
        $state.updates++
        if ($Fault -ceq 'before') { throw 'Rejected update' }
        $item.Definition=$args[1]
        if ($Fault -ceq 'after' -and $state.updates -eq 1) { throw 'Lost update result' }
    }
    function Get-LocalUser { return $check.sid }
    function Assert-AegisServiceUser {}
    function Confirm-RothOpsHost {}
    function Confirm-RothOpsPackage {}
    function Sync-RothOpsStop {}
    function Write-RothOpsRollback { $state.rolled=$true }
    function Start-Sleep {
        if ($state.pending) { $state.pending=0;return }
        $state.tick++
        Expect-Ops ($state.tick -eq 1)
        $item.LastRunTime=[datetime]::Now
        if ($Fault -ceq 'worker') { $item.LastTaskResult=515012 }
    }
    function Read-RothOpsStatus {
        if ($Fault -ceq 'unreadable') { throw 'Damaged receipt' }
        $drill=@{issue='none';checked=([datetimeoffset]::UtcNow.ToUnixTimeMilliseconds())}
        if ($Fault -ceq 'drill') { $drill.issue='blocked' }
        if ($Fault -ceq 'stale') { $drill.checked-=100000 }
        return @{held=$true;drill=$drill;archive=$(if ($Fault -ceq 'missing') {'missing'} else {'verified'})}
    }
    $synthetic=ConvertTo-SecureString 'fixture' -AsPlainText -Force
    $credential=[Management.Automation.PSCredential]::new("$env:COMPUTERNAME\AegisSvc",$synthetic)
    if ($Fault -cin '','drain') {
        $out=Install-RothOpsTask $machineTest $folder $check $credential
        Expect-Ops ($out.held -and $state.updates -eq 1 -and $state.tick -eq 1 -and $item.Enabled)
        Expect-Ops ($item.Definition.Actions.Entry.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth515' -and
            $item.Definition.Actions.Entry.Arguments.EndsWith($check.pin))
        Restore-RothOpsJob $machineTest $folder $check $credential
    } else {
        Reject-Ops { Install-RothOpsTask $machineTest $folder $check $credential }
        if ($Fault -cnotin 'opening','collision') { Expect-Ops $state.rolled }
    }
    if ($Fault -cin 'opening','collision') { Expect-Ops ($state.updates -eq 0 -and $item.Enabled);return }
    if ($Fault -ceq 'worker') { Expect-Ops ($check.failure -eq 515012) }
    $prior=Get-RothOpsJob $folder $check $false
    Expect-Ops ($prior.Definition.Actions.Entry.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth511' -and
        $prior.Definition.Actions.Entry.Arguments.EndsWith($check.previous.pin))
    Expect-Ops ($prior.Enabled -and $state.updates -eq $(if ($Fault -ceq 'before') {1} else {2}))
}
foreach ($caseTest in '','drain','opening','collision','before','after','drill','stale','worker','unreadable','missing') {
    Test-OpsSwap $caseTest
}

function Test-OpsPackage($Base) {
    $check=$checkTest.Clone()
    $check.pin=''
    $check.parent=$Base
    $check.bases=@{engine="$Base\engine";reader="$Base\reader";support="$Base\support";ops="$Base\ops"}
    function Get-RothOpsFiles { return 'worker.ps1','publish.ps1' }
    function New-AegisQualificationFolder {
        Expect-Ops ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $Base)
        $null=[IO.Directory]::CreateDirectory($qualificationRoot)
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        Expect-Ops ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $Base)
        [IO.File]::WriteAllBytes("$qualificationRoot\$Leaf",$Bytes)
    }
    function Get-Acl($LiteralPath) {
        $acl=[Security.AccessControl.DirectorySecurity]::new()
        $admin=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
        $principal=[Security.Principal.SecurityIdentifier]::new($check.sid)
        $acl.SetOwner($admin)
        $acl.SetAccessRuleProtection($true,$false)
        foreach ($id in $admin,[Security.Principal.SecurityIdentifier]::new('S-1-5-18')) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','Allow'))
        }
        $rights=if ($badAcl -and $LiteralPath.EndsWith('worker.ps1')) { 'Modify' } else { 'ReadAndExecute' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($principal,$rights,'Allow'))
        return $acl
    }
    $badAcl=$false
    $imports=Get-RothOpsImports
    foreach ($kind in 'engine','reader','support') {
        $null=[IO.Directory]::CreateDirectory($check.bases[$kind])
        foreach ($leaf in $imports[$kind]) {
            $target=Join-Path $check.bases[$kind] $leaf
            if ($kind -ceq 'engine' -and $leaf.EndsWith('.ps1')) {
                [IO.File]::Copy("$PSScriptRoot\..\aegis_backup\$leaf",$target)
            } else { [IO.File]::WriteAllText($target,'fixture') }
        }
    }
    $check.engine=(Get-FileHash -LiteralPath "$Base\engine\proof.json").Hash.ToLowerInvariant()
    $manifest=Get-RothOpsManifest $check
    Publish-RothOpsPackage $check $manifest
    Reject-Ops { Publish-RothOpsPackage $check $manifest }
    $lockTest=[IO.File]::Open("$Base\ops\install.lock",'Open','ReadWrite','Read')
    try {
        Confirm-RothOpsPackage $check "$Base\ops"
        Reject-Ops { [IO.File]::Open("$Base\ops\install.lock",'Open','ReadWrite','Read') }
    } finally { $lockTest.Dispose() }
    Expect-Ops (!(Get-RothOpsStop "$Base\ops" $check.sid))
    foreach ($i in 1,2) { Expect-Ops (Set-RothOpsStop "$Base\ops" $check.sid).stop }
    Confirm-RothOpsPackage $check "$Base\ops"
    $badAcl=$true
    Reject-Ops { Confirm-RothOpsPackage $check "$Base\ops" }
    $badAcl=$false
    foreach ($relative in 'ops\HOLD','ops\STOP','ops\release.json','ops\worker.ps1','engine\smb.ps1',
        'support\settings.json','reader\release.json','reader\protected.ps1') {
        $original=[IO.File]::ReadAllBytes("$Base\$relative")
        [IO.File]::WriteAllText("$Base\$relative",'bad')
        Reject-Ops { Confirm-RothOpsPackage $check "$Base\ops" }
        [IO.File]::WriteAllBytes("$Base\$relative",$original)
    }
    Confirm-RothOpsPackage $check "$Base\ops"
}

function Test-OpsRetry($Base) {
    $check=$checkTest.Clone()
    $check.bases=@{ops="$Base\ops"}
    $check.private511="$Base\retry"
    $proofTest=@{time=$now511-60000;status=0}
    function Get-RothReaderClock { return $proofTest.time }
    function Assert-RothReaderAccess($Path,$Directory) { Assert-AegisRegular $Path $Directory }
    function Assert-RothReaderPrivate($Path,$Directory) { Assert-AegisRegular $Path $Directory }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        Expect-Ops ($qualificationRoot -ceq "$Base\ops")
        $created=[IO.File]::Open("$qualificationRoot\$Leaf",'CreateNew','Write','None')
        try { $created.Write($Bytes,0,$Bytes.Length) } finally { $created.Dispose() }
    }
    function Read-RothReaderReceipt { return 'available' }
    function Confirm-RothOpsPrior {}
    function Get-RothOpsJob {
        Expect-Ops (!$args[2])
        $fakeJob=[pscustomobject]@{Enabled=$true;State=3;LastTaskResult=$proofTest.status
            LastRunTime=[datetimeoffset]::FromUnixTimeMilliseconds($proofTest.time).LocalDateTime}
        $fakeJob|Add-Member ScriptMethod GetInstances { return @{Count=0} }
        return $fakeJob
    }
    Reject-Ops { Assert-RothOpsRetry @{} $check }
    Write-RothOpsRollback $check
    Reject-Ops { Assert-RothOpsRetry @{} $check }
    $proofTest.time+=30000
    $proofTest.status=59
    Reject-Ops { Assert-RothOpsRetry @{} $check }
    $proofTest.status=0
    Assert-RothOpsRetry @{} $check
    $null=[IO.Directory]::CreateDirectory($check.private511)
    [IO.File]::WriteAllText("$Base\retry\projection.json",'{}')
    Reject-Ops { Assert-RothOpsRetry @{} $check }
    [IO.File]::Delete("$Base\retry\projection.json")
    [IO.File]::WriteAllText("$Base\retry\completion.json",'null')
    $active=[IO.File]::Open("$Base\retry\ops.lock",'CreateNew','ReadWrite','None')
    try { Reject-Ops { Assert-RothOpsRetry @{} $check } }
    finally { $active.Dispose() }
    New-RothOpsRetry @{} $check
    Reject-Ops { Assert-RothOpsRetry @{} $check }
}

function Test-OpsPair($Base) {
    # Use a staged, flat release closure, as on the Dell. Distinguish the
    # enrolled 5.9 session leaf from its updated, side-by-side 5.11 copy.
    $root=Join-Path $Base 'pair'
    $legacy=Join-Path $root 'aegis_reader'
    $ops=Join-Path $root 'aegis_ops'
    $engine=Join-Path $root 'aegis_backup'
    $support=Join-Path $root 'host55'
    foreach ($dir in $legacy,$ops,$engine,$support) { $null=[IO.Directory]::CreateDirectory($dir) }
    $check=$checkTest.Clone()
    $check.pin=''
    $check.parent=$root
    $check.root="$root\host59"
    $check.bases=@{reader=$check.root;support=$support;engine=$engine;ops="$root\host511"}
    $check.market='4'*64
    $src=[IO.Path]::GetFullPath("$PSScriptRoot\..")
    foreach ($leaf in (Get-RothOpsImports).engine) {
        if ($leaf -ceq 'proof.json') { [IO.File]::WriteAllText("$engine\$leaf",'fixture') }
        else { [IO.File]::Copy("$src\aegis_backup\$leaf","$engine\$leaf") }
    }
    $check.engine=(Get-FileHash -LiteralPath "$engine\proof.json").Hash.ToLowerInvariant()
    $files55=Get-RothSupportFiles
    foreach ($leaf in $files55.Keys) { [IO.File]::Copy($files55[$leaf],"$support\$leaf") }
    [IO.File]::WriteAllText("$support\settings.json",(@{sid=$check.sid;build=$check.support}|ConvertTo-Json -Compress))
    foreach ($leaf in @(Get-RothReaderFiles)+'install.ps1') {
        $source=switch ($leaf) {
            'protected.ps1' { "$src\aegis_ira\worker.ps1" }
            {$_ -in 'worker.ps1','reader.mjs','install.ps1'} { "$src\aegis_reader\$leaf" }
            {$_ -in 'store.mjs','pipe.mjs','guest.py'} { "$src\aegis_roth\$leaf" }
            {$_ -in 'bells.mjs','calendar.json'} { "$src\aegis_corona\$leaf" }
            default { "$src\aegis_ira\$leaf" }
        }
        [IO.File]::Copy($source,"$legacy\$leaf")
    }
    [IO.File]::AppendAllText("$legacy\session.py",'# Synthetic previous release')
    foreach ($leaf in @(Get-RothOpsFiles)+'install.ps1') {
        $source=if ($leaf -like '*.py' -and $leaf -cne 'ops_entry.py') { "$src\aegis_ira\$leaf" }
            else { "$src\aegis_ops\$leaf" }
        [IO.File]::Copy($source,"$ops\$leaf")
    }
    . "$legacy\install.ps1"
    . "$ops\install.ps1"
    function New-AegisQualificationFolder {
        Expect-Ops ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $check.parent)
        $null=[IO.Directory]::CreateDirectory($qualificationRoot)
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        Expect-Ops ([IO.Path]::GetDirectoryName($qualificationRoot) -ceq $check.parent)
        [IO.File]::WriteAllBytes("$qualificationRoot\$Leaf",$Bytes)
    }
    function Assert-AegisProbeAcl {}
    function Get-Acl {}
    function Assert-RothReaderAccess($Path,$Directory) { Assert-AegisRegular $Path $Directory }
    function Assert-RothReaderPrivate($Path,$Directory) { Assert-AegisRegular $Path $Directory }
    function Confirm-RothReaderHost($Check) {
        $null=Confirm-RothSupportBytes $Check.bases.support $Check.sid $Check.support
    }
    function Get-LocalUser {}
    function Assert-AegisServiceUser {}
    $check.files=Get-RothReaderSources
    Publish-RothReaderPackage $check ([byte[]](1,2,3))
    $qualificationRoot=$check.root
    $check.private=$check.root
    Write-AegisQualificationFile 'session-only.txt' ([Text.Encoding]::ASCII.GetBytes($check.run))
    $raw=Confirm-RothOpsHost $check
    Publish-RothOpsPackage $check $raw
    Expect-Ops ((Get-FileHash -LiteralPath "$root\host511\session.py").Hash -cne $check.files['session.py'])
    $null=Confirm-RothOpsHost $check
    Confirm-RothOpsPackage $check $check.bases.ops
    foreach ($leaf in 'host59\session.py','host59\binding.bin','host55\worker.ps1','host55\pipe.mjs','host55\settings.json') {
        $path=Join-Path $root $leaf
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,'changed')
        Reject-Ops { Confirm-RothOpsHost $check }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    $null=Confirm-RothOpsHost $check
    Confirm-RothOpsPackage $check $check.bases.ops
    # Hold the installed 5.11 bytes fixed and stage a distinct worker and
    # fresh mark-based reader. Reconstruct the old digest from prior-ops.
    $old=$check.Clone()
    $old.pin=''
    $old.priorStage="$root\prior-ops"
    $old.private511="$root\stored"
    $old.service=$support
    foreach ($dir in $old.priorStage,$old.private511) { $null=[IO.Directory]::CreateDirectory($dir) }
    foreach ($leaf in Get-RothOpsFiles) {
        [IO.File]::Copy("$ops\$leaf","$($old.priorStage)\$leaf")
    }
    [IO.File]::AppendAllText("$ops\worker.ps1",'# new release')
    [IO.File]::AppendAllText("$ops\evidence.py",'# new release')
    $stub="$root\stored\artifact"
    [IO.File]::WriteAllText($stub,'fixture')
    $checkpoint=(Get-FileHash -LiteralPath $stub).Hash.ToLowerInvariant()
    [IO.File]::Move($stub,"$root\stored\receipt-$checkpoint.json")
    [IO.File]::WriteAllText("$root\stored\sent-$checkpoint",'')
    [IO.File]::WriteAllText("$root\stored\archive.json",'{"sha":"'+$checkpoint+'"}')
    $oldHash=$check.pin
    $check.pin=''
    $check.previous=$old
    $check.bases=$old.bases.Clone()
    $check.bases.prior=$old.bases.ops
    $check.bases.ops="$root\host515"
    $check.build511='e'*40
    $updated=Confirm-RothOpsHost $check
    Expect-Ops ($old.pin -ceq $oldHash -and $old.pin -cne $check.pin -and $check.checkpoint -ceq $checkpoint)
    Publish-RothOpsPackage $check $updated
    Confirm-RothOpsPackage $check "$root\host515"
    $pair=Read-RothOpsPin $check.bases $check.pin
    Expect-Ops ($pair.version -eq 2 -and $pair.previous -ceq $oldHash -and $pair.checkpoint -ceq $checkpoint)
    foreach ($leaf in 'host511\release.json','host511\evidence.py','host511\HOLD',
        'prior-ops\worker.ps1','stored\archive.json','aegis_ops\worker.ps1') {
        $path=Join-Path $root $leaf
        $saved=[IO.File]::ReadAllBytes($path)
        [IO.File]::AppendAllText($path,'changed')
        Reject-Ops { Confirm-RothOpsHost $check }
        [IO.File]::WriteAllBytes($path,$saved)
    }
    $null=Confirm-RothOpsHost $check
    Confirm-RothOpsPackage $check "$root\host515"
    Expect-Ops (!(Get-RothOpsStop "$root\host515" $check.sid "$root\host511"))
    $null=Set-RothOpsStop "$root\host515" $check.sid
    Sync-RothOpsStop $check
    Expect-Ops (Get-RothOpsStop "$root\host511" $check.sid)
    Confirm-RothOpsPackage $old "$root\host511"
    Confirm-RothOpsPackage $check "$root\host515"
}

function Test-OpsPublication($Base) {
    $check=$checkTest.Clone()
    $check.bases=@{ops="$Base\515";prior="$Base\ops"}
    $null=[IO.Directory]::CreateDirectory($check.bases.ops)
    [IO.File]::WriteAllText("$Base\515\HOLD",'HELD')
    $check.private="$Base\old"
    $check.private511="$Base\new"
    $check.service="$Base\support"
    $privateTest=$check.private511
    $shared='4'*64
    $lineage='6'*64
    $marketTest="$Base\market.fixture"
    [IO.File]::WriteAllText($marketTest,'fixture')
    foreach ($dir in $check.private,$privateTest) { $null=[IO.Directory]::CreateDirectory($dir) }
    $releaseTest=@{sid=$check.sid;run=$check.run;issued=$now511-900000
        market=(Get-FileHash -LiteralPath $marketTest).Hash.ToLowerInvariant()}
    $contextTest=@{private=$check.private;service=$check.service;base=$check.bases.ops;market=$marketTest
        tag=$check.run;engine='fixture';release=$releaseTest}
    $opsTest=@{private=$privateTest;root=$check.bases.ops;pin=$check.pin;started=$now511-2000
        prior=$check.bases.prior;archive=@{private="$Base\old";sha=''}}
    $payloadTest=@{mode='session';boot=$check.boot}
    $stampTest=[datetimeoffset]::FromUnixTimeMilliseconds($opsTest.started).LocalDateTime
    $reportTest=[ordered]@{
        session=[ordered]@{version=1;held=$true;trading=$false;bound=$false;mode='session';identity=$false;result='unavailable'}
        evidence=[ordered]@{version=1;held=$true;trading=$false;bound=$false;identity=$true;roth='owner';assets=20
            positions=0;orders=0;activities=0;obligations='clear';funding='observed';clock='closed';marks=20
            issue='window';detail='history';missing=-1;checked=$now511-1000}
        drill=[ordered]@{version=1;held=$true;trading=$false;bound=$false;checked=$now511-200000;issue='none';scenarios=7}
    }
    $syntheticStatus=[ordered]@{source='independent';boot=$check.boot;observed=$now511-1000;held=$true;trading=$false;
        bound=$false;close='2026-12-31';due='2026-12-31';target=1;books=63;voters=60}
    $selectionTest=@{source='independent';result=@{deadline=$now511+800000;close='2026-12-31';next='2027-01-04'
        shared_sha256=$shared;lineage=$lineage;recovery_hold=$true;trading_enabled=$false;target=1;books=63;voters=60}}
    $publishedTest=@{source='independent';held=$true;trading=$false;shared_sha256=$shared;lineage=$lineage;close='2026-12-31'}
    $frameTest=[ordered]@{version=1;held=$true;trading=$false;bound=$false;boot=$check.boot;close='2026-12-31'
        shared_sha256=$shared;lineage=$lineage;source='independent';checked=$now511;issue='history'}
    $server=@{copies=0;reads=0;corrupt=$false}
    function Assert-AegisPrivate {}
    function Assert-RothReaderPrivate {}
    function Assert-RothReaderAccess($Path,$Directory) { Assert-AegisRegular $Path $Directory }
    function Test-RothSupportEngine { return @{run='fixture'} }
    function Get-RothReaderClock { return $now511 }
    function Get-RothPublicationSite { return @{site=@{Path=$Base};session='fixture'} }
    function Assert-AegisSession { Expect-Ops ($args[0].Path -ceq $Base -and $args[1] -ceq 'fixture');$server.reads++ }
    function Read-RothSelection($Key) { Expect-Ops ($Key -ceq $shared); return $selectionTest }
    function Invoke-RothOpsNode($Payload,$Private59,$Started) {
        Expect-Ops ($Payload.mode -ceq 'session' -and $Private59 -ceq $check.private)
        Write-RothReaderData "$Private59\pending-session.json" ($frameTest|ConvertTo-Json -Compress)
        return ConvertFrom-RothOpsOutput ($reportTest|ConvertTo-Json -Depth 4 -Compress) $Private59 $Started
    }
    # No process may start or use 5.9 dispatch in these fixtures.
    function Invoke-RothReaderNode { throw 'Unexpected original dispatch' }
    foreach ($pair in @(@('current',$selectionTest),@('published',$publishedTest),@('status',$syntheticStatus))) {
        Write-RothReaderData "$($check.service)\$($pair[0]).json" ($pair[1]|ConvertTo-Json -Depth 4 -Compress)
    }
    $wire=$reportTest|ConvertTo-Json -Depth 4 -Compress
    $null=ConvertFrom-RothOpsOutput $wire $check.private $opsTest.started
    foreach ($bad in @($wire.Replace('"held":true','"held":false'),$wire.Replace('"bound":false','"bound":true'),
        $wire.Replace('"trading":false','"trading":true'),$wire.Replace('"owner"','"wrong"'),
        $wire.Replace('"assets":20','"assets":22'),$wire.Replace('"window"','"other"'),
        $wire.Replace('"marks":20','"marks":21'),$wire.Replace('"detail"','"secret"'),$wire.Replace('"marks"','"quotes"'),
        $wire.Replace('"missing":-1','"missing":32'),$wire.Replace('"missing":-1','"missing":-2'),
        $wire.Replace('"version":1','"version":1,"extra":true'),($wire+' '))) {
        Expect-Ops ($wire -cne $bad)
        Reject-Ops { ConvertFrom-RothOpsOutput $bad $check.private $opsTest.started }
    }
    $null=Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest
    $out=Read-RothOpsStatus $check $stampTest
    Expect-Ops ($out.held -and $out.stop -and !$out.trading -and $out.archive -ceq 'missing' -and
        $out.alert.actions -ccontains 'Trading suspended. Contact Mipsu.' -and
        $out.session -ceq 'unavailable' -and $out.evidence.issue -ceq 'window' -and $server.reads -eq 0)
    $r=Read-RothOpsPrivate "$privateTest\completion.json" $check.sid
    Assert-RothOpsTimes $check $r $opsTest.started $now511
    Reject-Ops { Assert-RothOpsTimes $check $r $opsTest.started ($opsTest.started+480000) }
    Reject-Ops { Assert-RothOpsTimes $check $r ($opsTest.started+2100) $now511 }
    $serial=[IO.File]::Open("$($check.private)\reader.lock",'Open','ReadWrite','None')
    try { Reject-Ops { Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest } }
    finally { $serial.Dispose() }
    Reject-Ops { Read-RothOpsStatus $check $stampTest }
    $proof=[ordered]@{version=1;held=$true;trading=$false;bound=$false;kind='operations';close='2026-12-31';
        shared_sha256=$shared;lineage=$lineage;checked=$now511-200000;scenarios=7}
    function New-TestReceipt {
        $src="$privateTest\writing.tmp"
        [IO.File]::WriteAllText($src,($proof|ConvertTo-Json -Compress))
        $shaTest=(Get-FileHash -LiteralPath $src).Hash.ToLowerInvariant()
        [IO.File]::Move($src,"$privateTest\receipt-$shaTest.json")
        return $shaTest
    }
    $first=New-TestReceipt
    $proof.checked--
    $before=New-TestReceipt
    $proof.checked++
    $opsTest.archive.sha=$before
    [IO.File]::Move("$privateTest\receipt-$before.json","$Base\old\receipt-$before.json")
    [IO.File]::WriteAllText("$Base\old\sent-$before",'')
    Write-AegisLocal "$Base\old\archive.json" ([ordered]@{sha=$before})
    $null=[IO.Directory]::CreateDirectory("$Base\RothExecution")
    $remoteBefore="$Base\RothExecution\receipt-$before.json"
    Reject-Ops { Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest }
    [IO.File]::WriteAllText($remoteBefore,'bad')
    Reject-Ops { Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest }
    Expect-Ops (![IO.File]::Exists("$Base\RothExecution\receipt-$first.json"))
    [IO.File]::Copy("$Base\old\receipt-$before.json",$remoteBefore,$true)
    $opsTest.archive.sha='3'*64
    Reject-Ops { Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest }
    $opsTest.archive.sha=$before
    $null=Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest
    $result=Read-RothOpsStatus $check $stampTest
    $remoteTest="$Base\RothExecution\receipt-$first.json"
    Expect-Ops ($result.archive -ceq 'verified' -and $server.reads -gt 0 -and [IO.File]::Exists($remoteTest))
    function Test-OpsPrior {
        $view=@{previous=$check;checkpoint=$first}
        $mock=[pscustomobject]@{Enabled=$true;State=3;LastRunTime=$stampTest;LastTaskResult=0}
        $mock|Add-Member ScriptMethod GetInstances { return @{Count=0} }
        function Get-RothOpsJob { Expect-Ops (!$args[2]);return $mock }
        Confirm-RothOpsPrior @{} $view
        $mock.LastTaskResult=511
        Reject-Ops { Confirm-RothOpsPrior @{} $view }
        $mock.LastTaskResult=0
        $view.checkpoint='f'*64
        Reject-Ops { Confirm-RothOpsPrior @{} $view }
        $view.checkpoint=$first
        $mock.LastRunTime=$stampTest.AddMinutes(-9)
        Reject-Ops { Confirm-RothOpsPrior @{} $view }
    }
    Test-OpsPrior
    $server.reads=0
    $null=Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest
    Expect-Ops ($server.reads -eq 0)
    [IO.File]::WriteAllText("$privateTest\account-$first.aegis",'unbound')
    Reject-Ops { Publish-RothOpsArchive $privateTest $check.service @{} $shared }
    [IO.File]::Delete("$privateTest\account-$first.aegis")
    $proof.checked++
    $second=New-TestReceipt
    $saved=[IO.File]::ReadAllText($remoteTest)
    [IO.File]::Delete($remoteTest)
    Reject-Ops { Publish-RothOpsArchive $privateTest $check.service @{} $shared }
    [IO.File]::WriteAllText($remoteTest,'x')
    Reject-Ops { Publish-RothOpsArchive $privateTest $check.service @{} $shared }
    Expect-Ops (![IO.File]::Exists("$Base\RothExecution\receipt-$second.json"))
    [IO.File]::WriteAllText($remoteTest,$saved)
    Expect-Ops ((Publish-RothOpsArchive $privateTest $check.service @{} $shared) -ceq 'verified')
    $proof.extra='unreviewed'
    $null=New-TestReceipt
    Reject-Ops { Publish-RothOpsArchive $privateTest $check.service @{} $shared }
    $corrupt="$($check.service)\ops.json"
    [IO.File]::WriteAllText($corrupt,[IO.File]::ReadAllText($corrupt).Replace('"stop":true','"stop":false'))
    Reject-Ops { Read-RothOpsStatus $check $stampTest }
    Reject-Ops { ConvertFrom-RothOpsOutput $wire.Replace('"window"','"identity"') $check.private $opsTest.started }
    Expect-Ops ([IO.File]::Exists("$($check.private)\identity.hold"))
    Reject-Ops { Publish-RothOpsPoll $contextTest $payloadTest @{} $opsTest }
}

$fixtureRoot=[IO.Path]::GetFullPath($TemporaryRoot).TrimEnd('\')
$fixture=Join-Path $fixtureRoot ('ops-'+[guid]::NewGuid().ToString('N').Substring(0,12))
Expect-Ops (!(Test-Path -LiteralPath $fixture))
$null=New-Item -Type Directory -Path $fixture
try {
    Test-OpsPackage $fixture
    Test-OpsRetry $fixture
    Test-OpsPair $fixture
    Test-OpsPublication $fixture
} finally {
    $targetTest=(Resolve-Path -LiteralPath $fixture).ProviderPath
    if ($targetTest -ceq $fixture -and [IO.Path]::GetDirectoryName($targetTest) -ceq $fixtureRoot -and
        [IO.Path]::GetFileName($targetTest) -cmatch '\Aops-[0-9a-f]{12}\z') {
        Remove-Item -LiteralPath $targetTest -Recurse -Force
    }
}
Write-Output 'Held operations Windows fixtures passed'
