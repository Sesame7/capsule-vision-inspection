"""Device certification, offline trust and atomic publication with native disposable keys."""

import asyncio
import json
import socket
from collections.abc import Generator
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from secrets import randbits
from threading import Event, Thread
from typing import cast
from unittest.mock import patch

import pytest
from asn1crypto import cms, tsp  # pyright: ignore[reportMissingTypeStubs] -- test RFC 3161 messages.
from cryptography.x509 import load_der_x509_certificate
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import fields, signers
from pyhanko.sign.validation import async_validate_pdf_signature
from pyhanko.sign.validation.settings import KeyUsageConstraints
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext
from PySide6.QtWidgets import QApplication
from tests.integration.test_history_report import choose_file
from tests.support.application import WAIT
from tests.support.pdf_certificates import (
    DEVICE_URI,
    DOCUMENT_EKU,
    Certificate,
    issue,
    memory_store,
)
from tests.support.qt import until
from tests.support.reports import pdf_text
from tests.support.startup import TEST_PASSWORD
from tests.unit.test_alarm_report import event, offer
from tests.unit.test_alarm_report import owners as owners
from tests.unit.test_electronic_review import Owners, name_admin, settled

from capsule_vision.application import _windows_signing as windows
from capsule_vision.application import pdf_certification
from capsule_vision.application.alarm_report import AlarmReportRequest
from capsule_vision.application.audit_report import AuditReportRequest
from capsule_vision.application.report_scope import ReportExport, ReportRequest
from capsule_vision.configuration import pdf_signing
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui.records_export import RecordsExport


@dataclass
class Station:
    owned: ExitStack
    policy: Path
    root: Certificate
    issuer: Certificate
    leaf: Certificate
    personal: list[tuple[bytes, int | None]]
    issuers: list[tuple[bytes, int | None]]

    def configure(self, **fields: object) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "device_uri": DEVICE_URI,
                    "trust_anchor": "test-root.cer",
                }
                | fields
            ),
            encoding="utf-8",
        )


@pytest.fixture
def station(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Station]:
    with ExitStack() as owned:
        root = issue(
            owned,
            "Disposable report test root",
            usage="ca",
            start_days=-200,
            end_days=300,
        )
        issuer = issue(
            owned,
            "Disposable report issuing CA",
            root,
            usage="ca",
            start_days=-90,
            end_days=500,
        )
        leaf = issue(
            owned, "Fixture report device", issuer, start_days=-3, end_days=120
        )
        (tmp_path / "test-root.cer").write_bytes(root.der)
        station = Station(
            owned,
            tmp_path / "pdf-signing.json",
            root,
            issuer,
            leaf,
            [(leaf.der, leaf.key)],
            [(issuer.der, None)],
        )
        monkeypatch.setattr(pdf_signing, "policy_path", lambda: station.policy)

        def stores(name: str):
            return memory_store({"MY": station.personal, "CA": station.issuers}[name])

        monkeypatch.setattr(windows, "machine_store", stores)
        station.configure()
        yield station


def verify(path: Path, root: Certificate, *, tsa: Certificate | None = None) -> bytes:
    with path.open("rb") as stream:
        (embedded,) = PdfFileReader(stream, strict=True).embedded_signatures
        trust = ValidationContext(trust_roots=[root.asn1], allow_fetching=False)
        result = asyncio.run(
            async_validate_pdf_signature(
                embedded,
                signer_validation_context=trust,
                ts_validation_context=ValidationContext(
                    trust_roots=[tsa.asn1], allow_fetching=False
                )
                if tsa
                else None,
                key_usage_settings=KeyUsageConstraints(
                    key_usage={"digital_signature"}, extd_key_usage={DOCUMENT_EKU}
                ),
            )
        )
        assert (
            result.trusted
            and result.intact
            and result.valid
            and result.docmdp_ok
            and result.bottom_line
        )
        assert result.coverage == SignatureCoverageLevel.ENTIRE_FILE
        assert (
            embedded.docmdp_level == fields.MDPPerm.NO_CHANGES
            and embedded.sig_object["/SubFilter"] == "/ETSI.CAdES.detached"
        )
        assert embedded.sig_field["/Rect"] == [0, 0, 0, 0]
        assert bool(
            result.timestamp_validity and result.timestamp_validity.trusted
        ) == bool(tsa)
        return cast(bytes, embedded.signer_cert.dump())


