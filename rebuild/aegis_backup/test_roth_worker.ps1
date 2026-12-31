#requires -Version 5.1
# In-memory tests only. No task, credential, WSL, filesystem or broker operations.
. "$PSScriptRoot\backup.ps1"
. "$PSScriptRoot\roth_worker.ps1"
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Expect([bool]$Ok) {
    if (!$Ok) { throw "Roth worker regression at line $($MyInvocation.ScriptLineNumber)" }
}
function Reject([scriptblock]$Operation) {
    try { $null = & $Operation } catch { return }
    throw "Accepted invalid evidence at line $($MyInvocation.ScriptLineNumber)"
}

# No WSL invocation. A hanging pre-anchor client must be bounded and the
# exact local child is the only process that can be reaped.
$clientInfo=Get-AegisRothClientInfo list
Expect ($clientInfo.FileName -ceq 'C:\Windows\System32\wsl.exe' -and
    $clientInfo.Arguments -ceq '--list --running --quiet' -and !$clientInfo.UseShellExecute -and
    $clientInfo.CreateNoWindow -and $clientInfo.RedirectStandardOutput -and $clientInfo.RedirectStandardError)
Expect ((Get-AegisRothClientInfo verify).Arguments -ceq ((Get-AegisRothCommand verify) -join ' '))
Reject { Get-AegisRothClientInfo anchor }
$client=[pscustomobject]@{HasExited=$false;waits=@();kills=0}
$client | Add-Member ScriptMethod WaitForExit { $this.waits+=$args[0]; return $this.HasExited }
$client | Add-Member ScriptMethod Kill { $this.kills++; $this.HasExited=$true }
Reject { Wait-AegisRothClient $client 20000 }
Expect ($client.kills -eq 1 -and ($client.waits -join ',') -ceq '20000,5000')
Wait-AegisRothClient $client 240000
Expect ($client.kills -eq 1 -and $client.waits[-1] -eq 240000)
Assert-AegisRothReadyTime 1 2999999999
Reject { Assert-AegisRothReadyTime 1 3000000001 }
Reject { Assert-AegisRothReadyTime 2 1 }

$payload = [Text.Encoding]::ASCII.GetBytes('clean guest')
$image = Get-AegisHash ([IO.MemoryStream]::new($payload))
$raw = [ordered]@{sid='S-1-5-21-10-20-30-1004';build='a'*40;image=$image
    shared_sha256='b'*64;lineage='c'*64;close='2026-12-30'} | ConvertTo-Json -Compress
$pin = ConvertFrom-AegisRothProof $raw
Reject { ConvertFrom-AegisRothProof ($raw.Replace('2026-12-30','2026-02-30')) }
Reject { ConvertFrom-AegisRothProof ($raw.Replace($image,'wrong')) }
Reject { ConvertFrom-AegisRothProof ('{"image":"different",' + $raw.Substring(1)) }
Reject { ConvertFrom-AegisRothProof ('{"username":"private",' + $raw.Substring(1)) }

$localRoot = 'C:\Users\AegisSvc\AppData\Local'
$base = "$localRoot\AegisMaxRoth54"
$init = "$base\initialized.json"
$engine = "$base\engine.json"
$held = [pscustomobject]@{DistributionName='AegisRecovery52';Version=2
    PSChildName='{00000000-1111-2222-3333-444444444444}';BasePath="$localRoot\AegisMaxRecovery52\disk"}
$roth = [pscustomobject]@{DistributionName='AegisRoth54';Version=2;VhdFileName='ext4.vhdx'
    PSChildName='{11111111-2222-3333-4444-555555555555}';BasePath="\\?\$base\disk"}
$fixture = @{proof=$pin;local=$localRoot;base=$base;disk="$base\disk";guid='';phase=54
    image='C:\ProgramData\AegisMaxRoth54\base.tar';boot=[string][datetime]::UtcNow.AddHours(-1).Ticks}
