# Provision report certificates

## Prepare the authorities

Create production authorities in a controlled offline environment with distinct
production names and owner-controlled key protection. Keep the root offline
between issuer or root-CRL ceremonies. Give the issuing CA its own key, custody
and issuance database. Distribute only public certificates and signed CRLs.

| Certificate | RSA / SHA-256 profile | Maximum validity |
| --- | --- | --- |
| Root | 4096 bits, CA path length 1, certificate and CRL signing | 25 years |
| Document issuing CA | 4096 bits, CA path length 0, certificate and CRL signing | 15 years |
| Workstation | 3072 bits, non-exportable machine key, digital signature, one approved URI SAN | 10 years |

All three carry the document-signing EKU. Cap each child's expiry at its
issuer's expiry. Record UTC validity, serial numbers and SHA-256 fingerprints
of the DER certificates. Reserve a stable URI and display name per device in
the approved inventory. Record the Windows account that actually runs it.

For the OpenSSL 4 commands below, give each authority a new owner-only
directory on offline storage outside source checkouts and cloud sync. Copy
the [CA configuration](../scripts/report-ca.cnf) as `ca.cnf`.
Create `private/`, `requests/`, `newcerts/` and an empty `index.txt`. Initialize
`serial` with `openssl rand -hex 16` and `crlnumber` with `1000`, as separate
single-line ASCII files. Run one CA writer at a time. OpenSSL prompts locally
for the encrypted key's password.

```powershell
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -aes-256-cbc -out private/ca.p8
# In the root directory. Supply UTC end dates as yyyyMMddHHmmssZ.
openssl req -new -x509 -sha256 -config ca.cnf -extensions root_ca -key private/ca.p8 -subj "/CN=$RootName" -not_after $RootEnd -out ca.pem
# In the issuer directory, after generating its own key.
openssl req -new -sha256 -config ca.cnf -reqexts issuing_request -key private/ca.p8 -subj "/CN=$IssuerName" -out issuer.req
```

At the root, verify the issuer CSR's DER fingerprint against the issuer
custodian's copy. Inspect `openssl req -in issuer.req -verify -text -noout`.
Approve only the inventoried CN, RSA key, SHA-256 signature and the three
extensions in `issuing_request`. Sign with the root's `issuing_ca` profile
and return the public result as the issuer's `ca.pem`.

```powershell
openssl ca -config ca.cnf -extensions issuing_ca -in issuer.req -enddate $IssuerEnd -notext -out issuer.pem
openssl verify -trusted ca.pem issuer.pem
openssl x509 -in ca.pem -outform DER -out report-root.cer
openssl x509 -in issuer.pem -outform DER -out report-issuer.cer
```

## Enroll and renew a workstation

1. In elevated Windows PowerShell on the station, run the [request helper](../scripts/New-ReportDeviceRequest.ps1).
   It grants the runtime SID read/use on the new signing key. Retain the sibling
   INF locally. Transfer the public CSR to the issuer and authenticate its
   printed DER fingerprint independently.
2. On the offline issuer, use PowerShell 7.4+ and OpenSSL with the
   [issuance helper](../scripts/Issue-ReportDeviceCertificate.ps1). Take the CN
   and URI from the approved inventory. The helper verifies proof of possession
   and the complete requested extension set. It retains the approval, request
   and issued certificate under `requests/<CSR SHA-256>/`. After an interruption,
   reconcile that record with `index.txt` and `newcerts/` before issuing again.
   Supply `-OpenSsl` with the approved executable path if needed.

```powershell
.\New-ReportDeviceRequest.ps1 -DeviceName $Name -DeviceUri $Uri -RuntimeAccount $Account -OutputPath .\station.req
.\Issue-ReportDeviceCertificate.ps1 -RequestPath .\station.req -ExpectedSha256 $WorkstationPin -DeviceName $Name -DeviceUri $Uri -CaDirectory $IssuerDirectory -OutputPath .\station.cer
```

