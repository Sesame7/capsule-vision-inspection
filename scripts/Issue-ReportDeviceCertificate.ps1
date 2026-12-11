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
custody tool can instead supply one passphrase on standard input. Use
-UseProtectedCredential for the issuer owner's existing CurrentUser DPAPI credential.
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
    [switch]$PassphraseFromStdin,
    [switch]$UseProtectedCredential
)
$ErrorActionPreference = 'Stop'
if ($PassphraseFromStdin -and $UseProtectedCredential) { throw 'Choose one CA key credential source.' }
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
$issued = Join-Path $record 'issued.pem'
$requestPem = [PemEncoding]::WriteString('CERTIFICATE REQUEST', $der)
$extensionText = @"
[device]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = $documentSigning
subjectAltName = URI:$DeviceUri
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"@

function Invoke-ProtectedIssuance([string[]]$Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new($opensslExe)
    $info.WorkingDirectory = $ca
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    foreach ($arg in $Arguments) { $info.ArgumentList.Add($arg) }
    $secret = [Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes((Join-Path $ca 'private/access.dpapi')), $null,
        [Security.Cryptography.DataProtectionScope]::CurrentUser)
    try {
        $process = [Diagnostics.Process]::Start($info)
        try {
            try {
                $pipe = $process.StandardInput.BaseStream
                $pipe.Write($secret)
                $pipe.WriteByte(10)
                $pipe.Flush()
            } finally { $process.StandardInput.Close() }
            $process.WaitForExit()
            if ($process.ExitCode) { throw 'OpenSSL could not complete protected issuance.' }
        } finally { $process.Dispose() }
    } finally { [Array]::Clear($secret) }
}

# The serial register and signed archive must agree before retrying a request.
function Find-IssuedCertificate {
    if (Get-ChildItem -LiteralPath $ca -File -Filter '*.new') { throw 'Unfinished OpenSSL database update. Reconcile the CA before issuing.' }
    $rows = @{}
    foreach ($line in [IO.File]::ReadAllLines((Join-Path $ca 'index.txt'))) {
        $row = $line.Split([char]9)
        if ($row.Count -ne 6 -or $row[0] -notin 'V','R','E' -or $row[3] -notmatch '^[0-9A-Fa-f]+$' -or $rows.ContainsKey($row[3])) {
            throw 'Invalid or duplicate CA index entry.'
        }
        $rows[$row[3]] = $row[0]
    }
    $next = [IO.File]::ReadAllText((Join-Path $ca 'serial')).Trim()
    if ($next -notmatch '^[0-9A-Fa-f]+$') { throw 'Invalid CA serial counter.' }
    $number = [Numerics.BigInteger]::Parse("0$next", [Globalization.NumberStyles]::HexNumber)
    $files = @(Get-ChildItem -LiteralPath (Join-Path $ca 'newcerts') -File)
    if ($files.Count -ne $rows.Count) { throw 'CA index and certificate archive differ.' }
    $match = $null
    foreach ($file in $files) {
        $serial = $file.BaseName
        if ($file.Extension -ne '.pem' -or !$rows.ContainsKey($serial) -or
            [Numerics.BigInteger]::Parse("0$serial", [Globalization.NumberStyles]::HexNumber) -ge $number) { throw 'Inconsistent certificate archive or serial counter.' }
        $cert = [X509Certificate2]::CreateFromPem([IO.File]::ReadAllText($file.FullName))
        try {
            if ($cert.SerialNumber.TrimStart('0') -ne $serial.TrimStart('0')) { throw 'Archived serial differs from the CA index.' }
            if ([Convert]::ToHexString([SHA256]::HashData($cert.PublicKey.ExportSubjectPublicKeyInfo())) -ne $spki) { continue }
            if ($match -or $rows[$serial] -ne 'V') { throw 'Ambiguous or retired certificate for this key. Inspect the issuance records.' }
            $match = $file.FullName
        } finally { $cert.Dispose() }
    }
    return $match
}

