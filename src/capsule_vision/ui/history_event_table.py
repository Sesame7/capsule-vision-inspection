"""Local calendar presentation and the two read-only event tables in Records."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from html import escape
from itertools import islice
from math import ceil

from PySide6.QtCore import (
    QDate,
    QDateTime,
    QEvent,
    QObject,
    QSize,
    Qt,
    QTimer,
    QTimeZone,
)
from PySide6.QtGui import QTextTable
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.application.audit_presentation import AuditDetailTable
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.localization.record_text import readable_value as readable_value
from capsule_vision.localization.record_text import record_reason as record_reason

from .direction import column_heading_alignment, technical_columns
from .history_result_filter import RecordsFilterCombo
from .image_tools import navigation_image_icon
from .style import Style, theme_colors


def local_day_bounds(day: QDate) -> tuple[int, int | None]:
    """Half-open local calendar day, including DST gaps, folds and skipped dates."""
    zone = QTimeZone.systemTimeZone()

    def boundary(date: QDate) -> int:
        instant = date.startOfDay(zone)
        while (
            date.isValid() and not instant.isValid()
        ):  # A date can be skipped at the dateline.
            date = date.addDays(1)
            instant = date.startOfDay(zone)
        if not instant.isValid():
            raise ValueError("Invalid local calendar date")
        return instant.toSecsSinceEpoch()

    return boundary(day), None if day == QDate(9999, 12, 31) else boundary(
        day.addDays(1)
    )


def audit_utc_bound(stamp: int | None) -> str:
    if stamp is None:
        return ""
    # Match the owner's ISO +00:00 storage format for its lexical range query.
    return (
        QDateTime.fromSecsSinceEpoch(stamp, QTimeZone.utc()).toString(
            "yyyy-MM-ddTHH:mm:ss"
        )
        + "+00:00"
    )


def record_time(stamp: str | float, *, milliseconds: bool = False) -> tuple[str, str]:
    """Return a compact local caption and its full timestamp with UTC offset."""
    try:
        instant = (
            datetime.fromisoformat(stamp)
            if isinstance(stamp, str)
            else datetime.fromtimestamp(stamp, UTC)
        )
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        local = instant.astimezone()
    except ValueError, OSError, OverflowError:
        return str(stamp), str(stamp)  # Preserve an unreadable stored observation.
    caption = (
        local.strftime("%m-%d %H:%M:%S.%f")[:-3]
        if milliseconds
        else local.strftime("%Y-%m-%d %H:%M:%S")
    )
    return caption, local.isoformat(sep=" ", timespec="microseconds")


# Header, shortest usable sample, common sample, share of spare width.
type RecordColumn = tuple[str, str, str, int]


def fit_record_columns(
    table: QTableWidget | QTreeWidget,
    columns: tuple[RecordColumn, ...],
    *,
    padding: int = 2 * Style.space,
) -> None:
    """Fit visible columns to the viewport using header and sample widths."""
    if not columns:
        return
    body = table.fontMetrics()
    header = (
        table.header() if isinstance(table, QTreeWidget) else table.horizontalHeader()
    )
    headings: list[int] = []
    minimums: list[int] = []
    preferred: list[int] = []
    for col, (_, short, common, _) in enumerate(columns):
        heading = max(header.minimumSectionSize(), header.sectionSizeHint(col))
        headings.append(heading)
        minimum = max(heading, body.horizontalAdvance(short) + padding)
        minimums.append(minimum)
        preferred.append(max(minimum, body.horizontalAdvance(common) + padding))
    weights = tuple(weight for _, _, _, weight in columns)
    available = table.viewport().width()
    if available >= sum(preferred):
        widths = preferred
    elif available >= sum(minimums):
        widths = minimums
        weights = tuple(p - m for m, p in zip(minimums, preferred, strict=True))
    elif available >= sum(headings):
        widths = headings
        weights = tuple(m - h for m, h in zip(minimums, headings, strict=True))
    else:
        widths = [header.minimumSectionSize()] * len(columns)
        weights = tuple(h - base for h, base in zip(headings, widths, strict=True))
    extra = max(0, available - sum(widths))
    total, used = max(1, sum(weights)), 0
    for col, (base, weight) in enumerate(zip(widths, weights, strict=True)):
        width = base + extra * (used + weight) // total - extra * used // total
        used += weight
        if table.columnWidth(col) != width:
            table.setColumnWidth(col, width)


class RecordsPage(QWidget):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName(name + "Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(Style.small)
        bar = self.filter_bar = QHBoxLayout()
        bar.setSpacing(Style.small)
        root.addLayout(bar)
        self.kind = RecordsFilterCombo()
        self.kind.setObjectName("recordFilter")
        self.kind.currentTextChanged.connect(self.kind.setToolTip)
        self.kind.setMinimumHeight(Style.touch)
        self.kind.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.kind.setMaximumWidth(208)
        bar.addWidget(self.kind)
        bar.addStretch(1)
        self.newer, self.older, self.refresh_button = (
            QPushButton(),
            QPushButton(),
            QPushButton(),
        )
        for b in (self.newer, self.older, self.refresh_button):
            b.setFixedSize(Style.touch, Style.touch)
            bar.addWidget(b)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.hide()
        root.addWidget(self.message)

    def navigation_language(self, language: Language) -> None:
        for b, icon, key in (
            (self.newer, "previous", "previous_page"),
            (self.older, "next", "next_page"),
            (self.refresh_button, "refresh", "history_refresh"),
        ):
            b.setIcon(navigation_image_icon(self, icon, theme_colors(self).primary))
            b.setIconSize(QSize(Style.icon, Style.icon))
            b.setAccessibleName(text(key, language))
            b.setToolTip(b.accessibleName())


class HistoryEventTable(RecordsPage):
    _DETAIL_BATCH = 48

    def __init__(self, name: str) -> None:
        super().__init__(name)
        root = self.layout()
        assert isinstance(root, QVBoxLayout)
        self.table = QTableWidget(0, 5)
        self.table.setObjectName(name + "Records")
        technical_columns(self.table, 0)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.table.horizontalHeader().setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._columns: tuple[RecordColumn, ...] = ()
        self.table.viewport().installEventFilter(self)
        root.addWidget(self.table, 3)
        self.details = QTextEdit()
        self._detail_timer = QTimer(self)
        self._detail_timer.timeout.connect(self._append_detail_rows)
        self._pending_rows: Iterator[tuple[str, ...]] = iter(())
        self._pending_table: QTextTable | None = None
        self.details.setObjectName("recordDetails")
        self.details.setReadOnly(True)
        self.details.setTabChangesFocus(True)
        root.addWidget(self.details)
        self.details.hide()

    def columns(self, language: Language, columns: tuple[RecordColumn, ...]) -> None:
        self._columns = columns
        for col, (key, _, _, _) in enumerate(columns):
            caption = text(key, language)
            item = QTableWidgetItem(caption)
            item.setTextAlignment(column_heading_alignment(self.table, col))
            full_key = {
                "short_time": "audit_time",
                "records_user": "identity_username",
            }.get(key, key)
            full = text(full_key, language)
            item.setToolTip(full)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, full)
            self.table.setHorizontalHeaderItem(col, item)
        fit_record_columns(self.table, columns)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange)
            and watched is self.table.viewport()
        ):
            fit_record_columns(self.table, self._columns)
        return super().eventFilter(watched, event)

    def set_values(
        self, row: int, values: tuple[str, ...], descriptions: dict[int, str]
    ) -> None:
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            full = descriptions.get(column, value)
            item.setToolTip(full)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, full)
            self.table.setItem(row, column, item)

    def clear_details(self) -> None:
        self._stop_detail_rows()
        self.details.clear()
        self.details.setToolTip("")
        self.details.setAccessibleDescription("")
        self.details.hide()

    def _stop_detail_rows(self) -> None:
        self._detail_timer.stop()
        self._pending_table = None
        self._pending_rows = iter(())

    def _append_detail_rows(self) -> None:
        table = self._pending_table
        batch = tuple(islice(self._pending_rows, self._DETAIL_BATCH))
        if table is None or not batch:
            self._stop_detail_rows()
            return
        cursor = table.lastCursorPosition()
        cursor.beginEditBlock()
        first = table.rows()
        table.appendRows(len(batch))
        for row, values in enumerate(batch, start=first):
            for column, value in enumerate(values):
                table.cellAt(row, column).firstCursorPosition().insertText(value)
        cursor.endEditBlock()

    def show_details(
        self,
        language: Language,
        fields: tuple[tuple[str, str], ...],
        *,
        tables: tuple[AuditDetailTable, ...] = (),
        notices: tuple[str, ...] = (),
        description: str = "",
        caption: Callable[[str, Language], str] = text,
    ) -> None:
        self._stop_detail_rows()
        leading = "right" if self.isRightToLeft() else "left"
        direction = "rtl" if self.isRightToLeft() else "ltr"
        lines = [f"<p style='margin: 2px 0'>{escape(notice)}</p>" for notice in notices]
        for table in tables:
            visible = iter(table.rows)
            progressive = len(tables) == 1 and len(table.rows) > self._DETAIL_BATCH
            widths = (28, 36, 36) if len(table.headers) == 3 else (40, 60)
            headings = "".join(
                f'<th align="{leading}" width="{width}%">{escape(value)}</th>'
                for width, value in zip(widths, table.headers, strict=True)
            )
            rows = "".join(
                "<tr>"
                + "".join(
                    "<td><span style='white-space: pre-wrap'>"
                    + escape(value)
                    + "</span></td>"
                    for value in row
                )
                + "</tr>"
                for row in (
                    islice(visible, self._DETAIL_BATCH) if progressive else visible
                )
            )
            if progressive:
                self._pending_rows = visible
            lines.append(
                f'<table dir="{direction}" width="100%" cellpadding="3" cellspacing="1">'
                f"<tr>{headings}</tr>{rows}</table>"
            )
        for key, value in fields:
            if value:
                label = f"<b>{escape(caption(key, language))}</b> " if key else ""
                lines.append(
                    f"<p style='margin: 2px 0'>{label}<span style='white-space: pre-wrap'>{escape(value)}</span></p>"
                )
        if not lines:
            self.clear_details()
            return
        self.details.show()
        self.details.setToolTip(description)
        self.details.setAccessibleDescription(description)
        self.details.setHtml("".join(lines))
        if len(tables) == 1 and len(tables[0].rows) > self._DETAIL_BATCH:
            frame = self.details.document().rootFrame().childFrames()[0]
            assert isinstance(frame, QTextTable)
            self._pending_table = frame
            self._detail_timer.start(0)
        height = (
            ceil(self.details.document().size().height())
            + 2 * self.details.frameWidth()
        )
        self.details.setFixedHeight(
            min(height, 8 * self.details.fontMetrics().lineSpacing())
        )
        self.details.verticalScrollBar().setValue(0)
