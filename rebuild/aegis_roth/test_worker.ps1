#requires -Version 5.1
# No live scheduler, processes, registrations, network, secrets or guest calls.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\backup.ps1"
. "$PSScriptRoot\..\aegis_backup\roth_worker.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-Worker([bool]$Ok) {
    if (!$Ok) { throw "Roth worker regression at line $($MyInvocation.ScriptLineNumber)" }
}

function Reject-Worker([scriptblock]$Body) {
    try { $null=& $Body } catch { return }
    throw "Unexpected acceptance at line $($MyInvocation.ScriptLineNumber)"
}

function New-EngineSample {
    $boot=[datetime]::UtcNow.AddHours(-1)
    $start=$boot.AddMinutes(5)
    $proof=@{sid='S-1-5-21-101-202-303-1004';image='a'*64;build='b'*40
        shared_sha256='c'*64;lineage='d'*64;close='2026-12-28'}
    $id='{12345678-1234-1234-1234-123456789abc}'
    $context=@{proof=$proof;boot=[string]$boot.Ticks;guid=$id;base='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth54'}
    $config=@{sid=$proof.sid;image=$proof.image;engine=$proof.build;guid=$id
        seed=@{close=$proof.close;shared_sha256=$proof.shared_sha256;lineage=$proof.lineage}}
    $receipt=[ordered]@{sid=$proof.sid;image=$proof.image;build=$proof.build;shared_sha256=$proof.shared_sha256
        lineage=$proof.lineage;close=$proof.close;guid=$id;step='Engine';boot=$context.boot
        started=[string]$start.Ticks;verified=[string]$start.AddSeconds(30).Ticks;run='e'*32;pid=1234
        status='verified';recovery_hold=$true;account_bound=$false;trading_enabled=$false;books=63;voters=60}
    $shell='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $args54='-NoLogo -NonInteractive -NoProfile -File "C:\ProgramData\AegisMaxRoth54\roth_worker.ps1" -Step Engine'
    $engine=@{ProcessId=1234;CreationDate=$start.AddSeconds(-1);SessionId=0;ExecutablePath=$shell
        CommandLine='"'+$shell+'" '+$args54;owner=$proof.sid}
    $wsl='C:\Windows\System32\wsl.exe'
    $anchor=@{ParentProcessId=1234;CreationDate=$start.AddSeconds(26);SessionId=0;ExecutablePath=$wsl
        CommandLine=$wsl+' '+((Get-AegisRothCommand anchor) -join ' ');owner=$proof.sid}
    return @{context=$context;config=$config;receipt=$receipt;engine=$engine;anchor=$anchor;count=1
        registered=$true;running=$true;trace=@()}
}

function Get-AegisRothContext($Role) {
    Expect-Worker ($Role -ceq 'Engine')
    return $sample.context
}
function Assert-AegisRothRegistration($Context) {
    $sample.trace+='registration'
    Assert-AegisTransport $sample.registered
}
function Read-AegisRothText($Path) {
    Expect-Worker ($Path -ceq 'C:\Users\AegisSvc\AppData\Local\AegisMaxRoth54\engine.json')
    $sample.trace+='receipt'
    return ($sample.receipt | ConvertTo-Json -Compress)
}
function Get-CimInstance($ClassName,$Filter) {
    Expect-Worker ($ClassName -ceq 'Win32_Process')
    if ($Filter -ceq 'ProcessId=1234') { return $sample.engine }
    Expect-Worker ($Filter -ceq "ParentProcessId=1234 AND Name='wsl.exe'")
    for ($i=0;$i -lt $sample.count;$i++) { $sample.anchor }
}
function Invoke-CimMethod($InputObject,$MethodName) {
    Expect-Worker ($MethodName -ceq 'GetOwnerSid')
    $sample.trace+='owner'
    return @{Sid=$InputObject.owner}
}
function Assert-AegisRothRunning([bool]$Expected) {
    Expect-Worker $Expected
    $sample.trace+='running'
    Assert-AegisTransport $sample.running
}

$sample=New-EngineSample
$result=Test-RothSupportEngine $sample.config
Expect-Worker ($result.run -ceq $sample.receipt.run -and $result.recovery_hold -and
    !$result.trading_enabled -and !$result.account_bound -and
    ($sample.trace -join ',') -ceq 'registration,receipt,owner,owner,running')
