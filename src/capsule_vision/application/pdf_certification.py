"""PAdES device certification on the existing export worker."""

import asyncio
from collections.abc import Iterable
from concurrent.futures import CancelledError
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from math import ceil
from pathlib import Path
from threading import Event
from typing import cast

import aiohttp
from asn1crypto import tsp, x509  # pyright: ignore[reportMissingTypeStubs] -- DER codec has no published stubs.
from cryptography import x509 as public
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID
from pyhanko.pdf_utils.generic import DictionaryObject
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import fields, signers
from pyhanko.sign.timestamps import TimeStamper
from pyhanko.sign.validation import async_validate_pdf_signature
from pyhanko.sign.validation.settings import KeyUsageConstraints
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import CertificateValidator, ValidationContext
from pyhanko_certvalidator.errors import PathError, ValidationError
from pyhanko_certvalidator.path import ValidationPath
from pyhanko_certvalidator.registry import SimpleCertificateStore

from capsule_vision.configuration.pdf_signing import PdfSigning

from . import _windows_signing as windows

DOCUMENT_SIGNING = "1.3.6.1.5.5.7.3.36"
_FIELD = "DeviceCertification"


def _certificate(der: bytes) -> x509.Certificate:
    return cast(x509.Certificate, x509.Certificate.load(der, strict=True))  # pyright: ignore[reportUnknownMemberType] -- DER loader returns the concrete class.


def _der(cert: x509.Certificate) -> bytes:
    return cast(bytes, cert.dump())


def _anchor(path: Path, now: datetime) -> x509.Certificate:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Signing trust anchors must be local public certificate files")
    data = path.read_bytes()
    if data.lstrip().startswith(b"-----BEGIN"):
        (cert,) = public.load_pem_x509_certificates(data)
    else:
        cert = public.load_der_x509_certificate(data)
    if (
        not cert.extensions.get_extension_for_class(public.BasicConstraints).value.ca
        or not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc
    ):
        raise ValueError("The configured trust anchor is not a currently valid CA")
    return _certificate(cert.public_bytes(Encoding.DER))


def _trust(root: x509.Certificate) -> ValidationContext:
    # Only this explicitly supplied root. No AIA, CRL or OCSP network retrieval.
    return ValidationContext(
        trust_roots=[root], allow_fetching=False, revocation_mode="soft-fail"
    )


def _path_expiry(path: ValidationPath, purpose: str) -> datetime | None:
    chain = [
        public.load_der_x509_certificate(_der(cert))
        for cert in path.iter_certs(include_root=True)
    ]
    for issuer in chain[:-1]:
        try:
            purposes = issuer.extensions.get_extension_for_class(
                public.ExtendedKeyUsage
            ).value
        except public.ExtensionNotFound:
            continue
        if (
            public.ObjectIdentifier(purpose) not in purposes
            and ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE not in purposes
        ):
            return None
    return min(cert.not_valid_after_utc for cert in chain)


@dataclass(frozen=True, slots=True)
class _Device:
    certificate: x509.Certificate
    intermediates: tuple[x509.Certificate, ...]
    context: int
    key_bytes: int
    start: datetime


