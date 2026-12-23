"""Printed-page contracts without a PDF parser or additional runtime dependency."""

import re
import secrets
import sqlite3
from collections import Counter
from concurrent.futures import CancelledError
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Event

import pytest
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from tests.support.application import WAIT
from tests.support.reports import event, offer, pdf_text
from tests.support.reports import owners as owners
from tests.support.startup import TEST_PASSWORD, provision_account
from tests.unit.test_report_matrix import matrix_snapshot

from capsule_vision.application import (
    ProductionApplication,
    report_fonts,
    report_identification,
    report_pdf,
)
from capsule_vision.application.alarm_report import AlarmReportRequest
from capsule_vision.application.audit_presentation import (
    ChangeComparison,
    RecordedFields,
)
from capsule_vision.application.audit_report import AuditReportRequest
from capsule_vision.application.history import ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import Role, StaleSessionError
from capsule_vision.application.inspection_summary import ReviewSignature
from capsule_vision.application.report_content import AuditReportRow, ReportData, Table
from capsule_vision.application.report_fonts import text_width, wrap_text
from capsule_vision.application.report_pdf import write_pdf
from capsule_vision.application.report_scope import ReportFontError
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import (
    LANGUAGE_NAMES,
    LANGUAGES,
    PRIMARY_LANGUAGES,
    Language,
)


@pytest.fixture(autouse=True)
def isolated_export_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        report_identification, "workstation_label", lambda: "WS-0123-4567-89AB"
    )

    def suffix(_size: int) -> str:
        return "a1b2c3"

    monkeypatch.setattr(secrets, "token_hex", suffix)


def test_report_languages_and_operator_font_coverage() -> None:
    for language in LANGUAGES:
        assert report_identification.pdf_language(language) == (
            language if language in PRIMARY_LANGUAGES else "en"
        )
        assert text_width(LANGUAGE_NAMES[language], 10) > 0, language


@pytest.mark.parametrize("language", ["zh", "en"])
def test_multiscript_batch_fields_and_personal_review_survive_pdf_export(
    tmp_path: Path, language: Language
) -> None:
    snapshot = matrix_snapshot(tmp_path / "history.db", 1)
    path = tmp_path / "mixed.pdf"
    signature = ReviewSignature(
        "operator1", "김민수 Nguyễn", "2026-01-19T00:00:00+00:00"
    )
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute("UPDATE meta SET scope='batch'")
        db.execute(
            "UPDATE batch SET product=?, specification=?, notes=?",
            ("山田・검사", "Trần Thị Mai", "แคปซูล   राहुल   مُحَمَّد"),
        )
        write_pdf(ReportData(db, language, Event()), path, review=signature)
    body = pdf_text(path)
    assert text("customer_batch", language) in body
    for term in ("山田・", "검사", "Trần", "แคปซูล", "राहुल", "김민수", "Nguyễn"):
        assert term in body
    assert "مُحَمَّد" in body or "مُحَمَّد"[::-1] in body
    assert "�" not in body and "□" not in body


def test_english_report_does_not_require_a_chinese_font(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_fonts, "_CHINESE", ())
    snapshot = matrix_snapshot(tmp_path / "history.db", 1)
    path = tmp_path / "english.pdf"
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute("UPDATE meta SET scope='batch'")
        db.execute("UPDATE batch SET product=?", ("Nguyễn مُحَمَّد",))
        write_pdf(ReportData(db, "en", Event()), path)
    body = pdf_text(path)
    assert text("customer_batch", "en") in body
    assert "Nguyễn" in body
    assert "مُحَمَّد" in body or "مُحَمَّد"[::-1] in body


def test_unavailable_font_reports_an_error_without_a_character_or_file_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(report_fonts, "_CHINESE", ())
    monkeypatch.setattr(report_fonts, "_LATIN", ())
    with pytest.raises(ReportFontError) as error:
        text_width("Example", 10)
    assert not error.value.codes


@pytest.mark.parametrize(
    "first", ["Quality Control Team", "检测一组 Nguyễn", "فحص الجودة"]
)
def test_report_wrap_keeps_a_complete_word_at_the_line_boundary(first: str) -> None:
    assert wrap_text(first + " 123", text_width(first, 10), 10) == [first, "123"]


