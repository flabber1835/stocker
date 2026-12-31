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

$sample=New-EngineSample
$sample.context.proof=[pscustomobject]$sample.context.proof
$sample.config=[pscustomobject]$sample.config
$sample.context.proof | Add-Member -NotePropertyName fresh -NotePropertyValue 'shared-only-v1'
$sample.context.proof | Add-Member -NotePropertyName recovery_checkpoint -NotePropertyValue ('4'*64)
Reject-Worker { Test-RothSupportEngine $sample.config }
$sample.config | Add-Member -NotePropertyName recovery_checkpoint -NotePropertyValue ('5'*64)
Reject-Worker { Test-RothSupportEngine $sample.config }
$sample.config.recovery_checkpoint='4'*64
$null=Test-RothSupportEngine $sample.config
$sample.context.proof.PSObject.Properties.Remove('recovery_checkpoint')
Reject-Worker { Test-RothSupportEngine $sample.config }

$weekday=[datetime]::new(2026,12,28)
foreach ($minute in 500,504) {
    Expect-Worker ((Get-RothSupportSlot $weekday.AddMinutes($minute).AddSeconds(59)) -ceq 'morning')
}
foreach ($minute in 1030,1034) {
    Expect-Worker ((Get-RothSupportSlot $weekday.AddMinutes($minute).AddSeconds(59)) -ceq 'evening')
}
foreach ($minute in 499,505,1029,1035) { Reject-Worker { Get-RothSupportSlot $weekday.AddMinutes($minute) } }
foreach ($day in 5,6) { Reject-Worker { Get-RothSupportSlot $weekday.AddDays($day).AddMinutes(500) } }

foreach ($minute in 647,827) {
    $window=New-RothWorkWindow Market $weekday.AddMinutes($minute)
    Expect-Worker ($window.limit -eq 32*60000)
}
Expect-Worker ((New-RothWorkWindow Market $weekday.AddMinutes(980)).limit -eq 48*60000)
Expect-Worker ((New-RothWorkWindow Backup $weekday.AddMinutes(504)).limit -eq 21*60000)
$workWindow=@{clock=@{ElapsedMilliseconds=22};limit=23}
Expect-Worker ((Get-RothRemaining) -eq 1)
$workWindow.clock.ElapsedMilliseconds++
Reject-Worker { Get-RothRemaining }