def test_all_report_exports_preserve_content_and_device_signature(
    station: Station, owners: Owners, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, identity, history = owners

    connect = socket.socket.connect

    def disallow_network(sock: socket.socket, address: tuple[str, int]) -> None:
        # Windows asyncio creates a loopback socket pair to wake its own event loop.
        assert address[0] in ("127.0.0.1", "::1"), "Unexpected outgoing connection"
        connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", disallow_network)
    summary = settled(history)
    session = identity.snapshot().account
    assert session
    identity.sign_batch(
        history, summary, session.username, TEST_PASSWORD, revision=name_admin(identity)
    ).result(WAIT)
    offer(history, [event()])
    requests = (
        ("production", ReportRequest("batch", batch=summary.batch)),
        ("defect", ReportRequest("defects", batch=summary.batch)),
        ("audit", AuditReportRequest()),
        ("alarms", AlarmReportRequest()),
    )
    original = pdf_certification.certify_report
    rendered_bytes: list[bytes] = []

    def certify(
        source: Path, destination: Path, config: pdf_signing.PdfSigning, cancel: Event
    ):
        rendered_bytes.append(source.read_bytes())
        return original(source, destination, config, cancel)

    monkeypatch.setattr(pdf_certification, "certify_report", certify)
    languages: tuple[Language, ...] = ("zh", "en")
    for lang in languages:
        for name, request in requests:
            station.configure(enabled=False)
            plain = tmp_path / f"unsigned-{name}-{lang}.pdf"
            published = app.export_report(request, plain, lang)
            assert published.result(WAIT) == plain
            with plain.open("rb") as stream:
                assert not PdfFileReader(stream).embedded_signatures
            station.configure()
            signed = tmp_path / f"{name}-{lang}.pdf"
            published = app.export_report(request, signed, lang)
            assert published.result(WAIT) == signed and isinstance(
                published, ReportExport
            )
            assert published.certificate_expiry is not None
            assert signed.read_bytes().startswith(rendered_bytes.pop())
            assert verify(signed, station.root) == station.leaf.der
            with signed.open("rb") as stream:
                (embedded,) = PdfFileReader(stream).embedded_signatures
                embedded_certs = {
                    cast(bytes, cert.dump()) for cert in embedded.other_embedded_certs
                }
                assert (
                    station.issuer.der in embedded_certs
                    and station.root.der not in embedded_certs
                )
            for file in (signed, plain):
                body = pdf_text(file)
                if name in ("production", "audit"):
                    assert (
                        text("batch_review_meaning", lang) in body and "Lin Mei" in body
                    )
                if name == "production" and lang == "en":
                    assert "Prepared by:" in body and "Reviewed by:" in body


def test_selection_renewal_and_atomic_failures(
    station: Station, owners: Owners, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, history = owners
    summary = settled(history)
    req = ReportRequest("batch", batch=summary.batch)
    path = tmp_path / "published.pdf"
    renewal = issue(
        station.owned,
        "Renewed fixture device",
        station.issuer,
        start_days=-1,
        end_days=365,
    )
    station.personal.append((renewal.der, renewal.key))
    published = app.export_report(req, path, "en")
    assert (
        published.result(WAIT) == path
        and isinstance(published, ReportExport)
        and published.certificate_expiry is None
    )
    assert verify(path, station.root) == renewal.der
    previous = path.read_bytes()
    # Trust anchors can expire after selection. Verify again at completion.
    root_expiry = load_der_x509_certificate(station.root.der).not_valid_after_utc
    with patch.object(pdf_certification, "datetime", wraps=datetime) as clock:
        clock.now.side_effect = (datetime.now(UTC), root_expiry + timedelta(seconds=1))
        with pytest.raises(ValueError, match="expired before PDF verification"):
            app.export_report(req, path, "en").result(WAIT)
    assert path.read_bytes() == previous
    # Make an in-place change within the signed range, plus an appended revision.
    for bad in (
        previous.replace(b"/Type /Catalog", b"/Type /Catalox", 1),
        previous + b"\n% added after signature\n",
    ):
        assert bad != previous
        modified = tmp_path / "modified.pdf"
        modified.write_bytes(bad)
        with pytest.raises(ValueError):
            asyncio.run(
                pdf_certification.verify_certification(
                    modified, renewal.asn1, station.root.asn1, None
                )
            )
    other_ca = issue(station.owned, "Other CA", usage="ca")
    cases = [
        issue(station.owned, "Different identity", station.issuer, uri="urn:unrelated"),
        issue(station.owned, "Wrong CA", other_ca),
        issue(station.owned, "Expired", station.issuer, start_days=-10, end_days=-1),
        issue(station.owned, "Future", station.issuer, start_days=1),
        issue(station.owned, "Wrong usage", station.issuer, usage="other"),
    ]
    for wrong in cases:
        station.personal[:] = [(wrong.der, wrong.key)]
        with pytest.raises(ValueError, match="No eligible"):
            app.export_report(req, path, "en").result(WAIT)
        assert path.read_bytes() == previous
    # A newer certificate with an inaccessible key cannot fall back to an older one.
    station.personal[:] = [(station.leaf.der, station.leaf.key), (renewal.der, None)]
    with pytest.raises(OSError):
        app.export_report(req, path, "en").result(WAIT)
    assert path.read_bytes() == previous
    # A cached certificate handle can refer to the wrong RSA key. The completed
    # PDF must still verify with the selected certificate before publication.
    station.personal[:] = [(renewal.der, station.leaf.key)]
    with pytest.raises((ValueError, OSError)):
        app.export_report(req, path, "en").result(WAIT)
    assert path.read_bytes() == previous
    epoch = datetime.now(UTC)
    tied = [
        issue(station.owned, label, station.issuer, epoch=epoch)
        for label in ("First", "Second")
    ]
    station.personal[:] = [(cert.der, cert.key) for cert in tied]
    with pytest.raises(ValueError, match="Ambiguous"):
        app.export_report(req, path, "en").result(WAIT)
    assert path.read_bytes() == previous
    station.personal[:] = [(renewal.der, renewal.key)]
    station.configure(trust_anchor="../unknown.cer")
    with pytest.raises(ValueError):
        app.export_report(req, path, "en").result(WAIT)
    assert path.read_bytes() == previous
    station.configure()
    cancel = Event()
    original = windows.sign_sha256

    def cancelled(key: int, digest: bytes) -> bytes:
        result = original(key, digest)
        cancel.set()
        return result

    monkeypatch.setattr(windows, "sign_sha256", cancelled)
    with pytest.raises(CancelledError):
        app.export_report(req, path, "en", cancel=cancel).result(WAIT)
    assert path.read_bytes() == previous
    station.configure(enabled=False)
    assert (
        app.export_report(req, path, "en").result(WAIT) == path
        and path.read_bytes() != previous
    )


class _TestTsaSigner(signers.Signer):
    def __init__(self, cert: Certificate):
        super().__init__(signing_cert=cert.asn1)
        self.key = cert.key

    async def async_sign_raw(
        self, data: bytes, digest_algorithm: str, dry_run: bool = False
    ) -> bytes:
        assert digest_algorithm == "sha256"
        return (
            bytes(256)
            if dry_run
            else windows.sign_sha256(self.key, sha256(data).digest())
        )


@contextmanager
def timestamp_service(cert: Certificate) -> Generator[str]:
    signer = _TestTsaSigner(cert)
    stopping = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path in ("/timestamp/oversize", "/timestamp/slow"):
                self.send_response(200)
                self.send_header("Content-Type", "application/timestamp-reply")
                self.end_headers()
                if self.path.endswith("/slow"):
                    stopping.wait(8)
                else:
                    self.wfile.write(bytes(1024 * 1024 + 1))
                return
            if self.path != "/timestamp":
                self.send_error(503)
                return
            req = cast(
                tsp.TimeStampReq,
                tsp.TimeStampReq.load(  # pyright: ignore[reportUnknownMemberType] -- strict RFC 3161 DER request decoder.
                    self.rfile.read(int(self.headers["Content-Length"])), strict=True
                ),
            )
            info = tsp.TSTInfo(
                {
                    "version": "v1",
                    "policy": "1.3.6.1.4.1.4146.2.2",
                    "message_imprint": req["message_imprint"],
                    "serial_number": randbits(120) or 1,
                    "gen_time": datetime.now(UTC),
                    "nonce": req["nonce"],
                }
            )
            encap = cms.EncapsulatedContentInfo(
                {
                    "content_type": "tst_info",
                    "content": cms.ParsableOctetString(cast(bytes, info.dump())),
                }
            )
            token = asyncio.run(
                signer.async_sign_general_data(  # pyright: ignore[reportUnknownMemberType] -- pyHanko accepts encapsulated TSTInfo and returns CMS.
                    encap, "sha256", detached=False, use_cades=True
                )
            )
            body = cast(
                bytes,
                tsp.TimeStampResp(
                    {"status": {"status": "granted"}, "time_stamp_token": token}
                ).dump(),
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/timestamp-reply")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03})
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/timestamp"
        finally:
            stopping.set()
            server.shutdown()
            worker.join()


def test_timestamp_requires_verified_tsa_and_preserves_destination(
    station: Station, owners: Owners, tmp_path: Path
) -> None:
    app, _, history = owners
    req = ReportRequest("batch", batch=settled(history).batch)
    ca = issue(station.owned, "Disposable TSA root", usage="ca")
    tsa = issue(station.owned, "Isolated TSA", ca, usage="tsa")
    (tmp_path / "tsa-root.cer").write_bytes(ca.der)
    with timestamp_service(tsa) as endpoint:
        station.configure(timestamp={"url": endpoint, "trust_anchor": "tsa-root.cer"})
        dest = tmp_path / "timestamped.pdf"
        assert app.export_report(req, dest, "en").result(WAIT) == dest
        assert verify(dest, station.root, tsa=ca) == station.leaf.der
        before = dest.read_bytes()
        for url, root in (
            (endpoint, "test-root.cer"),
            (endpoint + "/down", "tsa-root.cer"),
            (endpoint + "/oversize", "tsa-root.cer"),
        ):
            station.configure(timestamp={"url": url, "trust_anchor": root})
            with pytest.raises(ValueError):
                app.export_report(req, dest, "en").result(WAIT)
            assert dest.read_bytes() == before
        station.configure(
            timestamp={"url": endpoint + "/slow", "trust_anchor": "tsa-root.cer"}
        )
        pending = app.export_report(req, dest, "en")
        with pytest.raises(TimeoutError):
            pending.result(9)
        assert pending.done() and isinstance(pending.exception(), TimeoutError)
        assert dest.read_bytes() == before


def test_device_policy_and_expiry_feedback(
    station: Station, owners: Owners, qapp: QApplication, tmp_path: Path
) -> None:
    app, _, history = owners
    assert pdf_signing.load_pdf_signing(tmp_path / "absent.json") is None
    for invalid in (
        '{"enabled":true,"enabled":false}',
        '{"enabled":"false"}',
        '{"enabled":true,"unknown":1}',
    ):
        station.policy.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError):
            pdf_signing.load_pdf_signing(station.policy)
    station.configure()
    batch = settled(history)
    action = RecordsExport(app)
    try:
        action.language = "en"
        action.request = ReportRequest("batch", batch=batch.batch)
        action.batch_label = batch.label
        action.present()
        action.show()
        action.click()
        target = tmp_path / "expiry.pdf"
        choose_file(action, target)
        until(
            lambda: (
                action.feedback is not None
                and action.feedback[0] == "report_certificate_expiring"
            )
        )
        expiry = load_der_x509_certificate(station.leaf.der).not_valid_after_utc.date()
        assert action.feedback == (
            "report_certificate_expiring",
            f"{expiry.isoformat()} · {target}",
        )
    finally:
        action.dispose()
        action.close()
