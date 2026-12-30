#requires -Version 5.1
# Commission only the dedicated read-only Windows probe. Never modify a deployed task.
[CmdletBinding(PositionalBinding=$false)]
param(
    [ValidateSet('Check','Install','Enroll','Test','Disable')][string]$Operation='Check',
    [string]$NasUser,
    [switch]$UseServiceIdentity
)
. "$PSScriptRoot\commission.ps1"
. "$PSScriptRoot\service_probe.ps1"
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$qualificationRoot = 'C:\ProgramData\AegisMaxQualification'
$qualificationTask = 'Aegis Max qualification'
$qualificationUser = 'AegisSvc'
$qualificationShell = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
$qualificationArgs = '-NoLogo -NonInteractive -NoProfile -File "' + $qualificationRoot + '\service_probe.ps1"'

function Get-AegisProofInput($Destination,$Status,$Seal,$Full,$Split) {
    $site = Get-AegisEndpoint $Destination.share
    Assert-AegisTransport ($site.Path -match '\A\\\\[a-z0-9.-]+\\home\\AegisMaxBackup\z' -and
        $Destination.principal -is [string] -and $Destination.principal -cmatch '\A[a-f0-9]{64}\z' -and
        $Status.name -is [string] -and $Status.name -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\.aegis\z' -and
        $Status.phase -ceq 'complete' -and $Seal.status -ceq 'sealed' -and
        $Seal.sha256 -cmatch '\A[a-f0-9]{64}\z' -and $Seal.lineage -cmatch '\A[a-f0-9]{64}\z' -and
        ($Seal.bytes -is [int] -or $Seal.bytes -is [long]) -and $Seal.bytes -ge 25 -and $Seal.bytes -le (16GB+32MB+23) -and
        $Seal.held -is [bool] -and !$Seal.held)
    foreach ($row in @($Full,$Status)) {
        Assert-AegisTransport ($row.mode -ceq 'Backup' -and $row.status -ceq 'verified' -and
            $row.comparison -ceq 'offline' -and $row.name -ceq $Status.name -and $row.name -ceq $Seal.name -and
            $row.sha256 -ceq $Seal.sha256 -and $row.lineage -ceq $Seal.lineage -and
            $row.close -ceq $Seal.close -and $row.bytes -eq $Seal.bytes)
        foreach ($key in @('held','stale','newer_evidence','trading_enabled')) {
            Assert-AegisTransport ($row.$key -is [bool] -and !$row.$key)
        }
    }
    Assert-AegisTransport ($Split.status -ceq 'verified' -and $Status.split.status -ceq 'verified' -and
        $Split.name -ceq $Seal.name -and $Split.source_sha256 -ceq $Seal.sha256 -and
        $Split.lineage -ceq $Seal.lineage -and $Split.close -ceq $Seal.close -and
        $Split.recovery_hold -is [bool] -and $Split.recovery_hold -and
        $Split.trading_enabled -is [bool] -and !$Split.trading_enabled)
    foreach ($key in @('shared_sha256','account_sha256')) {
        Assert-AegisTransport ($Split.$key -cmatch '\A[a-f0-9]{64}\z' -and $Split.$key -ceq $Status.split.$key)
    }
    return [ordered]@{share=$site.Path;principal=$Destination.principal;name=$Status.name
        sha256=$Seal.sha256;bytes=[long]$Seal.bytes}
}

function Read-AegisProofInput {
    $base = Join-Path (Get-AegisLocalRoot) 'AegisMaxBackup'
    foreach ($dir in @($base,"$base\receipts")) {
        Assert-AegisRegular $dir $true
        Assert-AegisPrivate $dir
    }
    $pin = Get-AegisPrivateRecord "$base\destination.json"
    $status = Get-AegisPrivateRecord "$base\status.json"
    Assert-AegisTransport ($status.name -is [string] -and
        $status.name -cmatch '\Aaegis-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\.aegis\z')
    $prefix = "$base\receipts\$($status.name)"
    return Get-AegisProofInput $pin $status (Get-AegisPrivateRecord "$prefix.json") (
        Get-AegisPrivateRecord "$prefix.verified.json") (Get-AegisPrivateRecord "$prefix.split.json")
}

function Resolve-AegisWorkerAccount([string]$Pinned) {
    return [Security.Principal.SecurityIdentifier]::new($Pinned).Translate([Security.Principal.NTAccount])
}

