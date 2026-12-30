#requires -Version 5.1
param([Parameter(Mandatory=$true)][string]$TemporaryRoot)
. "$PSScriptRoot\support_install.ps1"

function Expect($Ok) { if (!$Ok) { throw "Support regression at line $($MyInvocation.ScriptLineNumber)" } }
function Denied([scriptblock]$Work) {
    try { $null=& $Work } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}
foreach ($hour in '07:35','08:20','09:04','16:25','17:10','17:54') {
    Denied { Assert-AegisSupportWindow ([datetime]"2026-12-30 $hour") $false }
}
foreach ($hour in '06:30','13:30','14:20','14:45','15:15','16:10','18:50','20:20') {
    Denied { Assert-AegisSupportWindow ([datetime]"2026-12-30 $hour") $true }
}
foreach ($hour in '09:20','12:05','14:55','15:14','18:55','19:14') {
    Assert-AegisSupportWindow ([datetime]"2026-12-30 $hour") $true
}

$root=Join-Path $TemporaryRoot ('switch-'+[guid]::NewGuid().ToString('N'))
$state="$root\AegisMaxWatch\state"
$null=[IO.Directory]::CreateDirectory($state)
$now=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
$path="$state\report.json"
$sample=@{ready=$true;lastHeartbeat=$now-180000;checkedAt=$now-10000}
try {
    [IO.File]::WriteAllText($path,($sample|ConvertTo-Json))
    $null=Get-AegisSupportReport $root
    foreach ($change in @(@{ready='true'},@{ready=$false},@{checkedAt=$now+60000},
        @{lastHeartbeat=$now},@{lastHeartbeat=$now-500000},@{checkedAt=$now-160000})) {
        $bad=@{}+$sample
        foreach ($key in $change.Keys) { $bad[$key]=$change[$key] }
        [IO.File]::WriteAllText($path,($bad|ConvertTo-Json))
        Denied { Get-AegisSupportReport $root }
    }
} finally {
    [IO.File]::Delete($path)
    [IO.Directory]::Delete($state)
    [IO.Directory]::Delete("$root\AegisMaxWatch")
    [IO.Directory]::Delete($root)
}

function New-FakeTask($Role,$Enabled) {
    $task=[pscustomobject]@{Enabled=$Enabled;Role=$Role;Instances=[int]($Enabled -and $Role -ceq 'Display')
        NextRunTime=[datetime]::Now.AddDays(1);State=3}
    $task | Add-Member ScriptMethod GetInstances { param($Flags) return @{Count=$this.Instances} }
    $task | Add-Member ScriptMethod Stop {
        param($Flags)
        if ($this.Role -cne 'Display') { throw 'Stopped a writer' }
        $this.Instances=0
    }
    $task | Add-Member ScriptMethod Run {
        param($Unused)
        if (!$this.Enabled) { throw 'Disabled task' }
        if ($this.Role -ceq 'Display') { $this.Instances=1 }
        if ($this.Role -ceq 'Watch') { $script:stamp++ }
    }
    return $task
}
function New-FakeGroup {
    $c=@{originals=@{};owner='owner';sid='service';local='owner';service='service';build='test'
        roles=@('Display','Watch','Backup');old=@{};new=@{};probe=@{Enabled=$true};folder=@{}}
    foreach ($role in $c.roles) {
        $c.old[$role]=New-FakeTask $role $true
        $c.new[$role]=New-FakeTask $role $false
    }
    $c.new.Check=New-FakeTask Check $false
    return $c
}

