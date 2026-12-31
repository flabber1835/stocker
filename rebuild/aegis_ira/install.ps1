#requires -Version 5.1
# Dot-source from the reviewed tree in an elevated interactive owner process.
. "$PSScriptRoot\task.ps1"

function Assert-RothObservationPins([string]$Build56,[string]$Build55,[string]$Proof54) {
    Assert-AegisTransport ($Build56 -cmatch '\A[a-f0-9]{40}\z' -and $Build55 -cmatch '\A[a-f0-9]{40}\z' -and
        $Proof54 -cmatch '\A[a-f0-9]{64}\z')
}

function Get-RothObservationFiles {
    $files=[ordered]@{}
    foreach ($name in 'worker.ps1','runner.mjs','entry.py','observer.py','projection.py','sizing.py') {
        $files[$name]=Join-Path $PSScriptRoot $name
    }
    foreach ($name in 'pipe.mjs','store.mjs','guest.py') {
        $files[$name]=[IO.Path]::GetFullPath("$PSScriptRoot\..\aegis_roth\$name")
    }
    return $files
}

function Confirm-RothObservationPackage($Check) {
    $files=Get-RothObservationFiles
    Assert-AegisRegular 'C:\ProgramData' $true
    foreach ($source in $files.Values) { Assert-AegisRegular $source $false }
    if (!(Test-Path -LiteralPath $qualificationRoot)) {
        New-AegisQualificationFolder $Check.sid
        foreach ($name in $files.Keys) {
            Write-AegisQualificationFile $name ([IO.File]::ReadAllBytes($files[$name]))
        }
        Write-AegisQualificationFile 'revision.txt' ([Text.Encoding]::ASCII.GetBytes($Check.build))
    }
    Assert-AegisRegular $qualificationRoot $true
    $acl=Get-Acl -LiteralPath $qualificationRoot
    Assert-AegisProbeAcl $acl $Check.sid
    Assert-AegisTransport ($acl.AreAccessRulesProtected -and
        @(Get-ChildItem -LiteralPath $qualificationRoot -Force).Count -eq $files.Count+1)
    foreach ($name in @($files.Keys)+'revision.txt') {
        $path=Join-Path $qualificationRoot $name
        Assert-AegisRegular $path $false
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $path) $Check.sid
        if ($name -ceq 'revision.txt') {
            Assert-AegisTransport ([IO.FileInfo]::new($path).Length -eq 40 -and
                [IO.File]::ReadAllText($path).Equals($Check.build,[StringComparison]::Ordinal))
        } else {
            Assert-AegisTransport ((Get-FileHash -LiteralPath $path).Hash -ceq (Get-FileHash -LiteralPath $files[$name]).Hash)
        }
    }
}

function Protect-RothObservationInput([byte[]]$Bytes,[string]$Tag) {
    Add-Type -AssemblyName System.Security
    return ,([Security.Cryptography.ProtectedData]::Protect($Bytes,
        [Text.Encoding]::ASCII.GetBytes("AegisMaxRoth56:$Tag"),[Security.Cryptography.DataProtectionScope]::LocalMachine))
}

function New-RothObservationRequest($Check) {
    $label='RothAccountNumber'
    $cred=Get-Credential -UserName $label -Message ('Confirm this is your Roth IRA. Enter only its account number from your statement or account page in the Password box. Keep leading zeros. OK permits one read. No trades.')
    try {
        Assert-AegisTransport ($cred -and $cred.UserName -ceq $label -and
            $cred.Password.Length -ge 6 -and $cred.Password.Length -le 32)
        $number=$cred.GetNetworkCredential().Password
        Assert-AegisTransport ([regex]::IsMatch($number,'\A[A-Za-z0-9]{6,32}\z'))
        $issued=[datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
        $data=[ordered]@{run=$Check.run;issued=$issued;sid=$Check.sid;build=$Check.build
            support=$Check.support;engine=$Check.engine;account_number=$number}
        $raw=[Text.Encoding]::ASCII.GetBytes((ConvertTo-Json -InputObject $data -Compress))
        try { return @{issued=$issued;sealed=(Protect-RothObservationInput $raw $Check.run)} }
        finally { [array]::Clear($raw,0,$raw.Length) }
    } finally { if ($cred) { $cred.Password.Dispose() } }
}

function Remove-RothObservationInput($Path,[byte[]]$Expected) {
    if (![IO.File]::Exists($Path)) { return }
    Assert-AegisRegular $Path $false
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -eq $Expected.Length -and
        [Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) -ceq [Convert]::ToBase64String($Expected))
    [IO.File]::Delete($Path)
}

