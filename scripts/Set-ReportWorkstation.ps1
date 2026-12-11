#Requires -Version 5.1
#Requires -RunAsAdministrator
using namespace System.Security.Cryptography
using namespace System.Security.Cryptography.X509Certificates
using namespace System.Security.AccessControl
using namespace System.Security.Principal
param(
    [Parameter(Mandatory)][ValidateSet('Request','Install')][string]$Action,
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\z')][string]$DeviceName,
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z][A-Za-z0-9+.-]*:[A-Za-z0-9:./_~-]+\z')][string]$DeviceUri,
    [Parameter(Mandatory)][string]$RuntimeAccount,
    [string]$PackageDirectory,
    [ValidatePattern('^(absent|[A-F0-9]{64})$')][string]$PreviousPolicy,
    [ValidatePattern('^[A-F0-9]{64}$')][string]$DevicePin,
    [ValidatePattern('^[A-F0-9]{64}$')][string]$IssuerPin,
    [ValidatePattern('^[A-F0-9]{64}$')][string]$RootPin
)
$ErrorActionPreference = 'Stop'
$failure = 15
$base = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Capsule Vision Inspection'
$admins = 'S-1-5-32-544'
$system = 'S-1-5-18'

function Digest([byte[]]$Bytes) {
    $hash = [SHA256]::Create()
    try { [BitConverter]::ToString($hash.ComputeHash($Bytes)).Replace('-','') } finally { $hash.Dispose() }
}
function Assert-ManagedPath([string]$Path) {
    $item = Get-Item -Force -LiteralPath $Path
    $acl = Get-Acl -LiteralPath $Path
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $acl.GetOwner([SecurityIdentifier]).Value -notin $admins,$system) { throw 'Unsafe policy path.' }
    foreach ($rule in $acl.GetAccessRules($true,$true,[SecurityIdentifier])) {
        # Write, append, ACL/owner changes and deletion are reserved for administrators.
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $admins,$system -and
            ([int]$rule.FileSystemRights -band 0xD0156)) { throw 'Policy path is writable by an unprivileged account.' }
    }
}
function Ensure-Directory([string]$Path) {
    if (!(Test-Path -LiteralPath $Path)) {
        $acl = [DirectorySecurity]::new()
        $acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;0x1200a9;;;BU)')
        [IO.DirectoryInfo]::new($Path).Create($acl)
    }
    Assert-ManagedPath $Path
}
function Read-Public([string]$Name,[string]$Pin) {
    $bytes = [IO.File]::ReadAllBytes((Join-Path $PackageDirectory "$Name.cer"))
    if ((Digest $bytes) -cne $Pin -or [X509Certificate2]::GetCertContentType($bytes) -ne [X509ContentType]::Cert) { throw 'Public certificate mismatch.' }
    [X509Certificate2]::new($bytes)
}
function Publish([string]$Path,[byte[]]$Bytes) {
    $temp = Join-Path $base ([guid]::NewGuid().ToString('N')+'.tmp')
    try {
        $stream = [IO.File]::Open($temp,'CreateNew','Write','None')
        try { $stream.Write($Bytes,0,$Bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temp,$Path,[System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temp,$Path) }
    } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
}
function Copy-CurrentRequest([string]$From,[string]$To) {
    Assert-ManagedPath $From
    $bytes = [IO.File]::ReadAllBytes($From)
    if ([IO.File]::Exists($To)) {
        Assert-ManagedPath $To
        if ((Digest ([IO.File]::ReadAllBytes($To))) -ceq (Digest $bytes)) { return }
    }
    Publish $To $bytes
}
function Open-MachineKey([string]$Name) {
    $key = [CngKey]::Open($Name,[CngProvider]::MicrosoftSoftwareKeyStorageProvider,([CngKeyOpenOptions]::MachineKey -bor [CngKeyOpenOptions]::Silent))
    try {
        if (!$key.IsMachineKey -or $key.ExportPolicy -ne [CngExportPolicies]::None -or $key.KeyUsage -ne [CngKeyUsages]::Signing) { throw 'Unexpected key properties.' }
        $security = [RawSecurityDescriptor]::new($key.GetProperty('Security Descr',[CngPropertyOptions]4).GetValue(),0)
        $grant = @($security.DiscretionaryAcl | Where-Object { $_.SecurityIdentifier -eq $sid -and $_.AceType -eq 'AccessAllowed' -and ($_.AccessMask -band 0x80000001) })
        if (!$grant.Count) { $script:failure=10; throw 'Runtime SID has no signing key read grant.' }
        return [RSACng]::new($key)
    } finally { $key.Dispose() }
}
function Key-Name([X509Certificate2]$Cert) {
    # Read persisted provider metadata without acquiring a key or prompting for a PIN.
    [ReportEnrollment.KeyInfo]::Container($Cert.Handle)
}
function Add-Certificate([string]$StoreName,[X509Certificate2]$Cert) {
    $store = [X509Store]::new($StoreName,'LocalMachine')
    try { $store.Open('ReadWrite,OpenExistingOnly'); $store.Add($Cert) } finally { $store.Dispose() }
}

try {
    $failure = 10
    $sid = [NTAccount]::new($RuntimeAccount).Translate([SecurityIdentifier])
    $failure = 12
    Ensure-Directory $base
    $lockPath = Join-Path $base 'report-enrollment.lock'
    if (Test-Path -LiteralPath $lockPath) { Assert-ManagedPath $lockPath }
    $lock = [IO.File]::Open($lockPath,'OpenOrCreate','ReadWrite','None')
    try {
        Add-Type -Namespace ReportEnrollment -Name KeyInfo -MemberDefinition @'
[System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
struct Info { public IntPtr container, provider; public uint type, flags, count; public IntPtr parameters; public uint spec; }
[System.Runtime.InteropServices.DllImport("crypt32.dll")]
static extern bool CertGetCertificateContextProperty(IntPtr cert, uint id, IntPtr data, ref uint size);
public static string Container(IntPtr cert) {
    uint size=0;
    if (!CertGetCertificateContextProperty(cert,2,IntPtr.Zero,ref size)) return null;
    var buffer=System.Runtime.InteropServices.Marshal.AllocHGlobal((int)size);
    try {
        if (!CertGetCertificateContextProperty(cert,2,buffer,ref size)) return null;
        var info=(Info)System.Runtime.InteropServices.Marshal.PtrToStructure(buffer,typeof(Info));
        if(info.type!=0 || (info.flags & 32)==0 || System.Runtime.InteropServices.Marshal.PtrToStringUni(info.provider)!="Microsoft Software Key Storage Provider") return null;
        return System.Runtime.InteropServices.Marshal.PtrToStringUni(info.container);
    } finally { System.Runtime.InteropServices.Marshal.FreeHGlobal(buffer); }
}
[System.Runtime.InteropServices.DllImport("crypt32.dll")]
public static extern bool CryptVerifyCertificateSignatureEx(IntPtr provider, uint encoding, uint subjectType, IntPtr subject, uint issuerType, IntPtr issuer, uint flags, IntPtr reserved);
'@
        $personal = @(Get-ChildItem Cert:\LocalMachine\My)
        $pending = @(Get-ChildItem Cert:\LocalMachine\REQUEST -ErrorAction SilentlyContinue)
        if ($Action -eq 'Request') {
            $failure = 13
            $directory = Join-Path $base 'report-requests'
            Ensure-Directory $directory
            $stem = (Digest ([Text.Encoding]::ASCII.GetBytes($DeviceUri))).ToLowerInvariant()
            $currentRequest = Join-Path $directory "$stem.current.req"
            $container = $null
            $local = @($personal + $pending | Where-Object { $_.GetNameInfo([X509NameType]::UrlName,$false) -ceq $DeviceUri })
            if (@($local | Where-Object { $_.Subject -cne "CN=$DeviceName" }).Count) { throw 'This URI belongs to a different recorded device name.' }
            $same = { $_.Subject -ceq "CN=$DeviceName" -and $_.GetNameInfo([X509NameType]::UrlName,$false) -ceq $DeviceUri }
            $installed = @($personal | Where-Object $same | Sort-Object NotBefore -Descending)
            $installedKeys = @($installed | ForEach-Object { $_.GetPublicKeyString() })
            $waiting = @($pending | Where-Object $same | Where-Object { $_.GetPublicKeyString() -notin $installedKeys } | Group-Object { $_.GetPublicKeyString() })
            if ($waiting.Count -gt 1 -or (!$waiting.Count -and $installed.Count -gt 1 -and $installed[0].NotBefore -eq $installed[1].NotBefore)) { throw 'Multiple local keys match.' }
            $match = if ($waiting.Count) { $waiting[0].Group[0] } elseif ($installed.Count) { $installed[0] }
            if ($match) {
                $container = Key-Name $match
                if (!$container) { throw 'Existing key is unavailable.' }
                # Keep an older key's request available when the station has renewed.
                $originalInf = Join-Path $directory "$stem.inf"
                if ([IO.File]::Exists($originalInf)) {
                    Assert-ManagedPath $originalInf
                    if (![IO.File]::ReadAllText($originalInf).Contains("KeyContainer = ""$container""")) {
                        $stem += '-' + (Digest ([Text.Encoding]::UTF8.GetBytes($container)))
                    }
                }
            }
            $path = Join-Path $directory "$stem.req"
            $inf = Join-Path $directory "$stem.inf"
            if (Test-Path -LiteralPath $inf) {
                Assert-ManagedPath $inf
                $spec = [IO.File]::ReadAllText($inf)
                $container = [regex]::Match($spec,'(?m)^KeyContainer = "([^"]+)"').Groups[1].Value
                if (!$container -or !$spec.Contains("Subject = ""CN=$DeviceName""") -or !$spec.Contains("URL=$DeviceUri""")) { throw 'Existing enrollment has another identity.' }
                # A crash can leave our original INF before certreq creates its named key.
                if (!(Test-Path -LiteralPath $path) -and !$spec.Contains('UseExistingKeySet = TRUE') -and
                    ![CngKey]::Exists($container,[CngProvider]::MicrosoftSoftwareKeyStorageProvider,[CngKeyOpenOptions]::MachineKey)) {
                    if (!$spec.Contains("(A;;GR;;;$($sid.Value))")) { throw 'The recorded runtime account differs.' }
                    $scratch = Join-Path $directory ([guid]::NewGuid().ToString('N')+'.req')
                    try {
                        & "$env:SystemRoot\System32\certreq.exe" -new -machine -q $inf $scratch
                        if ($LASTEXITCODE) { throw 'Cannot resume the recorded machine request.' }
                        [IO.File]::Move($scratch,$path)
                    } finally { if ([IO.File]::Exists($scratch)) { [IO.File]::Delete($scratch) } }
                }
            } elseif (Test-Path -LiteralPath $path) { throw 'Request metadata is missing.' }
            if ($container) {
                $probe = Open-MachineKey $container
                $probe.Dispose()
                if ([IO.File]::Exists($path)) { Copy-CurrentRequest $path $currentRequest; return }
            }
            $argsNew = @{DeviceName=$DeviceName;DeviceUri=$DeviceUri;RuntimeAccount=$RuntimeAccount;OutputPath=$path}
            if ($container) { $argsNew.ExistingKeyContainer=$container }
            if (Test-Path -LiteralPath $inf) {
                $scratch = Join-Path $directory ([guid]::NewGuid().ToString('N')+'.req')
                $argsNew.OutputPath = $scratch
                try {
                    & (Join-Path $PSScriptRoot 'New-ReportDeviceRequest.ps1') @argsNew
                    [IO.File]::Move($scratch,$path)
                } finally {
                    foreach ($f in $scratch,([IO.Path]::ChangeExtension($scratch,'.inf'))) { if ([IO.File]::Exists($f)) { [IO.File]::Delete($f) } }
                }
            } else { & (Join-Path $PSScriptRoot 'New-ReportDeviceRequest.ps1') @argsNew }
            Copy-CurrentRequest $path $currentRequest
            return
        }
        $failure = 14
        $leaf = Read-Public 'Device' $DevicePin
        $issuer = Read-Public 'Issuer' $IssuerPin
        $root = Read-Public 'Root' $RootPin
        if ($leaf.Subject -cne "CN=$DeviceName" -or $leaf.GetNameInfo([X509NameType]::UrlName,$false) -cne $DeviceUri) { throw 'Unexpected device.' }
        foreach ($pair in @(@($leaf,$issuer),@($issuer,$root),@($root,$root))) {
            $cert,$parent = $pair
            if ($cert.Issuer -cne $parent.Subject -or $cert.NotBefore -gt (Get-Date) -or $cert.NotAfter -lt (Get-Date) -or
                !$parent.Extensions['2.5.29.19'].CertificateAuthority -or
                ![ReportEnrollment.KeyInfo]::CryptVerifyCertificateSignatureEx([IntPtr]::Zero,1,2,$cert.Handle,2,$parent.Handle,0,[IntPtr]::Zero)) { throw 'Invalid public certificate chain.' }
        }
        $failure = 12
        $policyPath = Join-Path $base 'pdf-signing.json'
        $policy = [pscustomobject]@{enabled=$true;device_uri=$DeviceUri;trust_anchor="report-root-$RootPin.cer"}
        $publishPolicy = $true
        if (Test-Path -LiteralPath $policyPath) {
            Assert-ManagedPath $policyPath
            $priorBytes = [IO.File]::ReadAllBytes($policyPath)
            if ((Digest $priorBytes) -cne $PreviousPolicy) { throw 'The machine policy changed during installation.' }
            $prior = [Text.Encoding]::UTF8.GetString($priorBytes).TrimStart([char]0xfeff) | ConvertFrom-Json
            if ($prior.enabled -isnot [bool] -or @($prior.psobject.Properties.Name | Where-Object { $_ -notin 'enabled','device_uri','trust_anchor','timestamp' }).Count) { throw 'Unexpected existing policy.' }
            if ($prior.device_uri -and $prior.device_uri -cne $DeviceUri) { throw 'Different configured device.' }
            if ($prior.enabled -and (!$prior.device_uri -or !$prior.trust_anchor)) { throw 'Incomplete active policy.' }
            if ($prior.trust_anchor) {
                if ($prior.trust_anchor -notmatch '\A[A-Za-z0-9_-][A-Za-z0-9._-]*\.(cer|der|pem)\z') { throw 'Invalid root path.' }
                $policy.trust_anchor = $prior.trust_anchor
            }
            if ($prior.psobject.Properties['timestamp']) { $policy | Add-Member NoteProperty timestamp $prior.timestamp }
            $publishPolicy = !$prior.enabled
        } elseif ($PreviousPolicy -cne 'absent') { throw 'The machine policy changed during installation.' }
        $anchor = Join-Path $base $policy.trust_anchor
        if (Test-Path -LiteralPath $anchor) {
            Assert-ManagedPath $anchor
            $existing = [X509Certificate2]::new($anchor)
            if ((Digest $existing.RawData) -ne $RootPin) { throw 'Existing anchor differs.' }
        } elseif (!$publishPolicy -or $prior.trust_anchor) { throw 'Configured anchor is unavailable.' }
        $failure = 11
        $matching = @($personal + $pending | Where-Object { $_.GetPublicKeyString() -ceq $leaf.GetPublicKeyString() -and $_.HasPrivateKey })
        $containers = @($matching | ForEach-Object { Key-Name $_ } | Where-Object { $_ } | Sort-Object -Unique)
        if ($containers.Count -ne 1) { throw 'Cannot identify the requested local machine key.' }
        $rsa = Open-MachineKey $containers[0]
        try {
            $data = New-Object byte[] 48
            $rng = [RandomNumberGenerator]::Create()
            try { $rng.GetBytes($data) } finally { $rng.Dispose() }
            $proof = $rsa.SignData($data,[HashAlgorithmName]::SHA256,[RSASignaturePadding]::Pkcs1)
            $pub = [RSACertificateExtensions]::GetRSAPublicKey($leaf)
            try { if (!$pub.VerifyData($data,$proof,[HashAlgorithmName]::SHA256,[RSASignaturePadding]::Pkcs1)) { throw 'Key mismatch.' } } finally { $pub.Dispose() }
            $failure = 12
            $conflict = @($personal | Where-Object { $_.Thumbprint -ne $leaf.Thumbprint -and $_.Issuer -ceq $leaf.Issuer -and $_.NotBefore -le (Get-Date) -and $_.NotBefore -ge $leaf.NotBefore -and $_.NotAfter -gt (Get-Date) -and $_.GetNameInfo([X509NameType]::UrlName,$false) -ceq $DeviceUri })
            if ($conflict.Count) { throw 'A newer or equally recent signing certificate exists.' }
            $failure = 15
            if (!(Test-Path -LiteralPath "Cert:\LocalMachine\CA\$($issuer.Thumbprint)")) { Add-Certificate 'CA' $issuer }
            if (!($personal | Where-Object { $_.Thumbprint -eq $leaf.Thumbprint -and (Key-Name $_) -eq $containers[0] })) {
                $bound = [RSACertificateExtensions]::CopyWithPrivateKey($leaf,$rsa)
                try { Add-Certificate 'My' $bound } finally { $bound.Dispose() }
            }
            $installed = Get-Item -LiteralPath "Cert:\LocalMachine\My\$($leaf.Thumbprint)"
            if ((Key-Name $installed) -cne $containers[0]) { throw 'Windows did not retain the machine key association.' }
            if (!(Test-Path -LiteralPath $anchor)) { Publish $anchor $root.RawData }
            if ($publishPolicy) { Publish $policyPath ([Text.UTF8Encoding]::new($false).GetBytes(($policy|ConvertTo-Json -Compress))) }
        } finally { $rsa.Dispose() }
    } finally { $lock.Dispose() }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit $failure
}