function New-State {
    return @{calls=@();records=@{};distros=@($held);running=@();fault='';badKey='';badValue='';made=$false}
}
$state = New-State
function Get-AegisRothContext($Role) {
    if ($state.fault -ceq 'identity') { throw 'Unexpected private output' }
    $context = $fixture.Clone()
    $context.started = [string][datetime]::UtcNow.Ticks
    $context.run = [guid]::NewGuid().ToString('N')
    return $context
}
function Get-AegisRecoveryDistros { return $state.distros }
function Assert-AegisRegular {}
function Assert-AegisPrivate {}
function New-AegisPrivateDirectory($Path) { Expect ($Path -ceq $base); $state.made=$true }
function Open-AegisRothImage($Path) {
    Expect ($Path -ceq $fixture.image)
    if ($state.fault -ceq 'image') { return [IO.MemoryStream]::new() }
    return [IO.MemoryStream]::new($payload)
}
function Test-Path([string]$LiteralPath) {
    return ($LiteralPath -ceq $base -and $state.made) -or $state.records.ContainsKey($LiteralPath)
}
function Read-AegisRothText($Path) { return $state.records[$Path] }
function Write-AegisLocal($Path,$Record,[bool]$Replace=$false) {
    Expect ($Path -cin $init,$engine -and $Replace -eq $state.records.ContainsKey($Path))
    $state.records[$Path] = ($Record | ConvertTo-Json -Compress)
    $state.calls += 'receipt'
}
function Start-Sleep {}
function Invoke-AegisRothClient($Action) {
    Expect ($Action -ceq 'list')
    if ($state.fault -ceq 'timedOut') { throw 'Synthetic timeout' }
    return @{code=0;lines=$state.running}
}
function Invoke-AegisRecoveryWsl([string[]]$Arguments) {
    switch ($Arguments[0]) {
        '--import' {
            Expect (($Arguments -join ' ') -ceq "--import AegisRoth54 $base\disk $($fixture.image) --version 2")
            $state.distros += $roth
            $state.calls += 'import'
        }
        '--terminate' {
            Expect (($Arguments -join ' ') -ceq '--terminate AegisRoth54')
            $state.calls += 'terminate'
            if ($state.fault -cne 'stillRunning') { $state.running = @() }
        }
        default { throw 'Unexpected WSL operation' }
    }
}
function Invoke-AegisRothGuest($Action) {
    Expect ($Action -cin 'initialize','verify')
    $state.calls += $Action
    $state.running = @('AegisRoth54')
    if ($state.fault -ceq 'replaced') { $state.distros = @($held) }
    if ($state.fault -ceq 'blocked' -and $Action -ceq 'verify') {
        return @{code=1;lines=@('{"status":"blocked","stage":"retained"}')}
    }
    $report = [ordered]@{status='verified';step=$Action;close=$pin.close;books=63;voters=60
        recovery_hold=$true;trading_enabled=$false;account_bound=$false;shared_sha256=$pin.shared_sha256;lineage=$pin.lineage}
    if ($state.badKey) { $report[$state.badKey] = $state.badValue }
    return @{code=0;lines=@($report | ConvertTo-Json -Compress)}
}
function Start-AegisRothAnchor {
    $state.calls += 'anchor'
    $process = [pscustomobject]@{HasExited=($state.fault -ceq 'exited')}
    $process | Add-Member ScriptMethod WaitForExit {
        if ($args.Count) { return $this.HasExited }
        $this.HasExited = $true
        $state.running = @()
    }
    $process | Add-Member ScriptMethod Kill { $this.HasExited = $true }
    $process | Add-Member ScriptMethod Dispose {}
    return $process
}

$prefix = '-d AegisRoth54 --cd / -u root --exec /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 ' +
    '/usr/bin/unshare --net --mount --propagation private --pid --fork --mount-proc -- '
foreach ($action in 'initialize','verify') {
    $limit=if ($action -ceq 'verify') { '/usr/bin/timeout -k 15s 180s ' } else { '' }
    Expect (((Get-AegisRothCommand $action) -join ' ') -ceq ($prefix + $limit + "/bin/bash /opt/aegis54/start.sh $action"))
}
Expect (((Get-AegisRothCommand 'anchor') -join ' ') -ceq ($prefix + '/usr/bin/setpriv ' +
    '--reuid=1002 --regid=1003 --clear-groups --bounding-set=-all --no-new-privs /usr/bin/sleep infinity'))
