#requires -Version 5.1
# Real exclusive handles and File.Replace. All inputs live in a fresh synthetic directory.
param([string]$TemporaryRoot=[IO.Path]::GetTempPath())
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. "$PSScriptRoot\..\aegis_backup\smb.ps1"
. "$PSScriptRoot\..\aegis_roth\watch_upgrade.ps1"
. "$PSScriptRoot\install.ps1"
. "$PSScriptRoot\repair.ps1"

function Expect-ProjectorRefusal([scriptblock]$Action) {
    try { $null=& $Action } catch { return }
    throw "Unexpected projector acceptance at line $($MyInvocation.ScriptLineNumber)"
}
function Assert-FixturePath($Path) {
    Assert-AegisTransport ([IO.Path]::GetFullPath($Path).StartsWith($sandbox+'\',[StringComparison]::Ordinal))
}
function Assert-CoronaAccess($Path,$Directory,$Sid) {
    Assert-FixturePath $Path
    Assert-AegisTransport ($Sid -ceq $fixture.sid)
    Assert-AegisRegular $Path $Directory
}
function Assert-RothReaderAccess($Path,$Directory,$Sid) { Assert-CoronaAccess $Path $Directory $Sid }
function Assert-ProjectorHost($C) {
    Assert-AegisTransport ($C.path -ceq $fixture.path -and $C.sid -ceq $fixture.sid)
    $trace.host++
}
function Get-RothSupportJob($Folder,$Role,$Sid,$Build,$Enabled) {
    Assert-AegisTransport ($Role -cin 'Backup','Market' -and $Enabled -and $Sid -ceq $fixture.sid)
    $gap=if ($Role -ceq $fixture.near) { 45 } else { 50 }
    return [pscustomobject]@{NextRunTime=[datetime]::UtcNow.AddMinutes($gap)}
}
function Start-Sleep($Seconds) {
    # Interrupt the retry rather than waiting up to 1,120 seconds for a busy projector.
    if ($Seconds -eq 1) { $trace.busy=$true }
    throw 'Simulated deadline'
}
function Assert-ProjectorState($C,$After) {
    Assert-AegisTransport ($C.path -ceq $fixture.path)
    if ($After -gt 0 -or $trace.block) { throw 'Unverified status' }
    Assert-AegisTransport ($After -eq 0)
}
function Write-AegisQualificationFile($Leaf,$Bytes) {
    Assert-AegisTransport ($qualificationRoot -ceq $sandbox -and $Leaf -cmatch '\Aswitch568-[a-f0-9]{32}\.tmp\z')
    Assert-ExclusiveRevision
    $file=[IO.File]::Open("$qualificationRoot\$Leaf",'CreateNew','Write','None')
    try { $file.Write($Bytes,0,$Bytes.Length) } finally { $file.Dispose() }
    $trace.writes++
}
function Assert-ExclusiveRevision {
    try { $reader=[IO.File]::Open($revision,'Open','Read','Read') }
    catch [IO.IOException] { return }
    $reader.Dispose()
    throw 'Projector could start during file verification or replacement'
}

$checkDirectory=(Get-Command Assert-CoronaDirectory).ScriptBlock
function Assert-CoronaDirectory($Path,$Payload,$Sid,$Gate=$null) {
    Assert-ExclusiveRevision
    & $checkDirectory $Path $Payload $Sid $Gate
    if ($trace.interrupt -and (Get-WatchImage $fixture $fixture.pair) -ceq 'updated') {
        $trace.interrupt=$false
        if ($trace.foreign) { [IO.File]::WriteAllText($fixture.pair.path,'foreign') }
        throw 'Interrupted during post-switch verification'
    }
}
function Assert-Image($Key) {
    # Reopen revision.txt to prove that both success and refusal released the gate.
    & $checkDirectory $fixture.path $fixture[$Key] $fixture.sid
    Assert-AegisTransport (@(Get-ChildItem -LiteralPath $sandbox -Force).Count -eq 1)
}

$parent=(Get-Item -LiteralPath $TemporaryRoot -Force).FullName.TrimEnd('\')
$tag='projector-'+[guid]::NewGuid().ToString('N')
$sandbox=Join-Path $parent $tag
Assert-AegisTransport (!(Test-Path -LiteralPath $sandbox))
$directory=Join-Path $sandbox 'corona'
$null=[IO.Directory]::CreateDirectory($directory)
try {
    $trace=@{host=0;writes=0;busy=$false;block=$false;interrupt=$false;foreign=$false}
    $revision=Join-Path $directory 'revision.txt'
    $before=[ordered]@{
        'revision.txt'=[Text.Encoding]::ASCII.GetBytes('e913d4ecca4fee7857482ed07f78764a6780339b')
        'project.mjs'=[Text.Encoding]::ASCII.GetBytes('old')
        'portrait.mjs'=[Text.Encoding]::ASCII.GetBytes('unchanged')
    }
    $after=[ordered]@{}
    foreach ($name in $before.Keys) {
        [IO.File]::WriteAllBytes("$directory\$name",$before[$name])
        $after[$name]=$before[$name]
    }
    $after['project.mjs']=[Text.Encoding]::ASCII.GetBytes('new')
    $fixture=@{folder='fake';build='fake';near='';base=@{support=$sandbox};path=$directory;sid='S-1-5-21-11-22-33-577';old=$before;updated=$after
        pair=@{path="$directory\project.mjs";old=$before['project.mjs'];updated=$after['project.mjs']}}

    $reader=[IO.File]::Open($revision,'Open','Read','Read')
    try { Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated } }
    finally { $reader.Dispose() }
    Assert-AegisTransport $trace.busy
    Assert-Image old
    $trace.block=$true
    Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated }
    $trace.block=$false
    foreach ($role in 'Market','Backup') {
        $fixture.near=$role
        Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated }
        Assert-Image old
    }
    $fixture.near=''
    [IO.File]::AppendAllText("$directory\portrait.mjs",'changed')
    Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated }
    [IO.File]::WriteAllBytes("$directory\portrait.mjs",$before['portrait.mjs'])
    Assert-AegisTransport ($trace.writes -eq 0)
    Assert-Image old

    Set-ProjectorVersion $fixture updated
    Assert-Image updated
    Assert-AegisTransport ($trace.writes -eq 1 -and $trace.host -gt 0)
    Set-ProjectorVersion $fixture old
    Assert-Image old
    $trace.interrupt=$true
    Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated }
    Assert-AegisTransport (!$trace.interrupt -and $trace.writes -eq 4)
    Assert-Image old

    # Still blocked on a later probe. Roll back under a newly acquired gate.
    Expect-ProjectorRefusal { Invoke-ProjectorRepair $fixture }
    Assert-AegisTransport ($trace.writes -eq 6)
    Assert-Image old

    $trace.foreign=$true
    $trace.interrupt=$true
    Expect-ProjectorRefusal { Set-ProjectorVersion $fixture updated }
    foreach ($target in 'old','updated') {
        Expect-ProjectorRefusal { Set-ProjectorVersion $fixture $target }
        Assert-AegisTransport ([IO.File]::ReadAllText($fixture.pair.path) -ceq 'foreign' -and $trace.writes -eq 7)
    }
    Assert-CoronaBytes $revision $before['revision.txt'] $fixture.sid
    'PASS isolated projector switch, exclusive gate, rollback and unknown image refusal'
} finally {
    $full=(Get-Item -LiteralPath $sandbox -Force).FullName
    Assert-AegisTransport ($full -ceq $sandbox -and [IO.Path]::GetDirectoryName($full) -ceq $parent -and
        $tag -cmatch '\Aprojector-[a-f0-9]{32}\z' -and [IO.Path]::GetFileName($full) -ceq $tag)
    Assert-AegisRegular $full $true
    Assert-AegisRegular $directory $true
    Remove-Item -LiteralPath $full -Recurse -Force
}
