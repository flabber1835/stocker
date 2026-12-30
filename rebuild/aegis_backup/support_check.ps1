#requires -Version 5.1
# One-shot, noninteractive qualification. Only the stage exit code leaves this task.
param()
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$stage=51
try {
    if ($args.Count -or $PSScriptRoot -cnotmatch
        '\AC:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxBackup\\(app-[0-9a-f]{40})\\rebuild\\aegis_backup\z') {
        exit 51
    }
    $release=$Matches[1]
    . "$PSScriptRoot\bridge.ps1"
    $null=Get-AegisBridgePin
    $stage=52
    Assert-AegisTransferRoot
    $stage=31
    $result=Invoke-AegisServiceProbe ([IO.File]::ReadAllText('C:\ProgramData\AegisMaxQualification\proof.json'))
    if ($result -isnot [int]) { exit 31 }
    if ($result -ne 0) { exit $result }

    $stage=53
    $root=Get-AegisLocalRoot
    $watch="$root\AegisMaxWatch"
    $display="$root\AegisMax"
    $node='C:\Program Files\nodejs\node.exe'
    Assert-AegisTransport (!$env:NODE_OPTIONS -and !$env:NODE_PATH)
    foreach ($dir in $watch,"$watch\$release",$display,"$display\push") {
        Assert-AegisRegular $dir $true
        Assert-AegisPrivate $dir
    }
    $apps=@(Get-ChildItem -LiteralPath $display -Force -Directory -Filter 'app-*')
    Assert-AegisTransport ($apps.Count -eq 1 -and $apps[0].Name -cmatch '\Aapp-[0-9a-f]{40}\z')
    $app=$apps[0].FullName
    foreach ($dir in $app,"$app\rebuild","$app\rebuild\aegis_display") {
        Assert-AegisRegular $dir $true
        Assert-AegisPrivate $dir
    }
    $route="$PSScriptRoot\support_route.mjs"
    foreach ($file in "$watch\settings.json","$watch\$release\watch.mjs",$route,
             "$app\rebuild\aegis_display\server.mjs","$display\display.env","$display\push\sender.env") {
        Assert-AegisRegular $file $false
        Assert-AegisPrivate $file
    }
    # Only the projector output is shared with the original Windows account.
    Assert-AegisRegular "$display\state" $true
    Assert-AegisRegular "$display\state\view.json" $false

    $stage=54
    $readOnly=@('--no-warnings','--permission',"--allow-fs-read=$watch\settings.json")
    $reply=& $node @readOnly "--allow-fs-read=$watch\$release" "$watch\$release\watch.mjs" --check 2>$null
    Assert-AegisTransport ($LASTEXITCODE -eq 0 -and $reply -is [string] -and $reply -ceq '{"ready":true}')

    $stage=55
    $permissions=@("--allow-fs-read=$route","--allow-fs-read=$app","--allow-fs-read=$display\state\view.json",
        "--allow-fs-read=$display\display.env","--allow-fs-read=$display\push\sender.env")
    $null=& $node @readOnly @permissions $route $apps[0].Name 2>$null
    Assert-AegisTransport ($LASTEXITCODE -eq 0)
    exit 0
} catch { exit $stage }