function New-AegisProbeProof($Source,[string]$Pinned,[bool]$LocalMapping) {
    $copy = [ordered]@{sid=$Pinned}
    $copy += $Source
    if ($LocalMapping) {
        # The expected Windows mapping owner is determined before any connection.
        $name = Resolve-AegisWorkerAccount $Pinned
        Assert-AegisTransport ($name.Value -ieq "$env:COMPUTERNAME\$qualificationUser" -and
            $name.Translate([Security.Principal.SecurityIdentifier]).Value -ceq $Pinned)
        $bytes = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($name.Value))
        try { $copy['principal'] = Get-AegisHash $bytes } finally { $bytes.Dispose() }
    }
    $text = $copy | ConvertTo-Json -Compress
    $null = ConvertFrom-AegisProbeText $text
    return $text
}

function Assert-AegisServiceIdentity($Account,[string]$Pinned,[bool]$Enabled,[switch]$BeforePolicy) {
    Assert-AegisTransport ($Account.Name -ceq $qualificationUser -and
        $Account.Enabled -is [bool] -and $Account.Enabled -eq $Enabled -and
        $Pinned -cmatch '\AS-1-5-21-\d+-\d+-\d+-\d+\z' -and
        $Account.SID.Value -ceq $Pinned -and
        $Account.SID.Translate([Security.Principal.NTAccount]).Value -ieq "$env:COMPUTERNAME\$qualificationUser")
    $admins = @(Get-LocalGroupMember -SID 'S-1-5-32-544')
    Assert-AegisTransport ($admins.Count -gt 0 -and $Pinned -notin $admins.SID.Value)
    Assert-AegisTransport ($Account.PasswordRequired -is [bool] -and ($Account.PasswordRequired -or $BeforePolicy))
}

function Test-AegisUsersMember([string]$Pinned) {
    return [bool](Get-LocalGroupMember -SID 'S-1-5-32-545' | Where-Object { $_.SID.Value -eq $Pinned })
}

function Assert-AegisServiceUser($Account,[string]$Pinned,[bool]$Enabled=$true) {
    Assert-AegisServiceIdentity $Account $Pinned $Enabled
    Assert-AegisTransport (Test-AegisUsersMember $Pinned)
}

function Set-AegisPasswordRequirement {
    # Local account flag only. Never supply a password to the native program.
    & 'C:\Windows\System32\net.exe' user AegisSvc /passwordreq:yes 2>&1 | Out-Null
    return $LASTEXITCODE
}

function New-AegisQualificationUser($Credential) {
    Confirm-AegisNewIdentity
    $user = New-LocalUser -Name $qualificationUser -Disabled -Password $Credential.Password -Description 'Aegis Max isolated worker'
    $pinned = $user.SID.Value
    $account = Get-LocalUser -Name $qualificationUser
    Assert-AegisServiceIdentity $account $pinned $false -BeforePolicy
    if (!$account.PasswordRequired) {
        $result = Set-AegisPasswordRequirement
        Assert-AegisTransport ($result -is [int] -and $result -eq 0)
    }
    Assert-AegisServiceIdentity (Get-LocalUser -Name $qualificationUser) $pinned $false
    if (!(Test-AegisUsersMember $pinned)) {
        Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $user
    }
    Assert-AegisServiceUser (Get-LocalUser -Name $qualificationUser) $pinned $false
    return $pinned
}

function Confirm-AegisNewIdentity {
    Assert-AegisRegular 'C:\ProgramData' $true
    Assert-AegisTransport (!(Test-Path -LiteralPath $qualificationRoot) -and
        !(Test-Path -LiteralPath "C:\Users\$qualificationUser") -and
        !(Get-LocalUser | Where-Object Name -eq $qualificationUser) -and
        !(Get-LocalGroup | Where-Object Name -eq $qualificationUser) -and
        !(Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $qualificationTask))
}

function New-AegisQualificationFolder([string]$Sid) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    foreach ($id in @('S-1-5-18','S-1-5-32-544',$Sid)) {
        $rights = if ($id -ceq $Sid) { 'ReadAndExecute' } else { 'FullControl' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($id),$rights,
            'ContainerInherit, ObjectInherit','None','Allow'))
    }
    $dir = [IO.DirectoryInfo]::new($qualificationRoot)
    Assert-AegisTransport (!$dir.Exists)
    $dir.Create($acl)
    Assert-AegisRegular $qualificationRoot $true
    $actual = Get-Acl -LiteralPath $qualificationRoot
    Assert-AegisTransport $actual.AreAccessRulesProtected
    Assert-AegisProbeAcl $actual $Sid
}

function Write-AegisQualificationFile([string]$Leaf,[byte[]]$Bytes) {
    $path = Join-Path $qualificationRoot $Leaf
    $file = [IO.File]::Open($path,'CreateNew','Write','None')
    try { $file.Write($Bytes,0,$Bytes.Length) } finally { $file.Dispose() }
    $acl = Get-Acl -LiteralPath $path
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
    Set-Acl -LiteralPath $path -AclObject $acl
    Assert-AegisRegular $path $false
}

