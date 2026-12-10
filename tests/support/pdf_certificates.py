"""Disposable public certificates backed exclusively by ephemeral Windows CNG keys."""

import ctypes as c
import struct
from collections.abc import Generator, Iterable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import randbits
from typing import Literal, cast

from asn1crypto import algos, keys, x509  # pyright: ignore[reportMissingTypeStubs] -- test certificate DER construction.

from capsule_vision.application._windows_signing import sign_sha256

_DWORD = c.c_uint32
_HANDLE = c.c_size_t
_PTR = c.c_void_p
_cng = c.WinDLL("ncrypt", use_last_error=True)
_crypto = c.WinDLL("crypt32", use_last_error=True)
DEVICE_URI = "urn:capsule-vision:fixture:station-01"
DOCUMENT_EKU = "1.3.6.1.5.5.7.3.36"


def _native(
    dll: c.WinDLL, name: str, result: type[c.c_int32] | type[c.c_void_p], *args: object
):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    return fn


def _check(status: int) -> None:
    if status:
        raise OSError(f"Fixture CNG error 0x{status & 0xFFFFFFFF:08x}")


@contextmanager
def _key() -> Generator[int]:
    open_provider = _native(
        _cng,
        "NCryptOpenStorageProvider",
        c.c_int32,
        c.POINTER(_HANDLE),
        c.c_wchar_p,
        _DWORD,
    )
    create = _native(
        _cng,
        "NCryptCreatePersistedKey",
        c.c_int32,
        _HANDLE,
        c.POINTER(_HANDLE),
        c.c_wchar_p,
        c.c_wchar_p,
        _DWORD,
        _DWORD,
    )
    set_property = _native(
        _cng, "NCryptSetProperty", c.c_int32, _HANDLE, c.c_wchar_p, _PTR, _DWORD, _DWORD
    )
    finalize = _native(_cng, "NCryptFinalizeKey", c.c_int32, _HANDLE, _DWORD)
    release = _native(_cng, "NCryptFreeObject", c.c_int32, _HANDLE)
    provider, key = _HANDLE(), _HANDLE()
    with ExitStack() as owned:
        _check(
            open_provider(
                c.byref(provider), "Microsoft Software Key Storage Provider", 0
            )
        )
        owned.callback(release, provider)
        # A null key name creates an ephemeral key. Only its public components leave CNG.
        _check(create(provider, c.byref(key), "RSA", None, 0, 0))
        owned.callback(release, key)
        for name, value in (("Length", 2048), ("Export Policy", 0)):
            _check(set_property(key, name, c.byref(_DWORD(value)), 4, 0))
        _check(finalize(key, 0))
        yield key.value


def _public_key(key: int) -> keys.PublicKeyInfo:
    export = _native(
        _cng,
        "NCryptExportKey",
        c.c_int32,
        _HANDLE,
        _HANDLE,
        c.c_wchar_p,
        _PTR,
        _PTR,
        _DWORD,
        c.POINTER(_DWORD),
        _DWORD,
    )
    length = _DWORD()
    _check(export(key, 0, "RSAPUBLICBLOB", None, None, 0, c.byref(length), 0))
    blob = c.create_string_buffer(length.value)
    _check(export(key, 0, "RSAPUBLICBLOB", None, blob, len(blob), c.byref(length), 0))
    magic, bits, e, n, _, _ = struct.unpack_from("<6I", blob.raw)
    assert magic == 0x31415352 and bits == 2048
    pk = keys.RSAPublicKey(
        {
            "public_exponent": int.from_bytes(blob.raw[24 : 24 + e], "big"),
            "modulus": int.from_bytes(blob.raw[24 + e : 24 + e + n], "big"),
        }
    )
    return keys.PublicKeyInfo({"algorithm": {"algorithm": "rsa"}, "public_key": pk})


@dataclass(frozen=True)
class Certificate:
    asn1: x509.Certificate
    key: int

    @property
    def der(self) -> bytes:
        return cast(bytes, self.asn1.dump())