def test_short_first_word_does_not_split_a_longer_header_word() -> None:
    for language in ("pt-BR", "pt-PT", "it", "es"):
        label = text("report_inspected", language)
        first, last = label.split()
        width = text_width(label[:-2], 10)
        assert width > max(text_width(first, 10), text_width(last, 10))
        assert wrap_text(label, width, 10) == [first, last]


def test_arabic_labels_keep_timestamps_offsets_and_registers_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    painted: list[str] = []

    def record(_canvas: Canvas, _x: float, _y: float, value: str) -> None:
        painted.append(value)

    monkeypatch.setattr(Canvas, "drawString", record)
    canvas = Canvas(str(tmp_path / "directions.pdf"))
    for label, value in (
        ("report_exported", "2026-09-18 11:15:00+08:00"),
        ("audit_requested", "5, 16, 101, 65535"),
        ("report_reference", "EXP-20260918-111500-ABC123"),
    ):
        painted.clear()
        report_fonts.draw_line(
            canvas, 500, 100, f"{text(label, 'ar')}: {value}", 10, right=True
        )
        assert "".join(painted).startswith(value)


def test_report_wrap_keeps_combining_marks_and_uses_fallback_advances() -> None:
    for cluster in ("e\u0302\u0303", "김", "กิ", "شَ", "क्ष"):
        width = text_width(cluster, 10) * 1.2
        lines = wrap_text(cluster * 6, width, 10)
        assert "".join(lines) == cluster * 6
        assert len(lines) > 1
        for line in lines:
            assert not line.replace(cluster, "")
            assert text_width(line, 10) <= width + 0.01


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("scope", ["batch", "defects"])
@pytest.mark.parametrize("workstation", ["WS-0123-4567-89AB", None])
def test_landscape_print_bounds_and_finalized_localized_footers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
    scope: str,
    workstation: str | None,
) -> None:
    monkeypatch.setattr(report_identification, "workstation_label", lambda: workstation)
    snapshot = matrix_snapshot(tmp_path / "history.db", 25)
    marks: list[tuple[int, float, float, str, float]] = []
    pages: list[int] = []
    font, size = "", 0.0
    draw, right, show, set_font = (
        Canvas.drawString,
        Canvas.drawRightString,
        Canvas.showPage,
        Canvas.setFont,
    )
    width, height = landscape(A4)

    def font_changed(
        c: Canvas, name: str, value: float, leading: float | None = None
    ) -> None:
        nonlocal font, size
        font, size = name, value
        set_font(c, name, value, leading)

    def record(c: Canvas, x: float, y: float, value: str) -> None:
        assert x >= 14 * mm - 0.01 and y >= 14 * mm - 0.01
        assert x + pdfmetrics.stringWidth(value, font, size) <= width - 14 * mm + 0.01
        assert y + size <= height - 14 * mm + 0.01
        marks.append((c.getPageNumber(), x, y, value, size))
        draw(c, x, y, value)

    def record_right(c: Canvas, x: float, y: float, value: str) -> None:
        assert x <= width - 14 * mm + 0.01 and y >= 14 * mm - 0.01
        assert x - pdfmetrics.stringWidth(value, font, size) >= 14 * mm - 0.01
        marks.append((c.getPageNumber(), x, y, value, size))
        right(c, x, y, value)

    def page(c: Canvas) -> None:
        pages.append(c.getPageNumber())
        show(c)

    monkeypatch.setattr(Canvas, "setFont", font_changed)
    monkeypatch.setattr(Canvas, "drawString", record)
    monkeypatch.setattr(Canvas, "drawRightString", record_right)
    monkeypatch.setattr(Canvas, "showPage", page)
    path = tmp_path / "report.pdf"
    before = datetime.now().astimezone().replace(microsecond=0)
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute("UPDATE meta SET scope=?, observed=1000000000", (scope,))
        write_pdf(ReportData(db, language, Event()), path)
    after = datetime.now().astimezone().replace(microsecond=0)
    assert len(pages) > 1 and pages == list(range(1, len(pages) + 1))
    captions = Counter(mark[3] for mark in marks)
    assert captions["Capsule Vision Inspection"] == len(pages)
    assert "SAMPLE" not in captions
    assert (
        captions[
            "Capsule Vision Inspection · " + text("report_system_generated", language)
        ]
        == 1
    )
    assert captions[text("customer_" + scope, language)] == len(pages)
    printed = " ".join(mark[3] for mark in marks)
    assert text("customer_count_basis", language) in printed
    assert (text("customer_category_overlap", language) in printed) == (
        scope == "defects"
    )
    # The inspected count fits on one line in both table layouts.
    assert captions[text("report_inspected", language)] >= 1
    assert captions[text("report_as_of", language)] == 1
    observed = datetime.fromtimestamp(1_000_000_000).strftime("%Y-%m-%d %H:%M:%S")
    assert captions[observed] == 1
    prefix = text("report_exported", language) + ": "
    exported = [value[len(prefix) :] for value in captions if value.startswith(prefix)]
    assert len(exported) == 1 and exported[0] != observed
    assert before <= datetime.fromisoformat(exported[0]) <= after
    assert captions[prefix + exported[0]] == len(pages)
    assert datetime.fromisoformat(exported[0]).utcoffset() is not None
    assert captions[
        text("report_workstation", language)
        + ": "
        + (workstation or text("unavailable", language))
    ] == len(pages)
    reference_prefix = text("report_reference", language) + ": "
    references = [
        v[len(reference_prefix) :] for v in captions if v.startswith(reference_prefix)
    ]
    assert len(references) == 1
    assert re.fullmatch(r"EXP-\d{8}-\d{6}-A1B2C3", references[0])
    assert captions[reference_prefix + references[0]] == len(pages)
    for number in pages:
        assert (
            captions[
                text("report_page_total", language).format(
                    page=number, total=len(pages)
                )
            ]
            == 1
        )
    # Each physical page references its own footer form; there is no extra blank
    # page after the forms are resolved. Production is landscape as well as matrices.
    pdf = path.read_bytes()
    assert b"/Creator (Capsule Vision Inspection)" in pdf
    if language == "en":
        assert b"/Title (" + text("customer_" + scope, language).encode() + b")" in pdf
    assert set(re.findall(rb"/FormXob\.footer-(\d+)\b", pdf)) == {
        str(n).encode() for n in pages
    }
    sizes = re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", pdf)
    assert len(sizes) == len(pages)
    assert all((float(w), float(h)) == pytest.approx((width, height)) for w, h in sizes)
    body = [m for m in marks if 14 * mm + 26 < m[2] < height - 14 * mm - 59]
    assert body and all(m[4] >= 9.5 for m in body)
    if scope == "batch":
        assert captions[text("report_signature_date", language)] == 2
        assert captions[text("customer_batch_total", language)] == 1
        assert captions[text("report_summary", language)] >= 1
        assert max(m[4] for m in body) == 12
        # Counts and rates share the right-aligned numeric table columns.
        assert any(
            m[1] == pytest.approx(width - 14 * mm - 6) and m[3].endswith("%")
            for m in body
        )


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("scope", ["batch", "defects"])
def test_sample_is_explicit_background_only_and_preserves_report_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: Language, scope: str
) -> None:
    snapshot = matrix_snapshot(tmp_path / "history.db", 25)
    identity = report_identification.ExportIdentification.create()
    monkeypatch.setattr(
        report_identification.ExportIdentification, "create", lambda: identity
    )
    marks: list[tuple[int, float, float, str]] = []
    order: list[tuple[int, str]] = []
    pages: list[int] = []
    backgrounds: list[tuple[int, str]] = []
    fills: list[tuple[float, float, float, float | None]] = []
    draw, centered, show, fill = (
        Canvas.drawString,
        Canvas.drawCentredString,
        Canvas.showPage,
        Canvas.setFillColorRGB,
    )

    def record(c: Canvas, x: float, y: float, value: str) -> None:
        marks.append((c.getPageNumber(), x, y, value))
        order.append((c.getPageNumber(), value))
        draw(c, x, y, value)

    def background(c: Canvas, x: float, y: float, value: str) -> None:
        backgrounds.append((c.getPageNumber(), value))
        order.append((c.getPageNumber(), value))
        centered(c, x, y, value)

    def page(c: Canvas) -> None:
        pages.append(c.getPageNumber())
        show(c)

    def color(
        c: Canvas, r: float, g: float, b: float, alpha: float | None = None
    ) -> None:
        fills.append((r, g, b, alpha))
        fill(c, r, g, b, alpha)

    monkeypatch.setattr(Canvas, "drawString", record)
    monkeypatch.setattr(Canvas, "drawCentredString", background)
    monkeypatch.setattr(Canvas, "showPage", page)
    monkeypatch.setattr(Canvas, "setFillColorRGB", color)
    baseline: list[tuple[int, float, float, str]] = []
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute("UPDATE meta SET scope=?", (scope,))
        # These ordinary stored values and filenames must never enable a watermark.
        db.execute("UPDATE batch SET label='SAMPLE'")
        for index, sample in enumerate((None, True, False)):
            marks.clear()
            order.clear()
            pages.clear()
            backgrounds.clear()
            fills.clear()
            path = tmp_path / f"SAMPLE-{index}.pdf"
            if sample is None:
                write_pdf(ReportData(db, language, Event()), path)
            else:
                write_pdf(ReportData(db, language, Event()), path, sample=sample)
            assert len(pages) > 1
            assert any(value == "SAMPLE" for *_, value in marks)
            if index == 0:
                baseline = marks.copy()
            else:
                assert marks == baseline  # Values, positions, pages and identities.
            if sample:
                assert backgrounds == [(number, "SAMPLE") for number in pages]
                assert fills.count((0.5, 0.5, 0.5, 0.12)) == len(pages)
                for number in pages:
                    assert [value for p, value in order if p == number][0] == "SAMPLE"
                assert b"/ca .12" in path.read_bytes()
            else:
                assert not backgrounds and all(alpha is None for *_, alpha in fills)


