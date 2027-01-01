#requires -Version 5.1
# Dot-source from a protected, hash-verified release. The outer launcher pins the
# entire reviewed tree, including these helpers, before executing any of it.
function Get-CoronaAssets([switch]$Pricing) {
    $assets='run.ps1','serve.mjs','portrait.mjs','project.mjs','projection.py','entry.py','field.py',
        'bells.mjs','calendar.json','face.css','face.mjs','reels.mjs','reels.css','motion.mjs',
        'corona.mjs','calendar.mjs','forum.svg','holdings.mjs','core.css'
    if ($Pricing) {
        $assets+='server.mjs','palace-32.png','palace-180.png','palace-192.png','palace-512.png',
            'welcome.mjs','welcome-worker.js','enroll.mjs'
    }
    return $assets
}

function Read-CoronaBytes($Reviewed,$Manifest,$Relative) {
    $pin=$Manifest.PSObject.Properties[$Relative]
    Assert-AegisTransport ($pin -and $pin.Name -ceq $Relative -and $pin.Value -is [string] -and
        $pin.Value -cmatch '\A[0-9A-Fa-f]{64}\z')
    $path=Join-Path $Reviewed $Relative
    Assert-AegisRegular $path $false
    $bytes=[IO.File]::ReadAllBytes($path)
    $stream=[IO.MemoryStream]::new($bytes)
    try { Assert-AegisTransport ($bytes.Length -gt 0 -and (Get-AegisHash $stream) -ieq $pin.Value) }
    finally { $stream.Dispose() }
    return ,$bytes
}

function Get-CoronaPayload($Reviewed,$Manifest,$Build58,[switch]$Pricing) {
    $bundle=@{assets=[ordered]@{};old=[ordered]@{};new=[ordered]@{}}
    foreach ($leaf in Get-CoronaAssets -Pricing:$Pricing) {
        $bundle.assets[$leaf]=Read-CoronaBytes $Reviewed $Manifest "rebuild/aegis_corona/$leaf"
    }
    if ($Pricing) {
        Assert-AegisTransport ($Manifest.'rebuild/aegis_corona/server.mjs' -ine $Manifest.'rebuild/aegis_roth/display.mjs')
    } else {
        Assert-AegisTransport (!$Manifest.PSObject.Properties['rebuild/aegis_corona/server.mjs'])
    }
    $bundle.assets['revision.txt']=[Text.Encoding]::ASCII.GetBytes($Build58)
    foreach ($leaf in 'display.mjs','worker.ps1') {
        $bundle.old[$leaf]=Read-CoronaBytes $Reviewed $Manifest "original/$leaf"
        $bundle.new[$leaf]=Read-CoronaBytes $Reviewed $Manifest "rebuild/aegis_roth/$leaf"
        Assert-AegisTransport ($Manifest."original/$leaf" -ine $Manifest."rebuild/aegis_roth/$leaf")
    }
    return $bundle
}

function Assert-CoronaAccess($Path,$Directory,$Sid) {
    Assert-AegisRegular $Path $Directory
    $acl=Get-Acl -LiteralPath $Path
    Assert-AegisProbeAcl $acl $Sid
    Assert-AegisTransport (!$Directory -or $acl.AreAccessRulesProtected)
    $rx=[Security.AccessControl.FileSystemRights]::ReadAndExecute
    $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    Assert-AegisTransport (@($rules | Where-Object {
        $_.IdentityReference.Value -ceq $Sid -and
        !($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
        ($_.FileSystemRights -band $rx) -eq $rx
    }).Count -eq 1)
}

function Assert-CoronaBytes($Path,$Bytes,$Sid) {
    Assert-CoronaAccess $Path $false $Sid
    $stream=[IO.MemoryStream]::new($Bytes)
    try { Assert-AegisReadback $Path $Bytes.Length (Get-AegisHash $stream) }
    finally { $stream.Dispose() }
}

function Assert-CoronaDirectory($Path,$Payload,$Sid,$Gate=$null) {
    Assert-CoronaAccess $Path $true $Sid
    $items=@(Get-ChildItem -LiteralPath $Path -Force)
    Assert-AegisTransport ($items.Count -eq $Payload.Count)
    foreach ($item in $items) {
        $leaf=$item.Name
        Assert-AegisTransport ($leaf -cin $Payload.Keys)
        if ($Gate -and $leaf -ceq 'revision.txt') {
            Assert-CoronaAccess $item.FullName $false $Sid
            $Gate.Position=0
            $expected=[IO.MemoryStream]::new($Payload[$leaf])
            try { Assert-AegisTransport ($Gate.Name -ceq $item.FullName -and (Get-AegisHash $Gate) -ceq (Get-AegisHash $expected)) }
            finally { $expected.Dispose() }
        } else { Assert-CoronaBytes $item.FullName $Payload[$leaf] $Sid }
    }
}

function Publish-CoronaDirectory($Root,$Name,$Payload,$Sid) {
    Assert-AegisTransport ($Name -cin 'corona','corona-rollback','corona-59','corona-515','corona-519','corona-523','corona-539')
    $destination=Join-Path $Root $Name
    if (!(Test-Path -LiteralPath $destination)) {
        # Shared writers require a dynamically scoped destination.
        $qualificationRoot=Join-Path $Root ('corona-stage-'+[guid]::NewGuid().ToString('N'))
        foreach ($path in $qualificationRoot,$destination) {
            Assert-AegisTransport ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($path)) -ceq $Root)
        }
        New-AegisQualificationFolder $Sid
        foreach ($leaf in $Payload.Keys) { Write-AegisQualificationFile $leaf $Payload[$leaf] }
        Assert-CoronaDirectory $qualificationRoot $Payload $Sid
        [IO.Directory]::Move($qualificationRoot,$destination)
    }
    Assert-CoronaDirectory $destination $Payload $Sid
}

function Set-CoronaDispatch($C,$Leaf,$From,$To) {
    Assert-AegisTransport ($Leaf -cin 'worker.ps1','display.mjs')
    $qualificationRoot=$C.root
    $path=Join-Path $qualificationRoot $Leaf
    $stage='corona-'+[guid]::NewGuid().ToString('N')+'.tmp'
    $temp=Join-Path $qualificationRoot $stage
    Write-AegisQualificationFile $stage $To[$Leaf]
    Assert-CoronaBytes $temp $To[$Leaf] $C.sid
    Assert-CoronaBytes $path $From[$Leaf] $C.sid
    [IO.File]::Replace($temp,$path,[NullString]::Value)
}

