#requires -Version 5.1
# Synthetic XML and fake scheduler. No registration, local user lookup or credential dialog.
. "$PSScriptRoot\unattended.ps1"
. "$PSScriptRoot\service_account.ps1"
. "$PSScriptRoot\support_jobs.ps1"

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Support task regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Expect-Blocked([scriptblock]$Operation) {
    try { $null = & $Operation } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$fixture='C:\Users\Owner\AppData\Local'
$service='C:\Users\AegisSvc\AppData\Local'
$old='a'*40
$next='b'*40
$pinned='S-1-5-21-121-232-343-1004'
$items=@{}
$clock='Pacific Standard Time'
$serviceSid=$pinned
function Get-AegisLocalRoot { return $script:fixture }
function Get-AegisSupportZone { return $script:clock }
function Assert-AegisTaskFile([string]$Root,[string]$Relative) { Expect ($Root -ceq $script:fixture) }
function Get-LocalUser([string]$Name) { Expect ($Name -ceq 'AegisSvc'); return $script:serviceSid }
function Assert-AegisServiceUser($Account,$Sid) { Assert-AegisSchedule ($Account -ceq $Sid) }

function New-Fixture($Role) {
    $name=Get-AegisTaskName $Role
    $command="$env:SystemRoot\System32\conhost.exe"
    $minutes=@{Display='PT0S';Watch='PT50S';Backup='PT45M'}[$Role]
    $wd=''
    $node='--headless "'+"$env:ProgramFiles\nodejs\node.exe"+'" '
    $backup="$fixture\AegisMaxBackup"
    if ($Role -ceq 'Backup') {
        $command="$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
        $line='-NoProfile -NonInteractive -File "'+"$backup\app-$old\rebuild\aegis_backup\backup.ps1"+'" -Mode Backup -Share "\\nas.invalid\home\AegisMaxBackup"'
        $triggers=foreach ($time in '08:20','17:10') {
            "<CalendarTrigger><StartBoundary>2026-12-29T$time" + ':00-08:00</StartBoundary>' +
            '<ScheduleByWeek><WeeksInterval>1</WeeksInterval><DaysOfWeek>' +
            '<Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek></ScheduleByWeek></CalendarTrigger>'
        }
    } else {
        if ($Role -ceq 'Display') {
            $period='PT2M'
            $dir="$fixture\AegisMax"
            $app="$dir\app-$old\rebuild\aegis_display"
            $line=$node + (('--permission "--allow-fs-read={0}\app-{1}" "--allow-fs-read={0}\state\view.json" ' +
                '"--allow-fs-read={0}\display.env" "--env-file={0}\display.env" "--allow-fs-read={0}\state\health.json" ' +
                '"--allow-fs-read={0}\push\sender.env" "--allow-fs-read={0}\push\queue" "--allow-fs-write={0}\push\queue" ' +
                '"--env-file={0}\push\sender.env" "{2}\server.mjs"') -f $dir,$old,$app)
        } else {
            $period='PT1M'
            $dir="$fixture\AegisMaxWatch"
            $app="$dir\app-$old"
            $line=$node + (('"--permission" "--allow-fs-read={0}" "--allow-fs-read={1}\settings.json" ' +
                '"--allow-fs-read={1}\state" "--allow-fs-write={1}\state" "--allow-fs-read={2}\status.json" ' +
                '"--allow-fs-read={2}\receipts" "{0}\watch.mjs"') -f $app,$dir,$backup)
        }
        $wd="<WorkingDirectory>$app</WorkingDirectory>"
        $triggers='<LogonTrigger/><TimeTrigger><StartBoundary>2026-12-29T17:00:00-08:00</StartBoundary>' +
            "<Repetition><Interval>$period</Interval></Repetition></TimeTrigger>"
    }
    return [xml]@"
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
 <RegistrationInfo><URI>\$name</URI></RegistrationInfo>
 <Triggers>$triggers</Triggers>
 <Principals><Principal><UserId>S-1-5-21-121-232-343-1001</UserId><LogonType>InteractiveToken</LogonType></Principal></Principals>
 <Settings><ExecutionTimeLimit>$minutes</ExecutionTimeLimit><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy></Settings>
 <Actions><Exec><Command>$command</Command><Arguments>$line</Arguments>$wd</Exec></Actions>
</Task>
"@
}

$scheduler=[pscustomobject]@{Connected=$true}
$folder=[pscustomobject]@{Counter=0;Tamper=$false}
$folder | Add-Member ScriptMethod GetTask { param($Name) return $script:items[$Name] }
$folder | Add-Member ScriptMethod GetTasks { param($Flag) Expect ($Flag -eq 1);return $script:items.Values }
$folder | Add-Member ScriptMethod RegisterTask {
    param($Name,$Xml,$Flags,$Account,$Secret,$Type,$Dacl)
    Expect ($Flags -eq 50 -and $Account -ieq "$env:COMPUTERNAME\AegisSvc" -and $Type -eq 1 -and
        $Secret.Length -eq 1 -and $Dacl -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $this.Counter++
    if ($this.Tamper) { $Xml=$Xml.Replace('--permission','--allow-child-process') }
    $job=[pscustomobject]@{Name=$Name;Path="\$Name";Xml=$Xml;Enabled=$false;State=1}
    $job | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    $script:items[$Name]=$job
}
$original=@{}
$before=@{}
foreach ($label in 'Display','Watch','Backup') {
    $original[$label]=New-Fixture $label
    $before[$label]=$original[$label].OuterXml
}
$dummy=[Security.SecureString]::new()
$dummy.AppendChar('x')
$cred=[pscredential]::new("$env:COMPUTERNAME\AegisSvc",$dummy)
try {
    $clock='UTC'
    Expect-Blocked { Register-AegisSupportJob $scheduler $folder Display $pinned $cred $next $original }
    $clock='Pacific Standard Time'
    $serviceSid='S-1-5-21-121-232-343-1010'
    Expect-Blocked { Register-AegisSupportJob $scheduler $folder Display $pinned $cred $next $original }
    $serviceSid=$pinned
    Expect ($folder.Counter -eq 0)
    foreach ($role in 'Display','Watch','Backup','Check') {
        $job=Register-AegisSupportJob $scheduler $folder $role $pinned $cred $next $original
        $xml=$job.Xml
        Expect ($job.Name -ceq "Aegis 5.3 $role" -and !$job.Enabled -and !$xml.Contains($fixture) -and
            $xml.Contains($service) -and $xml.Contains('<LogonType>Password</LogonType>'))
        Expect-Blocked { Register-AegisSupportJob $scheduler $folder $role $pinned $cred $next $original }
        if ($role -in 'Watch','Display') {
            Expect ($xml.Contains('<BootTrigger') -and !$xml.Contains('LogonTrigger'))
            $release=if($role -eq 'Watch'){$next}else{$old}
            Expect ($xml.Contains("app-$release"))
        } else {
            $leaf=if ($role -eq 'Backup') { 'bridge.ps1' } else { 'support_check.ps1' }
            $path="$service\AegisMaxBackup\app-$next\rebuild\aegis_backup\$leaf"
            Expect (([xml]$xml).Task.Actions.Exec.Arguments -ceq ('-NoProfile -NonInteractive -File "'+$path+'"'))
            Expect (!$xml.Contains('-08:00') -and !$xml.Contains('BootTrigger') -and !$xml.Contains('LogonTrigger'))
        }
        $changes=@(
            $xml.Replace('Password','S4U'),
            $xml.Replace($pinned,'S-1-5-21-121-232-343-1005'),
            $xml.Replace($service,$fixture),
            $xml.Replace('IgnoreNew','Parallel'),
            $xml.Replace('</Arguments>',' -unexpected</Arguments>'),
            $xml.Replace('<Settings>','<Settings><RestartOnFailure><Count>3</Count></RestartOnFailure>')
        )
        if ($role -eq 'Backup') {
            $changes+=$xml.Replace('08:20:00','08:20:00-08:00')
            $changes+=$xml.Replace('17:10:00','08:20:00')
            $changes+=$xml.Replace('2026-12-29','3026-12-29')
            $changes+=$xml.Replace('<Friday','<Saturday')
            $changes+=$xml.Replace('<Settings>','<Settings><StartWhenAvailable>true</StartWhenAvailable>')
        } elseif ($role -eq 'Check') {
            $changes+=($xml -creplace '<Triggers( ?/>|></Triggers>)','<Triggers><LogonTrigger/></Triggers>')
        } else {
            $changes+=$xml.Replace('BootTrigger','LogonTrigger')
            $changes+=$xml.Replace('</Repetition>','<StopAtDurationEnd>true</StopAtDurationEnd></Repetition>')
            $changes+=$xml.Replace('</Interval>','</Interval><Duration>PT1H</Duration>')
            $changes+=$xml.Replace('--permission','--allow-child-process')
        }
        foreach ($changed in $changes) {
            Expect ($xml -cne $changed)
            $job.Xml=$changed
            Expect-Blocked { Get-AegisSupportJob $folder $role $pinned $next $original $false }
        }
        $job.Enabled=$true
        $job.Xml=$xml.Replace('<Enabled>false</Enabled>','<Enabled>true</Enabled>')
        $null=Get-AegisSupportJob $folder $role $pinned $next $original $true
        Expect-Blocked { Get-AegisSupportJob $folder $role $pinned $next $original $false }
    }
    Expect ($folder.Counter -eq 4)
    $retry='<RestartOnFailure><Count>3</Count><Interval>PT5M</Interval></RestartOnFailure>'
    $stop='<StopAtDurationEnd>true</StopAtDurationEnd>'
    $installed=@{}+$original
    $installed.Display=[xml]$before.Display.Replace('<Settings>',"<Settings>$retry").Replace('</Repetition>',"$stop</Repetition>")
    $display=New-AegisSupportDefinition $scheduler Display $pinned $next $installed
    $xml=$display.OuterXml
    Expect ($xml.Contains($retry) -and $xml.Contains($stop))
    foreach ($bad in @($xml.Replace($retry,''),$xml.Replace('PT5M','PT4M'),$xml.Replace('<Count>3','<Count>4'),
                        $xml.Replace($stop,''),$xml.Replace($stop,'<StopAtDurationEnd>false</StopAtDurationEnd>'))) {
        Expect-Blocked { Assert-AegisSupportDefinition ([xml]$bad) Display $pinned $next $installed $false }
    }
    Expect-Blocked { Assert-AegisSupportDefinition $display Display $pinned $next $original $false }
    $installed.Watch=[xml]$before.Watch.Replace('<Settings>',"<Settings>$retry")
    Expect-Blocked { New-AegisSupportDefinition $scheduler Watch $pinned $next $installed }
    $installed.Watch=[xml]$before.Watch.Replace('</Repetition>',"$stop</Repetition>")
    $watch=New-AegisSupportDefinition $scheduler Watch $pinned $next $installed
    Expect ($watch.OuterXml.Contains($stop))
    Expect-Blocked { Assert-AegisSupportDefinition ([xml]$watch.OuterXml.Replace($stop,'')) Watch $pinned $next $installed $false }
    foreach ($key in $original.Keys) { Expect ($before[$key] -ceq $original[$key].OuterXml) }
    $items.Clear()
    $folder.Tamper=$true
    Expect-Blocked { Register-AegisSupportJob $scheduler $folder Display $pinned $cred $next $original }
    # Falsify the readback guard. The same tampered scheduler action now escapes.
    & {
        $script:items.Clear()
        function Assert-AegisSupportDefinition {}
        $changed=Register-AegisSupportJob $scheduler $folder Display $pinned $cred $next $original
        Expect ($changed.Xml.Contains('--allow-child-process'))
    }
} finally { $dummy.Dispose() }
Write-Output 'PASS isolated support definitions, restrictions, slot times and readback falsifier'
