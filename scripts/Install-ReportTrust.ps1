#Requires -Version 5.1
using namespace System.Security.Cryptography.X509Certificates
using namespace Microsoft.Win32

<#
.SYNOPSIS
Install a fingerprint-verified public report CA in the selected Windows Root store.
.PARAMETER ConfigureAcrobat
Let registered desktop Acrobat/Reader installations use all Windows roots for
signature and certified-document validation for the current Windows user.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$CertificatePath,
    [Parameter(Mandatory)][string]$ExpectedSha256,
    [Parameter(Mandatory)][ValidateSet('CurrentUser', 'LocalMachine')][string]$Scope,
    [switch]$ConfigureAcrobat
)

$ErrorActionPreference = 'Stop'

function Test-LocalFilePath([string]$Path) {
    return $Path -match '^[A-Za-z]:[\\/]' -and
        [IO.DriveInfo]::new($Path.Substring(0, 3)).DriveType -ne [IO.DriveType]::Network
}

function Read-ReportRoot([string]$File, [string]$Fingerprint) {
    if ($Fingerprint -notmatch '\A[0-9a-fA-F]{64}\z') { throw 'Expected a 64-digit SHA-256 fingerprint.' }
    $path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($File)
    if (!(Test-LocalFilePath $path)) { throw 'Supply a local public CA file.' }
    $der = [IO.File]::ReadAllBytes($path)
    if ($der.Length -gt 0 -and $der[0] -ne 0x30) {
        $pem = [Text.Encoding]::ASCII.GetString($der)
        if ($pem -cnotmatch '\A\s*-----BEGIN CERTIFICATE-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END CERTIFICATE-----\s*\z') {
            throw 'Supply exactly one DER or PEM public certificate.'
        }
        $der = [Convert]::FromBase64String($Matches[1])
    }
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($hash.ComputeHash($der)).Replace('-', '') }
    finally { $hash.Dispose() }
    if ($digest -ne $Fingerprint) { throw 'The certificate SHA-256 fingerprint does not match.' }
    # Reject containers before constructing a certificate, even a passwordless PFX.
    if ([X509Certificate2]::GetCertContentType($der) -ne [X509ContentType]::Cert) {
        throw 'Supply one public X.509 certificate.'
    }
    $cert = [X509Certificate2]::new($der)
    try {
        $ca = $cert.Extensions['2.5.29.19']
        $usage = $cert.Extensions['2.5.29.15']
        if ($cert.HasPrivateKey -or [Convert]::ToBase64String($cert.RawData) -cne [Convert]::ToBase64String($der) -or
            !($ca -and $ca.CertificateAuthority) -or
            ($usage -and !($usage.KeyUsages -band [X509KeyUsageFlags]::KeyCertSign)) -or
            [Convert]::ToBase64String($cert.SubjectName.RawData) -cne [Convert]::ToBase64String($cert.IssuerName.RawData)) {
            throw 'Expected a self-signed public root CA with certificate-signing usage.'
        }
        if (!('ReportTrust.Native' -as [type])) {
            Add-Type -Namespace ReportTrust -Name Native -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("crypt32.dll")]
public static extern bool CryptVerifyCertificateSignatureEx(
    IntPtr provider, uint encoding, uint subjectType, IntPtr subject,
    uint issuerType, IntPtr issuer, uint flags, IntPtr reserved);
'@
        }
        # Verify the CA's own signature with its public key, without chain discovery.
        if (![ReportTrust.Native]::CryptVerifyCertificateSignatureEx(
            [IntPtr]::Zero, 1, 2, $cert.Handle, 2, $cert.Handle, 0, [IntPtr]::Zero)) {
            throw 'Invalid root CA self-signature.'
        }
        return $cert
    } catch { $cert.Dispose(); throw }
}

function Read-RegistryValue([RegistryKey]$Root, [string]$Path, [string]$Name) {
    $key = $Root.OpenSubKey($Path)
    if ($key) {
        try { return ,$key.GetValue($Name) } finally { $key.Dispose() }
    }
}

