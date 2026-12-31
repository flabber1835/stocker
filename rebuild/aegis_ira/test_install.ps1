#requires -Version 5.1
# Offline only. No scheduler, user lookup, credential prompt, DPAPI or installed files.
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-Observation([bool]$Ok) {
    if (!$Ok) { throw "Observation test failed at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Observation([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Expected refusal at line $($MyInvocation.ScriptLineNumber)"
}

$check=@{sid='S-1-5-21-101-202-303-1004';run='1'*32;build='a'*40;support='b'*40;engine='c'*64}
$files=Get-RothObservationFiles
Expect-Observation (($files.Keys -join ',') -ceq 'worker.ps1,runner.mjs,entry.py,observer.py,projection.py,sizing.py,pipe.mjs,store.mjs,guest.py')
foreach ($source in $files.Values) { Expect-Observation (Test-Path -LiteralPath $source -PathType Leaf) }
Reject-Observation { Get-RothObservationArguments ($check.run+' -Other') }
Assert-RothObservationPins $check.build $check.support $check.engine
Reject-Observation { Assert-RothObservationPins 'bad' $check.support $check.engine }
Reject-Observation { Assert-RothObservationPins $check.build ($check.support+' ') $check.engine }
Reject-Observation { Assert-RothObservationPins $check.build $check.support $check.engine.ToUpperInvariant() }

# A retry must reuse identical code. Never replace an unrecognized revision or request.
& {
    $scratch=Join-Path ([IO.Path]::GetTempPath()) ([IO.Path]::GetRandomFileName())
    $qualificationRoot=Join-Path $scratch 'package'
    $fixture=Join-Path $scratch 'fixture'
    $sim=@{written=0}
    function Get-RothObservationFiles { return [ordered]@{'worker.ps1'=$fixture} }
    function Get-Acl { return @{AreAccessRulesProtected=$true} }
    function Assert-AegisProbeAcl($Acl,$Sid) { Expect-Observation ($Acl.AreAccessRulesProtected -and $Sid -ceq $check.sid) }
    function Assert-AegisRegular {}
    function New-AegisQualificationFolder { $null=New-Item -ItemType Directory -Path $qualificationRoot }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        $sim.written++
        [IO.File]::WriteAllBytes("$qualificationRoot\$Leaf",$Bytes)
    }
    $null=New-Item -ItemType Directory -Path $scratch -ErrorAction Stop
    try {
        [IO.File]::WriteAllText($fixture,'verified')
        Confirm-RothObservationPackage $check
        Confirm-RothObservationPackage $check
        $other=$check.Clone()
        $other.build='e'*40
        Reject-Observation { Confirm-RothObservationPackage $other }
        [IO.File]::WriteAllText($fixture,'different')
        Reject-Observation { Confirm-RothObservationPackage $check }
        [IO.File]::WriteAllText($fixture,'verified')
        [IO.File]::WriteAllText("$qualificationRoot\request.bin",'existing')
        Reject-Observation { Confirm-RothObservationPackage $check }
        Reject-Observation { Remove-RothObservationInput "$qualificationRoot\request.bin" ([Text.Encoding]::ASCII.GetBytes('distinct')) }
        Expect-Observation ($sim.written -eq 2 -and [IO.File]::ReadAllText("$qualificationRoot\worker.ps1") -ceq 'verified' -and
            [IO.File]::ReadAllText("$qualificationRoot\request.bin") -ceq 'existing')
    } finally {
        foreach ($name in 'worker.ps1','revision.txt','request.bin') { [IO.File]::Delete("$qualificationRoot\$name") }
        [IO.File]::Delete($fixture)
        if ([IO.Directory]::Exists($qualificationRoot)) { [IO.Directory]::Delete($qualificationRoot,$false) }
        [IO.Directory]::Delete($scratch,$false)
    }
}

