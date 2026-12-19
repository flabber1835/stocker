# Exercise the registered-volume decision with synthetic entries only.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\deploy\Test-RC1Capacity.ps1')
function Get-ItemProperty { param($Path) $fixture }
function Get-Volume {
    param($FilePath)
    if ($FilePath -ne 'D:\Virtual disks\ext4.vhdx') { throw 'Unexpected disk path' }
    return $volume
}
$entry = [PSCustomObject]@{DistributionName='Ubuntu'; Version=2; BasePath='\\?\D:\Virtual disks'}
$fixture = @($entry)
$volume = [PSCustomObject]@{DriveLetter='D'; SizeRemaining=10GB}
if ((Get-RC1BackingDrive) -cne 'd') { throw 'Expected the Ubuntu disk, not the system drive' }
foreach ($case in 'space','mount','duplicate','missing','version') {
    $fixture = @($entry)
    $entry.Version = 2
    $volume.DriveLetter = 'D'
    $volume.SizeRemaining = 10GB
    switch ($case) {
        'space' { $volume.SizeRemaining-- }
        'mount' { $volume.DriveLetter = $null }
        'duplicate' { $fixture += $entry }
        'missing' { $fixture = @() }
        'version' { $entry.Version = 1 }
    }
    try { Get-RC1BackingDrive | Out-Null } catch { continue }
    throw "Accepted invalid $case"
}
Write-Output '6 synthetic volume decisions passed'