function Enable-AcrobatWindowsTrust {
    [CmdletBinding(SupportsShouldProcess)]
    param([RegistryKey[]]$Machine, [RegistryKey]$User)

    $installed = @{}
    foreach ($base in (@($Machine) + $User)) {
        foreach ($product in 'Adobe Acrobat', 'Acrobat Reader') {
            $productKey = $base.OpenSubKey("Software\Adobe\$product")
            if (!$productKey) { continue }
            try {
                foreach ($version in $productKey.GetSubKeyNames()) {
                    $dir = Read-RegistryValue $productKey "$version\InstallPath" ''
                    $exe = if ($product -eq 'Adobe Acrobat') { 'Acrobat.exe' } else { 'AcroRd32.exe' }
                    if (!(Test-LocalFilePath $dir) -or ![IO.File]::Exists([IO.Path]::Combine($dir, $exe))) { continue }
                    if ($version -notmatch '\A(DC|20[0-9]{2}|(?:[7-9]|10|11)\.0)\z') {
                        Write-Warning "Unsupported Acrobat preference track: $product\$version"
                        continue
                    }
                    $installed["$product\$version"] = $true
                }
            } finally { $productKey.Dispose() }
        }
    }
    if (!$installed.Count) {
        Write-Warning 'No supported desktop Acrobat/Reader installation with a registered executable was found.'
        return
    }
    $provider = 'cASPKI\cMSCAPI_DirectoryProvider'
    foreach ($target in $installed.Keys | Sort-Object) {
        $managed = $false
        foreach ($base in $Machine) {
            foreach ($prefix in 'Software\Policies\Adobe', 'Software\Adobe') {
                $policy = "$prefix\$target\FeatureLockDown\cSecurity\$provider"
                $lock = Read-RegistryValue $base $policy 'bMSStoreTrusted'
                # Adobe documents DWORD 0 as locked, DWORD 1 or absent as unlocked.
                if (($null -ne $lock -and !($lock -is [int] -and $lock -eq 1)) -or
                    $null -ne (Read-RegistryValue $base $policy 'iMSStoreTrusted')) { $managed = $true }
            }
        }
        if ($managed) { Write-Warning "$target Windows trust is managed. Preference skipped."; continue }
        $path = "Software\Adobe\$target\Security\$provider"
        $previous = Read-RegistryValue $User $path 'iMSStoreTrusted'
        if ($previous -is [int] -and $previous -eq 0x62) { "HKCU\$path already uses DWORD 0x62."; continue }
        if ($null -ne $previous -and !($previous -is [int] -and $previous -in 0, 0x60)) {
            Write-Warning "Unrecognized iMSStoreTrusted value at HKCU\$path. Preference skipped."
            continue
        }
        $old = if ($null -eq $previous) { 'absent' } else { '0x{0:X2}' -f $previous }
        if ($PSCmdlet.ShouldProcess("HKCU\$path (previous: $old)", 'Trust all Windows roots for signatures and certified PDFs')) {
            $key = $User.CreateSubKey($path)
            try { $key.SetValue('iMSStoreTrusted', 0x62, [RegistryValueKind]::DWord) } finally { $key.Dispose() }
            "HKCU\$path iMSStoreTrusted = DWORD 0x62 (previous: $old). Restart Acrobat/Reader."
        }
    }
}

$fingerprint = $ExpectedSha256 -replace '[:\s-]', ''
$root = Read-ReportRoot $CertificatePath $fingerprint
try {
    "Verified $($root.Subject) (SHA-256 $fingerprint)."
    $destination = "Cert:\$Scope\Root"
    $store = Get-Item -LiteralPath $destination
    try {
        $store.Open([OpenFlags]'ReadOnly, OpenExistingOnly')
        $found = $store.Certificates.Find([X509FindType]::FindByThumbprint, $root.Thumbprint, $false)
        if ($found.Count) {
            foreach ($item in $found) {
                if ([Convert]::ToBase64String($item.RawData) -cne [Convert]::ToBase64String($root.RawData)) {
                    throw "A different certificate has the same Windows thumbprint in $destination."
                }
            }
            "Already present in $destination (effective store): $($root.Thumbprint)"
        } elseif ($PSCmdlet.ShouldProcess("$destination - $($root.Subject) [$($root.Thumbprint)]", 'Install fingerprint-verified root CA')) {
            if ($Scope -eq 'LocalMachine') {
                $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
                try { $admin = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) }
                finally { $identity.Dispose() }
                if (!$admin) { throw 'LocalMachine installation requires an elevated PowerShell.' }
            }
            $store.Open([OpenFlags]'ReadWrite, OpenExistingOnly')
            $store.Add($root)
            "Added to $destination. Windows thumbprint: $($root.Thumbprint)"
        } elseif (!$WhatIfPreference) { return }
    } finally { $store.Close() }
} finally { $root.Dispose() }

if ($ConfigureAcrobat) {
    $views = if ([Environment]::Is64BitOperatingSystem) { 'Registry64', 'Registry32' } else { 'Registry32' }
    $machine = foreach ($view in $views) { [RegistryKey]::OpenBaseKey([RegistryHive]::LocalMachine, $view) }
    $user = [RegistryKey]::OpenBaseKey([RegistryHive]::CurrentUser, [RegistryView]::Default)
    try { Enable-AcrobatWindowsTrust -Machine $machine -User $user }
    finally { $user.Dispose(); foreach ($key in $machine) { $key.Dispose() } }
}