@pytest.mark.parametrize(("count", "detail_count"), [(30, 2), (1, 25), (1, 105)])
def test_event_change_details_stay_together_or_split_without_losing_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, detail_count: int
) -> None:
    """Exercise just the table layout with controlled, unbounded recorded details."""
    marks: list[tuple[int, float, str]] = []
    pages: list[int] = []
    draw, show = Canvas.drawString, Canvas.showPage
    oversized = detail_count > 25

    def table(_data: ReportData) -> Table:
        return Table(
            "Events",
            ("Event",),
            (1,),
            (
                AuditReportRow(
                    (f"Event {i}",),
                    "\n".join(f"Change {i}.{n}" for n in range(detail_count)),
                )
                for i in range(count)
            ),
        )

    def record(c: Canvas, x: float, y: float, value: str) -> None:
        marks.append((c.getPageNumber(), y, value))
        draw(c, x, y, value)

    def page(c: Canvas) -> None:
        pages.append(c.getPageNumber())
        show(c)

    monkeypatch.setattr(ReportData, "table", table)
    monkeypatch.setattr(Canvas, "drawString", record)
    monkeypatch.setattr(Canvas, "showPage", page)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("""CREATE TABLE meta AS SELECT 'audit' AS scope,
            1000000000 AS observed,NULL AS since,NULL AS until,NULL AS filter_label,
            0 AS unbatched,0 AS scoped_segment,NULL AS account""")
        write_pdf(ReportData(db, "en", Event()), tmp_path / "events.pdf")
    assert len(pages) > 1
    captions = Counter(value for _, _, value in marks)
    content_pages = {
        p for p, _, value in marks if value.startswith(("Event ", "Change "))
    }
    heading_pages = {p for p, _, value in marks if value == "Event"}
    assert heading_pages == content_pages  # No orphan heading above a page break.
    assert captions["Events"] == captions["Event"] == len(content_pages)
    for i in range(count):
        assert captions[f"Event {i}"] == 1
        assert all(captions[f"Change {i}.{n}"] == 1 for n in range(detail_count))
        if not oversized:
            event_pages = {
                p
                for p, _, v in marks
                if v == f"Event {i}" or v.startswith(f"Change {i}.")
            }
            assert len(event_pages) == 1
    if oversized:
        # A detail longer than a page fills the remaining space instead of an
        # avoidable half-empty page, then continues under the repeated heading.
        for number in pages[:-1]:
            bottom = min(
                y for p, y, value in marks if p == number and value.startswith("Change")
            )
            assert 14 * mm + 26 < bottom < 14 * mm + 26 + 22