async def _select(
    personal: dict[bytes, int],
    issuers: Iterable[bytes],
    root: x509.Certificate,
    uri: str,
    now: datetime,
) -> _Device:
    intermediate = tuple(_certificate(der) for der in issuers)
    eligible: list[_Device] = []
    for der, context in personal.items():
        cert = public.load_der_x509_certificate(der)
        if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
            continue
        try:
            names = cert.extensions.get_extension_for_class(
                public.SubjectAlternativeName
            ).value
            eku = cert.extensions.get_extension_for_class(public.ExtendedKeyUsage).value
            ku = cert.extensions.get_extension_for_class(public.KeyUsage).value
        except public.ExtensionNotFound:
            continue
        if (
            uri not in names.get_values_for_type(public.UniformResourceIdentifier)
            or public.ObjectIdentifier(DOCUMENT_SIGNING) not in eku
            or not ku.digital_signature
        ):
            continue
        try:
            if cert.extensions.get_extension_for_class(
                public.BasicConstraints
            ).value.ca:
                continue
        except public.ExtensionNotFound:
            pass  # An end entity may omit Basic Constraints.
        key = cert.public_key()
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            continue
        leaf = _certificate(der)
        validator = CertificateValidator(leaf, intermediate, _trust(root))
        try:
            path: ValidationPath = await validator.async_validate_usage(  # pyright: ignore[reportUnknownMemberType] -- upstream takes sets of usage strings.
                {"digital_signature"}, {DOCUMENT_SIGNING}
            )
        except PathError, ValidationError:
            continue
        if _path_expiry(path, DOCUMENT_SIGNING) is None:
            continue
        chain = tuple(c for c in path.iter_certs(include_root=False) if _der(c) != der)
        eligible.append(
            _Device(
                leaf,
                chain,
                context,
                ceil(key.key_size / 8),
                cert.not_valid_before_utc,
            )
        )
    if not eligible:
        raise ValueError(
            "No eligible device signing certificate under the configured CA"
        )
    eligible.sort(key=lambda c: c.start, reverse=True)
    if len(eligible) > 1 and eligible[0].start == eligible[1].start:
        raise ValueError("Ambiguous device certificate renewal dates")
    return eligible[0]


class _CngSigner(signers.Signer):
    def __init__(self, device: _Device, handle: int) -> None:
        registry = SimpleCertificateStore.from_certs(device.intermediates)  # pyright: ignore[reportUnknownMemberType] -- accepts an iterable of X.509 certificates.
        super().__init__(
            signing_cert=device.certificate, cert_registry=registry, embed_roots=False
        )
        self.handle = handle
        self.size = device.key_bytes

    async def async_sign_raw(
        self, data: bytes, digest_algorithm: str, dry_run: bool = False
    ) -> bytes:
        if digest_algorithm != "sha256":
            raise ValueError("Device signing requires SHA-256")
        return (
            bytes(self.size)
            if dry_run
            else windows.sign_sha256(self.handle, sha256(data).digest())
        )


class _Timestamp(TimeStamper):
    def __init__(self, url: str, cancel: Event):
        super().__init__(include_nonce=True)
        self.url = url
        self.cancel = cancel

    async def async_request_tsa_response(
        self, req: tsp.TimeStampReq
    ) -> tsp.TimeStampResp:
        if self.cancel.is_set():
            raise CancelledError()
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=5), auto_decompress=False
            ) as client,
            client.post(
                self.url,
                data=cast(bytes, req.dump()),
                headers={
                    "Content-Type": "application/timestamp-query",
                    "Accept": "application/timestamp-reply",
                },
                allow_redirects=False,
            ) as response,
        ):
            if (
                response.status != 200
                or response.content_type != "application/timestamp-reply"
            ):
                raise ValueError("Timestamp service rejected the request")
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if self.cancel.is_set():
                    raise CancelledError()
                if len(body) + len(chunk) > 1024 * 1024:
                    raise ValueError("Timestamp reply exceeds 1 MiB")
                body.extend(chunk)
            decoded = tsp.TimeStampResp.load(bytes(body), strict=True)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType] -- strict DER response decoder.
            return cast(tsp.TimeStampResp, decoded)


