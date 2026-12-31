#requires -Version 5.1
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_backup\split_smb.ps1"
. "$PSScriptRoot\worker.ps1"

function Expect-ObservationBlocked([scriptblock]$Logic) {
    try { & $Logic } catch { return }
    throw 'An invalid observation was accepted'
}
$ok=[ordered]@{result='observed';reason='none';identity=$true;roth='owner';obligations='unknown';
    positions=0;orders=0;assets=20;intended=20;equities=19;sleeve=$true;funding='illustrated'
    held=$true;trading=$false;bound=$false;close='2026-12-30';settlement='unknown';marginAgreement='unknown';liveLimit='unset'}
$body=$ok|ConvertTo-Json -Compress
Assert-RothObservationReport ($body|ConvertFrom-Json)
foreach($fault in @(@{trading=$true},@{held=$false},@{bound=$true},@{identity=$false},@{sleeve=1},
    @{intended=22},@{assets=19},@{equities=1},@{reason='error'},@{positions=1},@{orders=1},@{orders='0'},
    @{obligations='present'},@{roth='unknown'},@{cash='100.00'},@{settlement='settled'},
    @{marginAgreement='confirmed'},@{liveLimit='1'},@{funding='unchecked'},@{close='not-a-day'})) {
    $copy=$body|ConvertFrom-Json
    foreach ($name in $fault.Keys) { $copy|Add-Member -MemberType NoteProperty -Name $name -Value $fault[$name] -Force }
    Expect-ObservationBlocked { Assert-RothObservationReport $copy }
}
$blocked=$body|ConvertFrom-Json
$blocked.result='blocked'
$blocked.reason='identity'
$blocked.identity=$false
$blocked.roth='unknown'
$blocked.assets=0
$blocked.equities=0
$blocked.orders=-1
$blocked.positions=-1
$blocked.sleeve=$false
$blocked.funding='unchecked'
Assert-RothObservationReport $blocked
$blocked.funding='illustrated'
Expect-ObservationBlocked { Assert-RothObservationReport $blocked }

$tag='1'*32
$sid='S-1-5-21-99-99-99-1004'
$revision='a'*40
$prior='b'*40
$proof='c'*64
$now=1900000000000L
$pulse=@{held=$true;bound=$false;trading=$false;observed=$now;close=$ok.close;due=$ok.close}
$market=@{close=$ok.close;deadline=$now+1}
Assert-RothObservationFresh $market $pulse $ok $now
Expect-ObservationBlocked { Assert-RothObservationFresh $market $pulse $ok ($now+1) }
$market.close='2026-12-31'
Expect-ObservationBlocked { Assert-RothObservationFresh $market $pulse $ok $now }
$request=[ordered]@{run=$tag;sid=$sid;build=$revision;support=$prior;engine=$proof;issued=$now;account_number='00000001'}
$inputJson=$request|ConvertTo-Json -Compress
Assert-RothObservationRequest ($inputJson|ConvertFrom-Json) $tag $sid $revision $prior $proof ($now+120000)
foreach($fault in @(@{run='2'*32},@{sid='other'},@{engine='d'*64},@{support=$revision},@{build=$prior},
    @{issued=$now+1},@{issued=$now-120001},@{account_number='AA/BB CC'},@{account_number=12345678},@{account_number=''})) {
    $copy=$inputJson|ConvertFrom-Json
    foreach ($name in $fault.Keys) { $copy.$name=$fault[$name] }
    Expect-ObservationBlocked { Assert-RothObservationRequest $copy $tag $sid $revision $prior $proof $now }
}
Write-Output 'Held observation report and request tests passed'
