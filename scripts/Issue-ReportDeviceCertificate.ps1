#Requires -Version 7.4
using namespace System.Security.Cryptography
using namespace System.Security.Cryptography.X509Certificates
using namespace System.Formats.Asn1

<#
.SYNOPSIS
Issue an approved workstation request on an offline OpenSSL document-signing CA.
.DESCRIPTION
Supply the name and URI from the device inventory and the DER SHA-256 from
the originating workstation. The CA directory owns ca.cnf, ca.pem and its
OpenSSL database. The default password prompt belongs to OpenSSL. An offline
custody tool can instead supply one passphrase on standard input.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RequestPath,
    [Parameter(Mandatory)][ValidatePattern('\A[0-9a-fA-F]{64}\z')][string]$ExpectedSha256,
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\z')][string]$DeviceName,
    [Parameter(Mandatory)][ValidatePattern('\A[A-Za-z][A-Za-z0-9+.-]*:[A-Za-z0-9:./_~-]+\z')][string]$DeviceUri,
    [Parameter(Mandatory)][string]$CaDirectory,
    [Parameter(Mandatory)][string]$OutputPath,
    [string]$OpenSsl = 'openssl',
    [switch]$PassphraseFromStdin
)
$ErrorActionPreference = 'Stop'
$der = [IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $RequestPath).Path)
if ($der.Length -gt 0 -and $der[0] -ne 0x30) {
    $pem = [Text.Encoding]::ASCII.GetString($der)
    if ($pem -cnotmatch '\A\s*-----BEGIN (NEW CERTIFICATE REQUEST|CERTIFICATE REQUEST)-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END \1-----\s*\z') {
        throw 'Supply one DER or PEM PKCS#10 request.'
    }
    $der = [Convert]::FromBase64String($Matches[2])
}
$pin = [Convert]::ToHexString([SHA256]::HashData($der))
if ($pin -ne $ExpectedSha256) { throw 'CSR fingerprint differs from the workstation approval.' }
# LoadSigningRequest verifies proof of possession. Load the requested extensions
# for exact comparison, including criticality, before giving OpenSSL any input.
$request = [CertificateRequest]::LoadSigningRequest($der, [HashAlgorithmName]::SHA256,
    [CertificateRequestLoadOptions]::UnsafeLoadCertificateExtensions, [RSASignaturePadding]::Pkcs1)
$asn = [AsnReader]::new([ReadOnlyMemory[byte]]::new($der), [AsnEncodingRules]::DER)
$sequence = $asn.ReadSequence()
$asn.ThrowIfNotEmpty()
$null = $sequence.ReadEncodedValue()
$algorithm = $sequence.ReadSequence().ReadObjectIdentifier()
$rsa = $request.PublicKey.GetRSAPublicKey()
if ($null -eq $rsa) { throw 'A workstation RSA key is required.' }
try {
    if ($algorithm -ne '1.2.840.113549.1.1.11' -or $request.PublicKey.Oid.Value -ne '1.2.840.113549.1.1.1' -or $rsa.KeySize -lt 3072 -or
        $request.SubjectName.Name -cne "CN=$DeviceName" -or $request.OtherRequestAttributes.Count) {
        throw 'CSR subject, attributes or signing algorithm differ from the approved device profile.'
    }
    $spki = [Convert]::ToHexString([SHA256]::HashData($rsa.ExportSubjectPublicKeyInfo()))
} finally { $rsa.Dispose() }
$san = [SubjectAlternativeNameBuilder]::new()
$uri = [uri]::new($DeviceUri, [UriKind]::Absolute)
if ($uri.AbsoluteUri -cne $DeviceUri) { throw 'Use a canonical device URI in the inventory and request.' }
$san.AddUri($uri)
$documentSigning = '1.3.6.1.5.5.7.3.36'
$oids = [OidCollection]::new()
$null = $oids.Add([Oid]::new($documentSigning))
$profile = @($san.Build($false), [X509KeyUsageExtension]::new([X509KeyUsageFlags]::DigitalSignature, $true),
    [X509EnhancedKeyUsageExtension]::new($oids, $false))
if ($request.CertificateExtensions.Count -ne $profile.Count) { throw 'Unexpected CSR extension count.' }
foreach ($approved in $profile) {
    $found = @($request.CertificateExtensions | Where-Object { $_.Oid.Value -eq $approved.Oid.Value })
    if ($found.Count -ne 1 -or $found[0].Critical -ne $approved.Critical -or
        [Convert]::ToHexString($found[0].RawData) -cne [Convert]::ToHexString($approved.RawData)) {
        throw "CSR extension $($approved.Oid.Value) differs from the approved device profile."
    }
}

