# Provision report certificates

## Prepare the authorities

Use distinct production identities and owner-controlled keys in a controlled
offline environment. Keep the root offline except for issuer and root CRL work.
Give the issuer separate custody and records. Distribute only public certificates
and signed CRLs.

| Certificate | RSA / SHA-256 profile | Maximum validity |
| --- | --- | --- |
| Root | 4096 bits, CA path length 1, certificate and CRL signing | 25 years |
| Document issuing CA | 4096 bits, CA path length 0, certificate and CRL signing | 15 years |
| Workstation | 3072 bits, non-exportable machine key, digital signature, one approved URI SAN | 10 years |

Require document-signing EKU throughout and cap child validity at issuer expiry.
Record UTC validity, serials and SHA-256 of DER certificates. Inventory each
device’s stable URI, name and actual Windows runtime account.

For each OpenSSL 4 authority use a new owner-only directory outside source
checkouts and cloud sync. Copy [the profile](../scripts/report-ca.cnf) as
`ca.cnf`. Create `private/`, `requests/`, `newcerts/` and empty `index.txt`.
Initialize single-line ASCII `serial` with `openssl rand -hex 16` and `crlnumber`
with `1000`. Run one writer. Enter key passwords only at the local prompt.

```powershell
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -aes-256-cbc -out private/ca.p8
# In the root directory. Supply UTC end dates as yyyyMMddHHmmssZ.
openssl req -new -x509 -sha256 -config ca.cnf -extensions root_ca -key private/ca.p8 -subj "/CN=$RootName" -not_after $RootEnd -out ca.pem
# In the issuer directory, after generating its own key.
openssl req -new -sha256 -config ca.cnf -reqexts issuing_request -key private/ca.p8 -subj "/CN=$IssuerName" -out issuer.req
```

At the root compare the issuer CSR’s DER fingerprint with the custodian’s copy.
Run `openssl req -in issuer.req -verify -text -noout`. Require the inventoried
CN, RSA key, SHA-256 signature and exactly the three `issuing_request` extensions.
Sign under `issuing_ca` and return `issuer.pem` as the issuer’s `ca.pem`.

```powershell
openssl ca -config ca.cnf -extensions issuing_ca -in issuer.req -enddate $IssuerEnd -notext -out issuer.pem
openssl verify -trusted ca.pem issuer.pem
openssl x509 -in ca.pem -outform DER -out report-root.cer
openssl x509 -in issuer.pem -outform DER -out report-issuer.cer
```

## Enroll and renew a workstation

Start [Report Certificate Manager](../scripts/report_certificate_manager.py)
in each checkout.

```powershell
uv run --no-sync python scripts/report_certificate_manager.py
```

1. **Workstation** — Enter device name, stable URI and runtime account.
   **Generate and copy request** reuses any recorded non-exportable key.
   Send the public request. Confirm its displayed SHA-256 independently.
   Administrators run the helper directly. Others approve elevation. On failure
   check the status for exit code and Windows error.
2. **Issuer** — As CA owner select the issuing directory, public root and local
   OpenSSL. **Paste device request**, check name and URI against inventory and
   compare the workstation fingerprint. Confirm **Issue and copy package**.
   Return the entire public text. PowerShell 7.4+ unlocks the issuer via
   `private/access.dpapi`. Retrying the approved request retrieves the same
   certificate. Conflicting index, archive or approval records stop issuance.
3. **Workstation** — On the machine holding the key, enter IT’s independently
   supplied root SHA-256. **Paste certificate package**, then **Install and
   enable PDF signing**. The Manager verifies the chain and key association,
   installs leaf and intermediate and enables the [policy](configuration.md#pdf-certification).
   Export a Records PDF as the runtime account and check the signer fingerprint.
   [Windows and Acrobat verification](configuration.md#trust-on-windows-verification-workstations)

For renewal use the [request helper](../scripts/New-ReportDeviceRequest.ps1)
with a fresh output filename and the same name and URI. Paste the new CSR in
Issuer. Require a later validity start. Install as above and keep the old
credential through the test export. The [issuance helper](../scripts/Issue-ReportDeviceCertificate.ps1)
also supports a local OpenSSL password prompt for manual unlock.

## Revocation and recovery

Offline selection does not enforce revocation. Immediately disable signing or
remove access to a compromised key. Revoke the device serial at its issuer,
or a compromised issuer at the root. For root compromise withdraw trust at
signers and verifiers and replace the hierarchy. Retain historical public records.

```powershell
openssl ca -config ca.cnf -revoke "newcerts/$Serial.pem" -crl_reason keyCompromise
openssl ca -config ca.cnf -gencrl -crldays 30 -out current.crl.pem
openssl crl -in current.crl.pem -outform DER -out current.crl
```

Initialize both CRLs. Refresh before 30 days for the issuer and 180 for the root
(`-crldays 180`). Redistribute after revocations. Verify issuer, signature, CRL
number and next update. Install public CRLs in the verifier’s Windows `CA` store
with `certutil -user -addstore CA current.crl`. Reader may show unavailable
revocation status. For mandatory offline checks use both current signed CRLs
with `openssl verify -trusted root.pem -untrusted issuer.pem -CRLfile both-crls.pem -crl_check_all leaf.pem`.

After issuance or revocation, back up each affected CA consistently. Include
encrypted PKCS#8 key, chain, profiles, approvals, issued certificates, index
and attributes, next serial and CRL number, current CRLs and recovery steps.
From private staging create separate encrypted archives with hidden filenames,
e.g. `7z a -t7z -mhe=on -p ..\issuer-backup.7z .`. The owner holds portable
passwords separately and controls offsite ciphertext. DPAPI alone is machine-bound.

Rehearse in a fresh offline directory. Verify manifest hashes and CA public
keys, sign a challenge, revoke a test leaf on the restored copy and confirm
rejection with its new CRL. Reconcile serials, revocations and CRL numbers
against independent inventory before resuming a single writer. Revoke a lost
workstation credential and re-enroll with a new CSR.
