"""A pinned CSR still needs a separate device identity and extension approval."""

import ctypes
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from shutil import copyfile, which
from subprocess import run
from tempfile import TemporaryDirectory

import pytest
import report_enrollment as enrollment
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from report_certificate_manager import Manager
from tests.support.qt import delete_widget


def issuer_shell() -> str:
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
    return shell


@pytest.mark.parametrize("already_admin", [True, False])
def test_workstation_helper_status_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already_admin: bool
) -> None:
    scripts = tmp_path / "Enrollment tools"
    scripts.mkdir()
    monkeypatch.setenv("PSModulePath", str(tmp_path / "Caller-only modules"))
    (scripts / "Set-ReportWorkstation.ps1").write_text(
        r"""
param($Action, [ValidateSet('Station 07', 'Report station')]$DeviceName, $DeviceUri, $RuntimeAccount)
if ($env:PSModulePath -like '*Caller-only modules*') { exit 97 }
$null = Get-Acl -LiteralPath $PSScriptRoot -ErrorAction Stop
if ($Action -cne "Request" -or $RuntimeAccount -cne "FIELD\测试") { exit 99 }
if ($DeviceName -ceq "Station 07") {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Out.WriteLine('unrelated standard output')
    [Console]::Error.WriteLine('Recorded request mismatch · 请求不符')
    exit 13
}
exit 0
""",
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(enrollment, "SCRIPTS", scripts)
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: already_admin)
    # Run the real Windows relay under the test token, without requesting UAC.
    # For an already elevated caller, even entering that relay fails the test.
    broker = (
        "exit 98"
        if already_admin
        else enrollment.RUN_AS_WORKSTATION.replace("-Verb RunAs ", "")
    )
    monkeypatch.setattr(enrollment, "RUN_AS_WORKSTATION", broker)
    account, uri = r"FIELD\测试", "urn:example:report:station-07"
    with pytest.raises(ValueError, match="code 13") as caught:
        enrollment.workstation_request("Station 07", uri, account)
    assert "Recorded request mismatch · 请求不符" in str(caught.value)
    assert "unrelated standard output" not in str(caught.value)
    with pytest.raises(ValueError, match="code 1[.]") as binding:
        enrollment.workstation_request("Unknown station", uri, account)
    assert "Unknown station" in str(binding.value)
    builder, key = device_request()
    csr = builder.sign(key, hashes.SHA256())
    monkeypatch.setattr(
        enrollment, "policy_path", lambda: tmp_path / "pdf-signing.json"
    )
    retained = enrollment.request_path(uri)
    retained.parent.mkdir()
    retained.write_bytes(csr.public_bytes(Encoding.PEM))
    assert enrollment.workstation_request("Report station", uri, account).csr == csr


def test_workstation_cancelled_elevation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    monkeypatch.setattr(
        enrollment,
        "RUN_AS_WORKSTATION",
        "function Start-Process { throw [ComponentModel.Win32Exception]::new(1223) }\n"
        + enrollment.RUN_AS_WORKSTATION,
    )
    with pytest.raises(ValueError, match="code 1223.*elevation was cancelled"):
        enrollment.workstation_request("Station", "urn:test:station", "Station\\Test")


def device_request() -> tuple[x509.CertificateSigningRequestBuilder, rsa.RSAPrivateKey]:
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
    return request, key


def test_issuer_rejects_unapproved_requests_before_touching_ca(tmp_path: Path) -> None:
    shell = issuer_shell()
    request, key = device_request()
    name, uri = "Report station", "urn:example:report:station-07"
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


def authority(
    name: str,
    key: rsa.RSAPrivateKey,
    parent: x509.Certificate | None = None,
    signing_key: rsa.RSAPrivateKey | None = None,
) -> x509.Certificate:
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(parent.subject if parent else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30 if parent else 60))
        .add_extension(x509.BasicConstraints(True, 0 if parent else 1), True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            True,
        )
        .add_extension(x509.ExtendedKeyUsage([enrollment.DOCUMENT]), False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .sign(signing_key or key, hashes.SHA256())
    )