$out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
if (Test-Path -LiteralPath $out) { throw 'Choose a new output file.' }
$ca = (Resolve-Path -LiteralPath $CaDirectory).Path
$opensslExe = (Get-Command $OpenSsl -CommandType Application).Source
$issuer = [X509Certificate2]::CreateFromPem([IO.File]::ReadAllText((Join-Path $ca 'ca.pem')))
$now = [datetime]::UtcNow
$end = $now.AddYears(10)
if ($end -gt $issuer.NotAfter.ToUniversalTime()) { $end = $issuer.NotAfter.ToUniversalTime() }
$constraints = $issuer.Extensions['2.5.29.19']
if ($now -lt $issuer.NotBefore.ToUniversalTime() -or $now -ge $end -or !$constraints.CertificateAuthority -or
    !$constraints.HasPathLengthConstraint -or $constraints.PathLengthConstraint -ne 0 -or
    $issuer.Extensions['2.5.29.15'].KeyUsages -ne ([X509KeyUsageFlags]::KeyCertSign -bor [X509KeyUsageFlags]::CrlSign) -or
    $issuer.Extensions['2.5.29.37'].EnhancedKeyUsages.Count -ne 1 -or
    $issuer.Extensions['2.5.29.37'].EnhancedKeyUsages.Value -notcontains $documentSigning) {
    throw 'A current document-signing issuing CA with path length zero is required.'
}
$record = Join-Path $ca "requests/$pin"
$lock = [IO.File]::Open((Join-Path $ca 'issuance.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    if (Test-Path -LiteralPath $record) { throw "This request has an issuance record. Reconcile $record with the CA database before retrying." }
    $null = New-Item -ItemType Directory -Path $record
    [IO.File]::WriteAllText((Join-Path $record 'request.pem'), [PemEncoding]::WriteString('CERTIFICATE REQUEST', $der))
    @{name=$DeviceName; uri=$DeviceUri; csr_sha256=$pin; spki_sha256=$spki; utc=$now.ToString('o')} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $record 'approval.json')
    @"
[device]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = $documentSigning
subjectAltName = URI:$DeviceUri
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"@ | Set-Content -LiteralPath (Join-Path $record 'device.cnf') -Encoding ascii
    $issued = Join-Path $record 'issued.pem'
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $arguments = @('ca', '-batch', '-notext', '-config', 'ca.cnf', '-extfile', (Join-Path $record 'device.cnf'),
        '-extensions', 'device', '-in', (Join-Path $record 'request.pem'), '-out', $issued, '-md', 'sha256',
        '-startdate', $now.ToString('yyyyMMddHHmmssZ', $culture), '-enddate', $end.ToString('yyyyMMddHHmmssZ', $culture))
    if ($PassphraseFromStdin) { $arguments += '-passin', 'stdin' }
    Push-Location -LiteralPath $ca
    try {
        & $opensslExe @arguments
        if ($LASTEXITCODE) { throw "OpenSSL issuance failed. Retain the request record and inspect the CA database." }
        & $opensslExe verify -no-CAfile -no-CApath -no-CAstore -partial_chain -trusted ca.pem $issued
        if ($LASTEXITCODE) { throw 'Issued certificate failed verification against the issuing CA.' }
    } finally { Pop-Location }
    $leaf = [X509Certificate2]::CreateFromPem([IO.File]::ReadAllText($issued))
    try {
        if ([Convert]::ToHexString([SHA256]::HashData($leaf.PublicKey.ExportSubjectPublicKeyInfo())) -ne $spki -or
            $leaf.SubjectName.Name -cne "CN=$DeviceName" -or $leaf.Extensions.Count -ne 6 -or
            !$leaf.Extensions['2.5.29.19'].Critical -or $leaf.Extensions['2.5.29.19'].CertificateAuthority -or
            $null -eq $leaf.Extensions['2.5.29.14'] -or $null -eq $leaf.Extensions['2.5.29.35'] -or
            $leaf.NotAfter.ToUniversalTime() -ne $end.AddTicks(-($end.Ticks % [TimeSpan]::TicksPerSecond))) {
            throw 'Issued certificate does not match the approved key, identity or lifetime.'
        }
        foreach ($approved in $profile) {
            $ext = $leaf.Extensions[$approved.Oid.Value]
            if ($null -eq $ext -or $ext.Critical -ne $approved.Critical -or
                [Convert]::ToHexString($ext.RawData) -cne [Convert]::ToHexString($approved.RawData)) {
                throw 'Issued certificate does not match the approved extension profile.'
            }
        }
        $stream = [IO.File]::Open($out, 'CreateNew', 'Write', 'None')
        try { $stream.Write($leaf.RawData); $stream.Flush($true) } finally { $stream.Dispose() }
        "Issued $out. Serial $($leaf.SerialNumber). SHA-256 $($leaf.GetCertHashString([HashAlgorithmName]::SHA256))."
    } finally { $leaf.Dispose() }
} finally { $lock.Dispose(); $issuer.Dispose() }
