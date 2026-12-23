"""Paginated A4 production reports. The export worker owns this canvas."""

from datetime import datetime
from itertools import zip_longest
from pathlib import Path

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

from capsule_vision.localization.languages import layout_direction

from .audit_presentation import disclosed_business_text
from .defect_records import Category
from .inspection_summary import ReviewSignature, display_value
from .report_content import AuditReportRow, ReportData, Table, Value
from .report_fonts import base_font, draw_line, text_width, wrap_text
from .report_identification import ExportIdentification

type _WrappedRow = list[list[str]]

_MARGIN = 14 * mm
_SIZE = 10.0
_LINE = 14.0
_PAD = 6.0
_ROW_PAD = 6.0
_BOTTOM = _MARGIN + 26


def _matrix_columns(
    data: ReportData, body: float
) -> list[tuple[tuple[Category, ...], list[float]]]:
    """Repeat Run, Inspected and NG in every group of readable category columns."""
    groups: list[tuple[tuple[Category, ...], list[float]]] = []
    keys: list[Category] = []
    widths: list[float] = []
    inspected, ng = data.positions.inspected, data.positions.channel_ng
    fixed = [
        144.0,
        max(
            66.0,
            text_width(str(inspected), _SIZE) + 2 * _PAD,
            text_width(data.t("report_inspected"), _SIZE) + 2 * _PAD + 1,
        ),
        max(54.0, text_width(str(ng), _SIZE) + 2 * _PAD),
    ]
    available = body - sum(fixed)
    category_widths = {
        key: max(68, min(118, text_width(name, _SIZE) + 2 * _PAD))
        for key, name in data.category_names().items()
    }
    if sum(category_widths.values()) <= available:
        # Share spare width across the whole table when all categories fit.
        columns = [*fixed, *category_widths.values()]
        extra = (body - sum(columns)) / len(columns)
        return [(tuple(category_widths), [width + extra for width in columns])]

    def finish() -> None:
        extra = (available - sum(widths)) / len(widths)
        groups.append((tuple(keys), [*fixed, *(w + extra for w in widths)]))

    for key, width in category_widths.items():
        if widths and sum(widths) + width > available:
            finish()
            keys, widths = [], []
        keys.append(key)
        widths.append(width)
    finish()
    return groups


def _wrap(value: Value, width: float, size: float) -> list[str]:
    return wrap_text(display_value(value), width, size)


def _band_height(cells: list[list[str]]) -> float:
    return max(map(len, cells)) * _LINE + _ROW_PAD


