#requires -Version 5.1
# Update one existing owner task. No task creation, process starts or credential parameters.
[CmdletBinding(PositionalBinding=$false)]
param(
    [ValidateSet('Display','Watch','Backup')][string]$Task,
    [ValidateSet('Inspect','Stage','S4U','Password','Rollback')][string]$Mode='Inspect',
    [string]$Revision,
    [switch]$DryRun
)
$change = @($Task, $Mode, $Revision, [bool]$DryRun)
. "$PSScriptRoot\backup.ps1"

function Assert-AegisSchedule([bool]$Condition) {
    if (!$Condition) { throw 'Unexpected Aegis task definition' }
}

function Get-AegisTaskName([string]$Role) {
    return @{
        Display='Aegis-Max-Display'
        Watch='Aegis Max external watch'
        Backup='Aegis Max invested backup'
    }[$Role]
}

function Assert-AegisTaskFile([string]$Root, [string]$Relative) {
    $path = $Root
    $parts = $Relative.Split([char]92)
    foreach ($part in $parts) {
        Assert-AegisComponent $part
        $path = [IO.Path]::Combine($path, $part)
        Assert-AegisRegular $path ($path -cne "$Root\$Relative")
        Assert-AegisPrivate $path
    }
}

function Assert-AegisAction($Exec, [string]$Role, [string]$Root) {
    # Validate the entire existing permission list, including order and quoting.
    $match = [regex]::Match($Exec.Arguments, '\\app-([a-f0-9]{40})\\')
    Assert-AegisSchedule $match.Success
    $release = 'app-' + $match.Groups[1].Value
    $backup = "$Root\AegisMaxBackup"
    $node = '--headless "' + "$env:ProgramFiles\nodejs\node.exe" + '" '
    if ($Role -eq 'Backup') {
        Assert-AegisSchedule ($Exec.Command -ieq "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -and
            !$Exec.WorkingDirectory)
        Assert-AegisTaskFile $Root 'AegisMaxBackup\destination.json'
        $pin = [IO.File]::ReadAllText("$backup\destination.json") | ConvertFrom-Json
        $share = (Get-AegisEndpoint $pin.share).Path
        Assert-AegisSchedule ($pin.principal -cmatch '\A[a-f0-9]{64}\z')
        $file = "AegisMaxBackup\$release\rebuild\aegis_backup\backup.ps1"
        $expected = '-NoProfile -NonInteractive -File "{0}" -Mode Backup -Share "{1}"' -f "$Root\$file",$share
    } else {
        Assert-AegisSchedule ($Exec.Command -ieq "$env:SystemRoot\System32\conhost.exe")
        if ($Role -eq 'Watch') {
            $watch = "$Root\AegisMaxWatch"
            $directory = "$watch\$release"
            $file = "AegisMaxWatch\$release\watch.mjs"
            $expected = $node + (('"--permission" "--allow-fs-read={0}" "--allow-fs-read={1}\settings.json" ' +
                '"--allow-fs-read={1}\state" "--allow-fs-write={1}\state" "--allow-fs-read={2}\status.json" ' +
                '"--allow-fs-read={2}\receipts" "{0}\watch.mjs"') -f $directory,$watch,$backup)
        } else {
            $display = "$Root\AegisMax"
            $directory = "$display\$release\rebuild\aegis_display"
            $file = "AegisMax\$release\rebuild\aegis_display\server.mjs"
            $expected = $node + (('--permission "--allow-fs-read={0}\{1}" "--allow-fs-read={0}\state\view.json" ' +
                '"--allow-fs-read={0}\display.env" "--env-file={0}\display.env" "--allow-fs-read={0}\state\health.json" ' +
                '"--allow-fs-read={0}\push\sender.env" "--allow-fs-read={0}\push\queue" "--allow-fs-write={0}\push\queue" ' +
                '"--env-file={0}\push\sender.env" "{2}\server.mjs"') -f $display,$release,$directory)
        }
        Assert-AegisSchedule ($Exec.WorkingDirectory -ceq $directory)
    }
    Assert-AegisSchedule ($Exec.Arguments -ceq $expected)
    Assert-AegisTaskFile $Root $file
    return $release
}

