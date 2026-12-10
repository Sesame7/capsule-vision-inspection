"""Read-only LocalMachine certificate enumeration and silent CNG RSA signing."""

import ctypes as c
from collections.abc import Generator
from contextlib import ExitStack, contextmanager

_DWORD = c.c_uint32
_HANDLE = c.c_size_t
_PTR = c.c_void_p
_crypt = c.WinDLL("crypt32", use_last_error=True)
_cng = c.WinDLL("ncrypt", use_last_error=True)


class _Context(c.Structure):
    _fields_ = [
        ("encoding", _DWORD),
        ("encoded", _PTR),
        ("length", _DWORD),
        ("info", _PTR),
        ("store", _PTR),
    ]
    encoded: int
    length: int


def _bind(
    dll: c.WinDLL, name: str, result: type[c.c_void_p] | type[c.c_int32], *args: object
):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


_open = _bind(_crypt, "CertOpenStore", _PTR, _PTR, _DWORD, _HANDLE, _DWORD, _PTR)
_close = _bind(_crypt, "CertCloseStore", c.c_int32, _PTR, _DWORD)
_enum = _bind(_crypt, "CertEnumCertificatesInStore", _PTR, _PTR, _PTR)
_duplicate = _bind(_crypt, "CertDuplicateCertificateContext", _PTR, _PTR)
_release = _bind(_crypt, "CertFreeCertificateContext", c.c_int32, _PTR)
_acquire = _bind(
    _crypt,
    "CryptAcquireCertificatePrivateKey",
    c.c_int32,
    _PTR,
    _DWORD,
    _PTR,
    c.POINTER(_HANDLE),
    c.POINTER(_DWORD),
    c.POINTER(c.c_int32),
)
_property = _bind(
    _cng,
    "NCryptGetProperty",
    c.c_int32,
    _HANDLE,
    c.c_wchar_p,
    _PTR,
    _DWORD,
    c.POINTER(_DWORD),
    _DWORD,
)
_sign = _bind(
    _cng,
    "NCryptSignHash",
    c.c_int32,
    _HANDLE,
    _PTR,
    _PTR,
    _DWORD,
    _PTR,
    _DWORD,
    c.POINTER(_DWORD),
    _DWORD,
)
_free = _bind(_cng, "NCryptFreeObject", c.c_int32, _HANDLE)


@contextmanager
def machine_store(name: str) -> Generator[int]:
    # CERT_STORE_PROV_SYSTEM_W, LOCAL_MACHINE | OPEN_EXISTING | READONLY.
    store: int = _open(10, 0, 0, 0x20000 | 0x4000 | 0x8000, c.c_wchar_p(name))
    if not store:
        raise c.WinError(c.get_last_error())
    try:
        yield store
    finally:
        _close(store, 0)


@contextmanager
def certificates(store: int) -> Generator[dict[bytes, int]]:
    with ExitStack() as owned:
        result: dict[bytes, int] = {}
        cursor: int | None = None
        try:
            while True:
                # CertEnum consumes the previous context, including on exhaustion.
                cursor = _enum(store, cursor)
                if not cursor:
                    if (
                        c.get_last_error() & 0xFFFFFFFF != 0x80092004
                    ):  # CRYPT_E_NOT_FOUND
                        raise c.WinError(c.get_last_error())
                    break
                ctx = _Context.from_address(cursor)
                der = c.string_at(ctx.encoded, ctx.length)
                if der not in result:
                    duplicate: int = _duplicate(cursor)
                    if not duplicate:
                        raise c.WinError(c.get_last_error())
                    owned.callback(_release, duplicate)
                    result[der] = duplicate
        finally:
            if cursor:
                _release(cursor)
        yield result


def _check(status: int) -> None:
    if status:
        raise OSError(f"Windows CNG signing error 0x{status & 0xFFFFFFFF:08X}")


@contextmanager
def signing_key(context: int) -> Generator[int]:
    key, kind, owned = _HANDLE(), _DWORD(), c.c_int32()
    # CACHE gives the live certificate context ownership of a cached handle.
    # ONLY_NCRYPT | SILENT | NO_HEALING | COMPARE_KEY also apply on acquisition.
    if not _acquire(
        context,
        0x40000 | 0x40 | 0x08 | 0x04 | 0x01,
        None,
        c.byref(key),
        c.byref(kind),
        c.byref(owned),
    ):
        raise c.WinError(c.get_last_error())
    try:
        if kind.value != 0xFFFFFFFF:
            raise ValueError("A Windows CNG signing key is required")
        policy, count = _DWORD(), _DWORD()
        _check(
            _property(key, "Export Policy", c.byref(policy), 4, c.byref(count), 0x40)
        )
        if count.value != 4 or policy.value:
            raise ValueError("The device RSA key must be non-exportable")
        yield key.value
    finally:
        if owned.value:
            _free(key)


def sign_sha256(key: int, digest: bytes) -> bytes:
    if len(digest) != 32:
        raise ValueError("Expected a SHA-256 digest")
    algorithm = c.c_wchar_p("SHA256")  # BCRYPT_PKCS1_PADDING_INFO
    length = _DWORD()
    flags = 0x02 | 0x40  # PKCS#1 v1.5, silent
    _check(
        _sign(
            key,
            c.byref(algorithm),
            digest,
            len(digest),
            None,
            0,
            c.byref(length),
            flags,
        )
    )
    signature = c.create_string_buffer(length.value)
    _check(
        _sign(
            key,
            c.byref(algorithm),
            digest,
            len(digest),
            signature,
            len(signature),
            c.byref(length),
            flags,
        )
    )
    return signature.raw[: length.value]