def issue(
    owned: ExitStack,
    label: str,
    issuer: Certificate | None = None,
    *,
    usage: Literal["ca", "device", "tsa", "other"] = "device",
    uri: str = DEVICE_URI,
    start_days: int = -1,
    end_days: int = 365,
    epoch: datetime | None = None,
) -> Certificate:
    key = owned.enter_context(_key())
    now = epoch or datetime.now(UTC)
    name = x509.Name.build({"common_name": label})  # pyright: ignore[reportUnknownMemberType] -- ASN.1 name builder.
    algorithm = algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa"})
    is_ca = usage == "ca"
    extensions: list[dict[str, object]] = [
        {
            "extn_id": "basic_constraints",
            "critical": True,
            "extn_value": x509.BasicConstraints({"ca": is_ca}),
        },
        {
            "extn_id": "key_usage",
            "critical": True,
            "extn_value": x509.KeyUsage(
                {"key_cert_sign", "crl_sign"}
                if is_ca
                else {"digital_signature", "non_repudiation"}
            ),
        },
    ]
    if not is_ca:
        eku = {"device": DOCUMENT_EKU, "tsa": "time_stamping", "other": "code_signing"}[
            usage
        ]
        extensions.append(
            {
                "extn_id": "extended_key_usage",
                "critical": True,
                "extn_value": x509.ExtKeyUsageSyntax([eku]),
            }
        )
        extensions.append(
            {
                "extn_id": "subject_alt_name",
                "extn_value": x509.GeneralNames(
                    [x509.GeneralName("uniform_resource_identifier", uri)]
                ),
            }
        )
    tbs = x509.TbsCertificate(
        {
            "version": "v3",
            "serial_number": randbits(120) or 1,
            "signature": algorithm,
            "issuer": issuer.asn1.subject if issuer else name,  # pyright: ignore[reportUnknownMemberType] -- parsed ASN.1 Name.
            "subject": name,
            "validity": {
                "not_before": x509.Time("utc_time", now + timedelta(days=start_days)),
                "not_after": x509.Time("utc_time", now + timedelta(days=end_days)),
            },
            "subject_public_key_info": _public_key(key),
            "extensions": extensions,
        }
    )
    signature = sign_sha256(
        issuer.key if issuer else key, sha256(cast(bytes, tbs.dump())).digest()
    )
    return Certificate(
        x509.Certificate(
            {
                "tbs_certificate": tbs,
                "signature_algorithm": algorithm,
                "signature_value": signature,
            }
        ),
        key,
    )


class _KeyContext(c.Structure):
    _fields_ = [("size", _DWORD), ("key", _HANDLE), ("spec", _DWORD)]


@contextmanager
def memory_store(entries: Iterable[tuple[bytes, int | None]]) -> Generator[int]:
    """Use the real crypt32 store and key association without registering a certificate."""
    open_store = _native(
        _crypto, "CertOpenStore", _PTR, _PTR, _DWORD, _HANDLE, _DWORD, _PTR
    )
    close = _native(_crypto, "CertCloseStore", c.c_int32, _PTR, _DWORD)
    add = _native(
        _crypto,
        "CertAddEncodedCertificateToStore",
        c.c_int32,
        _PTR,
        _DWORD,
        _PTR,
        _DWORD,
        _DWORD,
        c.POINTER(_PTR),
    )
    set_property = _native(
        _crypto,
        "CertSetCertificateContextProperty",
        c.c_int32,
        _PTR,
        _DWORD,
        _DWORD,
        _PTR,
    )
    free = _native(_crypto, "CertFreeCertificateContext", c.c_int32, _PTR)
    store: int = open_store(2, 0, 0, 0, None)  # CERT_STORE_PROV_MEMORY
    if not store:
        raise c.WinError(c.get_last_error())
    try:
        for der, key in entries:
            ctx = _PTR()
            if not add(store, 1, der, len(der), 4, c.byref(ctx)):
                raise c.WinError(c.get_last_error())
            try:
                if key is not None:
                    association = _KeyContext(c.sizeof(_KeyContext), key, 0xFFFFFFFF)
                    # The fixture owns the ephemeral key through the surrounding ExitStack.
                    if not set_property(ctx, 5, 1, c.byref(association)):
                        raise c.WinError(c.get_last_error())
            finally:
                free(ctx)
        yield store
    finally:
        close(store, 0)