def test_clipboard_enrollment_and_interrupted_issuance(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = issuer_shell()
    openssl = enrollment.locate_openssl()
    if not openssl:
        pytest.skip("The offline issuer requires OpenSSL")
    builder, device = device_request()
    csr = enrollment.parse_request(
        builder.sign(device, hashes.SHA256()).public_bytes(Encoding.PEM).decode()
    )
    root_key, issuer_key = (rsa.generate_private_key(65537, 4096) for _ in range(2))
    root = authority("Fixture root", root_key)
    issuer = authority("Fixture issuer", issuer_key, root, root_key)
    root_pin = enrollment.fingerprint(root)
    monkeypatch.setattr(enrollment, "configured_device", lambda: None)
    with TemporaryDirectory() as temp, ThreadPoolExecutor(1) as worker:
        ca = Path(temp)
        for sub in ("private", "requests", "newcerts"):
            (ca / sub).mkdir()
        copyfile(enrollment.SCRIPTS / "report-ca.cnf", ca / "ca.cnf")
        root_file = ca / "root.pem"
        root_file.write_bytes(root.public_bytes(Encoding.PEM))
        (ca / "ca.pem").write_bytes(issuer.public_bytes(Encoding.PEM))
        index, serial = ca / "index.txt", ca / "serial"
        index.write_bytes(b"")
        serial.write_bytes(b"1000\n")
        secret = token_hex(32).encode("ascii")
        (ca / "private/ca.p8").write_bytes(
            issuer_key.private_bytes(
                Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(secret),
            )
        )
        # An unavailable DPAPI credential interrupts this approved request before signing.
        with pytest.raises(ValueError):
            enrollment.issue(csr, ca, root_file, openssl)
        receipt = ca / "requests" / csr.pin
        assert (receipt / "approval.json").is_file() and not index.read_bytes()
        (receipt / "issued.pem").touch()
        protect = (
            "$m=[IO.MemoryStream]::new();[Console]::OpenStandardInput().CopyTo($m);"
            "$b=[Security.Cryptography.ProtectedData]::Protect($m.ToArray(),$null,'CurrentUser');"
            "[Console]::OpenStandardOutput().Write($b)"
        )
        wrapped = run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", protect],
            input=secret,
            capture_output=True,
            check=True,
            timeout=15,
        )
        credential = ca / "private/access.dpapi"
        credential.write_bytes(wrapped.stdout)
        package = enrollment.issue(csr, ca, root_file, openssl)
        assert package.leaf.public_key() == device.public_key()
        state = (index.read_bytes(), serial.read_bytes())
        assert len(state[0].splitlines()) == 1 and int(state[1], 16) == 0x1001
        # Simulate loss of public output after the database transaction committed.
        (receipt / "issued.pem").unlink()
        credential.unlink()
        assert enrollment.issue(csr, ca, root_file, openssl).pem == package.pem
        assert (receipt / "issued.pem").is_file() and state == (
            index.read_bytes(),
            serial.read_bytes(),
        )
        with pytest.raises(ValueError, match="approved root"):
            enrollment.parse_package(package.pem, "FF" * 32)
        with pytest.raises(ValueError):
            enrollment.parse_package(package.pem + csr.pem, root_pin)

        window = Manager(
            worker, QSettings(str(ca / "test.ini"), QSettings.Format.IniFormat), "en"
        )
        try:
            qapp.clipboard().setText(csr.pem)
            window.paste_request()
            assert window.request == csr and not window.issue_button.isEnabled()
            window.confirm.click()
            assert window.issue_button.isEnabled()
            qapp.clipboard().setText(package.pem)
            window.paste_request()
            assert window.request is None and not window.issue_button.isEnabled()
            window.pin.setText(root_pin)
            window.paste_package()
            assert window.install_button.isEnabled() and window.uri.text() == csr.uri
            window.uri.setText("urn:other")
            window.paste_package()
            assert not window.install_button.isEnabled()
        finally:
            qapp.clipboard().clear()
            window.close()
            delete_widget(window)
        index.write_bytes(state[0].replace(b"V\t", b"R\t", 1))
        with pytest.raises(ValueError, match="retired"):
            enrollment.issue(csr, ca, root_file, openssl)
        assert serial.read_bytes() == state[1]
