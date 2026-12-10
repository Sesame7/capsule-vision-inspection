"""Exercise the deployment script with private Windows registry and certificate stores."""

from contextlib import ExitStack
from os import environ
from pathlib import Path
from shutil import which
from subprocess import run

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, pkcs12
from tests.support.pdf_certificates import issue


@pytest.mark.parametrize("shell", ("powershell.exe", "pwsh.exe"))
def test_windows_report_trust(tmp_path: Path, shell: str) -> None:
    executable = which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not installed")
    with ExitStack() as keys:
        root = issue(keys, "Deployment fixture", usage="ca")
        rollover = issue(keys, "Deployment fixture", root, usage="ca")
        leaf = issue(keys, "Fixture workstation", root)
        (tmp_path / "root.cer").write_bytes(root.der)
        (tmp_path / "rollover.cer").write_bytes(rollover.der)
        (tmp_path / "leaf.cer").write_bytes(leaf.der)
        (tmp_path / "trailing.cer").write_bytes(root.der + b"extra content")
        public = x509.load_der_x509_certificate(root.der)
        pem = public.public_bytes(Encoding.PEM)
        (tmp_path / "ca.pem").write_bytes(pem)
        (tmp_path / "bundle.pem").write_bytes(pem + pem)
        (tmp_path / "container.pfx").write_bytes(
            pkcs12.serialize_key_and_certificates(
                None, None, None, [public], NoEncryption()
            )
        )
    fixture = Path(__file__).with_name("report_trust_fixture.ps1")
    script = fixture.parents[2] / "scripts" / "Install-ReportTrust.ps1"
    result = run(
        [
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(fixture),
            str(script),
            str(tmp_path),
        ],
        capture_output=True,
        # Let each PowerShell edition discover its own bundled modules.
        env={k: v for k, v in environ.items() if k.upper() != "PSMODULEPATH"},
        text=True,
        errors="replace",
        timeout=40,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