$sample.engine.CommandLine=$sample.engine.CommandLine.Replace('"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"', $sample.engine.ExecutablePath)
$sample.anchor.CommandLine=$sample.anchor.CommandLine.Replace($sample.anchor.ExecutablePath, '"C:\Windows\System32\wsl.exe"')
$null=Test-RothSupportEngine $sample.config
$quoted=$sample.anchor.CommandLine
$sample.anchor.CommandLine=$quoted+' '
$null=Test-RothSupportEngine $sample.config
foreach ($suffix in '  ',"`t","`r`n",' -Extra ',([string][char]0)) {
    $sample.anchor.CommandLine=$quoted+$suffix
    Reject-Worker { Test-RothSupportEngine $sample.config }
}
$sample.anchor.CommandLine=$quoted.Replace('AegisRoth54','AegisRecovery52')+' '
Reject-Worker { Test-RothSupportEngine $sample.config }

foreach ($mutation in @(
    { $sample.config.sid='other' }, { $sample.config.image='0'*64 }, { $sample.config.engine='0'*40 },
    { $sample.config.seed.shared_sha256='0'*64 }, { $sample.config.seed.lineage='0'*64 },
    { $sample.config.seed.close='2026-12-29' }, { $sample.config.guid='other' },
    { $sample.registered=$false }, { $sample.running=$false },
    { $sample.receipt.guid='{12345678-1234-1234-1234-123456789abd}' },
    { $sample.receipt.boot=[string]([long]$sample.context.boot-30000001) },
    { $sample.receipt.verified=[string][datetime]::UtcNow.AddHours(1).Ticks },
    { $sample.receipt.step='Initialize' }, { $sample.receipt.trading_enabled=$true },
    { $sample.receipt.account_bound=$true }, { $sample.receipt.recovery_hold=$false },
    { $sample.count=0 }, { $sample.count=2 },
    { $sample.engine.owner='other' }, { $sample.anchor.owner='other' },
    { $sample.engine.ProcessId=999 }, { $sample.anchor.ParentProcessId=999 },
    { $sample.engine.SessionId=1 }, { $sample.anchor.SessionId=1 },
    { $sample.engine.ExecutablePath='C:\Other\powershell.exe' }, { $sample.anchor.ExecutablePath='C:\Other\wsl.exe' },
    { $sample.engine.CommandLine+=' -Extra' }, { $sample.anchor.CommandLine+=' -Extra' },
    { $sample.engine.CommandLine+=' ' }, { $sample.anchor.CommandLine+=' ' },
    { $sample.engine.CommandLine=$sample.engine.CommandLine.Replace(' -NoLogo',' -Extra -NoLogo') },
    { $sample.anchor.CommandLine=$sample.anchor.CommandLine.Replace(' -d ',' -Extra -d ') },
    { $sample.anchor.CommandLine=$sample.anchor.CommandLine.Replace('AegisRoth54','AegisRecovery52') },
    { $sample.engine.CreationDate=$sample.engine.CreationDate.AddSeconds(-120) },
    { $sample.engine.CreationDate=$sample.engine.CreationDate.AddSeconds(2) },
    { $sample.anchor.CreationDate=$sample.anchor.CreationDate.AddSeconds(-27) },
    { $sample.anchor.CreationDate=$sample.anchor.CreationDate.AddSeconds(5) }
)) {
    $sample=New-EngineSample
    & $mutation
    Reject-Worker { Test-RothSupportEngine $sample.config }
}

$weekday=[datetime]::new(2026,12,28)
foreach ($minute in 500,504) {
    Expect-Worker ((Get-RothSupportSlot $weekday.AddMinutes($minute).AddSeconds(59)) -ceq 'morning')
}
foreach ($minute in 1030,1034) {
    Expect-Worker ((Get-RothSupportSlot $weekday.AddMinutes($minute).AddSeconds(59)) -ceq 'evening')
}
foreach ($minute in 499,505,1029,1035) { Reject-Worker { Get-RothSupportSlot $weekday.AddMinutes($minute) } }
foreach ($day in 5,6) { Reject-Worker { Get-RothSupportSlot $weekday.AddDays($day).AddMinutes(500) } }