function Invoke-RothObservationRequest($Folder,$Check,$Progress) {
    $path=Join-Path $qualificationRoot 'request.bin'
    $pending=$Check.run+'.tmp'
    $temp=Join-Path $qualificationRoot $pending
    Assert-AegisTransport (!(Test-Path -LiteralPath $path) -and !(Test-Path -LiteralPath $temp))
    $request=New-RothObservationRequest $Check
    try {
        Write-AegisQualificationFile $pending $request.sealed
        Assert-AegisProbeAcl (Get-Acl -LiteralPath $temp) $Check.sid
        [IO.File]::Move($temp,$path)
        try {
            Start-RothObservationJob $Folder $Check $Progress
            return $request.issued
        } finally { Remove-RothObservationInput $path $request.sealed }
    } finally { Remove-RothObservationInput $temp $request.sealed }
}

function ConvertFrom-RothObservationResult([string]$Text,$Check,[long]$Issued,[long]$Now) {
    $result=$Text | ConvertFrom-Json
    Assert-AegisSplitKeys $result @('run','observed','report')
    Assert-AegisTransport ($Text.Equals(($result | ConvertTo-Json -Compress -Depth 8),[StringComparison]::Ordinal) -and
        $result.run -is [string] -and $result.run -ceq $Check.run -and $result.observed -is [long] -and
        $result.observed -ge $Issued -and $result.observed -le $Now -and $Now-$Issued -le 2400000)
    $null=Assert-RothObservationReport $result.report
    return $result.report
}

function Read-RothObservationResult($Check,$Issued,$Path) {
    $directory=[IO.Path]::GetDirectoryName($Path)
    foreach ($item in $directory,$Path) {
        Assert-AegisRegular $item ($item -ceq $directory)
        $acl=Get-Acl -LiteralPath $item
        $type=[Security.Principal.SecurityIdentifier]
        Assert-AegisTransport ($acl.GetOwner($type).Value -ceq $Check.sid)
        foreach ($ace in $acl.GetAccessRules($true,$true,$type)) {
            Assert-AegisTransport ($ace.IdentityReference.Value -cin $Check.sid,'S-1-5-18','S-1-5-32-544')
        }
    }
    Assert-AegisTransport ([IO.FileInfo]::new($Path).Length -le 8192)
    . "$qualificationRoot\worker.ps1"
    return ConvertFrom-RothObservationResult ([IO.File]::ReadAllText($Path)) $Check $Issued (
        [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds())
}

function Invoke-RothObservationInstall([string]$Build56,[string]$Build55,[string]$Proof54) {
    Set-StrictMode -Version Latest
    $ErrorActionPreference='Stop'
    $phase='preflight'
    $check=$null
    try {
        # Import the readback helpers locally. Their script parameters must not replace the owner pins.
        . "$PSScriptRoot\..\aegis_roth\install.ps1"
        Assert-RothObservationPins $Build56 $Build55 $Proof54
        $null=Invoke-RothSetup Verify $Build55 $Proof54
        $scheduler=Get-AegisRecoveryScheduler
        $sid=(Get-LocalUser -Name AegisSvc).SID.Value
        Assert-AegisServiceUser (Get-LocalUser -Name AegisSvc) $sid
        $check=@{run=[guid]::NewGuid().ToString('N');sid=$sid;build=$Build56;support=$Build55;engine=$Proof54;failure=0}
        $path="C:\Users\AegisSvc\AppData\Local\AegisMaxRoth56\$($check.run).json"
        Assert-AegisTransport (!(Test-Path -LiteralPath $path))
        $phase='package'
        $qualificationRoot='C:\ProgramData\AegisMaxRoth56'
        Confirm-RothObservationPackage $check
        $phase='one-time task'
        $issued=Invoke-RothObservationTask $scheduler $check
        $phase='result'
        return Read-RothObservationResult $check $issued $path
    } catch {
        if ($check -and $check.failure) { throw "Held Roth observation blocked by worker code $($check.failure)" }
        throw "Held Roth observation blocked during $phase"
    }
}
