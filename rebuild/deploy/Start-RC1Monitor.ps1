# Windows owner only. The separate scheduler definition is disabled by default.
param([string]$Release,[string]$Revision,[string]$State,[string]$Config,[string]$Directory,[switch]$Opening,
      [string]$Publisher)

function Confirm-RC1Access($Path, [switch]$Folder) {
    $acl = Get-Acl -LiteralPath $Path
    $sid = [Security.Principal.SecurityIdentifier]
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($acl.GetOwner($sid).Value -ne $owner) { throw 'Unexpected owner' }
    $inherit = $false
    foreach ($entry in $acl.GetAccessRules($true,$true,$sid)) {
        if ($entry.AccessControlType -ne 'Allow') { continue }
        $id = $entry.IdentityReference.Value
        if ($id -notin @($owner,'S-1-5-18','S-1-5-32-544')) { throw 'Shared path' }
        if ($id -eq $owner -and ($entry.InheritanceFlags -band [Security.AccessControl.InheritanceFlags]::ObjectInherit)) {
            $inherit = $true
        }
    }
    if ($Folder -and !$inherit) { throw 'Owner access must be inherited' }
}

function Confirm-RC1Destination($Folder) {
    if ($Folder -notmatch '^[A-Z]:\\[^"<>|,:*?%\x00-\x1f]+$' -or $Folder.EndsWith('\') -or
        [IO.Path]::GetFullPath($Folder) -ne $Folder -or
        [IO.DriveInfo]::new($Folder.Substring(0,3)).DriveType -ne 'Fixed') { throw 'Local folder required' }
    $item = Get-Item -LiteralPath $Folder -Force
    if (!$item.PSIsContainer) { throw 'Missing output folder' }
    while ($item) {
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Name -match '^OneDrive($| - )' -or
            $item.FullName -in @($env:OneDrive,$env:OneDriveConsumer,$env:OneDriveCommercial)) {
            throw 'Redirected or synchronized folder'
        }
        $item = $item.Parent
    }
    Confirm-RC1Access $Folder -Folder
    $target = Join-Path $Folder 'view.json'
    if (Test-Path -LiteralPath $target) {
        $file = Get-Item -LiteralPath $target -Force
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Unexpected destination'
        }
        Confirm-RC1Access $target
    }
}

function Get-RC1Observation($GuestRelease,$Commit,$GuestState,$MobileConfig,$Mode,$GuestPublisher) {
    $collector = Join-Path $PSScriptRoot 'host_view.mjs'
    $process = [Diagnostics.Process]::new()
    try {
        $start = $process.StartInfo
        $start.FileName = Join-Path $env:ProgramFiles 'nodejs\node.exe'
        $start.Arguments = '"{0}" {1} {2} {3} {4} {5}' -f $collector,$GuestRelease,$Commit,$GuestState,$MobileConfig,$Mode
        if ($GuestPublisher) { $start.Arguments += ' ' + $GuestPublisher }
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables.Remove('NODE_OPTIONS')
        $start.EnvironmentVariables.Remove('NODE_PATH')
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        if (!$process.Start()) { throw 'Collector unavailable' }
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit(110000)) {
            $process.Kill()
            throw 'Collector timed out'
        }
        if ($process.ExitCode -ne 0 -or !$output.Wait(2000) -or !$errors.Wait(2000)) { throw 'Collector failed' }
        $json = $output.Result.Trim()
        if ($json.Length -gt 256KB -or $json -notmatch '^\{[\x20-\x7e]+\}$') { throw 'Unexpected report' }
        return $json
    } finally { $process.Dispose() }
}

function Set-RC1PendingOwner([IO.FileStream]$Stream) {
    # A scheduled login may default to group ownership. Persist only the owner.
    $owner = [Security.AccessControl.FileSecurity]::new()
    $owner.SetOwner([Security.Principal.WindowsIdentity]::GetCurrent().User)
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        $Stream.SetAccessControl($owner)
    } else {
        [IO.FileSystemAclExtensions]::SetAccessControl($Stream,$owner)
    }
}