# Stand in for both sides with empty directories under a fresh temporary root.
# No source, NAS object, or returned file is opened by the transport fakes.
$storage=Join-Path ([IO.Path]::GetTempPath()) ([IO.Path]::GetRandomFileName())
$runId='1'*32
$destination="$storage\RothShared"
$returned="$storage\$runId"
$settings=@{share='\\kingdom\home\AegisMaxBackup';principal='2'*64}
$digest='3'*64
$generation=@{result=@{shared_sha256=$digest};objects=@(
    @{name="$digest.verified.json";size=100;sha='4'*64},
    @{name='aegis-archive.role';size=23;sha='5'*64},
    @{name="$digest.aegis";size=1024;sha=$digest},
    @{name='2026-12-28.sha256';size=65;sha='6'*64}
)}
$transfer=@{fault='';uploads=@();downloads=@();readbacks=0;restore=0}
function Get-AegisEndpoint($Path) {
    Expect-Worker ($Path -ceq $settings.share)
    return @{Path=$storage}
}
function Connect-AegisDestination($Site) {
    Expect-Worker ($Site.Path -ceq $storage)
    if ($transfer.fault -eq 'mapping') { return 'other' }
    return $settings.principal
}
function Get-AegisSession($Site) {
    return @{Encrypted=($transfer.fault -ne 'plaintext');Principal=$settings.principal}
}
function Assert-AegisSession($Site,$Session) {
    # The session comparison checks continuity. The worker separately requires encryption.
    Expect-Worker ($Site.Path -ceq $storage -and $Session.Principal -ceq $settings.principal)
    if ($transfer.fault -eq 'changed') { throw 'Session changed' }
}
function New-AegisPrivateDirectory($Path) {
    Expect-Worker ($Path -ceq $returned)
    $null=[IO.Directory]::CreateDirectory($returned)
}
function Assert-AegisRegular($Path,$Directory) {
    if ($Directory) { Expect-Worker ($Path -cin $destination,$returned) }
    else { Expect-Worker ([IO.Path]::GetDirectoryName($Path) -ceq $returned) }
}
function Test-Path($LiteralPath) {
    Expect-Worker ($LiteralPath -ceq $returned -or [IO.Path]::GetDirectoryName($LiteralPath) -ceq $destination)
    return $LiteralPath -ceq "$destination\aegis-archive.role"
}
function Assert-AegisReadback($Path,$Length,$Hash,$Site,$Session) {
    Expect-Worker ($Path -ceq "$destination\aegis-archive.role" -and $Length -eq 23 -and $Hash -ceq ('5'*64))
    $transfer.readbacks++
    if ($transfer.fault -eq 'conflict') { throw 'Conflicting object' }
}
function Copy-AegisObject($From,$To,$Hash,$Publishing,$Site,$Session,$Length,$Metadata) {
    $leaf=[IO.Path]::GetFileName($From)
    $entry=$generation.objects | Where-Object { $_.name -ceq $leaf }
    Expect-Worker ($Length -eq $entry.size -and $Hash -ceq $entry.sha -and $Metadata -eq !$leaf.EndsWith('.aegis'))
    if ($Publishing) {
        Expect-Worker ($From -ceq "$storage\shared\$leaf" -and $To -ceq "$destination\$leaf")
        $transfer.uploads+=$leaf
    } else {
        Expect-Worker ($From -ceq "$destination\$leaf" -and $To -ceq "$returned\$leaf")
        $transfer.downloads+=$leaf
        if ($transfer.fault -eq 'download') { throw 'Readback failed' }
    }
    return $Length
}
function Invoke-RothSupportNode($Action,$Option) {
    Expect-Worker ($Action -ceq 'Restore' -and $Option -ceq $runId)
    $transfer.restore++
    if ($transfer.fault -eq 'restore') { throw 'Restore failed' }
}

