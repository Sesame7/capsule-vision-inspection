# Native stores for this process live entirely in the pytest directory.
using namespace Microsoft.Win32
using namespace System.Security.Cryptography.X509Certificates

param([string]$Installer, [string]$Directory)
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

public class ReportTrustFixture {
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode)]
    static extern int RegLoadAppKey(string file, out SafeRegistryHandle key, int access, int options, int reserved);
    [DllImport("crypt32.dll", SetLastError=true)]
    static extern IntPtr CertOpenStore(IntPtr provider, int encoding, IntPtr legacy, int flags, IntPtr key);
    [DllImport("crypt32.dll")]
    static extern bool CertCloseStore(IntPtr store, int flags);

    public static RegistryKey Hive(string file) {
        SafeRegistryHandle key;
        int error = RegLoadAppKey(file, out key, 0xF003F, 1, 0);
        if (error != 0) throw new Win32Exception(error);
        return RegistryKey.FromHandle(key);
    }
    readonly RegistryKey key;
    X509Store store;
    public int Adds { get; private set; }
    public X509Certificate2Collection Certificates { get { return store.Certificates; } }
    public ReportTrustFixture(RegistryKey key) { this.key = key; }
    public void Open(OpenFlags flags) {
        Close();
        // CERT_STORE_PROV_REG on a private application-hive handle, never a system store.
        int readOnly = (flags & OpenFlags.ReadWrite) == 0 ? 0x8000 : 0;
        IntPtr handle = CertOpenStore(new IntPtr(4), 0, IntPtr.Zero, readOnly, key.Handle.DangerousGetHandle());
        if (handle == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { store = new X509Store(handle); } finally { CertCloseStore(handle, 0); }
    }
    public void Add(X509Certificate2 cert) { store.Add(cert); Adds++; }
    public void Close() { if (store != null) { store.Close(); store = null; } }
}
'@

function Check([bool]$Condition, [string]$Message) { if (!$Condition) { throw $Message } }
function Reject([scriptblock]$Action, [string]$Message) {
    try { & $Action } catch {
        if ($_.Exception.Message -like "*$Message*") { return }
        throw
    }
    throw "Expected rejection: $Message"
}

