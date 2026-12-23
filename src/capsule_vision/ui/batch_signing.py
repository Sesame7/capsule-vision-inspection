"""Review exactly one frozen Production report and explicitly sign it."""

from datetime import datetime

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    Slot,
)
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.application.batch_review import BatchInformationConflict
from capsule_vision.application.history import ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import IdentityError, Role
from capsule_vision.application.inspection_summary import (
    HEADERS,
    InspectionSummary,
    ReviewSignature,
    Value,
    display_value,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language

from .direction import technical_columns, technical_run
from .future_delivery import FutureDelivery
from .identity_controls import identity_feedback
from .style import Style


def position_count_hint(language: Language) -> str:
    """Batch totals use completed group positions even in per-cycle display mode."""
    formula = technical_run("OK + NG", language)
    return f"{text('report_inspected', language)} = {formula} · {text('pilot_channels_help', language)}"


def _wrapped_heading(caption: str, metrics: QFontMetrics) -> str:
    """Split at one word boundary, keeping the two lines as even as possible."""
    options = (
        (caption[:i], caption[i + 1 :]) for i, char in enumerate(caption) if char == " "
    )
    lines = min(
        options,
        key=lambda pair: max(metrics.horizontalAdvance(line) for line in pair),
        default=(caption,),
    )
    return "\n".join(lines)


class _SummaryRows(QAbstractTableModel):
    def __init__(
        self, summary: InspectionSummary, language: Language, table: QTableView
    ):
        super().__init__(table)
        self.summary = summary
        self.language: Language = language
        self.headings = [text(key, language) for key in HEADERS]

    def wrap_headings(self, metrics: QFontMetrics, widths: list[int]) -> None:
        # The first column must accommodate the run outcome and any warning.
        # Wrapping the longer account and result headings saves more space.
        for column in (3, 4, 7):
            label = self.headings[column]
            if metrics.horizontalAdvance(label) > widths[column]:
                self.headings[column] = _wrapped_heading(label, metrics)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 3, 7)

    def rowCount(
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return (
            0 if parent is not None and parent.isValid() else len(self.summary.runs) + 1
        )

    def columnCount(
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return 0 if parent is not None and parent.isValid() else len(HEADERS)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if (
            index.isValid()
            and role == Qt.ItemDataRole.TextAlignmentRole
            and index.column() >= 4
        ):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if index.isValid() and role in (
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.ToolTipRole,
            Qt.ItemDataRole.AccessibleTextRole,
        ):
            return display_value(
                self.summary.row(index.row(), self.language)[index.column()]
            )
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if orientation != Qt.Orientation.Horizontal or not 0 <= section < len(HEADERS):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.headings[section]
        if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return text(HEADERS[section], self.language)
        return None


class BatchSigningDialog(QDialog):
    def __init__(
        self,
        history: ProductionHistory,
        identity: LocalIdentity,
        summary: InspectionSummary,
        revision: int,
        language: Language,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.history, self.identity, self.summary = history, identity, summary
        self.revision = revision
        self.language: Language = language
        self.busy = False
        self.setWindowTitle(text("batch_review_action", language))
        available = self.screen().availableGeometry().size()
        self.delivery = FutureDelivery()
        self.delivery.connect(self, self._completed)
        self.finished.connect(self.delivery.detach)
        layout = QVBoxLayout(self)

        def label(value: str, row: QHBoxLayout | QVBoxLayout = layout) -> QLabel:
            widget = QLabel(value)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            widget.setWordWrap(True)
            row.addWidget(widget)
            return widget

        title = label(f"{text('report_summary', language)} · {summary.label}")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        left, right = summary.field_groups(language)
        information = QHBoxLayout()
        layout.addLayout(information)

        def detail(value: Value) -> str:
            caption = display_value(value)
            return (
                technical_run(caption, language)
                if isinstance(value, datetime)
                else caption
            )

        for group in (left[1:], right):
            if group:
                block = label(
                    "\n".join(f"{key}: {detail(value)}" for key, value in group),
                    information,
                )
                block.setAlignment(
                    Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading
                )
                information.setStretchFactor(block, 1)
        self.table = QTableView()
        self.table.setObjectName("batchReview")
        self.table.setAccessibleName(text("report_summary", language))
        rows = _SummaryRows(summary, language, self.table)
        self.table.setModel(rows)
        self.table.setWordWrap(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        technical_columns(self.table, 1, 2, 4, 5, 6, 7)
        layout.addWidget(self.table, 1)
        self.table.ensurePolished()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # The first column can carry both an outcome and a second-line warning.
        # Measure the distinct captions, keeping the table model lazy.
        metrics = self.table.fontMetrics()
        self.table.verticalHeader().setDefaultSectionSize(
            max(66, 2 * metrics.lineSpacing() + 2 * Style.small)
        )
        labels = [text("customer_batch_total", language)]
        outcomes = {run.outcome for run in summary.runs}
        last = summary.runs[-1].number if summary.runs else 1
        run_label = f"{text('export_run', language)} {last}"
        labels.append(run_label)
        for outcome, key in (
            ("interrupted", "report_interrupted"),
            ("fault", "state_FAULT"),
        ):
            if outcome in outcomes:
                labels.append(f"{run_label} · {text(key, language)}")
        if any(run.uncertain for run in summary.runs):
            labels.append(text("run_uncertain_totals", language))
        timestamp = "2000-12-31 23:59:59"
        samples = (
            max(labels, key=metrics.horizontalAdvance),
            timestamp,
            timestamp,
            "Operator01",
            "999,999",
            "99,999",
            "99,999",
            "100.00%",
        )
        margins = layout.contentsMargins()
        overhead = (
            2 * self.table.frameWidth()
            + margins.left()
            + margins.right()
            + self.table.verticalScrollBar().sizeHint().width()
        )
        available_width = available.width() - 2 * Style.space
        values = [
            metrics.horizontalAdvance(sample) + 2 * Style.space for sample in samples
        ]

        def size_columns() -> int:
            for column, width in enumerate(values):
                self.table.setColumnWidth(
                    column, max(header.sectionSizeHint(column) + Style.small, width)
                )
            return header.length() + overhead

        preferred = size_columns()
        if preferred > available_width:
            rows.wrap_headings(header.fontMetrics(), values)
            preferred = size_columns()
        if preferred > available_width:
            # Both parts of a timestamp fit on separate lines in the existing
            # two-line rows. Keep the underlying timestamp and its tooltip intact.
            values[1] = values[2] = (
                metrics.horizontalAdvance("2000-12-31") + 2 * Style.space
            )
            preferred = size_columns()
        self.resize(
            min(max(980, preferred), available_width),
            min(650, available.height() - 64),
        )
        header.setStretchLastSection(True)
        self.count_basis = label(position_count_hint(language))
        self.count_basis.setProperty("role", "secondary")
        notices = "  ·  ".join(summary.notices(language))
        if notices:
            label(notices)
        account = identity.snapshot().account
        self.meaning = label(
            text("batch_review_confirmation", language)
            + (" · " + account.full_name if account and account.full_name else "")
        )
        form = QFormLayout()
        layout.addLayout(form)
        self.username, self.password = QLineEdit(), QLineEdit()
        for key, field in (
            ("identity_username", self.username),
            ("identity_password", self.password),
        ):
            field.setMinimumHeight(Style.touch)
            field.setAccessibleName(text(key, language))
            form.addRow(text(key, language), field)
        self.username.setMaxLength(64)
        self.password.setMaxLength(1024)
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.finished.connect(self.password.clear)
        self.status = label("")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.sign = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.sign.setText(text("batch_review_sign", language))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            text("cancel", language)
        )
        for button in self.buttons.buttons():
            button.setMinimumHeight(Style.touch)
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self._submit)
        layout.addWidget(self.buttons)
        if not account or not account.full_name:
            self.status.setText(text("batch_review_name_required", language))
            self.sign.setEnabled(False)
        else:
            self.status.hide()
        self.username.setFocus()

    @Slot()
    def _submit(self) -> None:
        if self.busy or not self.sign.isEnabled():
            return
        password = self.password.text()
        self.password.clear()
        try:
            future = self.identity.sign_batch(
                self.history,
                self.summary,
                self.username.text(),
                password,
                revision=self.revision,
            )
        except IdentityError as error:
            self._feedback(identity_feedback(error))
            return
        self.busy = True
        self.buttons.setEnabled(False)
        self._feedback("identity_working")
        self.delivery.watch("sign", future)

    def _feedback(self, key: str) -> None:
        self.status.setText(text(key, self.language))
        self.status.show()

    @Slot(str, object, object)
    def _completed(self, token: str, value: object, error: object) -> None:
        self.busy = False
        current = self.identity.snapshot()
        if self.revision != current.revision or not current.permits(Role.ENGINEER):
            self.reject()
        elif isinstance(value, ReviewSignature) and error is None:
            self.accept()
        else:
            self.buttons.setEnabled(True)
            if isinstance(error, BatchInformationConflict):
                self.sign.setEnabled(False)
                self._feedback("batch_review_changed")
            else:
                self._feedback(identity_feedback(error))