Reject { Get-AegisRothCommand 'other' }
$state.fault = 'identity'
Expect ((Invoke-AegisRothWorker Initialize) -eq 54)
$state.fault = 'image'
Expect ((Invoke-AegisRothWorker Initialize) -eq 56 -and !$state.made)
$state.running = @('AegisRecovery52')
Expect ((Invoke-AegisRothWorker Initialize) -eq 55)
$state.running = @()
$state.distros = @($roth)
Expect ((Invoke-AegisRothWorker Initialize) -eq 55)
$state.distros = @($held,$roth)
Expect ((Invoke-AegisRothWorker Initialize) -eq 55)
foreach ($key in 'Version','DistributionName','BasePath','VhdFileName','PSChildName') {
    $old = $roth.$key
    $roth.$key = 'wrong'
    Reject { Assert-AegisRothRegistration $fixture }
    $roth.$key = $old
}
Expect ($state.calls.Count -eq 0)
$state = New-State
$state.fault = 'replaced'
Expect ((Invoke-AegisRothWorker Initialize) -eq 60 -and ($state.calls -join ' ') -ceq 'import initialize')
$state = New-State
$state.fault = 'stillRunning'
Expect ((Invoke-AegisRothWorker Initialize) -eq 60 -and $state.records.Count -eq 0)
$state = New-State
$state.fault = 'blocked'
Expect ((Invoke-AegisRothWorker Initialize) -eq 75 -and $state.records.Count -eq 0)
Expect (($state.calls -join ' ') -ceq 'import initialize terminate verify terminate')
Expect ((Invoke-AegisRothWorker Engine) -eq 62)
foreach ($name in 'recovery_hold','account_bound','trading_enabled','step','close','status','lineage',
         'shared_sha256','books','voters','unexpected') {
    $state = New-State
    $state.badKey = $name
    $state.badValue = switch ($name) {
        'recovery_hold' { $false }
        'account_bound' { $true }
        'trading_enabled' { $true }
        default { 'invalid' }
    }
    Expect ((Invoke-AegisRothWorker Initialize) -eq 59 -and $state.records.Count -eq 0)
}
$state = New-State
$state.badKey='books'
$state.badValue=67
Expect ((Invoke-AegisRothWorker Initialize) -eq 0)
Expect (($state.records[$init]|ConvertFrom-Json).books -eq 67)
$state.badValue=68
Expect ((Invoke-AegisRothWorker Engine) -eq 64 -and !$state.records.ContainsKey($engine))
$state = New-State
$state.badKey='books'
$state.badValue=59
Expect ((Invoke-AegisRothWorker Initialize) -eq 59 -and !$state.records.Count)
$state = New-State
Expect ((Invoke-AegisRothWorker Initialize) -eq 0)
Expect (($state.calls -join ' ') -ceq 'import initialize terminate verify terminate receipt')
Expect ((Invoke-AegisRothWorker Initialize) -eq 55)
$first = $state.records[$init] | ConvertFrom-Json
Assert-AegisRothReceipt $first $pin 'Initialize'
Reject { ConvertFrom-AegisRothReceipt ('{"step":"Engine",'+$state.records[$init].Substring(1)) $pin 'Initialize' }
foreach ($key in 'step','guid','run','sid','boot','started','verified','pid','image','build') {
    $bad = $state.records[$init] | ConvertFrom-Json
    $bad.$key = 'invalid'
    Reject { Assert-AegisRothReceipt $bad $pin 'Initialize' }
}
$state.calls = @()
$state.fault='timedOut'
Expect ((Invoke-AegisRothWorker Engine) -eq 63 -and !$state.calls.Count)
$state.fault=''
$state.running = @('AegisRoth54')
Expect ((Invoke-AegisRothWorker Engine) -eq 63 -and !$state.calls.Count)
$state.running = @()
$state.fault = 'exited'
Expect ((Invoke-AegisRothWorker Engine) -eq 65 -and !$state.records.ContainsKey($engine))
$state.running = @()
$state.calls = @()
$state.fault = ''
Expect ((Invoke-AegisRothWorker Engine) -eq 67)
Expect (($state.calls -join ' ') -ceq 'verify anchor receipt')
$previous = $state.records[$engine] | ConvertFrom-Json
Assert-AegisRothReceipt $previous $pin 'Engine'
$fixture.boot = [string][datetime]::UtcNow.AddMinutes(-1).Ticks
$state.calls = @()
Expect ((Invoke-AegisRothWorker Engine) -eq 67)
$current = $state.records[$engine] | ConvertFrom-Json
Expect ($current.guid -ceq $first.guid -and $current.boot -ceq $fixture.boot -and
    $current.boot -cne $previous.boot -and $current.run -cne $previous.run)
$state.calls = @()
$state.records[$init] = $state.records[$init].Replace($first.guid,$held.PSChildName)
Expect ((Invoke-AegisRothWorker Engine) -eq 62 -and !$state.calls.Count)
Write-Output 'PASS isolated Roth import, verified cold start, hold, identity, interrupted recovery and boot evidence'