function Assert-AegisDefinition($Doc, $Role, $Sid, $Root) {
    # Omitted optional XML elements select the scheduler defaults.
    Set-StrictMode -Off
    $job = $Doc.Task
    $principal = $job.Principals.Principal
    $settings = $job.Settings
    $triggers = $job.Triggers
    $limit = @{Display='PT0S'; Watch='PT50S'; Backup='PT45M'}[$Role]
    Assert-AegisSchedule ($job.RegistrationInfo.URI -ceq ('\' + (Get-AegisTaskName $Role)) -and
        $job.Principals.ChildNodes.Count -eq 1 -and $principal.UserId -ceq $Sid -and
        (!$principal.RunLevel -or $principal.RunLevel -ceq 'LeastPrivilege') -and
        $principal.LogonType -cin @('InteractiveToken','Password','S4U') -and
        $job.Actions.ChildNodes.Count -eq 1 -and $job.Actions.Exec -and
        $settings.MultipleInstancesPolicy -ceq 'IgnoreNew' -and (!$settings.Enabled -or $settings.Enabled -ceq 'true') -and
        $settings.ExecutionTimeLimit -ceq $limit)
    foreach ($trigger in $triggers.ChildNodes) {
        Assert-AegisSchedule ((!$trigger.Enabled -or $trigger.Enabled -ceq 'true') -and
            !$trigger.EndBoundary -and !$trigger.RandomDelay)
    }
    if ($Role -eq 'Backup') {
        Assert-AegisSchedule ($principal.LogonType -cne 'S4U' -and
            (!$settings.StartWhenAvailable -or $settings.StartWhenAvailable -ceq 'false') -and
            !$settings.RestartOnFailure -and $triggers.ChildNodes.Count -eq 2)
        $times = foreach ($trigger in $triggers.ChildNodes) {
            $week = $trigger.ScheduleByWeek
            Assert-AegisSchedule ($trigger.LocalName -ceq 'CalendarTrigger' -and !$trigger.Repetition -and
                $week.WeeksInterval -ceq '1' -and
                ($week.DaysOfWeek.ChildNodes.LocalName -join ',') -ceq 'Monday,Tuesday,Wednesday,Thursday,Friday' -and
                $trigger.StartBoundary -cmatch '\A\d{4}-\d\d-\d\dT\d\d:\d\d:00(?:-0[78]:00)?\z')
            $trigger.StartBoundary.Substring(11,5)
        }
        Assert-AegisSchedule ((($times | Sort-Object) -join ',') -ceq '08:20,17:10')
    } else {
        $timer = $triggers.TimeTrigger
        $interval = if ($Role -eq 'Watch') { 'PT1M' } else { 'PT2M' }
        $kinds = ($triggers.ChildNodes.LocalName | Sort-Object) -join ','
        $allowed = if ($principal.LogonType -eq 'InteractiveToken') { 'LogonTrigger,TimeTrigger' }
            else { 'TimeTrigger','BootTrigger,TimeTrigger' }
        Assert-AegisSchedule ($kinds -cin $allowed -and
            $timer.StartBoundary -and $timer.Repetition.Interval -ceq $interval -and !$timer.Repetition.Duration)
    }
    return Assert-AegisAction $job.Actions.Exec $Role $Root
}

function Get-AegisTriggerTimes($Doc) {
    # The scheduler may reorder elements and serialize default values explicitly.
    Set-StrictMode -Off
    $times = foreach ($trigger in $Doc.Task.Triggers.ChildNodes) {
        $trigger.LocalName + ' ' + $trigger.StartBoundary
    }
    return ($times | Sort-Object) -join ','
}

function Set-AegisDefinition($Doc, $Role, $Operation, $Release, $Original, $Elevated) {
    Set-StrictMode -Off
    $job = $Doc.Task
    $exec = $job.Actions.Exec
    if ($Role -ne 'Display') {
        $exec.Arguments = $exec.Arguments.Replace("\$Original\", "\$Release\")
        if ($Role -eq 'Watch') {
            $exec.Arguments = $exec.Arguments.Replace("\$Original" + '"', "\$Release" + '"')
            $exec.WorkingDirectory = $exec.WorkingDirectory.Replace("\$Original", "\$Release")
        }
    }
    if ($Role -eq 'Backup') {
        foreach ($trigger in $job.Triggers.ChildNodes) {
            # Floating local Pacific time follows daylight saving at both slots.
            $trigger.StartBoundary = $trigger.StartBoundary.Substring(0,19)
        }
    }
    if ($Operation -eq 'Stage') { return }
    $job.Principals.Principal.LogonType = $Operation
    if ($Role -ne 'Backup') {
        $triggers = $job.Triggers
        $logon = $triggers['LogonTrigger']
        if ($logon) { $null = $triggers.RemoveChild($logon) }
        if ($Elevated -and !$triggers['BootTrigger']) {
            $null = $triggers.AppendChild($Doc.CreateElement('BootTrigger',$job.NamespaceURI))
        }
    }
}

function Get-AegisOwnerCredential($Owner) {
    Assert-AegisSchedule ($PSVersionTable.PSVersion.Major -eq 5 -and [Environment]::UserInteractive)
    $credential = Get-Credential -UserName $Owner.Name -Message 'Windows account password for the Aegis scheduled task'
    Assert-AegisSchedule ($credential -and $credential.UserName -ieq $Owner.Name -and $credential.Password.Length -gt 0)
    return $credential
}

function Update-AegisTask($Folder, $Name, $Owner, $Before, $After) {
    $login = $After.Task.Principals.Principal.LogonType
    # TASK_UPDATE | TASK_DONT_ADD_PRINCIPAL_ACE | TASK_IGNORE_REGISTRATION_TRIGGERS
    $flags = 4 -bor 16 -bor 32
    $credential = $null
    try {
        if ($login -eq 'Password') { $credential = Get-AegisOwnerCredential $Owner }
        # Recheck after a potentially long user prompt.
        Assert-AegisSchedule ($Folder.GetTask($Name).Xml -ceq $Before)
        if ($credential) {
            $null = $Folder.RegisterTask($Name, $After.OuterXml, $flags, $Owner.Name,
                $credential.GetNetworkCredential().Password, 1)
        } else {
            $type = @{S4U=2; InteractiveToken=3}[$login]
            $null = $Folder.RegisterTask($Name, $After.OuterXml, $flags, $Owner.Name, $null, $type)
        }
    } finally {
        if ($credential) { $credential.Password.Dispose() }
    }
}

function Invoke-AegisTaskChange($Role, $Operation, $Commit, $Preview) {
    $ErrorActionPreference = 'Stop'
    $name = Get-AegisTaskName $Role
    Assert-AegisSchedule ($name -and [TimeZoneInfo]::Local.Id -ceq 'Pacific Standard Time')
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $elevated = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    Invoke-AegisTaskPlan $scheduler.GetFolder('\') $identity $elevated $Role $Operation $Commit $Preview
}

function Invoke-AegisTaskPlan($Folder, $Owner, $Elevated, $Role, $Operation, $Commit, $Preview) {
    $ErrorActionPreference = 'Stop'
    $name = Get-AegisTaskName $Role
    $root = Get-AegisLocalRoot
    $before = $Folder.GetTask($name).Xml
    [xml]$doc = $before
    $original = Assert-AegisDefinition $doc $Role $Owner.User.Value $root
    $prior = $doc.OuterXml
    if ($Operation -ne 'Inspect') {
        Assert-AegisSchedule ($Commit -cmatch '\A[a-f0-9]{40}\z' -and
            $Operation -cin @('Stage','Password','S4U','Rollback') -and !($Role -eq 'Backup' -and $Operation -eq 'S4U'))
        $dir = "$root\AegisMaxBackup\tasks"
        $path = "$dir\$Commit-$Role.json"
        if ($Operation -eq 'Rollback') {
            Assert-AegisTaskFile $root "AegisMaxBackup\tasks\$Commit-$Role.json"
            $saved = [IO.File]::ReadAllText($path) | ConvertFrom-Json
            Assert-AegisSchedule ($saved.commit -ceq $Commit -and $saved.name -ceq $name -and
                ($Role -eq 'Display' -or $original -ceq "app-$Commit" -or $saved.xml -ceq $prior))
            $doc = [xml]$saved.xml
        } else {
            Set-AegisDefinition $doc $Role $Operation "app-$Commit" $original $Elevated
        }
    }
    $release = Assert-AegisDefinition $doc $Role $Owner.User.Value $root
    Assert-AegisSchedule ($Role -ne 'Display' -or $release -ceq $original)
    $changed = $prior -cne $doc.OuterXml
    Assert-AegisSchedule (!$changed -or $Operation -ne 'Stage' -or $doc.Task.Principals.Principal.LogonType -ne 'Password')
    if ($changed -and !$Preview) {
        if ($Operation -ne 'Rollback') {
            Assert-AegisRegular "$root\AegisMaxBackup" $true
            Assert-AegisPrivate "$root\AegisMaxBackup"
            New-AegisPrivateDirectory $dir
            if (![IO.File]::Exists($path)) {
                Write-AegisLocal $path @{name=$name; commit=$Commit; xml=$prior}
            } else {
                Assert-AegisTaskFile $root "AegisMaxBackup\tasks\$Commit-$Role.json"
                $saved = [IO.File]::ReadAllText($path) | ConvertFrom-Json
                Assert-AegisSchedule ($saved.commit -ceq $Commit -and $saved.name -ceq $name)
                $null = Assert-AegisDefinition ([xml]$saved.xml) $Role $Owner.User.Value $root
            }
        }
        Update-AegisTask $Folder $name $Owner $before $doc
        [xml]$actual = $Folder.GetTask($name).Xml
        $current = Assert-AegisDefinition $actual $Role $Owner.User.Value $root
        Assert-AegisSchedule ($current -ceq $release -and
            $actual.Task.Principals.Principal.LogonType -ceq $doc.Task.Principals.Principal.LogonType -and
            (Get-AegisTriggerTimes $actual) -ceq (Get-AegisTriggerTimes $doc))
    }
    return [pscustomobject]@{task=$Role; logon=$doc.Task.Principals.Principal.LogonType
        release=$release; boot=($null -ne $doc.Task.Triggers['BootTrigger']); changed=$changed; dryRun=$Preview}
}

if ($MyInvocation.InvocationName -ne '.') {
    try { Invoke-AegisTaskChange @change | ConvertTo-Json -Compress }
    catch {
        $code = $_.Exception.GetBaseException().HResult.ToString('X8')
        throw "Aegis task update blocked (0x$code). Inspect the task and rollback record before retrying."
    }
}