def test_audit_comparison_repeats_aligned_columns_across_page_breaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marks: dict[str, list[tuple[int, float, float]]] = {}
    draw = Canvas.drawString
    before = "\n".join(f"Original {i}" for i in range(53))
    after = "\n".join(f"Requested {i}" for i in range(52))
    comparison = ChangeComparison(
        ("Field", "Before", "Requested value"), (("Long value", before, after),)
    )
    recorded = RecordedFields(
        ("Field", "Recorded value · Before"),
        (("Additional evidence", "\n".join(f"Single value {i}" for i in range(55))),),
    )

    def table(_data: ReportData) -> Table:
        return Table(
            "Events",
            ("Event",),
            (1,),
            (
                AuditReportRow(
                    ("Audit event",), "Reasons: Timeout", (comparison, recorded)
                ),
            ),
        )

    def record(c: Canvas, x: float, y: float, value: str) -> None:
        marks.setdefault(value, []).append((c.getPageNumber(), x, y))
        draw(c, x, y, value)

    monkeypatch.setattr(ReportData, "table", table)
    monkeypatch.setattr(Canvas, "drawString", record)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("""CREATE TABLE meta AS SELECT 'audit' AS scope,
            1000000000 AS observed,NULL AS since,NULL AS until,NULL AS filter_label,
            0 AS unbatched,0 AS scoped_segment,NULL AS account""")
        write_pdf(ReportData(db, "en", Event()), tmp_path / "comparison.pdf")
    before_x = marks["Before"][0][1]
    after_x = marks["Requested value"][0][1]
    assert marks["Field"][0][1] < before_x < after_x
    pages = {p for p, _, _ in marks["Before"]}
    assert len(pages) >= 3
    assert {p for p, _, _ in marks["Requested value"]} == pages
    for i in range(53):
        [(page, x, y)] = marks[f"Original {i}"]
        assert x == before_x and y > 14 * mm + 26
        if i < 52:
            assert marks[f"Requested {i}"] == [(page, after_x, y)]
    single_pages = {p for p, _, _ in marks["Recorded value · Before"]}
    assert len(single_pages) >= 2
    assert {p for p, _, _ in marks["Field"]} == pages | single_pages
    value_x = marks["Recorded value · Before"][0][1]
    for i in range(55):
        [(page, x, y)] = marks[f"Single value {i}"]
        assert page in single_pages and x == value_x and y > 14 * mm + 26
    assert len(marks["Audit event"]) == len(marks["Reasons: Timeout"]) == 1