function Test-RothObservationTaskCase([string]$Case) {
    $name='Aegis 5.6 Roth Observe'
    $sim=@{prompts=0;registered=0;removed=0;started=0;identity=0;raw=$null;sealed=0;waited=0}
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create {
        Expect-Observation ($args[0] -eq 0)
        $this.Count++
        return $this.Entry
    }
    $actions | Add-Member ScriptMethod Item {
        Expect-Observation ($args[0] -eq 1)
        return $this.Entry
    }
    $definition=[pscustomobject]@{RegistrationInfo=@{};Actions=$actions;Triggers=@{Count=0};Principal=@{GroupId=''}
        Settings=@{RestartCount=0;RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;DeleteExpiredTaskAfter=''}}
    $job=[pscustomobject]@{Path="\$name";Definition=$definition;LastRunTime=[datetime]::MinValue;LastTaskResult=0}
    $job | Add-Member ScriptProperty Enabled { return $this.Definition.Settings.Enabled } {
        $this.Definition.Settings.Enabled=[bool]$args[0]
    }
    $job | Add-Member ScriptProperty State {
        if (!$this.Enabled) { return 1 }
        if ($sim.started -and !$sim.waited) { return 4 }
        return 3
    }
    $job | Add-Member ScriptMethod GetInstances {
        return @{Count=[int]($Case -eq 'running' -and $sim.started)}
    }
    $job | Add-Member ScriptMethod Run {
        $sim.started++
        Expect-Observation ($this.Enabled -and $sim.started -eq 1 -and $sim.sealed -eq 1 -and
            [IO.File]::ReadAllText("$qualificationRoot\request.bin") -ceq 'sealed')
        $this.LastRunTime=[datetime]::Now
        switch ($Case) {
            'failed' { $this.LastTaskResult=56 }
            'old' { $this.LastRunTime=[datetime]::Now.AddHours(-1) }
            'replacement' { $this.Definition.RegistrationInfo.Description='different' }
        }
    }
    $folder=[pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTasks {
        Expect-Observation ($args[0] -eq 1)
        if ($Case -ceq 'collision' -or ($sim.registered -and !$sim.removed)) { return @{Name='aegis 5.6 roth observe'} }
    }
    $folder | Add-Member ScriptMethod GetTask { Expect-Observation ($args[0] -ceq $name); return $job }
    $folder | Add-Member ScriptMethod RegisterTaskDefinition {
        $d=$args[1]
        $line='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth56\worker.ps1" -RunTag '+$check.run
        Expect-Observation ($args[0] -ceq $name -and !$d.Settings.Enabled -and !$d.Triggers.Count -and
            $d.Actions.Entry.Arguments -ceq $line -and $d.Principal.UserId -ceq $check.sid -and
            $d.Principal.RunLevel -eq 0 -and $d.Settings.ExecutionTimeLimit -ceq 'PT40M' -and
            $args[2] -eq 50 -and $args[3] -ceq "$env:COMPUTERNAME\AegisSvc" -and $args[4] -ceq 'dummy' -and
            $args[5] -eq 1 -and $args[6] -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)' -and $sim.prompts -eq 1)
        $sim.registered++
        switch ($Case) {
            'race' { throw 'Collision' }
            'trigger' { $d.Triggers.Count=1 }
            'admin' { $d.Principal.RunLevel=1 }
            'identity' { $d.Principal.UserId=$check.sid+'9' }
            's4u' { $d.Principal.LogonType=2 }
            'action' { $d.Actions.Entry.Arguments+=' -Other' }
            'restart' { $d.Settings.RestartCount=1 }
            'unbounded' { $d.Settings.ExecutionTimeLimit='PT0S' }
        }
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        Expect-Observation ($args[0] -ceq $name -and $args[1] -eq 0 -and !$job.Enabled -and
            ![IO.File]::Exists("$qualificationRoot\request.bin"))
        $sim.removed++
    }
    $scheduler=[pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod GetFolder { return $folder }
    $scheduler | Add-Member ScriptMethod NewTask { return $definition }
    function Get-LocalUser($Name) { return $Name }
    function Assert-AegisServiceUser($Account,$Pinned) {
        Expect-Observation ($Account -ceq 'AegisSvc' -and $Pinned -ceq $check.sid)
        $sim.identity++
        if ($Case -ceq 'user-changed' -and $sim.identity -eq 2) { throw 'Identity changed' }
    }
    function Get-Credential($UserName,$Message) {
        $sim.prompts++
        if ($sim.prompts -eq 1) {
            Expect-Observation ($UserName -ceq "$env:COMPUTERNAME\AegisSvc" -and $Message)
            if ($Case -ceq 'cancel') { return }
            $value='dummy'
        } else {
            Expect-Observation ($UserName -ceq 'RothAccountNumber' -and $Message.Contains('leading zeros') -and
                $sim.registered -eq 1 -and !$job.Enabled)
            if ($Case -ceq 'declined') { return }
            $value=if ($Case -ceq 'invalid') { '00-abc' } else { '001245Ab' }
        }
        $secure=[Security.SecureString]::new()
        foreach ($ch in $value.ToCharArray()) { $secure.AppendChar($ch) }
        return [pscredential]::new($UserName,$secure)
    }
    function Protect-RothObservationInput($Bytes,$Tag) {
        $sim.raw=$Bytes
        $data=[Text.Encoding]::ASCII.GetString($Bytes) | ConvertFrom-Json
        Assert-RothObservationRequest $data $Tag $check.sid $check.build $check.support $check.engine (
            [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds())
        Expect-Observation ($Tag -ceq $check.run -and $data.account_number -is [string] -and
            $data.account_number -ceq '001245Ab' -and $data.issued -is [long] -and $sim.prompts -eq 2)
        foreach ($key in 'run','sid','build','support','engine') { Expect-Observation ($data.$key -ceq $check.$key) }
        $sim.sealed++
        return ,([Text.Encoding]::ASCII.GetBytes('sealed'))
    }
    function Write-AegisQualificationFile($Leaf,$Bytes) {
        Expect-Observation ($Leaf -ceq ($check.run+'.tmp'))
        [IO.File]::WriteAllBytes("$qualificationRoot\$Leaf",$Bytes)
        if ($Case -ceq 'partial') { throw 'Interrupted' }
    }
    function Get-Acl($LiteralPath) { return 'synthetic' }
    function Assert-AegisProbeAcl($Acl,$Sid) { Expect-Observation ($Acl -ceq 'synthetic' -and $Sid -ceq $check.sid) }
    function Start-Sleep { $sim.waited++; Expect-Observation ($sim.waited -eq 1) }
    $ok=$false
    try { $issued=Invoke-RothObservationTask $scheduler $check; $ok=$true } catch { }
    Expect-Observation ($ok -eq ($Case -ceq 'ok'))
    if ($ok) { Expect-Observation ($issued -is [long] -and $issued -le [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()) }
    $started=$Case -cin 'ok','failed','old','running','replacement'
    Expect-Observation ($sim.started -eq [int]$started -and
        $sim.sealed -eq [int]($started -or $Case -ceq 'partial') -and
        $sim.removed -eq [int]($Case -cin 'ok','failed','declined','invalid','partial') -and
        $sim.registered -eq [int]($Case -cnotin 'collision','cancel','user-changed'))
    if ($sim.registered -and $Case -cne 'replacement') { Expect-Observation (!$job.Enabled) }
    if ($sim.raw) { Expect-Observation (@($sim.raw | Where-Object { $_ -ne 0 }).Count -eq 0) }
    Expect-Observation ([IO.Directory]::GetFileSystemEntries($qualificationRoot).Length -eq 0)
}

$qualificationRoot=Join-Path ([IO.Path]::GetTempPath()) ([IO.Path]::GetRandomFileName())
$null=New-Item -ItemType Directory -Path $qualificationRoot -ErrorAction Stop
try {
    foreach ($case in 'ok','failed','old','running','replacement','collision','race','trigger','admin','s4u',
                      'identity','action','restart','unbounded','cancel','declined','invalid','partial','user-changed') {
        Test-RothObservationTaskCase $case
    }
    # Falsifier. With no readback validation a substituted task reaches Run.
    Reject-Observation {
        function Assert-RothObservationDefinition {}
        Test-RothObservationTaskCase 'trigger'
    }
} finally { [IO.Directory]::Delete($qualificationRoot,$false) }

$now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
$row=[ordered]@{run=$check.run;observed=$now;report=[ordered]@{
    result='blocked';reason='identity';identity=$false;roth='unknown';obligations='unknown'
    positions=-1;orders=-1;assets=0;funding='unchecked';equities=0;sleeve=$false;intended=21
    close='2026-12-30';held=$true;bound=$false;trading=$false;settlement='unknown';marginAgreement='unknown';liveLimit='unset'
}}
$text=$row | ConvertTo-Json -Depth 8 -Compress
$result=ConvertFrom-RothObservationResult $text $check ($now-1000) $now
Expect-Observation ($result.held -and !$result.trading -and $result.reason -ceq 'identity' -and !$result.PSObject.Properties['run'])
Reject-Observation { ConvertFrom-RothObservationResult $text $check ($now+1) ($now+10) }
Reject-Observation { ConvertFrom-RothObservationResult $text $check ($now-100) ($now-1) }
Reject-Observation { ConvertFrom-RothObservationResult $text $check ($now-2400001) $now }
foreach ($bad in $text.Replace($check.run,'2'*32),$text.Replace('true','false'),
    $text.Replace('"held":','"held":false,"held":'),$text.Replace('"held":','"extra":0,"held":')) {
    Reject-Observation { ConvertFrom-RothObservationResult $bad $check ($now-1000) $now }
}
'PASS isolated observation task, protected input, cleanup and result validation'