function Get-CoronaJob($C,[bool]$Enabled) {
    return Get-RothSupportJob $C.folder Display $C.sid $C.build $Enabled
}

function Assert-CoronaSupportPins($Reviewed,$Manifest) {
    # The 5.23 support release predates retention.mjs. Never select newer
    # support dependencies implicitly from a checkout or the installed host.
    $files=Get-RothSupportFiles
    $expected='worker.ps1','display.mjs','service.mjs','store.mjs','pipe.mjs',
        'guest.py','advance.py','collect.py','provider.py','network.mjs'
    Assert-AegisTransport ($files.Count -eq $expected.Count)
    foreach ($leaf in $expected) {
        $dir=if ($leaf -ceq 'network.mjs') { 'aegis_watch' } else { 'aegis_roth' }
        $relative="rebuild/$dir/$leaf"
        Assert-AegisTransport ($leaf -cin $files.Keys -and $files[$leaf] -is [string] -and
            $files[$leaf] -ceq [IO.Path]::GetFullPath((Join-Path $Reviewed $relative)))
        $null=Read-CoronaBytes $Reviewed $Manifest $relative
    }
}

function Assert-CoronaObservation($Row,$Boot) {
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    Assert-AegisTransport ($Row -isnot [array] -and $Row.version -is [int] -and $Row.version -eq 1 -and
        $Row.boot -is [long] -and $Row.boot -eq $Boot -and $Row.boot -gt 0 -and
        $Row.observed -is [long] -and $Row.observed -ge $Boot -and $Row.observed -le $now -and
        $Row.observed -gt ($now-150000) -and $Row.nonce -is [string] -and $Row.nonce -cmatch '\A[a-f0-9]{32}\z' -and
        $Row.close -is [string] -and $Row.close -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')
}

function Read-CoronaHeldSample($C) {
    # The administrator reads AegisSvc's files. Check the service SID, not the caller's.
    $root='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55'
    $type=[Security.Principal.SecurityIdentifier]
    foreach ($path in $root,"$root\status.json","$root\monitor.json") {
        $dir=$path -ceq $root
        Assert-AegisRegular $path $dir
        $acl=Get-Acl -LiteralPath $path
        Assert-AegisTransport ($acl.GetOwner($type).Value -ceq $C.sid -and (!$dir -or $acl.AreAccessRulesProtected))
        $access=$false
        $read=[Security.AccessControl.FileSystemRights]::Read
        foreach ($rule in $acl.GetAccessRules($true,$true,$type)) {
            Assert-AegisTransport ($rule.AccessControlType -eq 'Allow' -and
                $rule.IdentityReference.Value -cin $C.sid,'S-1-5-18','S-1-5-32-544')
            if ($rule.IdentityReference.Value -ceq $C.sid -and
                !($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
                ($rule.FileSystemRights -band $read) -eq $read) { $access=$true }
        }
        Assert-AegisTransport $access
    }
    $status=Read-RothRetirementRecord "$root\status.json"
    $monitor=Read-RothRetirementRecord "$root\monitor.json"
    Assert-CoronaObservation $status $C.boot
    Assert-CoronaObservation $monitor $C.boot
    Assert-AegisTransport ($status.held -is [bool] -and $status.held -and $status.bound -is [bool] -and !$status.bound -and
        $status.trading -is [bool] -and !$status.trading -and
        $status.due -is [string] -and $status.due -cmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z' -and
        $status.close -clt $status.due -and $monitor.blocked -is [bool] -and $monitor.blocked -and
        $monitor.observed -eq $status.observed -and
        $monitor.nonce -ceq $status.nonce -and $monitor.close -ceq $status.close)
    foreach ($day in $status.close,$status.due) {
        $parsed=[datetime]::ParseExact($day,'yyyy-MM-dd',[Globalization.CultureInfo]::InvariantCulture)
        Assert-AegisTransport ($parsed -le [datetimeoffset]::FromUnixTimeMilliseconds($status.observed).UtcDateTime.Date)
    }
    return $status
}

function Confirm-CoronaHeldHost($C) {
    # Only the 5.23 <-> 5.39 display may verify during a known overdue hold.
    # Never use a failed Observe exit as a substitute for the two fresh records.
    $pin='C:\ProgramData\AegisMaxRoth54\proof.json'
    Assert-AegisRegular $pin $false
    Assert-AegisTransport ($C['overdue'] -and (Get-RothSupportZone) -ceq 'Pacific Standard Time' -and
        (Get-FileHash -LiteralPath $pin).Hash -ieq $C.proof -and $C.engineProof.sid -ceq $C.sid)
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $C.sid
    $null=Assert-AegisRothEngine $C.folder $C.engineProof $true
    $engine=Read-AegisRothServiceRecord $C.engineProof Engine
    $boot=[datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    $saved=Confirm-RothSupportBytes $C.root $C.sid $C.build
    Assert-AegisTransport ($boot -eq $C.boot -and $saved.guid -is [string] -and $saved.guid -ceq $engine.guid -and
        $saved.image -is [string] -and $saved.image -ceq $C.engineProof.image -and
        $saved.engine -is [string] -and $saved.engine -ceq $C.engineProof.build -and
        $saved.seed.shared_sha256 -is [string] -and $saved.seed.shared_sha256 -ceq $C.engineProof.shared_sha256)
    foreach ($name in 'market.bin','checks.bin') {
        $path=Join-Path $C.root $name
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $C.sid
    }
    $display=Get-CoronaJob $C $true
    $observe=Get-RothSupportJob $C.folder Observe $C.sid $C.build $true
    $status=Read-CoronaHeldSample $C
    $at=[datetimeoffset]::FromUnixTimeMilliseconds($status.observed).UtcDateTime
    $start=$observe.LastRunTime.ToUniversalTime()
    Assert-AegisTransport ($status.nonce -ceq $C.heldSample.nonce -and $status.observed -eq $C.heldSample.observed -and
        $status.close -ceq $C.heldSample.close -and $status.due -ceq $C.heldSample.due -and $status.close -cge $engine.close -and
        $display.State -eq 4 -and $display.GetInstances(0).Count -eq 1 -and $observe.State -eq 3 -and
        $observe.LastTaskResult -eq 55125 -and $start -gt [datetime]::UtcNow.AddSeconds(-150) -and
        $start -le $at -and $at -le $start.AddSeconds(90))
}

function Confirm-CoronaHost($C,[bool]$New) {
    # Preserve the full 5.5 verifier outside the explicit display-only overdue case.
    $coronaSources=Get-RothSupportFiles
    if (!$New) {
        foreach ($leaf in $C.package.old.Keys) { $coronaSources[$leaf]="$($C.reviewed)\original\$leaf" }
        function Get-RothSupportFiles { return $coronaSources }
    }
    if ($New -and $C['overdue'] -and $C['heldSample']) { Confirm-CoronaHeldHost $C }
    else { $null=Invoke-RothSetup Verify $C.build $C.proof }
    foreach ($roleName in $C.others.Keys) {
        $job=Get-RothSupportJob $C.folder $roleName $C.sid $C.build ($roleName -cne 'Drill')
        Assert-AegisTransport ($job.Xml -ceq $C.others[$roleName])
    }
}

function Get-CoronaListenerId {
    $listeners=@([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object Port -eq 8186)
    if (!$listeners.Count) { return 0 }
    Assert-AegisTransport ($listeners.Count -eq 1 -and $listeners[0].Address.ToString() -ceq '127.0.0.1')
    $sockets=@(Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -LocalPort 8186)
    Assert-AegisTransport ($sockets.Count -eq 1 -and $sockets[0].OwningProcess -gt 0)
    return $sockets[0].OwningProcess
}

function Get-CoronaListenerArgs($C,[bool]$New) {
    if ($New) {
        # All releases since 5.9 use the same session/monitor read permissions.
        return Get-CoronaArguments $C.boot $false ($C['previous'] -and !$C['pricing'])
    }
    $args55=@('--no-warnings','--permission','--allow-fs-read=C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55\status.json')
    foreach ($leaf in 'service.mjs','store.mjs','pipe.mjs','display.mjs','settings.json') {
        $args55+="--allow-fs-read=$($C.root)\$leaf"
    }
    return ($args55 -join ' ')+" $($C.root)\service.mjs Display"
}

function Assert-CoronaProcess($Proc,$Sid,$Exe,$Options) {
    Assert-AegisTransport ($Proc.SessionId -eq 0 -and $Proc.ExecutablePath -ieq $Exe -and
        (Test-RothSupportCommand $Proc $Exe $Options) -and
        (Invoke-CimMethod -InputObject $Proc -MethodName GetOwnerSid).Sid -ceq $Sid)
}

function Assert-CoronaListener($C,$New,$Handle,[bool]$Attached) {
    $id=Get-CoronaListenerId
    Assert-AegisTransport ($id -gt 0 -and $id -eq $Handle.Id -and !$Handle.HasExited)
    $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$id"
    Assert-CoronaProcess $proc $C.sid 'C:\Program Files\nodejs\node.exe' (Get-CoronaListenerArgs $C $New)
    $started=$proc.CreationDate.ToUniversalTime()
    Assert-AegisTransport ([math]::Abs($started.Ticks-$Handle.StartTime.ToUniversalTime().Ticks) -lt 10)
    if ($Attached) {
        $parent=Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.ParentProcessId)"
        Assert-CoronaProcess $parent $C.sid 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' (Get-RothSupportArguments Display)
        Assert-AegisTransport ($parent.CreationDate.ToUniversalTime() -le $started)
    }
}

function Get-CoronaHandle($C,$New) {
    $id=Get-CoronaListenerId
    Assert-AegisTransport ($id -gt 0)
    $handle=Get-Process -Id $id -ErrorAction Stop
    try {
        $null=$handle.Handle
        Assert-CoronaListener $C $New $handle $true
        return $handle
    } catch { $handle.Dispose(); throw }
}

function Stop-CoronaDisplay($C,$New) {
    $job=Get-CoronaJob $C $true
    Assert-AegisTransport ($job.State -eq 4 -and $job.GetInstances(0).Count -eq 1)
    $handle=Get-CoronaHandle $C $New
    try {
        $job.Enabled=$false
        $job=Get-CoronaJob $C $false
        Assert-CoronaListener $C $New $handle $true
        Assert-AegisTransport ($job.GetInstances(0).Count -eq 1)
        $job.Stop(0)
        for ($n=0;$n -lt 60 -and $job.GetInstances(0).Count;$n++) { Start-Sleep -Milliseconds 250 }
        Assert-AegisTransport (!$job.Enabled -and $job.GetInstances(0).Count -eq 0)
        if (!$handle.WaitForExit(3000)) {
            Assert-CoronaListener $C $New $handle $false
            Assert-AegisTransport (!$job.Enabled -and $job.GetInstances(0).Count -eq 0 -and !$handle.HasExited)
            $handle.Kill()
            Assert-AegisTransport ($handle.WaitForExit(10000))
        }
        Assert-AegisTransport ((Get-CoronaListenerId) -eq 0)
    } catch {
        if (!$job.Enabled -and $job.GetInstances(0).Count -eq 1 -and !$handle.HasExited) {
            Assert-CoronaListener $C $New $handle $true
            $job.Enabled=$true
        }
        throw
    } finally { $handle.Dispose() }
}

function Read-CoronaResponse($Origin,$Leaf,$Type) {
    $manifest=$Leaf -ceq '/palace.webmanifest' -and $Type -ceq 'application/manifest+json'
    Assert-AegisTransport ($Origin -cmatch '\Ahttps://[a-z0-9.-]+\.ts\.net:8444\z' -and
        ($Leaf -cin '/','/health.json' -or $manifest))
    $request=[Net.HttpWebRequest]::CreateHttp($Origin+$Leaf)
    $refresh=$Leaf -ceq '/' -and $Type -ceq 'application/json'
    if ($refresh) { $request.Accept='application/json' }
    $request.Proxy=$null
    $request.AllowAutoRedirect=$false
    $request.Timeout=7000
    $request.ReadWriteTimeout=7000
    $response=$request.GetResponse()
    try {
        if ($refresh) { Assert-AegisTransport ($response.Headers['Vary'] -match '(?:^|,)\s*Accept\s*(?:,|$)') }
        Assert-AegisTransport ([int]$response.StatusCode -eq 200 -and $response.Headers['Cache-Control'] -ceq 'no-store' -and
            $response.ContentType -ceq $Type -and $response.ContentLength -le 4MB)
        $reader=[IO.StreamReader]::new($response.GetResponseStream(),[Text.UTF8Encoding]::new($false,$true),$false)
        try {
            $limit=if ($refresh) { 256KB } elseif ($manifest) { 2KB } elseif ($Leaf -ceq '/') { 4MB } else { 256 }
            $buffer=[char[]]::new($limit+1)
            $count=$reader.ReadBlock($buffer,0,$buffer.Length)
            Assert-AegisTransport ($count -gt 0 -and $count -lt $buffer.Length)
            return [string]::new($buffer,0,$count)
        } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Confirm-CoronaPalace($C,$Page) {
    $name='Aegis Max'
    if (!$C.previous -or $C['overdue']) {
        $name="Caesar's Palace"
        $start=$Page.IndexOf('<head>',[StringComparison]::Ordinal)
        $end=$Page.IndexOf('</head>',[StringComparison]::Ordinal)
        Assert-AegisTransport ($start -gt 0 -and $end -gt $start)
        $head=$Page.Substring($start,$end-$start)
        Assert-AegisTransport ($head.Contains('<title>'+$name+'</title>') -and
            $head.Contains('<meta name="apple-mobile-web-app-title" content="'+$name+'">') -and
            ([regex]::Matches($head,'(?i)<title\b')).Count -eq 1 -and
            ([regex]::Matches($head,'(?i)apple-mobile-web-app-title')).Count -eq 1)
    }
    # Match the reviewed JSON.stringify output, including both icon identities.
    $expected=('{"name":"'+$name+'","short_name":"'+$name+'","start_url":"/","scope":"/","display":"standalone",'+
        '"theme_color":"#020309","background_color":"#020309","icons":['+
        '{"src":"/palace-192.png","sizes":"192x192","type":"image/png"},'+
        '{"src":"/palace-512.png","sizes":"512x512","type":"image/png"}]}')
    $actual=Read-CoronaResponse $C.origin '/palace.webmanifest' 'application/manifest+json'
    Assert-AegisTransport ($expected.Equals($actual,[StringComparison]::Ordinal))
}

function Assert-CoronaHeldPage($C,$Page,$View,$Status) {
    $state=if ($C.previous) { 'stale' } else { 'suspended' }
    $embedded=[regex]::Matches($Page,'\)\((\{"version":515,[^\r\n]+), art, wire\)')
    Assert-AegisTransport ($embedded.Count -eq 1 -and
        $Page.Contains('<section class="cp-screen" data-state="'+$state+'" data-model="missing">') -and
        ([regex]::Matches($Page,'<dt>Monitor</dt>')).Count -eq 1 -and
        $Page.Contains('<div><dt>Monitor</dt><dd>Review required</dd></div>') -and
        $Page.Contains('<div class="cp-grid" hidden></div>') -and $Page.Contains('<p class="rx-note">Market data overdue</p>'))
    $initial=$embedded[0].Groups[1].Value | ConvertFrom-Json
    foreach ($item in $initial,$View) {
        Assert-AegisTransport ($item.version -is [int] -and $item.version -eq 515 -and $item.pending -is [bool] -and
            $item.overdue -is [bool] -and $item.overdue -and $null -eq $item.model -and
            $null -eq $item.result -and $null -eq $item.sessionDate -and $item.ttl -is [int] -and
            $item.ttl -gt 0 -and $item.ttl -le 150000 -and $item.lines -is [array] -and $item.lines.Count -eq 18)
        for ($index=0; $index -lt $item.lines.Count; $index++) {
            $line=$item.lines[$index]
            Assert-AegisTransport ($line -is [array] -and $line.Count -eq 2 -and $line[0] -is [string] -and
                ($line[0] -ceq 'Monitor') -eq ($index -eq 15) -and
                ($index -notin 2,3,4,15 -or $line[1] -is [string]))
        }
        Assert-AegisTransport ($item.lines[15][1] -ceq 'Review required' -and $item.lines[2][0] -ceq 'Market data' -and
            $item.lines[2][1] -ceq 'Overdue' -and $item.lines[3][0] -ceq 'Verified close' -and
            $item.lines[3][1] -ceq $Status.close -and $item.lines[4][0] -ceq 'Required close' -and
            $item.lines[4][1] -ceq $Status.due)
    }
    Assert-AegisTransport ($initial.pending -eq $View.pending -and $initial.ttl -ge $View.ttl -and
        ($initial.lines | ConvertTo-Json -Compress -Depth 4) -ceq ($View.lines | ConvertTo-Json -Compress -Depth 4))
}

function Confirm-CoronaPage($C,[bool]$New) {
    $C.heldSample=$null
    $held=$false
    $path='C:\Users\AegisSvc\AppData\Local\AegisMaxRoth55\status.json'
    if ($C['overdue']) {
        $before=Read-RothRetirementRecord $path
        Assert-CoronaObservation $before $C.boot
        Assert-AegisTransport ($before.due -is [string])
        if ($before.close -cne $before.due) { $before=Read-CoronaHeldSample $C }
    }
    $page=Read-CoronaResponse $C.origin '/' 'text/html; charset=utf-8'
    Assert-AegisTransport ($page.Contains('data-corona="58"') -eq $New -and
        ($New -or ($page.Contains('Target exposure') -and $page.Contains('Trading disabled'))))
    if ($C['pricing']) {
        $expected=if ($C['overdue']) {
            if ($C.previous) { '523' } else { '539' }
        } elseif ($C['palace']) {
            if ($C.previous) { '519' } else { '523' }
        } elseif ($C['casino']) {
            if ($C.previous) { '515' } else { '519' }
        } elseif ($C.previous) { '59' } else { '515' }
        Assert-AegisTransport ($New -and ([regex]::Matches($page,'(?i)\bdata-reels\s*=')).Count -eq 1 -and
            $page.Contains('data-reels="'+$expected+'"'))
        if ($C['palace']) { Confirm-CoronaPalace $C $page }
        if ($expected -cne '59') {
            foreach ($link in '/palace-180.png','/palace-32.png','/palace.webmanifest') {
                Assert-AegisTransport ($page.Contains($link))
            }
            try {
                $view=Read-CoronaResponse $C.origin '/' 'application/json' | ConvertFrom-Json
                Assert-AegisTransport ($view.version -is [int] -and $view.version -eq 515 -and
                    $view.ttl -is [int] -and $view.ttl -gt 0 -and $view.ttl -le 150000 -and
                    $view.overdue -is [bool] -and (!$view.overdue -or $C['overdue']) -and $view.pending -is [bool])
                $held=$view.overdue
            } catch { throw 'Invalid held display refresh' }
        }
    } elseif ($New -and $C.ContainsKey('previous')) {
        Assert-AegisTransport ($page.Contains('data-reels="59"') -ne $C.previous)
    }
    if ($held) {
        $status=Read-CoronaHeldSample $C
        Assert-CoronaHeldPage $C $page $view $status
    } else {
        $status=Read-RothRetirementRecord $path
        Assert-AegisTransport ($status.close -ceq $status.due)
    }
    if ($C['overdue']) {
        Assert-CoronaObservation $status $C.boot
        Assert-AegisTransport ($status.due -is [string] -and $status.due -ceq $before.due -and
            $status.close -ceq $before.close -and $status.observed -eq $before.observed -and
            $status.nonce -ceq $before.nonce)
    }
    $health=Read-CoronaResponse $C.origin '/health.json' 'application/json'
    $now=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    Assert-AegisTransport ($status.version -eq 1 -and $status.boot -eq $C.boot -and $status.observed -le $now -and
        $status.observed -gt ($now-150000) -and $status.nonce -cmatch '\A[a-f0-9]{32}\z' -and
        $status.held -is [bool] -and $status.held -and $status.trading -is [bool] -and !$status.trading -and
        $status.bound -is [bool] -and !$status.bound -and
        $health -ceq ('{"version":1,"observed":'+$status.observed+',"nonce":"'+$status.nonce+'"}'))
    if ($held) { $C.heldSample=$status }
}

function Wait-CoronaHealthy($C,$New) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $limit=25
        try {
            if (!(Get-CoronaListenerId)) { throw 'Waiting for display' }
            $handle=Get-CoronaHandle $C $New
            $handle.Dispose()
            Confirm-CoronaPage $C $New
            # Observe can miss a probe during the switch. Allow the normal
            # minute tick to recover only with an authenticated, healthy page.
            $limit=110
            Confirm-CoronaHost $C $New
            return
        } catch {
            if ($timer.Elapsed.TotalSeconds -ge $limit) { throw }
            Start-Sleep -Seconds 1
        }
    }
}

function Assert-CoronaDispatch($C,$Set) {
    foreach ($leaf in $Set.Keys) { Assert-CoronaBytes "$($C.root)\$leaf" $Set[$leaf] $C.sid }
}

function Start-CoronaJob($C,$Set) {
    Assert-CoronaDispatch $C $Set
    $job=Get-CoronaJob $C $false
    Assert-AegisTransport ($job.GetInstances(0).Count -eq 0 -and (Get-CoronaListenerId) -eq 0)
    $job.Enabled=$true
    $job=Get-CoronaJob $C $true
    if (!$job.GetInstances(0).Count) { $null=$job.Run($null) }
}

function Suspend-CoronaRetry($C,$New) {
    # Called only after this switch has drained the previous display. A failed
    # launch may already have exited. Never stop an unidentified process.
    $task=$C.folder.GetTask('Aegis 5.5 Roth Display')
    $job=Get-CoronaJob $C $task.Enabled
    if ($job.Enabled) {
        for ($n=0;$n -lt 20 -and $job.GetInstances(0).Count -and !(Get-CoronaListenerId);$n++) {
            Start-Sleep -Milliseconds 250
        }
        if ((Get-CoronaListenerId) -ne 0) { Stop-CoronaDisplay $C $New; return }
        Assert-AegisTransport ($job.GetInstances(0).Count -eq 0)
        $job.Enabled=$false
    }
    Assert-AegisTransport (!$job.Enabled -and !$job.GetInstances(0).Count -and !(Get-CoronaListenerId))
}

function Get-CoronaLayout($C) {
    if ($C['overdue']) {
        Assert-AegisTransport ($C['pricing'] -eq $true -and $C['casino'] -eq $true -and $C['palace'] -eq $true)
        return @{prior='5b87343a4140cf7bc4ba6017d6c7e222ab1556f5';save='corona-523';stage='corona-539'}
    }
    if ($C['palace']) {
        Assert-AegisTransport ($C['pricing'] -eq $true -and $C['casino'] -eq $true)
        return @{prior='c6e4f27414f18ce0ad27278e4428474e695deb89';save='corona-519';stage='corona-523'}
    }
    if ($C['casino']) {
        Assert-AegisTransport ($C['pricing'] -eq $true)
        return @{prior='d65ad37f7072f6930d70a7cf7786870baaedd6e8';save='corona-515';stage='corona-519'}
    }
    if ($C['pricing']) {
        return @{prior='fdfcbaec8467c2f06a731486dbcfddaccf8ec13a';save='corona-59';stage='corona-515'}
    }
    return @{prior='38d59ca450b835c3c955af478616ab59737796b8';save='corona-58';stage='corona-59'}
}

function Get-CoronaPrevious($C,$Manifest) {
    $layout=Get-CoronaLayout $C
    $full=[bool]$C['casino']
    $older=[ordered]@{}
    foreach ($leaf in Get-CoronaAssets -Pricing:$full) {
        $older[$leaf]=Read-CoronaBytes $C.reviewed $Manifest "previous/$leaf"
        if ($full) {
            $same=$Manifest."previous/$leaf" -ieq $Manifest."rebuild/aegis_corona/$leaf"
            if ($C['overdue']) {
                Assert-AegisTransport ($same -eq ($leaf -cnotin 'face.mjs','face.css','corona.mjs'))
            } elseif ($C['palace']) {
                if ($leaf -cin 'face.mjs','serve.mjs') { Assert-AegisTransport (!$same) }
                elseif ($leaf -cnotin 'face.css','reels.css') { Assert-AegisTransport $same }
            } else {
                if ($leaf -ceq 'face.mjs') { Assert-AegisTransport (!$same) }
                elseif ($leaf -cnotin 'face.css','reels.mjs','reels.css','palace-32.png','palace-180.png',
                        'palace-192.png','palace-512.png') { Assert-AegisTransport $same }
            }
        }
    }
    $older['revision.txt']=[Text.Encoding]::ASCII.GetBytes($layout.prior)
    return $older
}

function Assert-CoronaVersionFolders($C,$Older) {
    $layout=Get-CoronaLayout $C
    $saved=Join-Path $C.root $layout.save
    $stage=Join-Path $C.root $layout.stage
    Assert-AegisTransport (!(Test-Path -LiteralPath "$($C.root)\corona-transition.json"))
    if ($C.previous) {
        Assert-AegisTransport (!(Test-Path -LiteralPath $saved))
        if (Test-Path -LiteralPath $stage) { Assert-CoronaDirectory $stage $C.package.assets $C.sid }
    } else {
        Assert-CoronaDirectory $saved $Older $C.sid
        Assert-AegisTransport (!(Test-Path -LiteralPath $stage))
    }
}

function Get-CoronaRecord($C,$Action,$Phase) {
    Assert-AegisTransport ($Action -is [string] -and $Action -cin 'Upgrade','Backout','Install','Rollback' -and
        $Phase -is [string] -and $Phase -cin 'prepared','drained','saved','promoted','started','verified')
    Assert-AegisTransport (!$C['pricing'] -or $Action -cin 'Upgrade','Backout')
    $prior=if ($Action -cin 'Upgrade','Backout') { (Get-CoronaLayout $C).prior } else { $C.build }
    $next=[Text.Encoding]::ASCII.GetString($C.package.assets['revision.txt'])
    Assert-AegisTransport ($next -cmatch '\A[a-f0-9]{40}\z' -and $prior -cne $next)
    return ([ordered]@{version=1;task='Aegis 5.5 Roth Display';enabled=$true;sid=$C.sid;support=$C.build
        proof=$C.proof;prior=$prior;next=$next;action=$Action;phase=$Phase} | ConvertTo-Json -Compress)
}

function Read-CoronaRecord($C) {
    $path="$($C.root)\corona-transition.json"
    Assert-CoronaAccess $path $false $C.sid
    Assert-AegisTransport ([IO.FileInfo]::new($path).Length -le 1024)
    $record=[IO.File]::ReadAllText($path)|ConvertFrom-Json
    $canonical=Get-CoronaRecord $C $record.action $record.phase
    Assert-CoronaBytes $path ([Text.Encoding]::ASCII.GetBytes($canonical)) $C.sid
    return $record
}

function Set-CoronaPhase($C,$Phase) {
    if (!$C.ContainsKey('transition')) { return }
    $qualificationRoot=$C.root
    $path="$qualificationRoot\corona-transition.json"
    $stage='corona-'+[guid]::NewGuid().ToString('N')+'.tmp'
    $temp=Join-Path $qualificationRoot $stage
    $bytes=[Text.Encoding]::ASCII.GetBytes((Get-CoronaRecord $C $C.transition $Phase))
    Write-AegisQualificationFile $stage $bytes
    Assert-CoronaBytes $temp $bytes $C.sid
    $stream=[IO.File]::Open($temp,'Open','Write','None')
    try { $stream.Flush($true) } finally { $stream.Dispose() }
    if ($Phase -ceq 'prepared') { [IO.File]::Move($temp,$path) }
    else {
        Assert-AegisTransport ((Read-CoronaRecord $C).action -ceq $C.transition)
        [IO.File]::Replace($temp,$path,[NullString]::Value)
    }
    Assert-CoronaBytes $path $bytes $C.sid
}

function Get-CoronaCurrentJob($C) {
    $job=$C.folder.GetTask('Aegis 5.5 Roth Display')
    return Get-CoronaJob $C $job.Enabled
}

function Restore-CoronaTransition($C,$Older) {
    # A crash may precede any progress update. Only exact byte sets and
    # known task states can establish which operations actually completed.
    $action=(Read-CoronaRecord $C).action
    $active="$($C.root)\corona"
    $job=Get-CoronaCurrentJob $C
    $instances=$job.GetInstances(0).Count
    $stopped=!$job.Enabled -and $instances -eq 0
    if ($stopped) { Assert-AegisTransport ($job.State -eq 1 -and !(Get-CoronaListenerId)) }
    else { Assert-AegisTransport ($instances -le 1) }
    Assert-CoronaDirectory "$($C.root)\corona-rollback" $C.package.old $C.sid
    $new=$true
    if ($action -cin 'Upgrade','Backout') {
        Assert-CoronaDispatch $C $C.package.new
        $forward=$action -ceq 'Upgrade'
        $from,$to=$Older,$C.package.assets
        $layout=Get-CoronaLayout $C
        $save,$stage=(Join-Path $C.root $layout.save),(Join-Path $C.root $layout.stage)
        if (!$forward) { $from,$to=$to,$from; $save,$stage=$stage,$save }
        $saved=Test-Path -LiteralPath $save
        $staged=Test-Path -LiteralPath $stage
        $live=Test-Path -LiteralPath $active
        Assert-AegisTransport (([int]$saved+[int]$staged+[int]$live) -eq 2)
        if ($saved) { Assert-CoronaDirectory $save $from $C.sid }
        if ($staged) { Assert-CoronaDirectory $stage $to $C.sid }
        if ($live) {
            $payload=if ($saved) { $to } else { $from }
            Assert-CoronaDirectory $active $payload $C.sid
        }
        if ($stopped -and $saved) {
            if ($live) { [IO.Directory]::Move($active,$stage) }
            [IO.Directory]::Move($save,$active)
            $saved=$false
        } else { Assert-AegisTransport $live }
        $C.previous=($forward -ne $saved)
        $payload=if ($saved) { $to } else { $from }
        Assert-CoronaDirectory $active $payload $C.sid
    } else {
        Assert-CoronaDirectory $active $C.package.assets $C.sid
        $from,$to=$C.package.old,$C.package.new
        if ($action -ceq 'Rollback') { $from,$to=$to,$from }
        $changed=@()
        foreach ($leaf in $from.Keys) {
            $path=Join-Path $C.root $leaf
            try { Assert-CoronaBytes $path $from[$leaf] $C.sid }
            catch { Assert-CoronaBytes $path $to[$leaf] $C.sid; $changed+=$leaf }
        }
        if ($stopped) {
            foreach ($leaf in $changed) { Set-CoronaDispatch $C $leaf $to $from }
            $changed=@()
        }
        $new=($action -ceq 'Rollback') -ne ($changed.Count -gt 0)
        $dispatch=if ($new) { $C.package.new } else { $C.package.old }
        Assert-CoronaDispatch $C $dispatch
    }
    if ($stopped) {
        if ($action -cin 'Upgrade','Backout') { Start-CoronaVersion $C $payload $C.previous; return }
        Start-CoronaJob $C $dispatch
    } elseif (!$job.Enabled) {
        # Interrupted after disabling, with original verified process still attached.
        $handle=Get-CoronaHandle $C $new
        try {
            Assert-AegisTransport (!$job.Enabled -and $job.GetInstances(0).Count -eq 1 -and !$handle.HasExited)
            $job.Enabled=$true
        } finally { $handle.Dispose() }
    }
    Wait-CoronaHealthy $C $new
}

function Invoke-CoronaTransition($C,$Older,$Step) {
    $path="$($C.root)\corona-transition.json"
    $qualificationRoot=$C.root
    $lock="$qualificationRoot\corona-transition.lock"
    if (!(Test-Path -LiteralPath $lock)) { Write-AegisQualificationFile 'corona-transition.lock' ([byte[]]@(1)) }
    Assert-CoronaBytes $lock ([byte[]]@(1)) $C.sid
    $guard=[IO.File]::Open($lock,'Open','Read','None')
    try {
        if ($Step -ceq 'Recover') {
            Restore-CoronaTransition $C $Older
        } else {
            $C.transition=$Step
            Set-CoronaPhase $C prepared
            try {
                if ($Step -cin 'Upgrade','Backout') { Switch-CoronaVersion $C $Older ($Step -ceq 'Upgrade') }
                else { Switch-CoronaDisplay $C ($Step -ceq 'Install') }
                Set-CoronaPhase $C verified
            } catch {
                # A failed rollback already tried and drained both versions.
                # Retain the authenticated journal for explicit Recover.
                if ($C['rollbackFailed']) { throw }
                Restore-CoronaTransition $C $Older
                $null=Read-CoronaRecord $C
                [IO.File]::Delete($path)
                throw
            }
        }
        $null=Read-CoronaRecord $C
        [IO.File]::Delete($path)
    } finally { $guard.Dispose(); $C.Remove('transition'); $C.Remove('rollbackFailed') }
}

function Switch-CoronaDisplay($C,[bool]$Install) {
    $from=$C.package.old
    $to=$C.package.new
    if (!$Install) { $from,$to=$to,$from }
    $changed=@()
    $gate=[IO.File]::Open("$($C.root)\corona\revision.txt",'Open','Read','None')
    try {
        Assert-CoronaDirectory "$($C.root)\corona" $C.package.assets $C.sid $gate
        Assert-CoronaDirectory "$($C.root)\corona-rollback" $C.package.old $C.sid
        Assert-CoronaDispatch $C $from
        Stop-CoronaDisplay $C (!$Install)
        Set-CoronaPhase $C drained
        try {
            foreach ($leaf in $to.Keys) {
                Set-CoronaDispatch $C $leaf $from $to
                $changed+=$leaf
            }
            Assert-CoronaDirectory "$($C.root)\corona" $C.package.assets $C.sid $gate
            Set-CoronaPhase $C promoted
            Start-CoronaJob $C $to
            Set-CoronaPhase $C started
            Wait-CoronaHealthy $C $Install
        } catch {
            Suspend-CoronaRetry $C $Install
            Assert-CoronaDirectory "$($C.root)\corona-rollback" $C.package.old $C.sid
            foreach ($leaf in $changed) { Set-CoronaDispatch $C $leaf $to $from }
            Start-CoronaJob $C $from
            Wait-CoronaHealthy $C (!$Install)
            throw 'Display switch failed. Previous display restored.'
        }
    } finally { $gate.Dispose() }
}

function Start-CoronaVersion($C,$Assets,[bool]$Previous) {
    $C.previous=$Previous
    $current="$($C.root)\corona"
    $guard=[IO.File]::Open("$current\revision.txt",'Open','Read','None')
    try {
        Assert-CoronaDirectory $current $Assets $C.sid $guard
        try {
            Start-CoronaJob $C $C.package.new
            Set-CoronaPhase $C started
            Wait-CoronaHealthy $C $true
        } catch {
            Suspend-CoronaRetry $C $true
            throw
        }
    } finally { $guard.Dispose() }
}

function Switch-CoronaVersion($C,$Older,[bool]$Forward) {
    $active="$($C.root)\corona"
    $from=$Older
    $to=$C.package.assets
    $layout=Get-CoronaLayout $C
    $save=Join-Path $C.root $layout.save
    $stage=Join-Path $C.root $layout.stage
    if (!$Forward) {
        $from,$to=$to,$from
        $stage,$save=$save,$stage
    }
    Assert-AegisTransport (!(Test-Path -LiteralPath $save) -and $C.previous -eq $Forward)
    Assert-CoronaDirectory $stage $to $C.sid
    $guard=[IO.File]::Open("$active\revision.txt",'Open','Read','None')
    try {
        Assert-CoronaDirectory $active $from $C.sid $guard
        Assert-CoronaDispatch $C $C.package.new
        Stop-CoronaDisplay $C $true
        Set-CoronaPhase $C drained
    } finally { $guard.Dispose() }
    # Only the disabled Display task can start a projector. No running
    # projector or listener can have survived the exclusive guard and drain.
    $saved=$false
    $switched=$false
    try {
        [IO.Directory]::Move($active,$save)
        $saved=$true
        Set-CoronaPhase $C saved
        Assert-CoronaDirectory $save $from $C.sid
        [IO.Directory]::Move($stage,$active)
        $switched=$true
        Set-CoronaPhase $C promoted
        Start-CoronaVersion $C $to (!$Forward)
    } catch {
        if ($switched) {
            $job=Get-CoronaJob $C $false
            Assert-AegisTransport (!$job.Enabled -and !$job.GetInstances(0).Count -and !(Get-CoronaListenerId))
            Assert-CoronaDirectory $active $to $C.sid
            [IO.Directory]::Move($active,$stage)
        }
        if ($saved) {
            Assert-CoronaDirectory $save $from $C.sid
            [IO.Directory]::Move($save,$active)
        }
        try { Start-CoronaVersion $C $from $Forward }
        catch {
            if ($C['overdue']) { $C.rollbackFailed=$true }
            throw
        }
        throw 'Dashboard upgrade failed. Original version restored.'
    }
}

function Invoke-RothCoronaInstall($Build58,$Build55,$Proof54,$Manifest,$Step58,[switch]$Pricing,[switch]$Casino,[switch]$Palace,[switch]$Overdue) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    . "$PSScriptRoot\..\aegis_roth\install.ps1"
    . "$PSScriptRoot\..\aegis_roth\worker.ps1"
    . "$PSScriptRoot\run.ps1"
    Assert-AegisTransport ($PSVersionTable.PSVersion.Major -eq 5 -and
        $Build58 -is [string] -and $Build58 -cmatch '\A[a-f0-9]{40}\z' -and
        $Build55 -is [string] -and $Build55 -cmatch '\A[a-f0-9]{40}\z' -and $Build58 -cne $Build55 -and
        $Proof54 -is [string] -and $Proof54 -cmatch '\A[a-f0-9]{64}\z' -and
        $Step58 -is [string] -and $Step58 -cin 'Check','Install','Verify','Rollback','Upgrade','Backout','CheckPrevious','Recover')
    $reviewed=[IO.Path]::GetFullPath("$PSScriptRoot\..\..")
    Assert-AegisTransport ((!$Casino -or $Pricing) -and (!$Palace -or ($Pricing -and $Casino)) -and
        (!$Overdue -or $Palace) -and
        (!$Pricing -or $Step58 -cin 'Upgrade','Backout','Verify','CheckPrevious','Recover'))
    $pkg=Get-CoronaPayload $reviewed $Manifest $Build58 -Pricing:$Pricing
    $scheduler=Get-AegisRecoveryScheduler
    $folder=$scheduler.GetFolder('\')
    $pin='C:\ProgramData\AegisMaxRoth54\proof.json'
    Assert-AegisRegular $pin $false
    Assert-AegisTransport ((Get-FileHash -LiteralPath $pin).Hash -ieq $Proof54)
    $proof=ConvertFrom-AegisRothProof ([IO.File]::ReadAllText($pin))
    Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $proof.sid
    $engine=Read-AegisRothServiceRecord $proof Engine
    $boot=[datetimeoffset]::new([datetime]::new([long]$engine.boot,[DateTimeKind]::Utc)).ToUnixTimeMilliseconds()
    $root='C:\ProgramData\AegisMaxRoth55'
    Assert-CoronaAccess $root $true $proof.sid
    Assert-CoronaAccess "$root\settings.json" $false $proof.sid
    if ($Overdue) {
        Assert-CoronaSupportPins $reviewed $Manifest
        $null=Confirm-RothSupportBytes $root $proof.sid $Build55
    }
    $config=[IO.File]::ReadAllText("$root\settings.json") | ConvertFrom-Json
    $context=@{reviewed=$reviewed;package=$pkg;root=$root;sid=$proof.sid;boot=$boot;origin=$config.origin
        folder=$folder;others=@{};build=$Build55;proof=$Proof54;pricing=[bool]$Pricing;casino=[bool]$Casino
        palace=[bool]$Palace;overdue=[bool]$Overdue;engineProof=$proof}
    $layout=Get-CoronaLayout $context
    Assert-AegisTransport (!$Pricing -or $layout.prior -cne $Build58)
    foreach ($roleName in 'Market','Observe','Backup','Drill') {
        $job=Get-RothSupportJob $folder $roleName $proof.sid $Build55 ($roleName -cne 'Drill')
        $context.others[$roleName]=$job.Xml
    }
    $new=$Step58 -cin 'Verify','Rollback','Upgrade','Backout','CheckPrevious'
    $changing=$Step58 -cin 'Upgrade','Backout','CheckPrevious'
    $journal=Test-Path -LiteralPath "$root\corona-transition.json"
    if ($Step58 -ceq 'Recover') {
        Assert-AegisTransport $journal
        $changing=(Read-CoronaRecord $context).action -cin 'Upgrade','Backout'
    } elseif ($Step58 -cin 'Install','Rollback','Upgrade','Backout') { Assert-AegisTransport (!$journal) }
    $context.previous=$Step58 -cin 'Upgrade','CheckPrevious'
    $active=$pkg.assets
    $older=$null
    if ($changing -or $Pricing) {
        $older=Get-CoronaPrevious $context $Manifest
        if ($context.previous) { $active=$older }
        if ($Pricing -and $Step58 -cne 'Recover') {
            Assert-CoronaVersionFolders $context $older
        }
    }
    if ($Step58 -ceq 'Recover') { Invoke-CoronaTransition $context $older $Step58; return }
    if ($new) { Assert-CoronaDispatch $context $pkg.new }
    else { Assert-CoronaDispatch $context $pkg.old }
    if ($new -or (Test-Path -LiteralPath "$root\corona-rollback")) {
        Assert-CoronaDirectory "$root\corona-rollback" $pkg.old $proof.sid
    }
    if ($new -or (Test-Path -LiteralPath "$root\corona")) {
        Assert-CoronaDirectory "$root\corona" $active $proof.sid
    }
    Wait-CoronaHealthy $context $new
    if ($Step58 -cin 'Check','Verify','CheckPrevious') { return }
    if ($changing) {
        if ($context.previous) { Publish-CoronaDirectory $root $layout.stage $pkg.assets $proof.sid }
        Invoke-CoronaTransition $context $older $Step58
        return
    }
    if (!$new) {
        Publish-CoronaDirectory $root corona-rollback $pkg.old $proof.sid
        Publish-CoronaDirectory $root corona $pkg.assets $proof.sid
    }
    Invoke-CoronaTransition $context $null $Step58
}
