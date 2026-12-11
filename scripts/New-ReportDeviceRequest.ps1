#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
Create a fresh machine RSA signing key and PKCS#10 request for an approved device.
.DESCRIPTION
Use the same approved device URI and display name for renewal. The sibling INF
records the new container and its runtime SID. Send only the CSR to the issuer.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\z')][string]$DeviceName,
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z][A-Za-z0-9+.-]*:[A-Za-z0-9:./_~-]+\z')][string]$DeviceUri,
    [Parameter(Mandatory)][string]$RuntimeAccount,
    [Parameter(Mandatory)][string]$OutputPath,
    [ValidatePattern('\A[A-Za-z0-9{}._ -]{1,160}\z')][string]$ExistingKeyContainer
)
$ErrorActionPreference = 'Stop'
if ($DeviceName.Trim() -cne $DeviceName -or ([uri]::new($DeviceUri, [UriKind]::Absolute)).AbsoluteUri -cne $DeviceUri) {
    throw 'Use the exact trimmed name and canonical URI from the device inventory.'
}
$sid = [Security.Principal.NTAccount]::new($RuntimeAccount).Translate([Security.Principal.SecurityIdentifier]).Value
$request = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
if ([IO.Path]::GetExtension($request) -notin '.req', '.csr') { throw 'Choose a .req or .csr filename.' }
$inf = [IO.Path]::ChangeExtension($request, '.inf')
if ([IO.File]::Exists($request) -or [IO.File]::Exists($inf)) { throw 'Use a new request filename. The existing key and enrollment files are retained.' }
$container = 'CapsuleVision-Report-' + [guid]::NewGuid().ToString('D')
$keyOptions = @"
KeyLength = 3072
Exportable = FALSE
ExportableEncrypted = FALSE
PrivateKeyArchive = FALSE
UserProtected = FALSE
KeyUsageProperty = NCRYPT_ALLOW_SIGNING_FLAG
SecurityDescriptor = "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GR;;;$sid)"
"@
if ($ExistingKeyContainer) {
    $container = $ExistingKeyContainer
    $keyOptions = 'UseExistingKeySet = TRUE'
}
$spec = @"
[Version]
Signature="`$Windows NT`$"
[NewRequest]
Subject = "CN=$DeviceName"
ProviderName = "Microsoft Software Key Storage Provider"
KeyAlgorithm = RSA
$keyOptions
HashAlgorithm = SHA256
KeyContainer = "$container"
MachineKeySet = TRUE
Silent = TRUE
KeyUsage = 0x80
RequestType = PKCS10
SuppressDefaults = TRUE
[Extensions]
2.5.29.17 = "{text}URL=$DeviceUri"
2.5.29.37 = "{text}1.3.6.1.5.5.7.3.36"
"@
$scratch = Join-Path (Split-Path $request) ([guid]::NewGuid().ToString('N')+'.req')
$draft = [IO.Path]::ChangeExtension($scratch,'.inf')
try {
    [IO.File]::WriteAllText($draft,$spec,[Text.Encoding]::ASCII)
    [IO.File]::Move($draft,$inf)
    & "$env:SystemRoot\System32\certreq.exe" -new -machine -q $inf $scratch
    if ($LASTEXITCODE -ne 0 -or ![IO.File]::Exists($scratch)) { throw "Machine enrollment failed. Inspect $inf before retrying." }
    [IO.File]::Move($scratch,$request)
} finally {
    foreach ($file in $draft,$scratch) { if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) } }
}
$der = [IO.File]::ReadAllBytes($request)
if ($der[0] -ne 0x30) {
    $pem = [Text.Encoding]::ASCII.GetString($der)
    if ($pem -cnotmatch '\A\s*-----BEGIN (NEW CERTIFICATE REQUEST|CERTIFICATE REQUEST)-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END \1-----\s*\z') {
        throw 'Unexpected certreq output. Retain the key and inspect the request.'
    }
    $der = [Convert]::FromBase64String($Matches[2])
}
$hash = [Security.Cryptography.SHA256]::Create()
try { $pin = [BitConverter]::ToString($hash.ComputeHash($der)).Replace('-', '') }
finally { $hash.Dispose() }
"Created $request for $DeviceUri. Runtime SID $sid. Key container $container."
"CSR SHA-256 (DER): $pin"