$null=New-Item -Path $storage -ItemType Directory -ErrorAction Stop
try {
    Copy-RothGeneration $settings $generation $runId
    Expect-Worker ($transfer.uploads.Count -eq 3 -and $transfer.downloads.Count -eq 4 -and
        $transfer.uploads[-1] -ceq "$digest.verified.json" -and $transfer.downloads[-1] -ceq "$digest.verified.json" -and
        $transfer.readbacks -eq 1 -and $transfer.restore -eq 1 -and ![IO.Directory]::Exists($returned))
    Reject-Worker { Copy-RothGeneration $settings $generation '..' }
    foreach ($fault in 'mapping','plaintext','changed','conflict','download','restore') {
        $transfer.fault=$fault
        $transfer.restore=0
        $transfer.uploads=@()
        Reject-Worker { Copy-RothGeneration $settings $generation $runId }
        if ($fault -ceq 'restore') {
            Expect-Worker ($transfer.restore -eq 1 -and [IO.Directory]::Exists($returned))
        } else {
            Expect-Worker ($transfer.restore -eq 0 -and "$digest.verified.json" -cnotin $transfer.uploads)
        }
        if ([IO.Directory]::Exists($returned)) { [IO.Directory]::Delete($returned,$false) }
    }
} finally {
    foreach ($dir in $returned,$destination,$storage) {
        if ([IO.Directory]::Exists($dir)) { [IO.Directory]::Delete($dir,$false) }
    }
}
# Two local closes accumulated while the NAS was down. Fail the second readback, then resume.
& {
    $first='a'*64
    $last='b'*64
    $engine=@{run='9'*32}
    $state=@{published='';failed=$last;copies=@();receipts=@();signals=@()}
    function Invoke-RothSupportNode($Action,$Option) {
        if ($Action -ceq 'Inspect') {
            if (!$state.published) { return $first }
            if ($state.published -ceq $first -or $Option -cne 'close') { return $last }
            return
        }
        Expect-Worker ($Action -ceq 'Backup' -and $state.published -ceq $last)
        $state.signals+=$Option
    }
    function Copy-RothGeneration($Config,$Row,$Id) {
        $state.copies+=$Row.result.shared_sha256
        if ($Row.result.shared_sha256 -ceq $state.failed) { throw 'Restore failed' }
    }
    function Test-RothSupportEngine($Config) { return $engine }
    function Write-AegisLocal($Path,$Record,$Replace) {
        if ($Replace) {
            Expect-Worker ($Path -ceq "$storage\published.json")
            $state.published=$Record.shared_sha256
        } else {
            Expect-Worker ($Path.StartsWith("$storage\$($Record.slot)-"))
            $state.receipts+=$Record.slot
        }
    }
    $null=New-Item -Path $storage -ItemType Directory -ErrorAction Stop
    try {
        foreach ($key in $first,$last) {
            $row=@{source='independent';previous=@{shared_sha256=$first};result=@{
                shared_sha256=$key;lineage='e'*64;deadline=[datetimeoffset]::UtcNow.AddDays(1).ToUnixTimeMilliseconds()
                close=if ($key -ceq $first) { '2026-12-29' } else { '2026-12-30' }
            }}
            $body=$row | ConvertTo-Json -Compress -Depth 4
            [IO.File]::WriteAllText("$storage\$key.selection.json",$body)
        }
        [IO.File]::WriteAllText("$storage\current.json",$body)
        Reject-Worker { Publish-RothGenerations $settings $engine morning ([datetime]::Now) $false }
        Expect-Worker ($state.published -ceq $first -and ($state.copies -join ',') -ceq "$first,$last" -and
            ($state.receipts -join ',') -ceq 'close' -and !$state.signals.Count)
        $state.failed=''
        Publish-RothGenerations $settings $engine evening ([datetime]::Now) $false
        Publish-RothGenerations $settings $engine close ([datetime]::Now) $false
        Expect-Worker ($state.published -ceq $last -and ($state.copies -join ',') -ceq "$first,$last,$last" -and
            ($state.receipts -join ',') -ceq 'close,evening' -and ($state.signals -join ',') -ceq 'evening')
    } finally {
        foreach ($file in 'current.json',"$first.selection.json","$last.selection.json") {
            [IO.File]::Delete("$storage\$file")
        }
        [IO.Directory]::Delete($storage,$false)
    }
}
'PASS Roth engine binding, task processes, slot windows, ordered publication and restore failures'
