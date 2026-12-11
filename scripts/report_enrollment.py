"""Public clipboard formats and offline operations for the standalone certificate manager."""

import base64
import ctypes
import getpass
import json
import mmap
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtensionOID, NameOID, SignatureAlgorithmOID

from capsule_vision.configuration.pdf_signing import load_pdf_signing, policy_path

SCRIPTS = Path(__file__).resolve().parent
DOCUMENT = x509.ObjectIdentifier("1.3.6.1.5.5.7.3.36")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
URI = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:[A-Za-z0-9:./_~-]+")
CERT_BLOCK = (
    r"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----"
)
SIGNING = x509.KeyUsage(True, False, False, False, False, False, False, False, False)


def fingerprint(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex().upper()


def approved_pin(text: str) -> str:
    pin = re.sub(r"[\s:-]", "", text).upper()
    if not re.fullmatch(r"[A-F0-9]{64}", pin):
        raise ValueError(
            "Enter the 64-digit root SHA-256 supplied independently by IT."
        )
    return pin


def identity(obj: x509.Certificate | x509.CertificateSigningRequest) -> tuple[str, str]:
    names = obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    san = obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    uris = san.get_values_for_type(x509.UniformResourceIdentifier)
    if len(names) != 1 or len(obj.subject) != 1 or len(uris) != 1 or len(san) != 1:
        raise ValueError("Expected one device name and one URI.")
    name = str(names[0].value)
    uri = uris[0]
    if not NAME.fullmatch(name) or name != name.strip() or not URI.fullmatch(uri):
        raise ValueError("The device identity does not match the report profile.")
    return name, uri


def signing_profile(obj: x509.Certificate | x509.CertificateSigningRequest) -> None:
    key = obj.public_key()
    usage = obj.extensions.get_extension_for_class(x509.KeyUsage)
    eku = obj.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    if (
        not isinstance(key, rsa.RSAPublicKey)
        or key.key_size < 3072
        or obj.signature_algorithm_oid != SignatureAlgorithmOID.RSA_WITH_SHA256
        or usage.value != SIGNING
        or not usage.critical
        or list(eku.value) != [DOCUMENT]
    ):
        raise ValueError("Expected a SHA-256 RSA document-signing credential.")


@dataclass(frozen=True)
class DeviceRequest:
    csr: x509.CertificateSigningRequest
    name: str
    uri: str
    pin: str

    @property
    def pem(self) -> str:
        return self.csr.public_bytes(serialization.Encoding.PEM).decode("ascii")


def parse_request(text: str) -> DeviceRequest:
    if len(text) > 65536:
        raise ValueError("The public request is too large.")
    text = text.strip().replace("NEW CERTIFICATE REQUEST", "CERTIFICATE REQUEST")
    if not re.fullmatch(
        r"-----BEGIN CERTIFICATE REQUEST-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE REQUEST-----",
        text,
    ):
        raise ValueError("Copy one public PEM device request.")
    try:
        csr = x509.load_pem_x509_csr(text.encode("ascii"))
        if not csr.is_signature_valid or len(csr.extensions) != 3:
            raise ValueError
        name, uri = identity(csr)
        signing_profile(csr)
        if [a.oid.dotted_string for a in csr.attributes] != ["1.2.840.113549.1.9.14"]:
            raise ValueError
        if any(e.critical for e in csr.extensions if e.oid != ExtensionOID.KEY_USAGE):
            raise ValueError
    except (
        ValueError,
        UnsupportedAlgorithm,
        x509.ExtensionNotFound,
        x509.DuplicateExtension,
    ) as exc:
        raise ValueError(
            "The request signature, identity or extensions are invalid."
        ) from exc
    pin = sha256(csr.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    return DeviceRequest(csr, name, uri, pin)


def read_cert(path: Path) -> x509.Certificate:
    raw = path.read_bytes()
    if raw.startswith(b"-----BEGIN CERTIFICATE-----"):
        return x509.load_pem_x509_certificate(raw)
    return x509.load_der_x509_certificate(raw)


def verify_authorities(issuer: x509.Certificate, root: x509.Certificate) -> None:
    now = datetime.now(UTC)
    try:
        root.verify_directly_issued_by(root)
        issuer.verify_directly_issued_by(root)
    except (InvalidSignature, ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError(
            "The issuing CA and root signatures do not form the configured chain."
        ) from exc
    if issuer.subject == root.subject:
        raise ValueError("Select the separate issuing CA and its root.")
    for cert, depth in ((issuer, 0), (root, 1)):
        constraints = cert.extensions.get_extension_for_class(x509.BasicConstraints)
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        key = cert.public_key()
        if (
            not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc
            or not constraints.critical
            or not constraints.value.ca
            or constraints.value.path_length != depth
            or not usage.key_cert_sign
            or not usage.crl_sign
            or list(eku) != [DOCUMENT]
            or not isinstance(key, rsa.RSAPublicKey)
            or key.key_size < 4096
            or cert.signature_algorithm_oid != SignatureAlgorithmOID.RSA_WITH_SHA256
            or any(
                e.critical
                and e.oid
                not in (
                    ExtensionOID.BASIC_CONSTRAINTS,
                    ExtensionOID.KEY_USAGE,
                    ExtensionOID.EXTENDED_KEY_USAGE,
                )
                for e in cert.extensions
            )
        ):
            raise ValueError(
                "The selected authorities do not satisfy the report CA profile."
            )


@dataclass(frozen=True)
class Package:
    leaf: x509.Certificate
    issuer: x509.Certificate
    root: x509.Certificate

    @property
    def pem(self) -> str:
        return b"".join(
            c.public_bytes(serialization.Encoding.PEM)
            for c in (self.leaf, self.issuer, self.root)
        ).decode("ascii")


def parse_package(text: str, root_pin: str) -> Package:
    pin = approved_pin(root_pin)
    if len(text) > 65536 or not re.fullmatch(rf"(?:\s*{CERT_BLOCK}){{3}}\s*", text):
        raise ValueError(
            "Copy the complete public package (device, issuing CA and root)."
        )
    try:
        leaf, issuer, root = x509.load_pem_x509_certificates(text.encode("ascii"))
        if fingerprint(root) != pin:
            raise ValueError(
                "The package root differs from the independently approved root."
            )
        verify_authorities(issuer, root)
        leaf.verify_directly_issued_by(issuer)
        identity(leaf)
        signing_profile(leaf)
        bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints)
        if (
            bc.value.ca
            or not bc.critical
            or not leaf.not_valid_before_utc
            <= datetime.now(UTC)
            <= leaf.not_valid_after_utc
            or leaf.not_valid_after_utc > issuer.not_valid_after_utc
            or any(
                e.critical
                and e.oid
                not in (ExtensionOID.BASIC_CONSTRAINTS, ExtensionOID.KEY_USAGE)
                for e in leaf.extensions
            )
        ):
            raise ValueError(
                "The device certificate is outside the report profile or validity period."
            )
    except (x509.DuplicateExtension, x509.ExtensionNotFound) as exc:
        raise ValueError(
            "The package is missing the required certificate profile."
        ) from exc
    except (InvalidSignature, UnsupportedAlgorithm) as exc:
        raise ValueError(
            "The public package contains an invalid certificate signature."
        ) from exc
    return Package(leaf, issuer, root)


def locate_openssl() -> str:
    programs = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    return next(
        (
            str(p)
            for p in (
                programs / "OpenSSL-Win64/bin/openssl.exe",
                programs / "Git/usr/bin/openssl.exe",
            )
            if p.is_file()
        ),
        shutil.which("openssl") or "",
    )


def _run(args: list[str], *, input_text: str | None = None) -> None:
    result = subprocess.run(
        args,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    if result.returncode:
        for line in result.stderr.splitlines():
            if line.startswith("REPORT: "):
                raise ValueError(line.removeprefix("REPORT: ")[:400])
        raise ValueError(
            "The operation did not complete. Check the approved paths, access and Windows elevation prompt."
        )


def issue(request: DeviceRequest, ca: Path, root_path: Path, openssl: str) -> Package:
    if any(
        not p.is_absolute() or p.drive.startswith("\\")
        for p in (ca, root_path, Path(openssl))
    ):
        raise ValueError("Choose local absolute paths for the authorities and OpenSSL.")
    issuer, root = read_cert(ca / "ca.pem"), read_cert(root_path)
    verify_authorities(issuer, root)
    shell = shutil.which("pwsh")
    if not shell or not Path(openssl).is_file():
        raise ValueError(
            "The issuer needs PowerShell 7.4+ and a local OpenSSL executable."
        )
    with TemporaryDirectory() as temp:
        csr, leaf = Path(temp, "request.pem"), Path(temp, "leaf.cer")
        csr.write_text(request.pem, encoding="ascii")
        parameters = dict(
            RequestPath=str(csr),
            ExpectedSha256=request.pin,
            DeviceName=request.name,
            DeviceUri=request.uri,
            CaDirectory=str(ca),
            OutputPath=str(leaf),
            OpenSsl=openssl,
            UseProtectedCredential=True,
        )
        wrapper = (
            "$ErrorActionPreference='Stop';try{$job=[Console]::In.ReadToEnd()|ConvertFrom-Json -AsHashtable;"
            "$params=$job.parameters;& $job.script @params|Out-Null}catch{"
            "[Console]::Error.WriteLine('REPORT: '+$_.Exception.Message);exit 1}"
        )
        _run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", wrapper],
            input_text=json.dumps(
                {
                    "script": str(SCRIPTS / "Issue-ReportDeviceCertificate.ps1"),
                    "parameters": parameters,
                }
            ),
        )
        package = parse_package(
            Package(read_cert(leaf), issuer, root).pem, fingerprint(root)
        )
    if (
        identity(package.leaf) != (request.name, request.uri)
        or package.leaf.public_key() != request.csr.public_key()
    ):
        raise ValueError("The issued credential differs from the approved request.")
    return package


def runtime_account() -> str:
    return os.environ.get("USERDOMAIN", ".") + "\\" + getpass.getuser()


def configured_device() -> tuple[str, str, str] | None:
    import ssl

    policy = load_pdf_signing(policy_path())
    if policy is None:
        return None
    names: set[str] = set()
    for der, encoding, _trust in ssl.enum_certificates("MY"):
        if encoding != "x509_asn":
            continue
        try:
            name, uri = identity(x509.load_der_x509_certificate(der))
        except ValueError, x509.ExtensionNotFound, x509.DuplicateExtension:
            continue
        if uri == policy.device_uri:
            names.add(name)
    return (
        names.pop() if len(names) == 1 else "",
        policy.device_uri,
        fingerprint(read_cert(policy.trust_anchor)),
    )


def request_path(uri: str) -> Path:
    return (
        policy_path().parent
        / "report-requests"
        / (sha256(uri.encode("ascii")).hexdigest() + ".current.req")
    )


# ShellExecute's RunAs cannot redirect stderr. The elevated relay runs exactly the
# same -File command and returns its stderr through a short-lived, pagefile-backed
# mapping. It never opens a caller-supplied output file with administrator rights.
_CAPTURE_WORKSTATION = r"""
$ErrorActionPreference = 'Stop'
$code = 1
try {
    $arguments = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('ARGS'))
    $start = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'powershell.exe'), $arguments)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    $err = [IO.MemoryStream]::new()
    $child.StandardError.BaseStream.CopyTo($err)
    $child.WaitForExit()
    $code = $child.ExitCode
    $bytes = $err.ToArray()
} catch { $bytes = [Text.Encoding]::UTF8.GetBytes($_.Exception.Message) }
try {
    if ($code -and $bytes.Length) {
        $map = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting('CHANNEL', 'Write')
        $view = $map.CreateViewStream(0, 0, 'Write')
        $view.Write($bytes, 0, [Math]::Min($view.Length, $bytes.Length))
        $view.Dispose()
        $map.Dispose()
    }
} finally { exit $code }
"""

RUN_AS_WORKSTATION = r"""
$ErrorActionPreference = 'Stop'
try {
    $argsLine = [Console]::In.ReadToEnd()
    # UAC can use a different administrator's account to run the helper.
    $map = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting('CHANNEL', 'ReadPermissions,ChangePermissions')
    try {
        $admin = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
        $acl = $map.GetAccessControl()
        $acl.AddAccessRule([Security.AccessControl.AccessRule[IO.MemoryMappedFiles.MemoryMappedFileRights]]::new($admin, 'Write', 'Allow'))
        $map.SetAccessControl($acl)
    } finally { $map.Dispose() }
    $p = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $argsLine -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $p.ExitCode
} catch {
    $e = $_.Exception.GetBaseException()
    [Console]::Error.WriteLine($e.Message)
    if ($e -is [ComponentModel.Win32Exception]) { exit $e.NativeErrorCode }
    exit 1
}
"""


def _workstation(arguments: list[str]) -> None:
    shell = str(
        Path(os.environ["SystemRoot"], "System32/WindowsPowerShell/v1.0/powershell.exe")
    )
    # PowerShell 7 only cleans its module paths when it launches 5.1 directly.
    # Starting 5.1 through Python must let it build its own module search path.
    env = {key: val for key, val in os.environ.items() if key.upper() != "PSMODULEPATH"}
    options = ["-NoProfile", "-NonInteractive"]
    args = [*options, "-File", str(SCRIPTS / "Set-ReportWorkstation.ps1"), *arguments]
    if ctypes.windll.shell32.IsUserAnAdmin():
        result = subprocess.run(
            [shell, *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        stderr = result.stderr
    else:
        channel = "Local\\ReportEnrollment-" + uuid4().hex
        # The argument string is data for ProcessStartInfo, never PowerShell source.
        argv = base64.b64encode(subprocess.list2cmdline(args).encode("utf-8")).decode(
            "ascii"
        )
        relay = _CAPTURE_WORKSTATION.replace("CHANNEL", channel).replace("ARGS", argv)
        broker = RUN_AS_WORKSTATION.replace("CHANNEL", channel)
        with mmap.mmap(-1, 8192, tagname=channel) as diagnostic:
            result = subprocess.run(
                [shell, *options, "-Command", broker],
                env=env,
                input=subprocess.list2cmdline([*options, "-Command", relay]).encode(
                    "ascii"
                ),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
            stderr = diagnostic.read().rstrip(b"\0") or result.stderr
    if not result.returncode:
        return
    errors = {
        10: "Use the account that runs the application. Check its access to the machine key.",
        11: "This workstation has no matching non-exportable machine key. Install on the station that created the request.",
        12: "The existing signing policy, root or directory permissions conflict. The policy was preserved.",
        13: "The existing request or machine keys are ambiguous. Inspect the local enrollment before retrying.",
        14: "The public files differ from the verified package. Paste the package again.",
        15: "Windows could not complete enrollment. Check the local key, enrollment files and administrative permissions.",
        1223: "Windows elevation was cancelled. Approve the prompt to continue.",
    }
    try:
        detail = stderr.decode("utf-8-sig")
    except UnicodeDecodeError:
        detail = stderr.decode("oem", errors="replace")
    hint = errors.get(
        result.returncode,
        "Windows PowerShell could not run the enrollment helper."
        if detail.strip()
        else "Run the Manager from Administrator PowerShell to inspect the helper error.",
    )
    raise ValueError(
        f"Workstation enrollment exited with code {result.returncode}. {hint}\n{detail.strip()[:1200]}".rstrip()
    )


def workstation_request(name: str, uri: str, account: str) -> DeviceRequest:
    if (
        not NAME.fullmatch(name)
        or name != name.strip()
        or not URI.fullmatch(uri)
        or not account.strip()
    ):
        raise ValueError("Enter the approved device name, URI and runtime account.")
    _workstation(
        [
            "-Action",
            "Request",
            "-DeviceName",
            name,
            "-DeviceUri",
            uri,
            "-RuntimeAccount",
            account,
        ]
    )
    req = parse_request(request_path(uri).read_text(encoding="ascii"))
    if (req.name, req.uri) != (name, uri):
        raise ValueError("The local request differs from this device identity.")
    return req


def install(package: Package, root_pin: str, account: str) -> None:
    package = parse_package(package.pem, root_pin)
    name, uri = identity(package.leaf)
    with TemporaryDirectory() as temp:
        # Validate retained settings with the exporter's parser before enabling
        # them. The elevated installer checks this same policy under its lock.
        try:
            prior = policy_path().read_bytes()
        except FileNotFoundError:
            prior = None
        candidate = Path(temp, "pdf-signing.json")
        policy: object = json.loads(prior) if prior is not None else {}
        if not isinstance(policy, dict):
            raise ValueError("Invalid existing machine signing policy.")
        candidate.write_text(
            json.dumps(
                {
                    "trust_anchor": "root.cer",
                    "device_uri": uri,
                    **policy,
                    "enabled": True,
                }
            ),
            encoding="utf-8",
        )
        config = load_pdf_signing(candidate)
        if config is None or config.device_uri != uri:
            raise ValueError("The existing policy belongs to a different device.")
        args = [
            "-Action",
            "Install",
            "-DeviceName",
            name,
            "-DeviceUri",
            uri,
            "-RuntimeAccount",
            account,
            "-PackageDirectory",
            temp,
            "-PreviousPolicy",
            sha256(prior).hexdigest().upper() if prior is not None else "absent",
        ]
        for label, cert in (
            ("Device", package.leaf),
            ("Issuer", package.issuer),
            ("Root", package.root),
        ):
            Path(temp, label + ".cer").write_bytes(
                cert.public_bytes(serialization.Encoding.DER)
            )
            args += ["-" + label + "Pin", fingerprint(cert)]
        _workstation(args)