function New-AegisQualificationDefinition($Scheduler,[string]$Sid) {
    $def = $Scheduler.NewTask(0)
    $def.RegistrationInfo.Description = 'Read-only Aegis service account NAS qualification. No trading or publication.'
    $def.Principal.UserId = $Sid
    $def.Principal.LogonType = 1  # TASK_LOGON_PASSWORD
    $def.Principal.RunLevel = 0
    $def.Settings.Enabled = $false
    $def.Settings.DisallowStartIfOnBatteries = $true
    $def.Settings.StopIfGoingOnBatteries = $true
    $def.Settings.MultipleInstances = 2
    $def.Settings.ExecutionTimeLimit = 'PT5M'
    $def.Settings.AllowDemandStart = $true
    $boot = $def.Triggers.Create(8)
    $boot.Delay = 'PT2M'
    $exec = $def.Actions.Create(0)
    $exec.Path = $qualificationShell
    $exec.Arguments = $qualificationArgs
    $exec.WorkingDirectory = $qualificationRoot
    return $def
}

function Assert-AegisQualificationDefinition($Def,[string]$Sid) {
    $principal = $Def.Principal
    $user = $principal.UserId
    if ($user -notlike 'S-1-*') {
        $user = [Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    Assert-AegisTransport ($user -ceq $Sid -and $principal.LogonType -eq 1 -and $principal.RunLevel -eq 0 -and
        $Def.Settings.AllowDemandStart -and $Def.Settings.DisallowStartIfOnBatteries -and
        $Def.Settings.StopIfGoingOnBatteries -and $Def.Triggers.Item(1).Enabled -and
        $Def.Settings.MultipleInstances -eq 2 -and $Def.Settings.ExecutionTimeLimit -ceq 'PT5M' -and
        $Def.Triggers.Count -eq 1 -and $Def.Triggers.Item(1).Type -eq 8 -and
        $Def.Triggers.Item(1).Delay -ceq 'PT2M' -and $Def.Actions.Count -eq 1)
    $exec = $Def.Actions.Item(1)
    Assert-AegisTransport ($exec.Type -eq 0 -and $exec.Path -ieq $qualificationShell -and
        $exec.Arguments -ceq $qualificationArgs -and $exec.WorkingDirectory -ceq $qualificationRoot)
}

function Register-AegisQualificationJob($Folder,$Scheduler,$Owner,$Credential,[string]$Pinned) {
    $def = New-AegisQualificationDefinition $Scheduler $Pinned
    Assert-AegisQualificationDefinition $def $Pinned
    $machineUser = "$env:COMPUTERNAME\$qualificationUser"
    Assert-AegisTransport (!$def.Settings.Enabled -and $Credential.UserName -ieq $machineUser)
    $dacl = 'D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GR;;;' + $Owner.User.Value + ')'
    Assert-AegisServiceUser (Get-LocalUser -Name $qualificationUser) $Pinned $false
    $registered = $false
    try {
        Enable-LocalUser -SID $Pinned
        Assert-AegisServiceUser (Get-LocalUser -Name $qualificationUser) $Pinned
        # CREATE only, no principal write access and no registration triggers.
        $null = $Folder.RegisterTaskDefinition($qualificationTask,$def,(2 -bor 16 -bor 32),
            $machineUser,$Credential.GetNetworkCredential().Password,1,$dacl)
        $registered = $true
    } finally {
        if (!$registered) { Disable-LocalUser -SID $Pinned }
    }
}

function Get-AegisQualificationJob($Folder) {
    $path = "$qualificationRoot\proof.json"
    $user = Get-LocalUser -Name $qualificationUser
    foreach ($item in @($qualificationRoot,$path,"$qualificationRoot\smb.ps1","$qualificationRoot\service_probe.ps1")) {
        Assert-AegisRegular $item ($item -ceq $qualificationRoot)
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $item) $user.SID.Value
    }
    $record = ConvertFrom-AegisProbeText ([IO.File]::ReadAllText($path))
    Assert-AegisServiceUser $user $record.sid
    $job = $Folder.GetTask($qualificationTask)
    Assert-AegisQualificationDefinition $job.Definition $record.sid
    return $job
}

function Test-AegisQualificationPending([int]$State,[bool]$Fresh,[double]$Seconds) {
    Assert-AegisTransport ($Seconds -lt 360)
    if ($State -in @(2,4)) { return $true } # Queued or running.
    Assert-AegisTransport ($Fresh -or $Seconds -lt 30)
    return !$Fresh
}

function Start-AegisQualificationJob($Job) {
    Assert-AegisTransport ($Job.Enabled -and $Job.State -eq 3)
    $prior = $Job.LastRunTime
    $start = [datetime]::Now.AddSeconds(-2)
    $null = $Job.Run($null)
    $elapsed = [Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Seconds 2
    } while (Test-AegisQualificationPending $Job.State ($Job.LastRunTime -gt $prior) $elapsed.Elapsed.TotalSeconds)
    Assert-AegisTransport ($Job.State -eq 3 -and $Job.LastRunTime -gt $prior -and $Job.LastRunTime -ge $start)
    return [int]$Job.LastTaskResult
}

function Test-AegisQualificationJob($Job) {
    $passed = $false
    try {
        if (!$Job.Enabled) { $Job.Enabled = $true }
        $code = Start-AegisQualificationJob $Job
        $passed = $code -is [int] -and $code -eq 0
        return $code
    } finally {
        if (!$passed) { $Job.Enabled = $false }
    }
}

function Invoke-AegisQualification([string]$Step,[string]$RemoteUser,[bool]$LocalMapping=$false) {
    Assert-AegisTransport (!$LocalMapping -or $Step -ceq 'Install')
    Assert-AegisTransport ($PSVersionTable.PSVersion.Major -eq 5 -and [Environment]::Is64BitProcess -and
        $env:SystemRoot -ieq 'C:\Windows' -and $env:ProgramData -ieq 'C:\ProgramData' -and
        $Step -cin @('Check','Install','Enroll','Test','Disable'))
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent()
    $machineUser = "$env:COMPUTERNAME\$qualificationUser"
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $folder = $scheduler.GetFolder('\')
    if ($Step -in @('Check','Install')) {
        Confirm-AegisNewIdentity
        $proof = Read-AegisProofInput
        $null = New-AegisProbeProof $proof $owner.User.Value $false
        $example = New-AegisQualificationDefinition $scheduler $owner.User.Value
        Assert-AegisQualificationDefinition $example $owner.User.Value
        $package = @{}
        foreach ($leaf in @('service_probe.ps1','smb.ps1')) {
            Assert-AegisRegular "$PSScriptRoot\$leaf" $false
            $package[$leaf] = [IO.File]::ReadAllBytes("$PSScriptRoot\$leaf")
        }
        if ($Step -eq 'Check') { return 0 }
    }
    Assert-AegisTransport ([Security.Principal.WindowsPrincipal]::new($owner).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator))
    if ($Step -ne 'Install') {
        $job = Get-AegisQualificationJob $folder
        if ($Step -eq 'Disable') {
            $job.Enabled = $false
            Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1)
            return 0
        }
        if ($Step -eq 'Test') { return Test-AegisQualificationJob $job }
        $proof = [IO.File]::ReadAllText("$qualificationRoot\proof.json") | ConvertFrom-Json
    }
    Assert-AegisTransport ([Environment]::UserInteractive -and $RemoteUser -cmatch '\A[a-zA-Z0-9_-]{1,64}\z')
    $server = (Get-AegisEndpoint $proof.share).Server
    $message = if ($Step -eq 'Install') { 'Choose a NEW dedicated local Windows password for AegisSvc.' }
        else { 'Enter the existing local Windows AegisSvc password.' }
    $cred = Get-Credential -UserName $machineUser -Message $message
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ieq $machineUser -and $cred.Password.Length -gt 0)
        if ($Step -eq 'Install') {
            $sid = New-AegisQualificationUser $cred
            $text = New-AegisProbeProof $proof $sid $LocalMapping
            New-AegisQualificationFolder $sid
            foreach ($leaf in $package.Keys) { Write-AegisQualificationFile $leaf $package[$leaf] }
            Write-AegisQualificationFile 'proof.json' ([Text.Encoding]::UTF8.GetBytes($text))
            Register-AegisQualificationJob $folder $scheduler $owner $cred $sid
        }
        $job = Get-AegisQualificationJob $folder
        Assert-AegisTransport (!$job.Enabled -and $job.State -eq 1)
        # A separate interactive Windows prompt runs as the new user. No NAS secret reaches this process.
        $inputJob = Start-Process -FilePath 'C:\Windows\System32\cmdkey.exe' -Credential $cred -LoadUserProfile -UseNewEnvironment -WorkingDirectory 'C:\Windows\System32' -ArgumentList @("/add:$server","/user:$RemoteUser",'/pass') -Wait -PassThru
        Assert-AegisTransport ($inputJob.ExitCode -eq 0)
    } finally {
        if ($cred) { $cred.Password.Dispose() }
    }
    return Test-AegisQualificationJob (Get-AegisQualificationJob $folder)
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $result = Invoke-AegisQualification $Operation $NasUser $UseServiceIdentity.IsPresent
        if ($result -ne 0) { exit $result }
        Write-Output "Qualification $Operation completed"
    } catch {
        $line = $_.InvocationInfo.ScriptLineNumber
        $code = $_.Exception.GetBaseException().HResult.ToString('X8')
        Write-Output "Qualification blocked at line $line (0x$code)"
        exit 30
    }
}
