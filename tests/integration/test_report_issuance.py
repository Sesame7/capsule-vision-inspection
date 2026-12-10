"""A pinned CSR still needs a separate device identity and extension approval."""

from hashlib import sha256
from pathlib import Path
from shutil import which
from subprocess import run

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding


def test_issuer_rejects_unapproved_requests_before_touching_ca(tmp_path: Path) -> None:
    shell = which("pwsh")
    if (
        shell is None
        or run(
            [
                shell,
                "-NoProfile",
                "-Command",
                "exit [int]($PSVersionTable.PSVersion -lt [version]'7.4')",
            ],
            timeout=10,
            check=False,
        ).returncode
    ):
        pytest.skip("The offline issuer requires PowerShell 7.4+")
    uri = "urn:example:report:station-07"
    name = "Report station"
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)]))
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]), False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.ObjectIdentifier("1.3.6.1.5.5.7.3.36")]), False
        )
    )
    extra = request.add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
    public = request.sign(key, hashes.SHA256()).public_bytes(Encoding.DER)
    privileged = extra.sign(key, hashes.SHA256()).public_bytes(Encoding.DER)
    ca = tmp_path / "issuer"
    ca.mkdir()
    csr = tmp_path / "request.der"
    output = tmp_path / "issued.cer"
    script = Path(__file__).parents[2] / "scripts" / "Issue-ReportDeviceCertificate.ps1"
    for content, pin, identity, message in (
        (public, "00" * 32, uri, "fingerprint differs"),
        (
            public,
            sha256(public).hexdigest(),
            uri + "-other",
            "extension 2.5.29.17 differs",
        ),
        (
            privileged,
            sha256(privileged).hexdigest(),
            uri,
            "Unexpected CSR extension count",
        ),
    ):
        csr.write_bytes(content)
        result = run(
            [
                shell,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(script),
                "-RequestPath",
                str(csr),
                "-ExpectedSha256",
                pin,
                "-DeviceName",
                name,
                "-DeviceUri",
                identity,
                "-CaDirectory",
                str(ca),
                "-OutputPath",
                str(output),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            check=False,
        )
        assert result.returncode != 0 and message in result.stderr
        assert not output.exists() and not list(ca.iterdir())