3. On the station, match the DER file hashes (`Get-FileHash`) to the issuer's
   receipt. Verify the issued PEM using
   `openssl verify -trusted root.pem -untrusted issuer.pem issued.pem`.
   Match its DER fingerprint to `station.cer`. Install
   the verified issuer in LocalMachine `CA`. If the root is already trusted
   by LocalMachine, use `certreq -accept -machine station.cer`. A signer
   using an application-pinned root can instead associate the public leaf
   with its matching machine key using the following elevated commands.

```powershell
Import-Certificate -FilePath .\report-issuer.cer -CertStoreLocation Cert:\LocalMachine\CA
certutil -addstore My station.cer
$leaf = [Security.Cryptography.X509Certificates.X509Certificate2]::new((Resolve-Path .\station.cer).Path)
certutil -csp "Microsoft Software Key Storage Provider" -repairstore My $leaf.Thumbprint
```

4. Install the pinned public root and [machine signing policy](configuration.md#pdf-certification)
   in ProgramData. Restrict the directory and files to administrators and
   SYSTEM for writes, with read/traverse for the runtime SID. Enable the policy
   after provisioning the key. Export a Records PDF as the runtime account and
   verify its signer fingerprint in an independent verifier. Use the
   [trust deployment procedure](configuration.md#trust-on-windows-verification-workstations)
   on each verification workstation.
5. For renewal, repeat with a fresh request filename and key, the same approved
   URI and a later validity start. Keep the prior certificate through the test
   export. Verify the new signer and an older PDF before retiring the old
   signing credential. An issuer renewal under the same root needs its new
   public intermediate on the station. A root rollover requires an explicit
   anchor and verifier-trust deployment.

## Revocation and recovery

For a compromised device, disable signing or remove its access to the affected
credential immediately. The exporter's offline certificate selection does
not enforce revocation. Revoke the recorded serial on its issuing CA. For an
issuer compromise, revoke the issuer at the root. For a root compromise,
withdraw that trust anchor from signing and verification stations and establish
a new hierarchy. Keep old public records for investigating earlier reports.

```powershell
openssl ca -config ca.cnf -revoke "newcerts/$Serial.pem" -crl_reason keyCompromise
openssl ca -config ca.cnf -gencrl -crldays 30 -out current.crl.pem
openssl crl -in current.crl.pem -outform DER -out current.crl
```

Generate an initial CRL at both authorities. Refresh the issuer CRL before
30 days and the root CRL before 180 days (use `-crldays 180` at the root).
Redistribute after each revocation. Verify the issuer, signature, CRL number
and next update, then install the public CRLs in the verifier's Windows
`CA` store, for example `certutil -user -addstore CA current.crl`. For a
mandatory offline status check, supply both current signed CRLs to
`openssl verify -trusted root.pem -untrusted issuer.pem -CRLfile both-crls.pem -crl_check_all leaf.pem`.
Reader can validate certification through Windows while reporting revocation
as unavailable. B-B signing time comes from the signing computer.

After every issuance or revocation, take a consistent backup of each affected
authority. Include the encrypted PKCS#8 key, public chain, profiles, approvals,
issued certificates, index and attributes, next serial and CRL number, current
CRLs and recovery instructions. Use separate locally encrypted archives with
encrypted filenames, e.g. `7z a -t7z -mhe=on -p ..\issuer-backup.7z .` from private
staging. The owner retains the passwords separately and controls any offsite
copy of the ciphertext. Machine-bound key protection alone is insufficient
for a portable CA backup.

Rehearse extraction to a fresh offline directory. Match manifest hashes and CA
public keys, sign a challenge, then revoke a test leaf and verify its rejection
with a new CRL from the restored copy. Before resuming issuance, reconcile the
latest serials, revocations and CRL numbers against the independent inventory.
Keep a single authoritative writer. Re-enroll a lost workstation key with a new
CSR and revoke the lost credential.
