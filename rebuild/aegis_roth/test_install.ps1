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
Expect-Stage ($files.Count -eq 11 -and $files.Contains('network.mjs') -and $files.Contains('retention.mjs'))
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
$lines=@(foreach ($name in Get-RothPreviousUnits) {
    "Id=$name"
    'LoadState=loaded'
    'ActiveState=inactive'
    'SubState=dead'
    'Job='
    if ($name.EndsWith('.timer')) { 'UnitFileState=disabled' }
    else { 'UnitFileState=static'; 'MainPID=0' }
    ''
})
Assert-RothDrained $lines
foreach ($id in 'testudo-check.timer','testudo-repair.timer','testudo-repair.service',
                 'testudo-close.service','testudo-backup.service','testudo-check.service') {
    Expect-Stage ($lines -ccontains "Id=$id")
    Reject-Stage { Assert-RothDrained @($lines | Where-Object { $_ -cne "Id=$id" }) }
}
Reject-Stage {Assert-RothDrained ($lines -replace 'State=disabled','State=enabled')}
Reject-Stage {Assert-RothDrained ($lines -replace 'MainPID=0','MainPID=412')}
Reject-Stage {Assert-RothDrained ($lines -replace 'Job=','Job=222')}
Reject-Stage {Assert-RothDrained ($lines -replace 'aegis-max-daily','aegis-max-paper-open')}
Reject-Stage {Assert-RothDrained $lines[7..($lines.Length-1)]}

$now=[datetimeoffset]::Parse('2026-12-31T01:30:00Z')
$stamp=$now.ToUnixTimeMilliseconds()
$engine=$fixture.Clone()
$engine.run='f'*32
$engine.boot=[string]$now.UtcDateTime.AddHours(-2).Ticks
$final=$fixture.Clone()
$final.source_sha256='1'*64
$final.completed_utc=$now.UtcDateTime.AddMinutes(-4).ToString('o')
$selection=@{source='seed';result=$fixture.Clone()}
$selection.result.next='2026-12-31'
$selection.result.deadline=$stamp+3600000
$drill=$fixture.Clone()
$drill.source='seed'
$drill.run=$engine.run
Assert-RothHandoff $engine $final $selection $drill $stamp
Reject-Stage {Assert-RothHandoff $engine $final $selection $drill ($stamp+3600000)}
foreach ($bad in 'shared_sha256','lineage','close') {
    $wrong=$final.Clone()
    $wrong[$bad]='wrong'
    Reject-Stage {Assert-RothHandoff $engine $wrong $selection $drill $stamp}
}
$final.completed_utc=$now.UtcDateTime.AddHours(-4).ToString('o')
Reject-Stage {Assert-RothHandoff $engine $final $selection $drill $stamp}
'Roth settings, stage allowlist, manual drill, drain and handoff checks passed'