async def verify_certification(
    path: Path,
    device: x509.Certificate,
    root: x509.Certificate,
    tsa_root: x509.Certificate | None,
) -> datetime:
    with path.open("rb") as output:
        reader = PdfFileReader(output, strict=True)
        (signature,) = reader.embedded_signatures
        permissions = cast(object, reader.root["/Perms"])
        if (
            not isinstance(permissions, DictionaryObject)
            or signature.field_name != _FIELD
            or signature.sig_object["/SubFilter"] != "/ETSI.CAdES.detached"
            or signature.docmdp_level != fields.MDPPerm.NO_CHANGES
            or permissions.raw_get("/DocMDP") != signature.sig_field.raw_get("/V")
            or _der(signature.signer_cert) != _der(device)
        ):
            raise ValueError("Unexpected PDF certification signature")
        status = await async_validate_pdf_signature(
            signature,
            signer_validation_context=_trust(root),
            ts_validation_context=_trust(tsa_root) if tsa_root is not None else None,
            key_usage_settings=KeyUsageConstraints(
                key_usage={"digital_signature"}, extd_key_usage={DOCUMENT_SIGNING}
            ),
        )
        if (
            not (status.intact and status.valid and status.trusted)
            or status.validation_path is None
            or not status.docmdp_ok
            or status.coverage != SignatureCoverageLevel.ENTIRE_FILE
        ):
            raise ValueError(
                "PDF certification did not verify against the configured CA"
            )
        expiry = _path_expiry(status.validation_path, DOCUMENT_SIGNING)
        if expiry is None:
            raise ValueError("Issuing CA does not permit document signing")
        timestamp = status.timestamp_validity
        if tsa_root is not None:
            if (
                timestamp is None
                or not (timestamp.intact and timestamp.valid and timestamp.trusted)
                or timestamp.validation_path is None
                or timestamp.timestamp > datetime.now(UTC) + timedelta(seconds=60)
            ):
                raise ValueError(
                    "A valid timestamp from the configured TSA is required"
                )
            tsa_cert = public.load_der_x509_certificate(_der(timestamp.signing_cert))
            eku = tsa_cert.extensions.get_extension_for_class(public.ExtendedKeyUsage)
            tsa_usage = ExtendedKeyUsageOID.TIME_STAMPING
            tsa_expiry = _path_expiry(
                timestamp.validation_path, tsa_usage.dotted_string
            )
            if not eku.critical or list(eku.value) != [tsa_usage] or tsa_expiry is None:
                raise ValueError("A dedicated time-stamping certificate is required")
            expiry = min(expiry, tsa_expiry)
        elif timestamp is not None:
            raise ValueError("Unexpected timestamp on a baseline signature")
        if not status.bottom_line:
            raise ValueError("PDF signature validation failed")
        if expiry < datetime.now(UTC):
            raise ValueError("A certificate expired before PDF verification completed")
        return expiry


async def _certify(
    source: Path, destination: Path, config: PdfSigning, cancel: Event
) -> date | None:
    now = datetime.now(UTC)
    root = _anchor(config.trust_anchor, now)
    tsa = config.timestamp
    tsa_root = _anchor(tsa.trust_anchor, now) if tsa else None
    with (
        windows.machine_store("MY") as my,
        windows.certificates(my) as personal,
        windows.machine_store("CA") as ca,
        windows.certificates(ca) as intermediates,
    ):
        device = await _select(personal, intermediates, root, config.device_uri, now)
        if cancel.is_set():
            raise CancelledError()
        with (
            windows.signing_key(device.context) as key,
            source.open("rb") as plain,
            destination.open("wb") as signed,
        ):
            meta = signers.PdfSignatureMetadata(
                field_name=_FIELD,
                md_algorithm="sha256",
                certify=True,
                docmdp_permissions=fields.MDPPerm.NO_CHANGES,
                subfilter=fields.SigSeedSubFilter.PADES,
            )
            signer = signers.PdfSigner(
                meta,
                _CngSigner(device, key),
                timestamper=_Timestamp(tsa.url, cancel) if tsa else None,
            )
            await signer.async_sign_pdf(IncrementalPdfFileWriter(plain), output=signed)  # pyright: ignore[reportUnknownMemberType] -- pyHanko accepts a binary output stream.
    if cancel.is_set():
        raise CancelledError()
    expires = await verify_certification(
        destination, device.certificate, root, tsa_root
    )
    return (
        expires.date() if expires - datetime.now(UTC) <= timedelta(days=180) else None
    )


def certify_report(
    source: Path, destination: Path, config: PdfSigning, cancel: Event
) -> date | None:
    return asyncio.run(_certify(source, destination, config, cancel))
