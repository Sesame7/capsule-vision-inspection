"""The single nullable date range and searchable Batch picker shared by Records."""

from dataclasses import replace

from PySide6.QtCore import QDate, QEvent, QLocale, QSize, Qt, Signal, Slot
from PySide6.QtGui import QColor, QKeyEvent, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from capsule_vision.application.history import HistoryReader
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import Role
from capsule_vision.application.records_query import (
    BatchChoice,
    BatchChoices,
    RecordsScope,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language

from .direction import LTR, popup_below, technical_run
from .future_delivery import FutureDelivery
from .history_event_table import local_day_bounds
from .image_tools import image_icon, navigation_image_icon
from .style import Style, theme_colors


def set_filter_button_caption(
    button: QPushButton, field: str, value: str, *, stored: bool
) -> None:
    """Fit translated scopes in full and bound only operator-supplied names."""
    metrics = button.fontMetrics()
    # Leave space for the search icon and the native button padding.
    inset = 48
    width = max(Style.touch, metrics.horizontalAdvance(value) + inset)
    button.setFixedWidth(min(width, 208) if stored else width)
    visible = (
        metrics.elidedText(value, Qt.TextElideMode.ElideRight, button.width() - inset)
        if stored
        else value
    )
    button.setText(visible.replace("&", "&&"))
    button.setToolTip(value)
    button.setAccessibleName(f"{field} · {value}")


def _selectable(item: QListWidgetItem | None) -> bool:
    required = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    return item is not None and (item.flags() & required) == required


class _BatchChoiceList(QListWidget):
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not _selectable(
            self.currentItem()
        ):
            # Keep an unhandled activation from triggering the enclosing menu action.
            event.accept()
            return
        super().keyPressEvent(event)


class OptionalDate(QLineEdit):
    changed = Signal()

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.setLayoutDirection(LTR)
        self.language: Language = "zh"
        self.value: QDate | None = None
        self.setClearButtonEnabled(True)
        self.setMinimumHeight(Style.touch)
        self._size_field()
        self.calendar = QCalendarWidget()
        self.calendar.setObjectName("historyCalendar")
        self.calendar.setVerticalHeaderFormat(
            QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
        )
        self.calendar.setMinimumSize(8 * Style.touch, 8 * Style.touch)
        self.popup = QMenu(self)
        action = QWidgetAction(self.popup)
        action.setDefaultWidget(self.calendar)
        self.popup.addAction(action)
        self.open_calendar = self.addAction(
            image_icon("calendar", theme_colors(self).primary),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self.open_calendar.triggered.connect(self._open)
        self.calendar.clicked.connect(self.set_date)
        self.calendar.activated.connect(self.set_date)
        self.textChanged.connect(self._typed)

    def set_date(self, date: QDate | None) -> None:
        self.setText(date.toString("yyyy-MM-dd") if date else "")
        self.popup.hide()

    def _size_field(self) -> None:
        # Leave room for both the calendar and the clear action after styling
        # installs the actual font. The clear affordance must not hide the year.
        self.setFixedWidth(
            max(
                self.fontMetrics().horizontalAdvance("2000-00-00") + 72,
                min(
                    208,
                    self.fontMetrics().horizontalAdvance(self.placeholderText()) + 48,
                ),
            )
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._size_field()

    def _open(self) -> None:
        self.calendar.setSelectedDate(self.value or QDate.currentDate())
        popup_below(self.popup, self)
        self.calendar.setFocus()

    def _typed(self, value: str) -> None:
        date = QDate.fromString(value, "yyyy-MM-dd") if value else None
        valid = date is None or date.isValid()
        if valid and date != self.value:
            self.value = date
            self.changed.emit()
        self._present_date(not valid)

    def _present_date(self, invalid: bool) -> None:
        label = text(self.key, self.language)
        hint = "YYYY-MM-DD"
        if invalid:
            hint = (
                text("records_invalid_date", self.language)
                + " · "
                + (
                    text("records_date_retained", self.language).format(
                        date=technical_run(
                            self.value.toString("yyyy-MM-dd"), self.language
                        )
                    )
                    if self.value is not None
                    else text("records_date_unset", self.language)
                )
            )
        self.setToolTip(label + " · " + hint)
        self.setAccessibleDescription(hint)
        if bool(self.property("dateInvalid")) != invalid:
            self.setProperty("dateInvalid", invalid)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def set_language(self, language: Language) -> None:
        self.language = language
        label = text(self.key, language)
        self.setPlaceholderText(label)
        self._size_field()
        self.setAccessibleName(label)
        self._present_date(bool(self.property("dateInvalid")))
        self.calendar.setLocale(QLocale("zh_TW" if language == "lzh" else language))
        self.calendar.setAccessibleName(label)
        self.calendar.setFirstDayOfWeek(self.calendar.locale().firstDayOfWeek())
        color = theme_colors(self).primary
        day_format = QTextCharFormat()
        day_format.setForeground(QColor(color))
        for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
            self.calendar.setWeekdayTextFormat(day, day_format)
        for name, icon in (
            ("qt_calendar_prevmonth", "previous"),
            ("qt_calendar_nextmonth", "next"),
        ):
            button = self.calendar.findChild(QToolButton, name)
            if button is not None:
                button.setIcon(navigation_image_icon(self.calendar, icon, color))
                button.setIconSize(QSize(Style.icon, Style.icon))
        self.open_calendar.setToolTip(label)
        self.open_calendar.setText(label)
        self.open_calendar.setIcon(image_icon("calendar", theme_colors(self).primary))


class RecordsFilters(QWidget):
    changed = Signal()

    def __init__(
        self, history: HistoryReader | None, identity: LocalIdentity | None = None
    ) -> None:
        super().__init__()
        self.history = history
        self.identity = identity
        self._revision: int | None = None
        self.language: Language = "zh"
        self.scope = RecordsScope()
        self._requested_scope = self.scope
        self.label = ""
        self._token = 0
        self._busy = False
        self._cursor: tuple[float, str] | None = None
        self._previous: list[tuple[float, str] | None] = []
        self._choices = BatchChoices((), False, True, False)
        self._delivery = FutureDelivery()
        self._delivery.connect(self, self._completed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(Style.small)
        self.start = OptionalDate("records_from")
        self.end = OptionalDate("records_to")
        self.batch = QPushButton()
        self.batch.setObjectName("recordsBatch")
        self.batch.setFixedHeight(Style.touch)
        for widget in (self.start, self.end, self.batch):
            row.addWidget(widget)
        self.popup = QMenu(self)
        panel = QWidget()
        panel.setFixedWidth(360)
        content = QVBoxLayout(panel)
        content.setContentsMargins(Style.small, Style.small, Style.small, Style.small)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(Style.touch)
        content.addWidget(self.search)
        self.choices = _BatchChoiceList()
        self.choices.setObjectName("reportBatches")
        self.choices.setMinimumHeight(6 * Style.touch)
        content.addWidget(self.choices)
        self.previous, self.next = QPushButton(), QPushButton()
        paging = QHBoxLayout()
        paging.addStretch()
        for button in (self.previous, self.next):
            button.setFixedSize(Style.touch, Style.touch)
            paging.addWidget(button)
        content.addLayout(paging)
        action = QWidgetAction(self.popup)
        action.setDefaultWidget(panel)
        self.popup.addAction(action)
        self.batch.clicked.connect(self._open)
        self.search.textChanged.connect(self._search)
        self.previous.clicked.connect(self._back)
        self.next.clicked.connect(self._next)
        self.choices.itemClicked.connect(self._choose)
        self.choices.itemActivated.connect(self._choose)
        self.start.changed.connect(self._dates)
        self.end.changed.connect(self._dates)
        self.set_language(self.language)

    def _dates(self) -> None:
        self.scope = replace(
            self.scope,
            since=local_day_bounds(self.start.value)[0] if self.start.value else None,
            until=local_day_bounds(self.end.value)[1] if self.end.value else None,
        )
        self.changed.emit()
        self._search()

    def select_batch(
        self, batch: str | None, label: str = "", *, unbatched: bool = False
    ) -> None:
        self.scope = replace(self.scope, batch=batch, unbatched=unbatched)
        self.label = label
        self._caption()
        self.changed.emit()

    def _caption(self) -> None:
        value = (
            self.label
            if self.scope.batch
            else text(
                "records_no_batch" if self.scope.unbatched else "records_all_batches",
                self.language,
            )
        )
        set_filter_button_caption(
            self.batch,
            text("batch_input", self.language),
            value,
            stored=bool(self.scope.batch),
        )

    def _open(self) -> None:
        self._search()
        popup_below(self.popup, self.batch)
        self.search.setFocus()

    def _search(self) -> None:
        self._cursor = None
        self._previous.clear()
        self._request()

    def _next(self) -> None:
        if self._choices.more and self._choices.rows:
            self._previous.append(self._cursor)
            self._cursor = self._choices.rows[-1].cursor
            self._request()

    def _back(self) -> None:
        if self._previous:
            self._cursor = self._previous.pop()
            self._request()

    def _request(self) -> None:
        self._token += 1
        self.choices.setEnabled(False)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        if not self._busy:
            self._submit()

    def _submit(self) -> None:
        self._requested_scope = self.scope
        session = self.identity.snapshot() if self.identity else None
        self._revision = session.revision if session else None
        if self.history is None:
            self._completed(str(self._token), None, RuntimeError("History unavailable"))
            return
        self._busy = True
        try:
            future = self.history.batch_choices(
                self.scope,
                self.search.text().strip(),
                self._cursor,
                alarm_revision=session.revision
                if session and session.role >= Role.OPERATOR
                else None,
            )
        except RuntimeError as exc:
            self._completed(str(self._token), None, exc)
            return
        self._delivery.watch(str(self._token), future)

    @Slot(str, object, object)
    def _completed(self, token: str, result: object, error: object) -> None:
        self._busy = False
        if token != str(self._token):
            self._submit()
            return
        if self.identity and self.identity.snapshot().revision != self._revision:
            self._request()
            return
        self.choices.clear()
        self.choices.addItem(text("records_all_batches", self.language))
        self.choices.item(0).setData(Qt.ItemDataRole.UserRole, None)
        if isinstance(result, BatchChoices) and error is None:
            self._choices = result
            if not result.selected_matches and self.scope == self._requested_scope:
                self.select_batch(None)
            if result.unbatched:
                self.choices.addItem(text("records_no_batch", self.language))
                self.choices.item(1).setData(Qt.ItemDataRole.UserRole, "unbatched")
            for choice in result.rows:
                self.choices.addItem(choice.label)
                item = self.choices.item(self.choices.count() - 1)
                item.setData(Qt.ItemDataRole.UserRole, choice)
                item.setToolTip(choice.label)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, choice.label)
            self.next.setEnabled(result.more)
            self.previous.setEnabled(bool(self._previous))
        else:
            self._choices = BatchChoices((), False, True, False)
            self.choices.addItem(text("history_unavailable", self.language))
            status = self.choices.item(1)
            status.setFlags(Qt.ItemFlag.NoItemFlags)
            if error is not None:
                detail = str(error) or type(error).__name__
                status.setToolTip(detail)
                status.setData(Qt.ItemDataRole.AccessibleDescriptionRole, detail)
        for i in range(self.choices.count()):
            item = self.choices.item(i)
            item.setSizeHint(QSize(300, Style.touch))
            if not _selectable(item):
                continue
            value: object = item.data(Qt.ItemDataRole.UserRole)
            if (
                isinstance(value, BatchChoice)
                and value.uuid == self.scope.batch
                or value == "unbatched"
                and self.scope.unbatched
                or value is None
                and self.scope.batch is None
                and not self.scope.unbatched
            ):
                self.choices.setCurrentRow(i)
        self.choices.setEnabled(True)

    def _choose(self, item: QListWidgetItem) -> None:
        if not self.choices.isEnabled() or not _selectable(item):
            return
        value: object = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, BatchChoice):
            self.select_batch(value.uuid, value.label)
        else:
            self.select_batch(None, unbatched=value == "unbatched")
        self.popup.hide()
        self.batch.setFocus()

    def set_language(self, language: Language) -> None:
        self.language = language
        self.batch.setIcon(image_icon("discover", theme_colors(self).primary))
        self.batch.setIconSize(QSize(Style.icon, Style.icon))
        self.start.set_language(language)
        self.end.set_language(language)
        self.search.setPlaceholderText(text("records_find_batch", language))
        self.search.setAccessibleName(self.search.placeholderText())
        self.choices.setAccessibleName(text("batch_input", language))
        for button, icon, key in (
            (self.previous, "previous", "previous_page"),
            (self.next, "next", "next_page"),
        ):
            button.setIcon(
                navigation_image_icon(self, icon, theme_colors(self).primary)
            )
            button.setToolTip(text(key, language))
            button.setAccessibleName(button.toolTip())
        self._caption()

    def identity_changed(self) -> None:
        self.popup.hide()
        self._choices = BatchChoices((), False, True, False)
        self.choices.clear()
        self._token += 1

    def dispose(self) -> None:
        self.popup.hide()
        self.start.popup.hide()
        self.end.popup.hide()
        self._delivery.detach()
