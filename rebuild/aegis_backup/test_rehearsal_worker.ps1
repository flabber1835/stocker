#requires -Version 5.1
# Fake all registry and WSL activity. Never register a task in tests.
. "$PSScriptRoot\rehearsal_install.ps1"

function Check-Result([bool]$Ok) {
    if (!$Ok) { throw "Unexpected result at $($MyInvocation.ScriptLineNumber)" }
}
function Expect-Refusal([scriptblock]$Check) {
    try { $null = & $Check } catch { return }
    throw "Unexpected acceptance at $($MyInvocation.ScriptLineNumber)"
}
$example='{"status":"verified","close":"2026-12-29","opening":"2026-12-30","voters":60,"books":63,"positions":20,"target":0.55,"trading_enabled":false,"recovery_hold":true}'
$proof=($example | ConvertFrom-Json)
$disk='C:\private\disk'
$tar='C:\staged\image.tar'
function Test-Path { return $false }
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function Get-AegisRecoveryDistros {
    if ($trace.registered) { return [pscustomobject]@{DistributionName='AegisRecovery52';Version=2;BasePath=$trace.path} }
}
function Invoke-AegisRecoveryWsl([string[]]$Arguments) {
    $trace.calls+=$Arguments[0]
    switch ($Arguments[0]) {
        '--import' {
            Check-Result (($Arguments -join '|') -ceq "--import|AegisRecovery52|$disk|$tar|--version|2")
            $trace.registered=$true
        }
        '-d' {
            Check-Result (($Arguments -join '|') -ceq ('-d|AegisRecovery52|--cd|/|-u|root|--exec|/usr/bin/env|-i|' +
                'PATH=/usr/sbin:/usr/bin:/sbin:/bin|LANG=C.UTF-8|/usr/bin/unshare|--net|--mount|--propagation|private|' +
                '--pid|--fork|--mount-proc|--|/bin/bash|/opt/aegis52/start.sh'))
            if ($trace.fault) { throw 'No result' }
            return $example
        }
        '--terminate' { Check-Result (($Arguments -join '|') -ceq '--terminate|AegisRecovery52') }
        default { throw 'Unexpected command' }
    }
}
$trace=@{registered=$false;path="\\?\$disk";calls=@();fault=$false}
$report=Start-AegisRecoveryGuest $disk $tar
Assert-AegisRecoveryResult $report $proof
Check-Result (($trace.calls -join ' ') -ceq '--import -d --terminate')
$trace.calls=@()
Expect-Refusal { Start-AegisRecoveryGuest $disk $tar }
Check-Result ($trace.calls.Count -eq 0)
$trace.registered=$false
$trace.path='C:\wrong'
Expect-Refusal { Start-AegisRecoveryGuest $disk $tar }
Check-Result (($trace.calls -join ' ') -ceq '--import')
$trace=@{registered=$false;path=$disk;calls=@();fault=$true}
Expect-Refusal { Start-AegisRecoveryGuest $disk $tar }
Check-Result (($trace.calls -join ' ') -ceq '--import -d --terminate')
foreach ($field in 'trading_enabled','recovery_hold','opening','close','books','voters','status','positions','target') {
    $report=($example | ConvertFrom-Json)
    $report.$field='invalid'
    Expect-Refusal { Assert-AegisRecoveryResult $report $proof }
}
$report=($example | ConvertFrom-Json)
$report.trading_enabled=$true
Expect-Refusal { Assert-AegisRecoveryResult $report $proof }
$report.trading_enabled=$false
$report.recovery_hold=$false
Expect-Refusal { Assert-AegisRecoveryResult $report $proof }
Write-Output 'PASS isolated WSL registration, network namespace, result and termination guards'
