"""Use the real export worker to cover every primary language and report type."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtPdf import QPdfDocument
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from tests.support.application import WAIT
from tests.support.reports import STAMP, event, offer
from tests.support.reports import owners as owners
from tests.unit.test_durable_batches import RECIPE
from tests.unit.test_production_report import FOUR_CYCLE, record_group

from capsule_vision.application import ProductionApplication, report_pdf
from capsule_vision.application.alarm_report import AlarmReportRequest
from capsule_vision.application.audit import AuditOperation
from capsule_vision.application.audit_report import AuditReportRequest
from capsule_vision.application.batch_review import StartAccount
from capsule_vision.application.history import HistoryContext, ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.report_fonts import draw_line, text_width
from capsule_vision.application.report_scope import ReportRequest
from capsule_vision.localization.audit_translations import AUDIT_TRANSLATIONS
from capsule_vision.localization.audit_wording import AUDIT_CAPTIONS, audit_text
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import PRIMARY_LANGUAGES


def test_audit_and_counting_terms_in_primary_languages() -> None:
    assert set(AUDIT_TRANSLATIONS) == set(PRIMARY_LANGUAGES) - {"zh", "en"}
    for language in PRIMARY_LANGUAGES:
        basis = text("customer_count_basis", language)
        assert "OK + NG" in basis and "EMPTY" in basis
        assert text("customer_audit_from", language) != text(
            "customer_audit_before", language
        )
        assert (
            len(
                {
                    audit_text(k, language)
                    for k in (
                        "audit_plc_acknowledged",
                        "audit_registers_matched",
                        "audit_plc_rejected",
                        "audit_plc_unknown",
                        "audit_plc_timeout",
                    )
                }
            )
            == 5
        )
        if language in AUDIT_TRANSLATIONS:
            assert AUDIT_TRANSLATIONS[language].keys() == AUDIT_CAPTIONS.keys()
        for key in AUDIT_CAPTIONS:
            caption = audit_text(key, language)
            assert caption.strip() and text_width(caption, 10) > 0, (language, key)


def test_all_primary_reports(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, identity, history = owners
    batch = history.select_batch("QA-015").result(WAIT)
    assert batch
    context = HistoryContext(STAMP, batch.uuid, batch.label, "run-a", RECIPE)
    history.start_run(
        batch.uuid, context.run_id, RECIPE, FOUR_CYCLE, StartAccount("a1", "Alex")
    ).result(WAIT)
    record_group(history, context, 1, 5, 1)
    history.finish_run(context.run_id, "stopped", False).result(WAIT)
    offer(
        history,
        [
            replace(
                event(),
                translations=(("de", "Luftdruck zu niedrig"), ("ja", "空気圧低下")),
            ),
            replace(
                event(1),
                source="application",
                signal="production_fault",
                category="software",
                zh="生产应用故障",
                en="Production application fault",
                detail="runtime · TimeoutError",
            ),
        ],
    )
    op = AuditOperation(
        "a1", "Alex", "plc.write", "FINS/TCP 127.0.0.1:9600 177 100 × 2", after="5, 6"
    )
    identity.audit.intent(op).result(WAIT)
    identity.audit.complete(op, "success", "").result(WAIT)

    identity.audit.record(
        AuditOperation(
            "a1",
            "Alex",
            "production.clear_statistics",
            "unbatched",
            "cycles=28, groups=7",
        ),
        "success",
    )

    width, height = landscape(A4)
    margin = 14 * mm - 0.01
    painted: list[str] = []

    def checked_line(
        c: Canvas, x: float, y: float, value: str, size: float, *, right: bool = False
    ) -> None:
        advance = text_width(value, size)
        left = x - advance if right else x
        assert margin <= left and left + advance <= width - margin, value
        assert margin <= y <= height - margin - size, value
        painted.append(value)
        draw_line(c, x, y, value, size, right=right)

    monkeypatch.setattr(report_pdf, "draw_line", checked_line)
    reports: dict[str, ReportRequest | AuditReportRequest | AlarmReportRequest] = {
        "batch": ReportRequest("batch", batch=batch.uuid),
        "defects": ReportRequest("defects", batch=batch.uuid),
        "audit": AuditReportRequest(),
        "alarm": AlarmReportRequest(),
    }
    for language in PRIMARY_LANGUAGES:
        for scope, request in reports.items():
            painted.clear()
            path = tmp_path / f"{scope}-{language}.pdf"
            app.export_report(request, path, language).result(WAIT)
            title = text("customer_" + scope, language)
            assert title in painted
            assert f"/Lang ({language})".encode() in path.read_bytes()
            document = QPdfDocument()
            assert document.load(str(path)) == QPdfDocument.Error.None_
            try:
                assert document.metaData(QPdfDocument.MetaDataField.Title) == title
                total = document.pageCount()
                assert total > 0 and painted.count(title) == total
                for number in range(1, total + 1):
                    assert (
                        text("report_page_total", language).format(
                            page=number, total=total
                        )
                        in painted
                    )
            finally:
                document.close()
            if scope in ("batch", "defects"):
                assert batch.label in painted and "25" in painted and "20" in painted
                assert text("customer_batch_total", language) in painted
                assert "EMPTY" in " ".join(painted)
            if scope == "batch":
                assert "20.00%" in painted and "Alex" in painted
                assert painted.count(text("report_signature_date", language)) == 2
            if scope == "audit":
                assert audit_text("audit_plc_acknowledged", language) in painted
                assert "127.0.0.1" not in " ".join(painted)
                assert "5, 6" in " ".join(painted)
                assert f"{text('short_cycles', language)} = 28" in " ".join(painted)
                assert f"{text('pilot_batches', language)} = 7" in " ".join(painted)
            if scope == "alarm":
                expected = {
                    "zh": "气压低",
                    "de": "Luftdruck zu niedrig",
                    "ja": "空気圧低下",
                }.get(language, event().en)
                assert expected in painted
                assert text("report_application_fault", language) in painted
                assert text("record_timeout", language) in " ".join(painted)
