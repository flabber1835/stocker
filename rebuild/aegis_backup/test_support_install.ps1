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

function Assert-AegisSupportWindow {}
function Start-Sleep {}
function Get-AegisBackupLock { return [IO.MemoryStream]::new() }
function Get-AegisListener { return ($script:group.old.Display.Instances+$script:group.new.Display.Instances) -gt 0 }
function Assert-AegisListener($Sid) {
    $g=$script:group
    if ($Sid -ceq 'service') {
        Expect ($g.new.Display.Instances -eq 1 -and !$g.old.Display.Enabled -and !$g.old.Backup.Enabled -and !$g.old.Watch.Enabled)
        if ($script:fault -ceq 'listener') { throw 'failed display' }
    } else { Expect ($g.old.Display.Instances -eq 1 -and !$g.new.Display.Enabled) }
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
