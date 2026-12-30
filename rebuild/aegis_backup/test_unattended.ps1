#requires -Version 5.1
# Synthetic task definitions and fake scheduler. No scheduler, credential UI, network or WSL access.
[CmdletBinding()]
param([string]$TemporaryRoot = [IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\unattended.ps1"

function Expect([bool]$Condition) {
    if (!$Condition) { throw "Task regression at line $($MyInvocation.ScriptLineNumber)" }
}

$base = (Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$token = 'Aegis-Task-' + [guid]::NewGuid().ToString('N')
$script:local = [IO.Path]::Combine($base,$token)
$old = 'a' * 40
$next = 'b' * 40
$owner = [pscustomobject]@{Name='TEST\Owner'; User=@{Value='S-1-5-21-123-456-789-1001'}}
$vault = "$script:local\AegisMaxBackup"
$watch = "$script:local\AegisMaxWatch"
$display = "$script:local\AegisMax"
$unc = '\\nas.invalid\backup\Aegis Max'
$script:prompts = 0
$script:cancel = $false

function Get-AegisLocalRoot { return $script:local }
function Get-AegisOwnerCredential($Owner) {
    $script:prompts++
    if ($script:cancel) { throw 'Synthetic cancellation' }
    $dummy = [Security.SecureString]::new()
    $dummy.AppendChar('x')
    return [pscredential]::new($Owner.Name,$dummy)
}

function New-TestFolder($Role) {
    $name = Get-AegisTaskName $Role
    $node = '--headless "' + "$env:ProgramFiles\nodejs\node.exe" + '" '
    $command = "$env:SystemRoot\System32\conhost.exe"
    $wd = ''
    $settings = ''
    if ($Role -eq 'Backup') {
        $limit = 'PT45M'
        $command = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
        $arguments = '-NoProfile -NonInteractive -File "' + "$vault\app-$old\rebuild\aegis_backup\backup.ps1" +
            '" -Mode Backup -Share "' + $unc + '"'
        $triggers = foreach ($time in @('08:20','17:10')) {
            "<CalendarTrigger><StartBoundary>2026-12-29T$time" + ':00-08:00</StartBoundary>' +
                '<ScheduleByWeek><WeeksInterval>1</WeeksInterval><DaysOfWeek>' +
                '<Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek></ScheduleByWeek></CalendarTrigger>'
        }
    } else {
        if ($Role -eq 'Watch') {
            $interval = 'PT1M'
            $limit = 'PT50S'
            $wd = "$watch\app-$old"
            $arguments = $node + '"--permission" "--allow-fs-read=' + $wd +
                '" "--allow-fs-read=' + "$watch\settings.json" + '" "--allow-fs-read=' + "$watch\state" +
                '" "--allow-fs-write=' + "$watch\state" + '" "--allow-fs-read=' + "$vault\status.json" +
                '" "--allow-fs-read=' + "$vault\receipts" + '" "' + "$wd\watch.mjs" + '"'
        } else {
            $interval = 'PT2M'
            $limit = 'PT0S'
            $settings = '<StartWhenAvailable>true</StartWhenAvailable>'
            $wd = "$display\app-$old\rebuild\aegis_display"
            $arguments = $node + '--permission "--allow-fs-read=' + "$display\app-$old" +
                '" "--allow-fs-read=' + "$display\state\view.json" + '" "--allow-fs-read=' + "$display\display.env" +
                '" "--env-file=' + "$display\display.env" + '" "--allow-fs-read=' + "$display\state\health.json" +
                '" "--allow-fs-read=' + "$display\push\sender.env" + '" "--allow-fs-read=' + "$display\push\queue" +
                '" "--allow-fs-write=' + "$display\push\queue" + '" "--env-file=' + "$display\push\sender.env" +
                '" "' + "$wd\server.mjs" + '"'
        }
        $wd = "<WorkingDirectory>$wd</WorkingDirectory>"
        $triggers = '<LogonTrigger/><TimeTrigger><StartBoundary>2026-12-29T17:00:00-08:00</StartBoundary>' +
            "<Repetition><Interval>$interval</Interval></Repetition></TimeTrigger>"
    }
    $xml = @"
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
 <RegistrationInfo><URI>\$name</URI></RegistrationInfo>
 <Triggers>$triggers</Triggers>
 <Principals><Principal><UserId>$($owner.User.Value)</UserId><LogonType>InteractiveToken</LogonType></Principal></Principals>
 <Settings><ExecutionTimeLimit>$limit</ExecutionTimeLimit><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>$settings</Settings>
 <Actions><Exec><Command>$command</Command><Arguments>$arguments</Arguments>$wd</Exec></Actions>
</Task>
"@
    $folder = [pscustomobject]@{name=$name; Xml=$xml; updates=0; login=0; fail=$false; normalize=$false; stale=$false}
    $folder | Add-Member ScriptMethod GetTask {
        param($Name)
        Expect ($Name -ceq $this.name)
        return $this
    }
    $folder | Add-Member ScriptMethod RegisterTask {
        param($Name,$Xml,$Flags,$User,$Secret,$Type)
        Expect ($Name -ceq $this.name -and $Flags -eq 52 -and $User -ceq 'TEST\Owner')
        Expect (($Type -eq 1) -eq [bool]$Secret)
        if ($this.fail) { throw 'Synthetic scheduler refusal' }
        $this.updates++
        $this.login = $Type
        if (!$this.stale) { $this.Xml = $Xml }
        if ($this.normalize) {
            $this.Xml = $this.Xml.Replace('</StartBoundary>','</StartBoundary><Enabled>true</Enabled>')
        }
    }
    return $folder
}

function Expect-Blocked($Folder, $Role, $Action, $Commit=$next) {
    $count = $Folder.updates
    $blocked = $false
    try { $null = Invoke-AegisTaskPlan $Folder $owner $false $Role $Action $Commit $false }
    catch { $blocked = $true }
    Expect ($blocked -and $count -eq $Folder.updates)
}

Expect (![IO.Directory]::Exists($script:local))
New-AegisPrivateDirectory $script:local
try {
    foreach ($dir in @($vault,$watch,$display)) { New-AegisPrivateDirectory $dir }
    foreach ($release in @($old,$next)) {
        $job = "$vault\app-$release\rebuild\aegis_backup"
        $poll = "$watch\app-$release"
        foreach ($dir in @($job,$poll)) { $null = [IO.Directory]::CreateDirectory($dir) }
        [IO.File]::WriteAllText("$job\backup.ps1",'')
        [IO.File]::WriteAllText("$poll\watch.mjs",'')
    }
    $web = "$display\app-$old\rebuild\aegis_display"
    $null = [IO.Directory]::CreateDirectory($web)
    [IO.File]::WriteAllText("$web\server.mjs",'')
    Write-AegisLocal "$vault\destination.json" @{share=$unc; principal=('e'*64)}

    $backup = New-TestFolder Backup
    $prior = ([xml]$backup.Xml).OuterXml
    $result = Invoke-AegisTaskPlan $backup $owner $false Backup Inspect '' $false
    Expect (!$result.changed -and !$backup.updates -and $result.logon -ceq 'InteractiveToken')
    $result = Invoke-AegisTaskPlan $backup $owner $true Backup Password $next $true
    Expect ($result.changed -and !$result.boot -and !$backup.updates -and !$script:prompts)
    Expect (![IO.Directory]::Exists("$vault\tasks"))
    Expect-Blocked $backup Backup S4U
    Expect-Blocked $backup Backup Stage ('c'*40)
    Expect-Blocked $backup Backup Stage '../other'
    $result = Invoke-AegisTaskPlan $backup $owner $true Backup Stage $next $false
    Expect ($backup.login -eq 3 -and $result.changed -and !$result.boot -and !$script:prompts)
    Expect ($backup.Xml -ceq $prior.Replace($old,$next).Replace('-08:00',''))
    $result = Invoke-AegisTaskPlan $backup $owner $true Backup Stage $next $false
    Expect (!$result.changed -and $backup.updates -eq 1)
    $script:cancel = $true
    Expect-Blocked $backup Backup Password
    $script:cancel = $false
    $backup.fail = $true
    Expect-Blocked $backup Backup Password
    $backup.fail = $false
    $backup.normalize = $true
    $result = Invoke-AegisTaskPlan $backup $owner $false Backup Password $next $false
    Expect ($result.logon -ceq 'Password' -and $backup.login -eq 1 -and $script:prompts -eq 3)
    Expect (($result | ConvertTo-Json) -notmatch 'Owner|nas.invalid')
    $backup.normalize = $false
    $result = Invoke-AegisTaskPlan $backup $owner $false Backup Rollback $next $false
    Expect ($backup.login -eq 3 -and $backup.Xml -ceq $prior)

    foreach ($role in @('Display','Watch')) {
        $folder = New-TestFolder $role
        $prior = ([xml]$folder.Xml).OuterXml
        $result = Invoke-AegisTaskPlan $folder $owner $false $role S4U $next $false
        Expect ($result.logon -ceq 'S4U' -and !$result.boot -and $folder.login -eq 2)
        $expected = $prior.Replace('InteractiveToken','S4U').Replace('<LogonTrigger />','')
        if ($role -eq 'Watch') { $expected = $expected.Replace($old,$next) }
        Expect ($folder.Xml -ceq $expected)
        $result = Invoke-AegisTaskPlan $folder $owner $true $role S4U $next $false
        Expect ($result.boot -and $folder.Xml.Contains('<TimeTrigger>') -and $folder.Xml.Contains('<BootTrigger'))
        $result = Invoke-AegisTaskPlan $folder $owner $true $role Rollback $next $false
        Expect ($folder.Xml -ceq $prior -and $folder.login -eq 3)
    }
    foreach ($entry in @(
        @('Backup','<Friday/>','<Saturday/>'), @('Backup','08:20','08:21'),
        @('Backup','-Mode Backup','-Mode Compare'), @('Backup','nas.invalid','other.invalid'),
        @('Backup','</Settings>','<StartWhenAvailable>true</StartWhenAvailable></Settings>'),
        @('Backup','</Triggers>','<BootTrigger/></Triggers>'), @('Watch','PT1M','PT3M'),
        @('Watch','</Repetition>','<Duration>PT1H</Duration></Repetition>'),
        @('Display','</TimeTrigger>','<Enabled>false</Enabled></TimeTrigger>'),
        @('Backup','</CalendarTrigger>','<Repetition><Interval>PT1H</Interval></Repetition></CalendarTrigger>'),
        @('Watch','--permission','--allow-child-process'), @('Display','IgnoreNew','Parallel'),
        @('Display','</Principal>','<RunLevel>HighestAvailable</RunLevel></Principal>'),
        @('Watch',$owner.User.Value,'S-1-5-18'), @('Watch','</Actions>','<ComHandler/></Actions>')
    )) {
        $folder = New-TestFolder $entry[0]
        $folder.Xml = $folder.Xml.Replace($entry[1],$entry[2])
        Expect-Blocked $folder $entry[0] Stage
    }
    $folder = New-TestFolder Watch
    $folder.stale = $true
    $caught = $false
    try { $null = Invoke-AegisTaskPlan $folder $owner $false Watch Stage $next $false }
    catch { $caught = $true }
    Expect ($caught -and $folder.updates -eq 1)
    Write-Output 'Aegis task checks passed using synthetic definitions and local files.'
} finally {
    $actual = (Resolve-Path -LiteralPath $script:local).ProviderPath
    Expect ($actual -ceq [IO.Path]::Combine($base,$token) -and $token -cmatch '\AAegis-Task-[a-f0-9]{32}\z')
    Remove-Item -LiteralPath $actual -Recurse -Force
}
