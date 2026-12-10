"""Externally provisioned, machine-wide report signing policy. Read on export only."""

import ctypes
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from ._io import read_json


@dataclass(frozen=True, slots=True)
class TimestampService:
    url: str
    trust_anchor: Path


@dataclass(frozen=True, slots=True)
class PdfSigning:
    device_uri: str
    trust_anchor: Path
    timestamp: TimestampService | None


def policy_path() -> Path:
    # CSIDL_COMMON_APPDATA resolves the Windows machine location independently
    # of the launcher, working directory and process environment overrides.
    folder = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x23, None, 0, folder) != 0:
        raise OSError("Cannot locate the Windows report signing configuration")
    return Path(folder.value) / "Capsule Vision Inspection" / "pdf-signing.json"


def _fields(value: object, allowed: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(cast(dict[str, object], value)) - allowed:
        raise ValueError("Invalid PDF signing configuration fields")
    return cast(dict[str, object], value)


def _anchor(directory: Path, value: object) -> Path:
    if (
        not isinstance(value, str)
        or not re.fullmatch(
            r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:cer|der|pem)", value, re.I
        )
        or os.path.isreserved(value)
    ):
        raise ValueError("Expected a local public CA certificate filename")
    return directory / value


def load_pdf_signing(path: Path) -> PdfSigning | None:
    try:
        raw = read_json(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise ValueError("Broken PDF signing configuration link") from None
        return None
    data = _fields(raw, {"enabled", "device_uri", "trust_anchor", "timestamp"})
    if data.get("enabled") is False:
        return None
    if data.get("enabled") is not True:
        raise ValueError("PDF signing requires an explicit enabled flag")
    uri = data.get("device_uri")
    if not isinstance(uri, str) or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9+.-]*:[!-~]+", uri
    ):
        raise ValueError("Expected an exact device URI from the certificate SAN")
    timestamp = None
    if "timestamp" in data:
        ts = _fields(data["timestamp"], {"url", "trust_anchor"})
        url = ts.get("url")
        if not isinstance(url, str):
            raise ValueError("Missing timestamp service URL")
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or not url.isascii()
            or any(c.isspace() for c in url)
        ):
            raise ValueError("Invalid timestamp service URL")
        timestamp = TimestampService(url, _anchor(path.parent, ts.get("trust_anchor")))
    return PdfSigning(uri, _anchor(path.parent, data.get("trust_anchor")), timestamp)