@pytest.mark.parametrize("report", [AuditReportRequest(), AlarmReportRequest()])
@pytest.mark.parametrize(
    "ending", ["logout", "role", "disable", "reset", "cancel", "close", "write_error"]
)
def test_pending_export_rechecks_publication_and_cleans_up(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
    report: AuditReportRequest | AlarmReportRequest,
) -> None:
    app, identity, history = owners
    if isinstance(report, AlarmReportRequest):
        offer(history, [event()])
        role, next_role = Role.OPERATOR, Role.ENGINEER
    else:
        role, next_role = Role.ENGINEER, Role.OPERATOR
    actor = provision_account(identity, "Reviewer", role, TEST_PASSWORD)
    identity.login(actor.username, TEST_PASSWORD).result(WAIT)
    entered, release, cancel = Event(), Event(), Event()
    write = report_pdf.write_pdf

    def held(data: ReportData, path: Path, *, review: ReviewSignature | None) -> None:
        entered.set()
        assert release.wait(WAIT)
        if ending == "write_error":
            path.write_bytes(b"incomplete")
            raise OSError("Controlled export failure")
        write(data, path, review=review)

    monkeypatch.setattr(report_pdf, "write_pdf", held)
    destination = tmp_path / "report.pdf"
    destination.write_bytes(b"previous")
    future = app.export_report(report, destination, "en", cancel=cancel)
    try:
        assert entered.wait(WAIT)
        if ending == "logout":
            identity.logout()
        elif ending in ("role", "disable", "reset"):
            identity.login("Admin", TEST_PASSWORD).result(WAIT)
            if ending == "role":
                identity.set_role(actor.account_id, next_role).result(WAIT)
            elif ending == "disable":
                identity.set_enabled(actor.account_id, False).result(WAIT)
            else:
                identity.reset_password(
                    actor.account_id, TEST_PASSWORD + " reset"
                ).result(WAIT)
        elif ending == "cancel":
            cancel.set()
        elif ending == "close":
            assert not app.close().done()
        release.set()
        with pytest.raises(
            (CancelledError, StaleSessionError)
            if ending in ("cancel", "close")
            else OSError
            if ending == "write_error"
            else StaleSessionError
        ):
            future.result(WAIT)
        assert destination.read_bytes() == b"previous"
        assert not list(tmp_path.glob("*.tmp"))
    finally:
        release.set()
