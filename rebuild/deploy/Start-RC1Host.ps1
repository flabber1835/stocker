# Run only as the Windows owner of Ubuntu, after supervised startup qualification.
# The foreground process keeps the guest available to its persistent user manager.
$ErrorActionPreference = 'Stop'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
& $wsl --distribution Ubuntu --user stocker-rc1 --cd / --exec /usr/bin/sleep infinity
throw "The RC1 Linux session ended (exit $LASTEXITCODE). Check the RC1 user services."