# Detached display checks use synthetic task XML and a fake, identity-bound
# handle. Never consult the actual network stack or process table.
function New-DisplayFixture([bool]$Service) {
    $name=if ($Service) { 'Aegis 5.3 Display' } else { 'Aegis-Max-Display' }
    $user=if ($Service) { 'AegisSvc' } else { 'Operator' }
    $sid=if ($Service) { 'S-1-5-21-121-232-343-1004' } else { 'S-1-5-21-121-232-343-1001' }
    $node="$env:ProgramFiles\nodejs\node.exe"
    $root="C:\Users\$user\AppData\Local\AegisMax"
    $app="$root\app-"+('a'*40)
    $server="$app\rebuild\aegis_display\server.mjs"
    $options=('--permission "--allow-fs-read={0}" "--allow-fs-read={1}\state\view.json" ' +
        '"--allow-fs-read={1}\display.env" "--env-file={1}\display.env" "--allow-fs-read={1}\state\health.json" ' +
        '"--allow-fs-read={1}\push\sender.env" "--allow-fs-read={1}\push\queue" "--allow-fs-write={1}\push\queue" ' +
        '"--env-file={1}\push\sender.env" "{2}"') -f $app,$root,$server
    $arguments='"'+$node+'" '+$options
    $job=New-FakeTask Display $false
    $job.State=1
    $job | Add-Member NoteProperty Name $name
    $job | Add-Member NoteProperty Path "\$name"
    $job | Add-Member NoteProperty Xml @"
<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
 <RegistrationInfo><URI>\$name</URI></RegistrationInfo>
 <Principals><Principal><UserId>$sid</UserId></Principal></Principals>
 <Actions><Exec><Command>$env:SystemRoot\System32\conhost.exe</Command>
 <Arguments>--headless $arguments</Arguments><WorkingDirectory>$app\rebuild\aegis_display</WorkingDirectory></Exec></Actions>
</Task>
"@
    $started=([datetime]'2026-12-30T19:01:00Z').ToUniversalTime()
    $info=@{pid=12345;started=$started;sid=$sid;path=$node;arguments=$arguments}
    $handle=[pscustomobject]@{Id=$info.pid;StartTime=$started.ToLocalTime();HasExited=$false;Kills=0;Wait=0;Disposed=$false}
    $handle | Add-Member ScriptMethod Kill {
        $this.Kills++
        $this.HasExited=$true
    }
    $handle | Add-Member ScriptMethod WaitForExit {
        param($Milliseconds)
        $this.Wait=$Milliseconds
        return $this.HasExited
    }
    $handle | Add-Member ScriptMethod Dispose { $this.Disposed=$true }
    return @{job=$job;info=$info;handle=$handle;sid=$sid;duringBind='';listening=$true}
}
function Get-AegisLocalRoot { return 'C:\Users\Operator\AppData\Local' }
function Assert-AegisTaskFile($Root,$Relative) {
    Expect ($Root -ceq (Get-AegisLocalRoot))
    Expect ($Relative -ceq ('AegisMax\app-'+('a'*40)+'\rebuild\aegis_display\server.mjs'))
}
function Get-AegisListener { return ($script:displayTest.listening -and !$script:displayTest.handle.HasExited) }
function Get-AegisListenerInfo {
    Assert-AegisSchedule (Get-AegisListener)
    return (@{}+$script:displayTest.info)
}
function Get-AegisDisplayHandle($Id) {
    $d=$script:displayTest
    Expect ($Id -eq 12345)
    switch ($d.duringBind) {
        'owner' { $d.info.sid='S-1-5-21-121-232-343-2002' }
        'pid' { $d.info.pid++ }
        'started' { $d.info.started=$d.info.started.AddMinutes(1) }
        'args' { $d.info.arguments+=' extra' }
        'restart' { $d.job.Enabled=$true }
        'instance' { $d.job.Instances=1 }
        'listener' { $d.listening=$false }
    }
    return $d.handle
}
foreach ($serviceTask in $false,$true) {
    $displayTest=New-DisplayFixture $serviceTask
    $d=$displayTest
    Expect ((Assert-AegisListener $d.sid $d.job).pid -eq $d.info.pid)
    # conhost may strip quotes around arguments which have no spaces.
    $d.info.arguments=$d.info.arguments -creplace '"([^" ]+)"','$1'
    Expect ((Assert-AegisListener $d.sid $d.job).pid -eq $d.info.pid)
    $d.handle.StartTime=$d.handle.StartTime.AddTicks(9)
    Stop-AegisDetachedDisplay $d.job $d.sid
    Expect ($d.handle.Kills -eq 1 -and $d.handle.Wait -eq 10000 -and $d.handle.Disposed)
}
foreach ($alter in 'owner','extra','path','options','job','uri','principal','mixed','enabled','active','reused','wrongId') {
    $displayTest=New-DisplayFixture $true
    $d=$displayTest
    switch ($alter) {
        'owner' { $d.info.sid='S-1-5-21-121-232-343-2002' }
        'extra' { $d.info.arguments+=' extra' }
        'path' { $d.info.path='C:\unexpected\node.exe' }
        'options' { $d.info.arguments=$d.info.arguments.Replace('--permission','--allow-child-process') }
        'job' { $d.job.Name='Aegis 5.3 Watch' }
        'uri' { $d.job.Xml=$d.job.Xml.Replace('Aegis 5.3 Display','Aegis 5.3 Watch') }
        'principal' { $d.job.Xml=$d.job.Xml.Replace($d.sid,'S-1-5-21-121-232-343-2002') }
        'mixed' { $d.info.arguments=(New-DisplayFixture $false).info.arguments }
        'enabled' { $d.job.Enabled=$true }
        'active' { $d.job.Instances=1 }
        'reused' { $d.handle.StartTime=$d.handle.StartTime.AddSeconds(1) }
        'wrongId' { $d.handle.Id++ }
    }
    Denied { Stop-AegisDetachedDisplay $d.job $d.sid }
    Expect ($d.handle.Kills -eq 0)
}
foreach ($change in 'owner','pid','started','args','restart','instance','listener') {
    $displayTest=New-DisplayFixture $false
    $d=$displayTest
    $d.duringBind=$change
    Denied { Stop-AegisDetachedDisplay $d.job $d.sid }
    Expect ($d.handle.Kills -eq 0 -and $d.handle.Disposed)
}