# Real disposable local files and synthetic transport identities. Only the
# in-memory session and local transfer fakes replace SMB / Node / WSL.
$storage=Join-Path $PSScriptRoot ('worker-test-'+[guid]::NewGuid().ToString('N'))
$destination="$storage\RothShared"
$proofs="$storage\RothCheckpoints"
$transfer=@{fault='';restores=@();signals=@();uploads=@();downloads=@();failId='';pin=''}
$settings=@{share='\\kingdom\home\AegisMaxBackup';principal='2'*64}
$engine=@{run='9'*32}
$workWindow=@{clock=@{ElapsedMilliseconds=0};limit=1200000}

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
function Assert-AegisSession($Site,$Session,$Handle) {
    Expect-Worker ($Site.Path -ceq $storage -and $Session.Principal -ceq $settings.principal)
    if ($transfer.fault -eq 'changed') { throw 'Session changed' }
}
function Assert-AegisPrivate($Path) {
    Expect-Worker ($Path.StartsWith("$storage\") -or $Path -ceq $storage)
}
function New-AegisPrivateDirectory($Path) {
    Assert-AegisPrivate $Path
    $null=[IO.Directory]::CreateDirectory($Path)
}
function Get-RothLegacyPin($Config) { return $transfer.pin }
function Test-RothSupportEngine($Config) {
    if ($transfer.fault -ceq 'engine') { throw 'Engine stopped' }
    return $engine
}
function Copy-AegisObject($From,$To,$Hash,$Publishing,$Site,$Session,$Length,$Metadata) {
    $leaf=[IO.Path]::GetFileName($From)
    Expect-Worker ($Metadata -eq !$leaf.EndsWith('.aegis') -and [IO.Path]::GetFileName($To) -in
        $leaf,($leaf.Replace('.checkpoint.json','.json')))
    Assert-AegisReadback $From $Length $Hash
    if ($Publishing) {
        Expect-Worker ($To.StartsWith("$destination\") -or $To.StartsWith("$proofs\"))
        $transfer.uploads+=$leaf
    } else {
        Expect-Worker ($From.StartsWith("$destination\") -and $To.StartsWith("$storage\"))
        $transfer.downloads+=$leaf
        if ($transfer.fault -ceq 'disk') {
            [IO.File]::WriteAllText((Join-Path ([IO.Path]::GetDirectoryName($To)) ('aegis-'+('a'*32)+'.partial')),'short')
            throw 'Synthetic low space'
        }
    }
    [IO.File]::Copy($From,$To,$false)
    if (!$Publishing -and $transfer.fault -ceq $leaf) { throw 'Synthetic transfer interrupted' }
    if ($To.StartsWith("$proofs\") -and $transfer.fault -ceq 'checkpoint') { throw 'Lost publication confirmation' }
    if ($transfer.fault -ceq 'slow') { $workWindow.clock.ElapsedMilliseconds=$workWindow.limit }
    return $Length
}
function Read-WorkerReceipt {
    if ([IO.File]::Exists("$storage\published.json")) {
        return [IO.File]::ReadAllText("$storage\published.json") | ConvertFrom-Json
    }
}
function Invoke-RothSupportNode($Action,$Option) {
    $prior=Read-WorkerReceipt
    $candidate=if (!$prior) { $first } elseif ($prior.shared_sha256 -ceq $first) { $second } else { $last }
    if ($Action -ceq 'Inspect') {
        if (!$prior -or $prior.shared_sha256 -cne $sampleKey) { return $candidate }
        if ($Option -cne 'close') { return $sampleKey }
        return
    }
    if ($Action -ceq 'Restore') {
        Expect-Worker ($Option -cmatch '\A[a-f0-9]{32}\z' -and [IO.Directory]::Exists("$storage\$Option"))
        $key=if ($prior -and $prior.shared_sha256 -ceq $sampleKey) { $sampleKey } else { $candidate }
        $transfer.restores+=$key
        if ($key -ceq $transfer.failId) { throw 'Synthetic restore failed' }
        return
    }
    Expect-Worker ($Action -ceq 'Backup' -and $prior.shared_sha256 -ceq $sampleKey)
    $transfer.signals+=$Option
}

function Add-WorkerSelection($Date,$Previous,[long]$Deadline) {
    $source="$storage\shared"
    [IO.File]::WriteAllText("$source\sample",$Date)
    $key=Get-RothPrivateDigest "$source\sample"
    [IO.File]::Move("$source\sample","$source\$key.aegis")
    $items=@()
    foreach ($leaf in "$key.verified.json","$key.aegis",'aegis-archive.role',"$Date.sha256") {
        if (![IO.File]::Exists("$source\$leaf")) { [IO.File]::WriteAllText("$source\$leaf",$leaf) }
        $items+=@{name=$leaf;sha=Get-RothPrivateDigest "$source\$leaf";size=[IO.FileInfo]::new("$source\$leaf").Length}
    }
    $record=@{result=@{close=$Date;lineage='3'*64;shared_sha256=$key;deadline=$Deadline}
        previous=$Previous;source=if ($Previous) { 'independent' } else { 'seed' };objects=$items}
    $selection="$storage\$key.selection.json"
    [IO.File]::WriteAllText($selection,($record | ConvertTo-Json -Compress -Depth 6))
    [IO.File]::WriteAllText("$storage\$key.seal",(Get-RothPrivateDigest $selection))
    return $key
}

function Send-WorkerSample($Slot) {
    Publish-RothGenerations $settings $engine $Slot ([datetime]::Now) $false
}
function Assert-WorkerClean {
    Expect-Worker (![IO.File]::Exists("$storage\return.json") -and
        !@([IO.Directory]::GetDirectories($storage) | Where-Object { [IO.Path]::GetFileName($_) -cmatch '^[a-f0-9]{32}$' }).Count)
}
$null=New-Item -Path $storage -ItemType Directory -ErrorAction Stop
try {
    $null=[IO.Directory]::CreateDirectory("$storage\shared")
    $busy=Open-RothWriter "$storage\writer.lock"
    try {
        $workWindow.clock.ElapsedMilliseconds=120000
        Reject-Worker { Open-RothWriter "$storage\writer.lock" }
    } finally { $busy.Dispose() }
    $workWindow.clock.ElapsedMilliseconds=0
    $future=[datetimeoffset]::UtcNow.AddDays(1).ToUnixTimeMilliseconds()
    $first=Add-WorkerSelection '2026-12-28' $null $future
    $settings.seed=(Read-RothSelection $first).result
    $second=Add-WorkerSelection '2026-12-29' $settings.seed $future
    $last=Add-WorkerSelection '2026-12-30' (Read-RothSelection $second).result $future
    $sampleKey=$first
    [IO.File]::Copy("$storage\$first.selection.json","$storage\current.json")
    Reject-Worker { Send-WorkerSample close }
    Expect-Worker (![IO.Directory]::Exists($destination))
    $recovered55=[pscustomobject]$settings
    $recovered55 | Add-Member -NotePropertyName recovery_checkpoint -NotePropertyValue ('f'*64)
    Reject-Worker { Confirm-RothPublished (Get-RothPublicationSite $settings) $recovered55 manual $first }
    Expect-Worker (![IO.Directory]::Exists($destination))
    foreach ($fault in 'mapping','plaintext','changed') {
        $transfer.fault=$fault
        Reject-Worker { Send-WorkerSample manual }
        Expect-Worker (!$transfer.uploads.Count)
    }
    $transfer.fault=''
    Reject-Worker { Copy-RothGeneration (Get-RothPublicationSite $settings) (Read-RothSelection $first) '..' $false }
    foreach ($fault in (@('disk','slow')+(Read-RothSelection $first).objects.name)) {
        $transfer.fault=$fault
        Reject-Worker { Send-WorkerSample manual }
        $workWindow.clock.ElapsedMilliseconds=0
        Assert-WorkerClean
        Expect-Worker (!$transfer.restores.Count -and !(Read-WorkerReceipt))
    }
    $transfer.fault=''
    $transfer.failId=$first
    foreach ($attempt in 1..2) {
        Reject-Worker { Send-WorkerSample manual }
        Assert-WorkerClean
    }
    Expect-Worker ($transfer.restores.Count -eq 2 -and $transfer.uploads[-1] -ceq "$first.verified.json")
    $transfer.failId=''
    $transfer.fault='engine'
    Reject-Worker { Send-WorkerSample manual }
    Expect-Worker (![IO.File]::Exists("$proofs\$first.json") -and !(Read-WorkerReceipt))
    $transfer.fault='checkpoint'
    Reject-Worker { Send-WorkerSample manual }
    Expect-Worker ([IO.File]::Exists("$proofs\$first.json") -and !(Read-WorkerReceipt))
    $transfer.fault=''
    Send-WorkerSample manual
    $seedReceipt=Read-WorkerReceipt
    Expect-Worker ($seedReceipt.checkpoint_sha256 -ceq (Get-RothPrivateDigest "$proofs\$first.json"))
    # Only a separately pinned legacy receipt plus the pre-existing Shared bytes can migrate.
    [IO.File]::Delete("$proofs\$first.json")
    [IO.File]::Delete("$storage\$first.checkpoint.json")
    [IO.Directory]::Delete($proofs,$false)
    $seedReceipt.PSObject.Properties.Remove('checkpoint_sha256')
    Write-AegisLocal "$storage\published.json" $seedReceipt $true
    Reject-Worker { Send-WorkerSample close }
    $transfer.pin=Get-RothPrivateDigest "$storage\published.json"
    [IO.Directory]::Move($destination,"$storage\old")
    Reject-Worker { Send-WorkerSample close }
    Expect-Worker (![IO.Directory]::Exists($destination))
    [IO.Directory]::Move("$storage\old",$destination)
    Send-WorkerSample close
    $seedProof=[IO.File]::ReadAllText("$proofs\$first.json") | ConvertFrom-Json
    Expect-Worker ($seedProof.legacy -and $seedProof.verified -ceq $seedReceipt.verified)
    # A crash left a marked scratch directory. Unknown entries stop rather than disappear.
    $run='b'*32
    $null=[IO.Directory]::CreateDirectory("$storage\$run")
    Write-AegisLocal "$storage\return.json" @{version=1;id=$run;shared_sha256=$first}
    [IO.File]::WriteAllText("$storage\$run\unknown",'untouched')
    Reject-Worker { Clear-RothReturn }
    Expect-Worker ([IO.File]::ReadAllText("$storage\$run\unknown") -ceq 'untouched')
    [IO.File]::Delete("$storage\$run\unknown")
    [IO.File]::WriteAllText("$storage\$run\$first.aegis",'stale copy')
    Clear-RothReturn
    Assert-WorkerClean
    # Two accumulated closes. Stop on loss of the previous archive or checkpoint.
    $sampleKey=$last
    [IO.File]::Copy("$storage\$last.selection.json","$storage\current.json",$true)
    foreach ($path in "$proofs\$first.json","$destination\$first.aegis") {
        [IO.File]::Move($path,"$path.keep")
        Reject-Worker { Send-WorkerSample morning }
        Expect-Worker (![IO.File]::Exists($path) -and ![IO.File]::Exists("$destination\$second.aegis"))
        [IO.File]::Move("$path.keep",$path)
    }
    $transfer.failId=$last
    Reject-Worker { Send-WorkerSample morning }
    Expect-Worker ((Read-WorkerReceipt).shared_sha256 -ceq $second -and !$transfer.signals.Count)
    $transfer.failId=''
    $secondHash=Get-RothPrivateDigest "$proofs\$second.json"
    [IO.File]::Move("$proofs\$second.json","$proofs\$second.keep")
    Reject-Worker { Send-WorkerSample evening }
    [IO.File]::Move("$proofs\$second.keep","$proofs\$second.json")
    # Even a successful restore cannot signal a late backup.
    $old=([IO.File]::ReadAllText("$storage\current.json") | ConvertFrom-Json)
    $old.result.deadline=1
    [IO.File]::WriteAllText("$storage\current.json",($old | ConvertTo-Json -Compress -Depth 8))
    Reject-Worker { Send-WorkerSample evening }
    $lastHash=Get-RothPrivateDigest "$proofs\$last.json"
    Expect-Worker ((Read-WorkerReceipt).checkpoint_sha256 -ceq $lastHash -and !$transfer.signals.Count)
    [IO.File]::Copy("$storage\$last.selection.json","$storage\current.json",$true)
    Send-WorkerSample evening
    Send-WorkerSample close
    Assert-WorkerClean
    Expect-Worker (($transfer.signals -join ',') -ceq 'evening' -and (Get-RothPrivateDigest "$proofs\$last.json") -ceq $lastHash)
    # Recover lineage from only external head hash and the synthetic NAS.
    $record=[IO.File]::ReadAllText("$proofs\$last.json") | ConvertFrom-Json
    Expect-Worker ($record.previous_checkpoint_sha256 -ceq $secondHash -and $record.previous_shared_sha256 -ceq $second -and
        $record.seed -ceq $first -and $record.close -ceq '2026-12-30' -and
        $record.verification_sha256 -ceq (Get-RothPrivateDigest "$destination\$last.verified.json"))
} finally {
    foreach ($directory in (@([IO.Directory]::GetDirectories($storage))+@($storage))) {
        Assert-AegisPrivate $directory
        Assert-AegisRegular $directory $true
        foreach ($leaf in [IO.Directory]::GetFiles($directory)) { [IO.File]::Delete($leaf) }
        [IO.Directory]::Delete($directory,$false)
    }
}
'PASS Roth engine, task process, slot budgets, publication order, bounded scratch, independent checkpoints and recovery'
