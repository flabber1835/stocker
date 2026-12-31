#requires -Version 5.1
# All registrations and enrollment effects are synthetic.
. "$PSScriptRoot\install.ps1"
function Expect-Stage($ok) { if (!$ok) { throw "Installer test failed at line $($MyInvocation.ScriptLineNumber)" } }
function Reject-Stage([scriptblock]$body) {
    try { $null=& $body } catch { return }
    throw "Installer guard missed at line $($MyInvocation.ScriptLineNumber)"
}
$fixture=@{sid='S-1-5-21-1-2-3-1004';build='a'*40;image='b'*64;close='2026-12-30';lineage='c'*64;shared_sha256='d'*64}
$reg='{12345678-1234-1234-1234-123456789abc}'
$dest=@{share='\\kingdom\home\AegisMaxBackup';principal='e'*64}
$view="STOCKER_MOBILE_LOGIN='local@example.test'"+[char]10+"STOCKER_MOBILE_ORIGIN=https://computer.example.ts.net:8444"
$build='f'*40
$sample=Get-RothSupportSettings $fixture $reg $build $dest ($view+[char]10+'EXTRA=discard')
Expect-Stage ($sample.origin -ceq 'https://computer.example.ts.net:8444' -and $sample.login -ceq 'local@example.test' -and
    $sample.seed.close -ceq '2026-12-30' -and ($sample|ConvertTo-Json) -notmatch 'discard')
Reject-Stage { Get-RothSupportSettings $fixture $reg $build $dest ($view+[char]10+$view) }
Reject-Stage { Get-RothSupportSettings $fixture $reg $build $dest ($view.Replace('8444','8445')) }
Reject-Stage { Get-RothSupportSettings $fixture $reg $build $dest ($view.Replace('ts.net','example.org')) }
Reject-Stage { Get-RothSupportSettings $fixture $reg $build @{share='\\kingdom\home';principal='e'*64} $view }
Reject-Stage { Get-RothSupportSettings $fixture $reg ('x'*40) $dest $view }
$files=Get-RothSupportFiles
Expect-Stage ($files.Count -eq 10 -and $files.Contains('network.mjs'))
foreach ($path in $files.Values) { Expect-Stage (Test-Path -LiteralPath $path -PathType Leaf) }

function Get-RothSupportJob($Folder,$Role,$Sid,$BuildId,$Enabled) {
    Expect-Stage (!$Enabled -and $Role -ceq 'Drill')
    return $fake
}
function Start-Sleep { }
foreach ($code in 0,1) {
    $fake=[pscustomobject]@{State=1;Enabled=$false;LastTaskResult=$code;LastRunTime=[datetime]::Now.AddDays(-5)}
    $fake | Add-Member ScriptMethod GetInstances { return @{Count=0} }
    $fake | Add-Member ScriptMethod Run {
        if (!$this.Enabled) { throw 'Disabled' }
        $this.LastRunTime=[datetime]::Now
        $this.State=3
    }
    if ($code) { Reject-Stage {Invoke-RothSupportDrill a b c} }
    else { Invoke-RothSupportDrill a b c }
    Expect-Stage (!$fake.Enabled -and $fake.State -eq 3)
}
'Roth settings, stage allowlist and manual drill checks passed'
