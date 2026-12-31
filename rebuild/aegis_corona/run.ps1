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
    $server=[Diagnostics.Process]::Start((Get-CoronaStartInfo $Boot $false))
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
                        $projection=[Diagnostics.Process]::Start((Get-CoronaStartInfo $Boot $true))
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
