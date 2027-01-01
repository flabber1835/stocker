#requires -Version 5.1
# Offline, synthetic files and task substitutes only. No host or provider access.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_roth\install.ps1"
. "$PSScriptRoot\..\aegis_reader\install.ps1"
. "$PSScriptRoot\..\aegis_reader\worker.ps1"
. "$PSScriptRoot\..\aegis_funding\install.ps1"
. "$PSScriptRoot\..\aegis_timing\install.ps1"
. "$PSScriptRoot\..\aegis_timing\worker.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\worker.ps1"
. "$PSScriptRoot\rate_install.ps1"
. "$PSScriptRoot\rate_worker.ps1"
. "$PSScriptRoot\notice_protocol.ps1"
function Get-RateAdvanceSource { return "$PSScriptRoot\..\aegis_roth\advance.py" }
function Get-AegisRecoveryScheduler { throw 'No scheduler' }
function Get-Credential { throw 'No prompt' }
function Expect-Notice([bool]$Ok) {
    if (!$Ok) { throw "Notice regression at $($MyInvocation.ScriptLineNumber)" }
}
function Reject-Notice([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Notice accepted at $($MyInvocation.ScriptLineNumber)"
}

$one='R553|ABC:cash_dividends:2026-12-31:P:CHANGED:1001:payable_date=N>2027-01-04,rate=1>0.832'
$many=$one+'|UNKNOWN:unknown:2027-01-01:C:MISSING:????:none|MORE'
foreach ($code in $one,$many,'C553.10','C553.29',
    $one.Replace('rate=1>0.832','special=F>T'),
    $one.Replace('rate=1>0.832','record_date=X>N'),
    $one.Replace('payable_date=N>2027-01-04','currency=USD>XXX')) {
    Expect-Notice ((Confirm-NoticeCode $code) -ceq $code)
    Reject-Notice { Confirm-RateCode $code -Replay }
}
foreach ($bad in @($null,@($one),'C548.24.69.07','R548.TWO.63.60','C553.09','C553.30','R553|MORE',
    ($one+"`n"),($one+[char]0),($one+[char]0x660),($one+'|'+('x'*8192)),
    ($one+',rate'),($one+',ex_date'),($one+',other=1>2'),($one+',none'),($one+'|MORE|MORE'),
    $one.Replace('rate=1>','rate=01>'),$one.Replace('rate=1>','rate=USD>'),
    $one.Replace('rate=1>0.832','special=F>SECRET'),
    $one.Replace('payable_date','cusip'),$one.Replace('payable_date','currency'),
    $one.Replace('2026-12-31','2026-12-30'),$one.Replace('2027-01-04','2027-02-29'),
    $one.Replace('1001','0102'),$one.Replace('ABC','123456789'),$one.Replace('CHANGED','HELD'),
    $one.Replace('cash_dividends','invalid'),$one.Replace(':P:',':A:'),
    ('R553'+('|ABC:unknown:2027-01-04:P:CHANGED:0000:none'*33)))) {
    Reject-Notice { Confirm-NoticeCode $bad }
}
$now=[datetimeoffset]::Parse('2027-01-01T08:00:00Z').ToUnixTimeMilliseconds()
$si=Get-RateStartInfo ($now+50000) -Replay -Notices
Expect-Notice ($si.WorkingDirectory -ceq 'C:\ProgramData\AegisMaxRoth553' -and
    $si.Arguments -ceq '--no-warnings "C:\ProgramData\AegisMaxRoth553\notices.mjs"' -and
    $si.EnvironmentVariables.Count -eq 3 -and $si.EnvironmentVariables['AEGIS_NOTICE_BEFORE'] -ceq [string]($now+50000))
Reject-Notice { Invoke-RothNoticeInstall ('a'*40) 'S-1-5-21-1-2-3-1001' ('e'*64) ('7'*63) -CheckOnly }
& {
    # The installer reloads the scheduler function. Substitute it only in this
    # synthetic scope, before it can inspect Windows or create a COM object.
    function Get-NoticeTestScheduler { return 'synthetic' }
    Set-Alias -Name Get-AegisRecoveryScheduler -Value Get-NoticeTestScheduler -Scope Local
    function Invoke-RothRateStep($Scheduler,$Check,[switch]$CheckOnly) {
        Expect-Notice ($Scheduler -ceq 'synthetic' -and $CheckOnly -and
            $Check.completedManifest -ceq ('7'*64) -and $Check.proof -ceq ('e'*64) -and
            $Check.pairedProgram -ceq 'C:\ProgramData\AegisMaxRoth548' -and
            (Get-RothCaptureTaskName) -ceq 'Aegis 5.53 Roth Announcement Review' -and
            (Get-RothCaptureProgram) -ceq 'C:\ProgramData\AegisMaxRoth553')
        return 'checked'
    }
    $result=Invoke-RothNoticeInstall ('a'*40) 'S-1-5-21-1-2-3-1001' ('e'*64) ('7'*64) -CheckOnly
    Expect-Notice ($result -ceq 'checked')
}

$parent=(Resolve-Path -LiteralPath $TemporaryRoot).ProviderPath
$root=Join-Path $parent ('notice553-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $root
try {
    $plan=@{build='a'*40;sid='S-1-5-21-1-2-3-1001';run='8'*32;prior='b'*32;ops='c'*64;engine='d'*32
        boot=([datetimeoffset]::FromUnixTimeMilliseconds($now-1000000)).UtcDateTime.Ticks;latest=$now+600000
        modules=@{'pipe.mjs'='f'*64};selection='e'*64;receipt='a'*64;capture='b'*64;claim='3'*32
        review='1'*64;reviewRun='4'*32;replay='2'*64;replayRun='5'*32;diagnostic='4'*64;diagnosticRun='6'*32
        completedManifest='5'*64;paired='5'*64;pairedRun='7'*32;historicalSelection='d'*64
        reviewProgram='a';replayProgram='b';diagnosticProgram='c';pairedProgram='d'
        reviewPrivate='e';replayPrivate='f';diagnosticPrivate='g';pairedPrivate='h';service=$root}
    $target=Join-Path $root 'program'
    $null=New-Item -ItemType Directory -Path $target
    $bytes=New-RothRatePackage $plan
    foreach ($file in $bytes.Keys) { [IO.File]::WriteAllBytes((Join-Path $target $file),$bytes[$file]) }
    $p=Read-RatePackage $target $plan.pin -Replay -Notices
    Expect-Notice ($p.run -ceq $plan.run -and $p.paired -ceq $plan.completedManifest -and
        $p.historicalSelection -ceq $plan.historicalSelection -and $p.selection -ceq $plan.selection -and
        $bytes.Count -eq 19)
    Reject-Notice { Read-RatePackage $target $plan.pin -Replay }
    Reject-Notice { Read-RatePackage $target $plan.pin -Notices }
    foreach ($leaf in $bytes.Keys) {
        [IO.File]::AppendAllText("$target\$leaf",'x')
        Reject-Notice { Read-RatePackage $target $plan.pin -Notices -Replay }
        [IO.File]::WriteAllBytes("$target\$leaf",$bytes[$leaf])
    }
    $lock="$root\writer.lock"
    [IO.File]::WriteAllText($lock,'lock')
    $state=@{calls=0;checks=0;mode=''}
    function Assert-RothReaderAccess($Path,$Directory,$Sid) {
        Expect-Notice ($Sid -ceq $plan.sid -and $Path.StartsWith(($root+'\'),[StringComparison]::Ordinal))
        Assert-AegisRegular $Path $Directory
    }
    function Assert-RothReaderPrivate($Path,$Directory,$Sid) { Assert-RothReaderAccess $Path $Directory $Sid }
    function Assert-AegisPrivate($Path) { Expect-Notice ($Path.StartsWith(($root+'\'),[StringComparison]::Ordinal)) }
    function Assert-RateObservation { }
    function Assert-RateCustody { }
    function Read-RothOpsPin { }
    function Assert-RothOpsAccess { }
    function Get-RothReaderClock { return $now }
    function Confirm-CaptureSelection { return 'checked' }
    function Get-RateDigest($Text) {
        Expect-Notice ($Text -ceq 'checked')
        return $plan.selection
    }
    function Confirm-RothNoticesProof($Check,$CompletedManifest,[switch]$Worker) {
        Expect-Notice ($Worker -and $CompletedManifest -ceq $plan.completedManifest -and
            $Check.historicalSelection -ceq $plan.historicalSelection -and $Check.selection -ceq $plan.selection)
        $state.checks++
        if ($state.mode -ceq 'late' -and $state.checks -eq 2) { throw 'Change' }
    }
    function Invoke-RateNode($Latest,[switch]$Replay,[switch]$Notices) {
        Expect-Notice ($Replay -and $Notices -and $Latest -eq $plan.latest -and
            [IO.File]::ReadAllText("$($ctx.private)\notice.claim") -ceq $plan.run)
        $state.calls++
        if ($state.mode -ceq 'malformed') { return 'R548.TWO.63.60' }
        if ($state.mode -ceq 'interrupted') { throw 'Lost response' }
        return $many
    }
    [IO.File]::WriteAllText("$root\status.json",'test')
    foreach ($mode in 'late','malformed','interrupted','busy','ok') {
        $state.mode=$mode
        $state.calls=0
        $state.checks=0
        $plan.private=Join-Path $root $mode
        $null=New-Item -ItemType Directory -Path $plan.private
        $ctx=$plan.Clone()
        $ctx.root=$target
        $ctx.package=$p
        $ctx.digest=$plan.pin
        $ctx.config=@{seed=@{}}
        $ctx.bases=@{ops='ops'}
        $ctx.evidence='evidence'
        $ctx.program='capture'
        if ($mode -ceq 'ok') {
            Invoke-RateReview $ctx
            Expect-Notice ((Read-RateResult $plan) -ceq $many -and $state.checks -eq 2)
            [IO.File]::WriteAllText("$($ctx.private)\notice.claim",'7'*32)
            Reject-Notice { Read-RateResult $plan }
        } else {
            if ($mode -ceq 'busy') { $handle=[IO.File]::Open($lock,'Open','Read','None') }
            try { Reject-Notice { Invoke-RateReview $ctx } }
            finally { if ($mode -ceq 'busy') { $handle.Dispose() } }
            Expect-Notice (!(Test-Path -LiteralPath "$($ctx.private)\notice.code"))
        }
        Reject-Notice { Invoke-RateReview $ctx }
        Expect-Notice ($state.calls -eq [int]($mode -cne 'busy'))
    }
} finally {
    $full=[IO.Path]::GetFullPath($root)
    if ([IO.Path]::GetDirectoryName($full) -cne $parent -or
        [IO.Path]::GetFileName($full) -cnotmatch '\Anotice553-[a-f0-9]{32}\z') { throw 'Unexpected path' }
    foreach ($directory in (@([IO.Directory]::GetDirectories($full))+@($full))) {
        Assert-AegisRegular $directory $true
        foreach ($file in [IO.Directory]::GetFiles($directory)) { [IO.File]::Delete($file) }
        [IO.Directory]::Delete($directory,$false)
    }
}
'PASS 553 scope, manifest, private worker, task exclusion and terminal response'