function Assert-AegisSupportWindow {}
function Start-Sleep {}
function Get-AegisBackupLock { return [IO.MemoryStream]::new() }
function Get-AegisListener { return ($script:group.old.Display.Instances+$script:group.new.Display.Instances) -gt 0 }
function Assert-AegisListener($Sid,$Job) {
    $g=$script:group
    if ($Sid -ceq 'service') {
        Expect ($g.new.Display.Instances -eq 1 -and !$g.old.Display.Enabled -and !$g.old.Backup.Enabled -and !$g.old.Watch.Enabled)
        if ($script:fault -ceq 'listener') { throw 'failed display' }
    } else { Expect ($g.old.Display.Instances -eq 1 -and !$g.new.Display.Enabled) }
    $expected=if ($Sid -ceq 'service') { $g.new.Display } else { $g.old.Display }
    Expect ([object]::ReferenceEquals($Job,$expected))
    return @{sid=$Sid;pid=12345}
}
function Get-AegisSupportReport($Root,[switch]$Frozen) { return @{checkedAt=$script:stamp;lastHeartbeat=1;ready=$true} }
function Copy-AegisSupportRecords($From,$To) {
    Expect (!(Get-AegisListener))
    $script:records+=$To
}
function Copy-AegisStoppedQueue($From,$To) {
    Expect (!(Get-AegisListener))
    $script:queue+=$To
}
function Invoke-AegisSupportLinux($Context,$Command) {
    if ($script:fault -ceq $Command) { throw 'projector failure' }
    if ($Command -ceq 'Switch') { $script:redirected=$true }
    if ($Command -ceq 'Rollback') { $script:redirected=$false }
}
function Get-AegisSupportJob {
    if ($script:fault -ceq 'registration') { throw 'unexpected task' }
}
function Test-AegisQualificationJob($Job) { $Job.Enabled=$true; return 53 }
foreach ($fault in 'none','Switch','listener','Verify','registration','busy') {
    $group=New-FakeGroup
    $stamp=1
    $redirected=$false
    $queue=@()
    $records=@()
    Denied { Test-AegisSupportGroup $group }
    Expect (!$group.new.Check.Enabled)
    if ($fault -ceq 'busy') { $group.old.Backup.Instances=1 }
    if ($fault -ceq 'none') {
        Switch-AegisSupportGroup $group
        Expect ($redirected -and !$group.probe.Enabled -and $stamp -eq 2)
        foreach ($role in $group.roles) { Expect (!$group.old[$role].Enabled -and $group.new[$role].Enabled) }
        $fault='CheckRollback'
        Denied { Undo-AegisSupportSwitch $group $true $true }
        foreach ($role in $group.roles) { Expect ($group.new[$role].Enabled) }
        $fault='none'
        Undo-AegisSupportSwitch $group $true $true
    } else { Denied { Switch-AegisSupportGroup $group } }
    Expect (!$redirected -and $group.probe.Enabled -and $group.old.Display.Instances -eq 1)
    foreach ($role in $group.roles) { Expect ($group.old[$role].Enabled -and !$group.new[$role].Enabled) }
    $expected=if ($fault -ceq 'busy') { '' } elseif ($fault -ceq 'Switch') { 'service' } else { 'service,owner' }
    Expect (($queue -join ',') -ceq $expected -and ($records -join ',') -ceq $expected)
}
Write-Output 'PASS support scheduling, heartbeat freshness, single publisher, failed switch and rollback'
