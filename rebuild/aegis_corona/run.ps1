#requires -Version 5.1
# Dot-sourced only by Display, after the worker has verified its engine and identity.
function Get-CoronaArguments([long]$Boot,[bool]$Project,[bool]$Previous=$false) {
    Assert-AegisTransport ($Boot -gt 0)
    $program='C:\ProgramData\AegisMaxRoth55'
    $private='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'
    if ($Project) { return "--no-warnings $program\corona\project.mjs $Boot" }
    $options=@('--no-warnings','--permission',"--allow-fs-read=$program\corona",
        "--allow-fs-read=$program\display.mjs","--allow-fs-read=$program\settings.json",
        "--allow-fs-read=$private\status.json","--allow-fs-read=$private\portrait.json",
        "--allow-fs-read=$private\published.json")
    if (!$Previous) { $options+=@("--allow-fs-read=$private\session.json","--allow-fs-read=$private\monitor.json") }
    $options+=@("$program\corona\serve.mjs",$Boot)
    return $options -join ' '
}

function Get-CoronaStartInfo([long]$Boot,[bool]$Project) {
    $info=[Diagnostics.ProcessStartInfo]::new('C:\Program Files\nodejs\node.exe',(Get-CoronaArguments $Boot $Project))
    $info.WorkingDirectory='C:\ProgramData\AegisMaxRoth55\corona'
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    $info.EnvironmentVariables.Clear()
    $info.EnvironmentVariables['SystemRoot']='C:\Windows'
    $info.EnvironmentVariables['WINDIR']='C:\Windows'
    $info.EnvironmentVariables['LOCALAPPDATA']='C:\Users\AegisSvc\AppData\Local'
    $info.EnvironmentVariables['USERPROFILE']='C:\Users\AegisSvc'
    if ($Project) { $info.EnvironmentVariables['WSL_UTF8']='1' }
    return $info
}

function Get-CoronaWelcomeDirectory {
    $who=Get-AegisProbeIdentity
    Assert-AegisProbeIdentity $who $who.LocalSid
    Assert-AegisRegular 'C:\Users' $true
    return Join-Path $who.Local 'AegisWelcome'
}

function New-CoronaWelcomeSeal {
    # Ephemeral Windows P-256 key. Persist only its user-protected scalar.
    $signer=[Security.Cryptography.ECDsaCng]::new([Security.Cryptography.ECCurve+NamedCurves]::nistP256)
    $scalar=$null
    try {
        $scalar=$signer.ExportParameters($true).D
        Assert-AegisTransport ($scalar.Length -eq 32)
        return ,([Security.Cryptography.ProtectedData]::Protect($scalar,
            [Text.Encoding]::ASCII.GetBytes('AegisWelcome/v1'),[Security.Cryptography.DataProtectionScope]::CurrentUser))
    } finally {
        if ($null -ne $scalar) { [array]::Clear($scalar,0,$scalar.Length) }
        $signer.Dispose()
    }
}

function Unprotect-CoronaWelcomeSeal([byte[]]$Seal) {
    return ,([Security.Cryptography.ProtectedData]::Unprotect($Seal,
        [Text.Encoding]::ASCII.GetBytes('AegisWelcome/v1'),[Security.Cryptography.DataProtectionScope]::CurrentUser))
}

function Get-CoronaWelcomeKey {
    $folder=Get-CoronaWelcomeDirectory
    $path=Join-Path $folder 'vapid.dpapi'
    Add-Type -AssemblyName System.Security
    # Never rotate a missing or unreadable key in an existing installation.
    if (!(Test-Path -LiteralPath $folder -ErrorAction Stop)) {
        $sealedBytes=New-CoronaWelcomeSeal
        Assert-AegisTransport ($sealedBytes.Length -gt 32 -and $sealedBytes.Length -le 4096)
        New-AegisPrivateDirectory $folder
        $stream=[IO.File]::Open($path,'CreateNew','Write','None')
        try { $stream.Write($sealedBytes,0,$sealedBytes.Length); $stream.Flush($true) }
        finally { $stream.Dispose() }
    }
    Assert-AegisRegular $folder $true
    Assert-AegisPrivate $folder
    Assert-AegisRegular $path $false
    Assert-AegisPrivate $path
    $size=[IO.FileInfo]::new($path).Length
    Assert-AegisTransport ($size -gt 32 -and $size -le 4096)
    $scalar=Unprotect-CoronaWelcomeSeal ([IO.File]::ReadAllBytes($path))
    try {
        Assert-AegisTransport ($scalar -is [byte[]] -and $scalar.Length -eq 32 -and ($scalar -ne 0))
        return [Convert]::ToBase64String($scalar)
    } finally { if ($null -ne $scalar) { [array]::Clear($scalar,0,$scalar.Length) } }
}

function New-CoronaProcess($Info) { return [Diagnostics.Process]::Start($Info) }

function Start-CoronaChild([long]$Boot,[bool]$Project) {
    $info=Get-CoronaStartInfo $Boot $Project
    if ($Project) { return New-CoronaProcess $info }
    try {
        try { $info.EnvironmentVariables['AEGIS_WELCOME_KEY']=Get-CoronaWelcomeKey }
        catch { $info.EnvironmentVariables.Remove('AEGIS_WELCOME_KEY') }
        return New-CoronaProcess $info
    } finally { $info.EnvironmentVariables.Remove('AEGIS_WELCOME_KEY') }
}

function Close-CoronaChild($Child) {
    try {
        if (!$Child.HasExited) {
            $Child.Kill()
            Assert-AegisTransport ($Child.WaitForExit(10000))
        }
    } finally { $Child.Dispose() }
}

function Start-CoronaDisplay([long]$Boot) {
    Assert-AegisTransport ($PSScriptRoot -ceq 'C:\ProgramData\AegisMaxRoth55\corona')
    $projection=$null
    $gate=$null
    $clock=[Diagnostics.Stopwatch]::StartNew()
    $next=0
    $server=Start-CoronaChild $Boot $false
    try {
        while (!$server.HasExited) {
            if ($projection) {
                # The projector has its own shorter guest and WSL deadlines.
                if ($projection.HasExited -or $clock.Elapsed.TotalSeconds -ge $deadline) {
                    Close-CoronaChild $projection
                    $projection=$null
                    $gate.Dispose()
                    $gate=$null
                    $next=$clock.Elapsed.TotalSeconds+90
                }
            } elseif ($clock.Elapsed.TotalSeconds -ge $next) {
                # The installer takes an exclusive handle across any switch. No guest
                # replay during the switch, no interruption of a replay on rollback.
                try { $gate=[IO.File]::Open("$PSScriptRoot\revision.txt",'Open','Read','Read') }
                catch [IO.IOException] { $gate=$null }
                if ($gate) {
                    try {
                        $projection=Start-CoronaChild $Boot $true
                        $deadline=$clock.Elapsed.TotalSeconds+1100
                    } catch {
                        $gate.Dispose()
                        $gate=$null
                        $next=$clock.Elapsed.TotalSeconds+90
                    }
                }
            }
            $null=$server.WaitForExit(1000)
        }
        throw 'Display exited'
    } finally {
        try { if ($projection) { Close-CoronaChild $projection } }
        finally {
            if ($gate) { $gate.Dispose() }
            Close-CoronaChild $server
        }
    }
}
