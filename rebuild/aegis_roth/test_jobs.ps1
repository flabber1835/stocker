#requires -Version 5.1
# The scheduler, account and credential dialog below are in-memory fakes.
. "$PSScriptRoot\..\aegis_backup\service_account.ps1"
. "$PSScriptRoot\jobs.ps1"

function Expect-RothJob([bool]$Ok) {
    if (!$Ok) { throw "Roth task regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Reject-RothJob([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

$sid='S-1-5-21-121-232-343-1004'
$build='a'*40
$fake=[pscustomobject]@{}
$fake | Add-Member ScriptMethod NewTask {
    Expect-RothJob ($args[0] -eq 0)
    $actions=[pscustomobject]@{Count=0;Entry=@{Type=0}}
    $actions | Add-Member ScriptMethod Create {
        Expect-RothJob ($args[0] -eq 0)
        $this.Count++
        return $this.Entry
    }
    $actions | Add-Member ScriptMethod Item { Expect-RothJob ($args[0] -eq 1); return $this.Entry }
    $triggers=[pscustomobject]@{Count=0;Entries=@()}
    $triggers | Add-Member ScriptMethod Create {
        $entry=[pscustomobject]@{Type=$args[0];Enabled=$true;EndBoundary='';StartBoundary=''
            RandomDelay='';Delay='';ExecutionTimeLimit='';DaysOfWeek=0;WeeksInterval=0
            Repetition=@{Duration='';StopAtDurationEnd=$false;Interval=''}}
        $this.Entries+=$entry
        $this.Count++
        return $entry
    }
    $triggers | Add-Member ScriptMethod Item { return $this.Entries[$args[0]-1] }
    return [pscustomobject]@{
        RegistrationInfo=@{};Principal=@{GroupId=''};Actions=$actions;Triggers=$triggers
        Settings=@{RunOnlyIfIdle=$false;RunOnlyIfNetworkAvailable=$false;RestartCount=0;DeleteExpiredTaskAfter=''}
    }
}

$limits=@{Display=0;Observe=90;Market=3000;Backup=3000;Drill=3000}
$times=@{Market='10:47,11:20,13:47,14:20,16:20,18:20,20:20';Backup='08:20,17:10'}
foreach ($role in $limits.Keys) {
    $def=New-RothSupportDefinition $fake $role $sid $build
    Assert-RothSupportDefinition $def $role $sid $build $false
    Reject-RothJob { Assert-RothSupportDefinition $def $role $sid $build $true }
    Reject-RothJob { Assert-RothSupportDefinition $def $role $sid ('b'*40) $false }
    $line='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth55\worker.ps1" -Role '+$role
    Expect-RothJob ($def.Actions.Entry.Arguments -ceq $line -and !$def.Settings.Enabled -and
        $def.Principal.UserId -ceq $sid -and $def.Principal.LogonType -eq 1 -and $def.Principal.RunLevel -eq 0 -and
        [Xml.XmlConvert]::ToTimeSpan($def.Settings.ExecutionTimeLimit).TotalSeconds -eq $limits[$role])
    $mutations=@(
        { $d.Principal.UserId='S-1-5-21-121-232-343-1005' },
        { $d.Principal.LogonType=2 }, { $d.Principal.RunLevel=1 }, { $d.Principal.GroupId='wrong' },
        { $d.Settings.StartWhenAvailable=$true }, { $d.Settings.MultipleInstances=0 },
        { $d.Settings.RestartCount=1 }, { $d.Settings.ExecutionTimeLimit='PT1H' },
        { $d.Actions.Entry.Path='cmd.exe' }, { $d.Actions.Entry.WorkingDirectory='C:\Other' },
        { $d.Actions.Entry.Arguments+=' -Extra' }, { $d.Actions.Count=2 }, { $null=$d.Triggers.Create(8) }
    )
    if ($role -eq 'Drill') {
        Expect-RothJob ($def.Triggers.Count -eq 0)
    } elseif ($times.ContainsKey($role)) {
        $actual=foreach ($t in $def.Triggers.Entries) {
            Expect-RothJob ($t.Type -eq 3 -and $t.DaysOfWeek -eq 62 -and $t.WeeksInterval -eq 1)
            $t.StartBoundary.Substring(11,5)
        }
        Expect-RothJob (($actual -join ',') -ceq $times[$role])
        [array]::Reverse($def.Triggers.Entries)
        Assert-RothSupportDefinition $def $role $sid $build $false
        $mutations+=@(
            { $d.Triggers.Entries[0].DaysOfWeek=63 }, { $d.Triggers.Entries[0].WeeksInterval=2 },
            { $d.Triggers.Entries[1].StartBoundary=$d.Triggers.Entries[0].StartBoundary },
            { $d.Triggers.Entries[1].StartBoundary+='-08:00' },
            { $d.Triggers.Entries[0].StartBoundary='2026-12-29T01:00:00' },
            { $d.Triggers.Entries[0].RandomDelay='PT1M' }, { $d.Triggers.Entries[0].Repetition.Interval='PT1H' },
            { $d.Triggers.Entries[0].Type=8 }, { $d.Triggers.Entries[0].Enabled=$false }
        )
    } else {
        $interval=if ($role -eq 'Observe') { 'PT1M' } else { 'PT2M' }
        Expect-RothJob ($def.Triggers.Count -eq 2 -and $def.Triggers.Entries[0].Type -eq 8 -and
            $def.Triggers.Entries[1].Type -eq 1 -and $def.Triggers.Entries[1].Repetition.Interval -ceq $interval)
        $mutations+=@(
            { $d.Triggers.Entries[0].Type=9 }, { $d.Triggers.Entries[0].Delay='PT1M' },
            { $d.Triggers.Entries[1].Repetition.Interval='PT5M' },
            { $d.Triggers.Entries[1].Repetition.Duration='PT1H' },
            { $d.Triggers.Entries[1].Repetition.StopAtDurationEnd=$true },
            { $d.Triggers.Entries[1].EndBoundary='2027-01-01T00:00:00' },
            { $d.Triggers.Entries[1]=$d.Triggers.Entries[0] }
        )
    }
    foreach ($mutation in $mutations) {
        $d=New-RothSupportDefinition $fake $role $sid $build
        & $mutation
        Reject-RothJob { Assert-RothSupportDefinition $d $role $sid $build $false }
    }
}
Reject-RothJob { New-RothSupportDefinition $fake 'Trade' $sid $build }
Reject-RothJob { New-RothSupportDefinition $fake 'Display' $sid 'bad' }
Reject-RothJob { New-RothSupportDefinition $fake 'Display' 'bad' $build }

$state=@{zone='Pacific Standard Time';user=$sid;prompts=0;jobs=@{};tamper=$false}
function Get-RothSupportZone { return $state.zone }
function Get-LocalUser($Name) { Expect-RothJob ($Name -ceq 'AegisSvc'); return $state.user }
function Assert-AegisServiceUser($Account,$Pinned) { Assert-AegisTransport ($Pinned -ceq $Account) }
function Get-Credential($UserName,$Message) {
    Expect-RothJob ($UserName -ceq "$env:COMPUTERNAME\AegisSvc" -and $Message)
    $state.prompts++
    $dummy=[Security.SecureString]::new()
    $dummy.AppendChar('x')
    return [pscredential]::new($UserName,$dummy)
}
$folder=[pscustomobject]@{}
$folder | Add-Member ScriptMethod GetTasks { Expect-RothJob ($args[0] -eq 1); return $state.jobs.Values }
$folder | Add-Member ScriptMethod GetTask { return $state.jobs[$args[0]] }
$folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($Name,$Definition,$Flags,$Account,$Secret,$Type,$Dacl)
    Expect-RothJob ($Flags -eq 50 -and $Account -ceq "$env:COMPUTERNAME\AegisSvc" -and $Type -eq 1 -and
        $Secret.Length -eq 1 -and $Dacl -ceq 'D:P(A;;GA;;;SY)(A;;GA;;;BA)' -and !$Definition.Settings.Enabled)
    if ($state.tamper) { $Definition.Actions.Entry.Arguments+=' -Extra' }
    $job=[pscustomobject]@{Name=$Name;Path="\$Name";Definition=$Definition;Enabled=$false;State=1}
    $job | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    $state.jobs.Add($Name,$job)
}
$state.zone='UTC'
Reject-RothJob { Register-RothSupportJobs $fake $folder $sid $build }
$state.zone='Pacific Standard Time'
$state.user='wrong'
Reject-RothJob { Register-RothSupportJobs $fake $folder $sid $build }
$state.user=$sid
$state.jobs['collision']=@{Name='aegis 5.5 roth drill'}
Reject-RothJob { Register-RothSupportJobs $fake $folder $sid $build }
Expect-RothJob ($state.prompts -eq 0 -and $state.jobs.Count -eq 1)
$state.jobs.Clear()
Register-RothSupportJobs $fake $folder $sid $build
Expect-RothJob ($state.prompts -eq 1 -and $state.jobs.Count -eq 5)
foreach ($role in $limits.Keys) {
    $job=Get-RothSupportJob $folder $role $sid $build $false
    Expect-RothJob ($job.Path -ceq "\Aegis 5.5 Roth $role" -and !$job.Enabled -and $job.State -eq 1)
    $job.Enabled=$true
    $job.Definition.Settings.Enabled=$true
    $null=Get-RothSupportJob $folder $role $sid $build $true
    Reject-RothJob { Get-RothSupportJob $folder $role $sid $build $false }
}
$state.jobs.Clear()
$state.tamper=$true
Reject-RothJob { Register-RothSupportJobs $fake $folder $sid $build }
Expect-RothJob ($state.jobs.Count -eq 1 -and !$state.jobs['Aegis 5.5 Roth Display'].Enabled)
# Without the readback guard the very same substituted command is accepted.
& {
    $state.jobs.Clear()
    function Assert-RothSupportDefinition {}
    Register-RothSupportJobs $fake $folder $sid $build
    Expect-RothJob ($state.jobs.Count -eq 5 -and $state.jobs['Aegis 5.5 Roth Display'].Definition.Actions.Entry.Arguments.EndsWith(' -Extra'))
}
'PASS held Roth task roles, isolation, slots, registration and readback falsifier'
