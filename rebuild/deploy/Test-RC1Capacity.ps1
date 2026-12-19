# Run after establishing Ubuntu. The probe stores private daily free-space samples only.
function Get-RC1BackingDrive {
    $path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss\*'
    $ubuntu = @(Get-ItemProperty -Path $path | Where-Object { $_.DistributionName -eq 'Ubuntu' })
    if ($ubuntu.Count -ne 1 -or $ubuntu[0].Version -ne 2) { throw 'Unknown Ubuntu registration' }
    $directory = $ubuntu[0].BasePath -replace '^\\\\\?\\',''
    $file = $ubuntu[0].VhdFileName
    if (!$file) { $file = 'ext4.vhdx' }
    if ($directory -notmatch '^[A-Z]:\\' -or $file -notmatch '^[\w.-]+\.vhdx$') { throw 'Unknown disk path' }
    $volumes = @(Get-Volume -FilePath ([IO.Path]::Combine($directory, $file)))
    if ($volumes.Count -ne 1 -or $volumes[0].DriveLetter -notmatch '^[A-Z]$' -or
        $volumes[0].SizeRemaining -lt 10GB) { throw 'Windows storage needs review' }
    return ([string]$volumes[0].DriveLetter).ToLowerInvariant()
}

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
try {
    $drive = Get-RC1BackingDrive
    $probe = Join-Path $PSScriptRoot 'rc1_capacity.py'
    if ($probe -notmatch '^[A-Z]:\\') { throw 'Local drive required' }
    $source = '/mnt/' + $probe.Substring(0,1).ToLowerInvariant() + $probe.Substring(2).Replace('\','/')
    $wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
    $command = @('--distribution','Ubuntu','--user','stocker-rc1','--cd','/','--exec',
                 '/usr/bin/env','-i','PATH=/usr/bin:/bin','/usr/bin/python3','-ISB',$source,$drive)
    & $wsl @command
    $result = $LASTEXITCODE
} catch {
    throw 'RC1 storage or volume verification needs attention.'
}
if ($result -eq 2) { throw 'RC1 storage could fall below 10 GiB within 30 days.' }
if ($result -ne 0) { throw 'RC1 storage or volume verification needs attention.' }