function Write-RC1Observation($Folder,$Json) {
    if ([IO.Directory]::GetFileSystemEntries($Folder,'.view*.pending').Length) {
        throw 'Review interrupted staging before publishing'
    }
    $pending = Join-Path $Folder ('.view.' + [guid]::NewGuid().ToString('N') + '.pending')
    $target = Join-Path $Folder 'view.json'
    # Only a successful exclusive create grants this run permission to clean up.
    $rights = [Security.AccessControl.FileSystemRights]::Write -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
    # Inherit permissions normally. Supplying an empty FileSecurity here would suppress them.
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        $stream = [IO.FileStream]::new($pending,'CreateNew',$rights,'None',4096,'None')
    } else {
        $stream = [IO.FileSystemAclExtensions]::Create([IO.FileInfo]::new($pending),'CreateNew',$rights,'None',4096,'None',$null)
    }
    try {
        try {
            Set-RC1PendingOwner $stream
            $data = [Text.Encoding]::UTF8.GetBytes($Json)
            $stream.Write($data,0,$data.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        Confirm-RC1Access $pending
        if ([IO.File]::Exists($target)) {
            [IO.File]::Replace($pending,$target,[Management.Automation.Language.NullString]::Value)
        } else { [IO.File]::Move($pending,$target) }
    } catch {
        [IO.File]::Delete($pending)
        throw
    }
}

function Confirm-RC1MonitorInputs {
    $paths = @($Release,$State,$Config)
    if ($Publisher) { $paths += $Publisher }
    foreach ($argument in $paths) {
        if ($argument -notmatch '^/[a-z0-9_.-]+(?:/[a-z0-9_.-]+)*\z' -or $argument -match '/\.\.?(/|$)') {
            throw 'Invalid Linux path'
        }
    }
    if ($Revision -cnotmatch '^[a-f0-9]{40}$') { throw 'Invalid revision' }
    $dependencies = @(
        (Join-Path $env:ProgramFiles 'nodejs\node.exe')
        (Join-Path $env:SystemRoot 'System32\wsl.exe')
        (Join-Path $PSScriptRoot 'host_view.mjs')
        (Join-Path $PSScriptRoot '..\mobile\view.mjs')
        (Join-Path $PSScriptRoot 'Test-RC1Capacity.ps1')
        (Join-Path $PSScriptRoot 'rc1_capacity.py')
    )
    foreach ($component in $dependencies) {
        if (!(Test-Path -LiteralPath $component -PathType Leaf)) { throw 'Missing RC1 monitor dependency' }
    }
    Confirm-RC1Destination $Directory
}

function Invoke-RC1Monitor {
    Confirm-RC1MonitorInputs
    $mode = if ($Opening) { 'opening' } else { 'disabled' }
    try {
        $json = Get-RC1Observation $Release $Revision $State $Config $mode $Publisher
        $view = $json | ConvertFrom-Json
        $fields = @($view.PSObject.Properties.Name | Sort-Object) -join ','
        if ($fields -cnotin @('fills,health,observed,plan,version','fills,health,nextOpen,observed,plan,version') -or
            $view.version -ne 2 -or
            ($view.version -isnot [int] -and $view.version -isnot [long])) { throw 'Wrong collector version' }
    } catch {
        $check = @{name='Dell';ok=$false;detail='Collector unavailable'}
        $json = @{version=2;observed=[datetime]::UtcNow.ToString('o');plan=$null;fills=$null;
                  health=@($check)} | ConvertTo-Json -Compress -Depth 4
    }
    Write-RC1Observation $Directory $json
}

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
$mutex = [Threading.Mutex]::new($false,'Global\StockerRC1HostMonitor')
try {
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (!$owned) { throw 'Already running' }
    try { Invoke-RC1Monitor } finally { $mutex.ReleaseMutex() }
} catch {
    throw 'RC1 private monitor could not publish a report.'
} finally { $mutex.Dispose() }