$lock = [IO.File]::Open((Join-Path $ca 'issuance.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $archived = Find-IssuedCertificate
    $recovered = [bool]$archived
    if ((Test-Path -LiteralPath $out) -and !$archived) { throw 'Choose a new output file.' }
    $requestFile = Join-Path $record 'request.pem'
    $approvalFile = Join-Path $record 'approval.json'
    $extensionFile = Join-Path $record 'device.cnf'
    if (Test-Path -LiteralPath $record) {
        $approval = Get-Content -Raw -LiteralPath $approvalFile | ConvertFrom-Json
        if ($approval.name -cne $DeviceName -or $approval.uri -cne $DeviceUri -or $approval.csr_sha256 -ne $pin -or $approval.spki_sha256 -ne $spki -or
            [IO.File]::ReadAllText($requestFile).Replace("`r",'').TrimEnd() -cne $requestPem.Replace("`r",'').TrimEnd() -or
            [IO.File]::ReadAllText($extensionFile).Replace("`r",'').TrimEnd() -cne $extensionText.Replace("`r",'').TrimEnd()) { throw 'Existing approval differs from this request.' }
    } elseif (!$archived) {
        $staging = Join-Path (Split-Path $record) ([guid]::NewGuid().ToString('N')+'.pending')
        $null = [IO.Directory]::CreateDirectory($staging)
        [IO.File]::WriteAllText((Join-Path $staging 'request.pem'), $requestPem)
        @{name=$DeviceName; uri=$DeviceUri; csr_sha256=$pin; spki_sha256=$spki; utc=$now.ToString('o')} |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $staging 'approval.json')
        [IO.File]::WriteAllText((Join-Path $staging 'device.cnf'), $extensionText)
        [IO.Directory]::Move($staging,$record)
    }
    if ((Test-Path -LiteralPath $issued) -and (Get-Item -LiteralPath $issued).Length -and (!$archived -or
        [IO.File]::ReadAllText($issued).Trim() -cne [IO.File]::ReadAllText($archived).Trim())) { throw 'Signed request receipt and CA database disagree.' }
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $arguments = @('ca', '-batch', '-notext', '-config', 'ca.cnf', '-extfile', (Join-Path $record 'device.cnf'),
        '-extensions', 'device', '-in', (Join-Path $record 'request.pem'), '-out', $issued, '-md', 'sha256',
        '-startdate', $now.ToString('yyyyMMddHHmmssZ', $culture), '-enddate', $end.ToString('yyyyMMddHHmmssZ', $culture))
    if ($PassphraseFromStdin -or $UseProtectedCredential) { $arguments += '-passin', 'stdin' }
    Push-Location -LiteralPath $ca
    try {
        if (!$archived) {
            if ($UseProtectedCredential) { Invoke-ProtectedIssuance $arguments }
            else {
                & $opensslExe @arguments
                if ($LASTEXITCODE) { throw 'OpenSSL issuance failed. Retain the request record.' }
            }
            $archived = Find-IssuedCertificate
            if (!$archived -or [IO.File]::ReadAllText($issued).Trim() -cne [IO.File]::ReadAllText($archived).Trim()) { throw 'Issuance was not confirmed in the CA database.' }
        }
        & $opensslExe verify -no-CAfile -no-CApath -no-CAstore -partial_chain -trusted ca.pem $archived
        if ($LASTEXITCODE) { throw 'Issued certificate failed verification against the issuing CA.' }
    } finally { Pop-Location }
    $leaf = [X509Certificate2]::CreateFromPem([IO.File]::ReadAllText($archived))
    try {
        if ([Convert]::ToHexString([SHA256]::HashData($leaf.PublicKey.ExportSubjectPublicKeyInfo())) -ne $spki -or
            $leaf.SubjectName.Name -cne "CN=$DeviceName" -or $leaf.Extensions.Count -ne 6 -or
            !$leaf.Extensions['2.5.29.19'].Critical -or $leaf.Extensions['2.5.29.19'].CertificateAuthority -or
            $null -eq $leaf.Extensions['2.5.29.14'] -or $null -eq $leaf.Extensions['2.5.29.35'] -or
            $leaf.NotAfter.ToUniversalTime() -gt $issuer.NotAfter.ToUniversalTime() -or
            $leaf.NotAfter.ToUniversalTime() -gt $leaf.NotBefore.ToUniversalTime().AddYears(10)) {
            throw 'Issued certificate does not match the approved key, identity or lifetime.'
        }
        foreach ($approved in $profile) {
            $ext = $leaf.Extensions[$approved.Oid.Value]
            if ($null -eq $ext -or $ext.Critical -ne $approved.Critical -or
                [Convert]::ToHexString($ext.RawData) -cne [Convert]::ToHexString($approved.RawData)) {
                throw 'Issued certificate does not match the approved extension profile.'
            }
        }
        if ((Test-Path -LiteralPath $record) -and (!(Test-Path -LiteralPath $issued) -or !(Get-Item -LiteralPath $issued).Length)) {
            [IO.File]::Copy($archived,$issued,$true)
        }
        if (Test-Path -LiteralPath $out) {
            if ([Convert]::ToHexString([IO.File]::ReadAllBytes($out)) -cne [Convert]::ToHexString($leaf.RawData)) { throw 'Output already contains a different certificate.' }
        } else {
            $temp = Join-Path (Split-Path $out) ([guid]::NewGuid().ToString('N')+'.tmp')
            try {
                $stream = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
                try { $stream.Write($leaf.RawData); $stream.Flush($true) } finally { $stream.Dispose() }
                [IO.File]::Move($temp,$out)
            } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
        }
        $verb = if ($recovered) { 'Recovered' } else { 'Issued' }
        "$verb $out. Serial $($leaf.SerialNumber). SHA-256 $($leaf.GetCertHashString([HashAlgorithmName]::SHA256))."
    } finally { $leaf.Dispose() }
} finally { $lock.Dispose(); $issuer.Dispose() }
