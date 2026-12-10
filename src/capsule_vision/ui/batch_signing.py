"""Review exactly one frozen Production report and explicitly sign it."""

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    Slot,
)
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
    display_value,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language

from .future_delivery import FutureDelivery
from .identity_controls import identity_feedback
from .style import Style


class _SummaryRows(QAbstractTableModel):
    def __init__(
        self, summary: InspectionSummary, language: Language, table: QTableView
    ):
        super().__init__(table)
        self.summary = summary
        self.language: Language = language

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
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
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
        self.resize(min(980, available.width() - 24), min(650, available.height() - 64))
        self.delivery = FutureDelivery()
        self.delivery.emitter.completed.connect(
            self._completed, Qt.ConnectionType.QueuedConnection
        )
        self.finished.connect(self.delivery.detach)
        self.destroyed.connect(self.delivery.detach, Qt.ConnectionType.DirectConnection)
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
        for group in (left[1:], right):
            if group:
                block = label(
                    "\n".join(f"{key}: {display_value(value)}" for key, value in group),
                    information,
                )
                block.setAlignment(
                    Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading
                )
                information.setStretchFactor(block, 1)
        self.table = QTableView()
        self.table.setAccessibleName(text("report_summary", language))
        self.table.setModel(_SummaryRows(summary, language, self.table))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(66)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for col, width in enumerate((194, 145, 145, 122, 86, 56, 56, 90)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        notices = "  ·  ".join(summary.notices(language))
        if notices:
            label(notices)
        account = identity.snapshot().account
        self.meaning = label(
            text("batch_review_meaning", language)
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