class _Pages:
    def __init__(self, data: ReportData, path: Path, *, sample: bool = False):
        self.data = data
        self.sample = sample
        self.rtl = layout_direction(data.language) == "rtl"
        self.width, self.height = landscape(A4)
        self.body = self.width - 2 * _MARGIN
        self.top = self.height - _MARGIN - 59
        self.identification = ExportIdentification.create()
        self.canvas = Canvas(
            str(path),
            pagesize=(self.width, self.height),
            pageCompression=1,
            lang=data.language,
        )
        self.title = data.title
        self.canvas.setTitle(self.title)
        self.canvas.setCreator("Capsule Vision Inspection")
        self.y = 0.0
        self.page()

    def _x(self, x: float) -> float:
        return self.width - x if self.rtl else x

    def _line(
        self, x: float, y: float, value: str, size: float, *, end: bool = False
    ) -> None:
        """Coordinates start at the reading edge. Keep source and table order logical."""
        draw_line(self.canvas, self._x(x), y, value, size, right=self.rtl != end)

    def page(self) -> None:
        self.data.check()
        c = self.canvas
        if self.y:
            c.showPage()
        if self.sample:
            # Paint before the document, with graphics state isolated from all
            # text/table content. Only an explicit engineering renderer opts in.
            c.saveState()
            c.translate(self.width / 2, self.height / 2)
            c.rotate(30)
            c.setFillColorRGB(0.5, 0.5, 0.5, alpha=0.12)
            c.setFont(base_font(), 64)
            c.drawCentredString(0, -22, "SAMPLE")
            c.restoreState()
        c.setFillColorRGB(0.38, 0.40, 0.43)
        self._line(
            _MARGIN, self.height - _MARGIN - 8.5, "Capsule Vision Inspection", 8.5
        )
        for offset, key, value in (
            (
                8.5,
                "report_workstation",
                self.identification.workstation or self.data.t("unavailable"),
            ),
            (22, "report_reference", self.identification.reference),
        ):
            self._line(
                self.width - _MARGIN,
                self.height - _MARGIN - offset,
                f"{self.data.t(key)}: {value}",
                8.5,
                end=True,
            )
        c.setFillColorRGB(0.16, 0.25, 0.34)
        self._line(_MARGIN, self.height - _MARGIN - 33, self.title, 17)
        c.setStrokeColorRGB(0.78, 0.80, 0.82)
        c.setLineWidth(0.5)
        c.line(_MARGIN, self.top + 14, self.width - _MARGIN, self.top + 14)
        # Forward-referenced forms give an exact total without retaining/replaying
        # page canvases or consuming the snapshot's row iterators a second time.
        # types-reportlab omits the form argument types; these calls use only a
        # string name and default bounds, and no extra endForm attributes.
        c.doForm(f"footer-{c.getPageNumber()}")  # pyright: ignore[reportUnknownMemberType]
        self.y = self.top

    def issuance_mark(self) -> None:
        """An underlined software name and explicit process label, never a signer."""
        c = self.canvas
        brand = "Capsule Vision Inspection"
        caption = brand + " · " + self.data.t("report_system_generated")
        size = 8.5
        x = (self.width - text_width(caption, size)) / 2
        c.saveState()
        c.setFillColorRGB(0.38, 0.40, 0.43)
        draw_line(c, x, _MARGIN, caption, size)
        c.setStrokeColorRGB(0.66, 0.68, 0.70)
        c.setLineWidth(0.5)
        c.line(
            x,
            _MARGIN - 2.5,
            x + text_width(brand, size),
            _MARGIN - 2.5,
        )
        c.line(x - 6, _MARGIN - 2.5, x - 6, _MARGIN + 8.5)
        c.line(x - 6, _MARGIN + 8.5, x - 2, _MARGIN + 8.5)
        c.restoreState()

    def save(self) -> None:
        c = self.canvas
        total = c.getPageNumber()
        c.showPage()
        for number in range(1, total + 1):
            self.data.check()
            c.beginForm(f"footer-{number}")  # pyright: ignore[reportUnknownMemberType]
            c.setStrokeColorRGB(0.78, 0.80, 0.82)
            c.setLineWidth(0.5)
            c.line(_MARGIN, _MARGIN + 13, self.width - _MARGIN, _MARGIN + 13)
            c.setFillColorRGB(0.38, 0.40, 0.43)
            self._line(
                _MARGIN,
                _MARGIN,
                f"{self.data.t('report_exported')}: {self.identification.exported.isoformat(' ', timespec='seconds')}",
                9,
            )
            if number == 1:
                self.issuance_mark()
            self._line(
                self.width - _MARGIN,
                _MARGIN,
                self.data.t("report_page_total").format(page=number, total=total),
                9,
                end=True,
            )
            c.endForm()  # pyright: ignore[reportUnknownMemberType]
        self.data.check()
        c.save()

    def paragraph(self, value: Value, *, size: float = 10, gap: float = 6) -> None:
        for line in _wrap(value, self.body, size):
            if self.y - size - 5 < _BOTTOM:
                self.page()
            self.canvas.setFillColorRGB(0.12, 0.19, 0.23)
            self._line(_MARGIN, self.y - size, line, size)
            self.y -= size + 5
        self.y -= gap

    def summary(self) -> None:
        groups = self.data.field_groups()
        groups[1].append(
            (
                self.data.t("report_as_of"),
                datetime.fromtimestamp(self.data.meta["observed"]),
            )
        )
        group_width = (self.body - 22) / 2
        label_widths = [
            min(
                group_width * 0.42,
                max(
                    (text_width(label, _SIZE) for label, _ in group),
                    default=0,
                )
                + 9,  # One point of tolerance avoids splitting an exact-width label.
            )
            for group in groups
        ]
        for pair in zip_longest(*groups):
            cells: list[tuple[float, list[str]]] = []
            for i, field in enumerate(pair):
                if field is None:
                    continue
                x = _MARGIN + i * (group_width + 22)
                label, value = field
                cells.extend(
                    (
                        (x, _wrap(label, label_widths[i] - 8, _SIZE)),
                        (
                            x + label_widths[i],
                            _wrap(value, group_width - label_widths[i], _SIZE),
                        ),
                    )
                )
            for line in range(max(len(lines) for _, lines in cells)):
                if self.y - _LINE < _BOTTOM:
                    self.page()
                self.canvas.setFillColorRGB(0.18, 0.20, 0.23)
                for x, lines in cells:
                    if line < len(lines):
                        self._line(x, self.y - _SIZE, lines[line], _SIZE)
                self.y -= _LINE
            self.y -= 4
        self.y -= 8

    def band(
        self,
        cells: list[list[str]],
        widths: list[float],
        *,
        head: bool = False,
        numeric: tuple[int, ...] = (),
        emphasize: bool = False,
        separator: bool = True,
    ) -> None:
        h = _band_height(cells)
        c = self.canvas
        if head:
            c.setFillColorRGB(0.94, 0.95, 0.96)
            c.rect(_MARGIN, self.y - h, self.body, h, fill=1, stroke=0)
            c.setFillColorRGB(0.16, 0.25, 0.34)
        else:
            if emphasize:
                c.setFillColorRGB(0.97, 0.97, 0.98)
                c.rect(_MARGIN, self.y - h, self.body, h, fill=1, stroke=0)
            c.setFillColorRGB(0.18, 0.20, 0.23)
        x = _MARGIN
        for column, (width, lines) in enumerate(zip(widths, cells, strict=True)):
            for i, line in enumerate(lines):
                # Keep numbers physically right aligned in either direction.
                end = column in numeric and not self.rtl
                self._line(
                    x + (width - _PAD if end else _PAD),
                    self.y - 13 - i * _LINE,
                    line,
                    _SIZE,
                    end=end,
                )
            x += width
        self.y -= h
        if separator:
            c.setStrokeColorRGB(0.84, 0.85, 0.87)
            c.line(_MARGIN, self.y, self.width - _MARGIN, self.y)

    def table(self, table: Table, widths: list[float] | None = None) -> None:
        if widths is None:
            weights = sum(table.widths)
            widths = [self.body * w / weights for w in table.widths]

        def cells(row: tuple[Value, ...], sizes: list[float]) -> list[list[str]]:
            return [
                _wrap(v, w - 2 * _PAD, _SIZE) for v, w in zip(row, sizes, strict=True)
            ]

        headers = cells(table.headers, widths)
        # Recorded labels are unbounded text. A repeated heading must leave room
        # for at least one data line; otherwise pagination cannot make progress.
        header_height = 21 + _band_height(headers)
        row_space = self.top - _BOTTOM - header_height
        if row_space < _LINE + _ROW_PAD:
            raise ValueError("Report table heading is too tall for an A4 page")

        def heading() -> None:
            self.canvas.setFillColorRGB(0.15, 0.31, 0.39)
            self._line(_MARGIN, self.y - 12, table.title, 12)
            self.y -= 21
            self.band(headers, widths, head=True, numeric=table.numeric_columns)

        count = 0
        for row in table.rows:
            self.data.check()
            count += 1
            values = row.values if isinstance(row, AuditReportRow) else row
            sections: list[tuple[list[_WrappedRow], list[float], _WrappedRow]] = [
                ([cells(values, widths)], widths, [])
            ]
            if isinstance(row, AuditReportRow):
                for fields in row.detail_tables:
                    weights = (
                        (0.24, 0.38, 0.38) if len(fields.headers) == 3 else (0.4, 0.6)
                    )
                    sizes = [self.body * weight for weight in weights]
                    sections.append(
                        (
                            [cells(value, sizes) for value in fields.rows],
                            sizes,
                            cells(fields.headers, sizes),
                        )
                    )
                if row.detail:
                    sections.append(
                        (
                            [[_wrap(row.detail, self.body - 2 * _PAD, _SIZE)]],
                            [self.body],
                            [],
                        )
                    )
            height = sum(
                (_band_height(titles) if titles else 0)
                + sum(_band_height(lines) for lines in rows)
                for rows, _, titles in sections
            )
            if count == 1:
                # Keep the first event with its heading. An event larger than a
                # whole page can instead start here and continue on the next.
                required = height if height <= row_space else _LINE + _ROW_PAD
                if self.y - header_height - required < _BOTTOM:
                    self.page()
                heading()
            if self.y - height < _BOTTOM and height <= row_space:
                self.page()
                heading()
            for section, (rows, sizes, titles) in enumerate(sections):
                title_height = _band_height(titles) if titles else 0
                if row_space < title_height + _LINE + _ROW_PAD:
                    raise ValueError("Audit detail heading is too tall for an A4 page")
                heading_pending = bool(titles)
                for index, lines in enumerate(rows):
                    if titles:
                        row_height = _band_height(lines)
                        reserved = title_height if heading_pending else 0
                        if (
                            row_height <= row_space - title_height
                            and self.y - _BOTTOM < reserved + row_height
                        ):
                            self.page()
                            heading()
                            heading_pending = True
                    while any(lines):
                        reserved = title_height if heading_pending else 0
                        fit = int((self.y - _BOTTOM - _ROW_PAD - reserved) // _LINE)
                        if fit < 1:
                            self.page()
                            heading()
                            heading_pending = bool(titles)
                            fit = int(
                                (self.y - _BOTTOM - _ROW_PAD - title_height) // _LINE
                            )
                        if heading_pending:
                            self.band(titles, sizes, head=True)
                            heading_pending = False
                        self.band(
                            [v[:fit] for v in lines],
                            sizes,
                            numeric=table.numeric_columns if section == 0 else (),
                            emphasize=table.emphasize_first and count == 1,
                            separator=section == len(sections) - 1
                            and index == len(rows) - 1
                            and all(len(v) <= fit for v in lines),
                        )
                        lines = [v[fit:] for v in lines]
        if not count:
            if self.y - header_height - _LINE - _ROW_PAD < _BOTTOM:
                self.page()
            heading()
            self.band([[self.data.t("export_none")]], [self.body])
        self.y -= 14

    def signatures(self) -> None:
        if self.y - 84 < _BOTTOM:
            self.page()
        c = self.canvas
        width = (self.body - 36) / 2
        c.setFillColorRGB(0.18, 0.20, 0.23)
        c.setStrokeColorRGB(0.65, 0.67, 0.70)
        for i, key in enumerate(("customer_prepared", "customer_reviewed")):
            x = _MARGIN + i * (width + 36)
            caption = self.data.t(key).rstrip("_ ")
            for offset, label in (
                (26, caption),
                (62, self.data.t("report_signature_date")),
            ):
                self._line(x, self.y - offset, label, _SIZE)
                start = x + text_width(label, _SIZE) + 10
                c.line(
                    self._x(start),
                    self.y - offset - 2,
                    self._x(x + width),
                    self.y - offset - 2,
                )
        self.y -= 84


def write_pdf(
    data: ReportData,
    path: Path,
    *,
    sample: bool = False,
    review: ReviewSignature | None = None,
) -> None:
    """Render a report; sample marking is an explicit engineering-only opt-in."""
    pages = _Pages(data, path, sample=sample)
    pages.summary()
    if data.scope in ("batch", "defects"):
        pages.paragraph(data.t("customer_count_basis"), gap=4)
    if data.scope == "defects":
        pages.paragraph(data.t("customer_category_overlap"), gap=4)
        for i, (keys, widths) in enumerate(_matrix_columns(data, pages.body)):
            if i:
                pages.page()
            pages.table(data.table(keys), widths)
    else:
        pages.table(data.table())
    for note in data.notes():
        pages.paragraph(note, gap=4)
    if data.scope == "batch":
        if review is not None:
            pages.paragraph(
                review.caption(data.language, disclose=disclosed_business_text)
            )
        pages.signatures()
    data.check()
    pages.save()