$hive = [ReportTrustFixture]::Hive((Join-Path $Directory 'registry.hiv'))
$userSpace = $hive.CreateSubKey('CurrentUser')
$machine64 = $hive.CreateSubKey('Machine64')
$machine32 = $hive.CreateSubKey('Machine32')
$custore = $userSpace.CreateSubKey('Root')
$lmstore = $machine64.CreateSubKey('Root')
$cuFixture = [ReportTrustFixture]::new($custore)
$lmFixture = [ReportTrustFixture]::new($lmstore)
# The installer receives the real X509Store API backed by the selected fixture.
function Get-Item([string]$LiteralPath) {
    switch -exact ($LiteralPath) {
        'Cert:\CurrentUser\Root' { return $cuFixture }
        'Cert:\LocalMachine\Root' { return $lmFixture }
        default { throw "Unexpected store lookup: $LiteralPath" }
    }
}
try {
    $inputFile = Join-Path $Directory 'root.cer'
    $digest = (Get-FileHash -LiteralPath $inputFile -Algorithm SHA256).Hash
    $argsCU = @{ CertificatePath=$inputFile; ExpectedSha256=$digest; Scope='CurrentUser' }
    # Load the same preference function for use with the private hive handles below.
    . $Installer @argsCU -WhatIf
    & $Installer -CertificatePath $inputFile -ExpectedSha256 $digest -Scope LocalMachine -WhatIf
    Check ($cuFixture.Adds -eq 0 -and $lmFixture.Adds -eq 0) 'Preview wrote a certificate'
    Reject { & $Installer -CertificatePath $inputFile -ExpectedSha256 ('0'*64) -Scope CurrentUser } 'does not match'
    Reject { & $Installer -CertificatePath $inputFile -ExpectedSha256 'ABC' -Scope CurrentUser } '64-digit'
    Reject { & $Installer -CertificatePath $inputFile -ExpectedSha256 $digest -Scope Other } 'Scope'
    foreach ($entry in @(
        @('leaf.cer','root CA'), @('rollover.cer','self-signature'), @('container.pfx','public X.509'),
        @('trailing.cer','root CA'), @('bundle.pem','exactly one')
    )) {
        $bad = Join-Path $Directory $entry[0]
        Reject { & $Installer -CertificatePath $bad -ExpectedSha256 (Get-FileHash $bad).Hash -Scope CurrentUser } $entry[1]
    }
    Check ($cuFixture.Adds -eq 0) 'Invalid input changed trust'
    & $Installer @argsCU
    & $Installer -CertificatePath (Join-Path $Directory 'ca.pem') -ExpectedSha256 ($digest -replace '(..)(?!$)','$1:') -Scope CurrentUser
    Check ($cuFixture.Adds -eq 1 -and $lmFixture.Adds -eq 0) 'Wrong scope or duplicate write'
    $cuFixture.Open([OpenFlags]::ReadOnly)
    Check ([Convert]::ToBase64String($cuFixture.Certificates[0].RawData) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($inputFile))) 'Wrong stored certificate'
    $cuFixture.Close()
    $argsLM = @{ CertificatePath=$inputFile; ExpectedSha256=$digest; Scope='LocalMachine' }
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        & $Installer @argsLM
        & $Installer @argsLM
        Check ($lmFixture.Adds -eq 1) 'Machine store write count'
    } else {
        Reject { & $Installer @argsLM } 'elevated'
        Check ($lmFixture.Adds -eq 0) 'Machine trust changed without elevation'
    }

    $regArgs = @{ Machine=@($machine64,$machine32); User=$userSpace }
    $none = Enable-AcrobatWindowsTrust @regArgs 3>&1 | Out-String
    Check ($none -like '*No supported*') 'Missing installation was not reported'
    foreach ($exe in 'Acrobat.exe','AcroRd32.exe') { [IO.File]::WriteAllBytes((Join-Path $Directory $exe), [byte[]]@()) }
    foreach ($install in @(
        @($machine64,'Adobe Acrobat\DC'), @($machine32,'Adobe Acrobat\DC'),
        @($machine32,'Acrobat Reader\2020'), @($machine64,'Adobe Acrobat\Unknown')
    )) {
        $path = $install[0].CreateSubKey("Software\Adobe\$($install[1])\InstallPath")
        $path.SetValue('', $Directory)
        $path.Dispose()
    }
    $stale = $machine32.CreateSubKey('Software\Adobe\Acrobat Reader\11.0\InstallPath')
    $stale.SetValue('', (Join-Path $Directory 'missing'))
    $stale.Dispose()
    $provider = 'cASPKI\cMSCAPI_DirectoryProvider'
    $reader = "Software\Adobe\Acrobat Reader\2020\Security\$provider"
    $acrobat = "Software\Adobe\Adobe Acrobat\DC\Security\$provider"
    $policy = $machine32.CreateSubKey("Software\Policies\Adobe\Adobe Acrobat\DC\FeatureLockDown\cSecurity\$provider")
    $policy.SetValue('bMSStoreTrusted', 0, 'DWord')
    $pref = $userSpace.CreateSubKey($reader)
    $pref.SetValue('iMSStoreTrusted', 0x60, 'DWord')
    $pref.SetValue('untouched', 19, 'DWord')
    Enable-AcrobatWindowsTrust @regArgs -WhatIf
    Check ($pref.GetValue('iMSStoreTrusted') -eq 0x60) 'Preview changed the preference'
    $messages = Enable-AcrobatWindowsTrust @regArgs 3>&1 | Out-String
    Check ($messages -like '*previous: 0x60*' -and $messages -like '*Unsupported*' -and $messages -like '*managed*') 'Missing deployment status'
    Check ($pref.GetValue('iMSStoreTrusted') -eq 98 -and $pref.GetValueKind('iMSStoreTrusted') -eq 'DWord') 'Reader mapping'
    Check ($pref.GetValue('untouched') -eq 19 -and $null -eq $userSpace.OpenSubKey($acrobat)) 'Policy or unrelated preference changed'
    Check ($null -eq $userSpace.OpenSubKey('Software\Adobe\Acrobat Reader\11.0')) 'Stale registration used'
    $policy.SetValue('bMSStoreTrusted', 1, 'DWord')
    $enabled = Enable-AcrobatWindowsTrust @regArgs 3>&1 | Out-String
    Check ($enabled -like '*previous: absent*' -and $enabled -like '*already uses*') 'Unlock or idempotence'
    Check ((Read-RegistryValue $userSpace $acrobat 'iMSStoreTrusted') -eq 98 -and $policy.GetValue('bMSStoreTrusted') -eq 1) 'Acrobat mapping or policy modification'
    $otherPolicy = $machine64.CreateSubKey("Software\Adobe\Acrobat Reader\2020\FeatureLockDown\cSecurity\$provider")
    $otherPolicy.SetValue('iMSStoreTrusted', 0, 'DWord')
    $pref.SetValue('iMSStoreTrusted', 0, 'DWord')
    Enable-AcrobatWindowsTrust @regArgs
    Check ($pref.GetValue('iMSStoreTrusted') -eq 0) 'Policy in another registry view was ignored'
    $otherPolicy.DeleteValue('iMSStoreTrusted')
    $otherPolicy.Dispose()
    $pref.SetValue('iMSStoreTrusted', 99, 'DWord')
    Enable-AcrobatWindowsTrust @regArgs
    Check ($pref.GetValue('iMSStoreTrusted') -eq 99) 'Unrecognized setting overwritten'
    $pref.Dispose()
    $policy.Dispose()
} finally {
    $cuFixture.Close()
    $lmFixture.Close()
    foreach ($key in $custore,$lmstore,$userSpace,$machine32,$machine64,$hive) { $key.Dispose() }
}
