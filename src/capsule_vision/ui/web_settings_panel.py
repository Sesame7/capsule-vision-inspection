"""Saved Web preferences and independent observations of the one runtime owner."""

from PySide6.QtCore import QEvent, QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.configuration.communication_preferences import WebPreferences
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.web.hosts import local_ipv4_addresses
from capsule_vision.web.runtime import WebRuntime, WebRuntimeSnapshot, WebState

from .direction import LTR
from .style import (
    ChevronComboBox,
    Style,
    production_icon,
    service_power_width,
    set_button_caption,
    set_service_status,
    set_service_title,
    shell_icon,
    theme_colors,
)


class WebSettingsPanel(QFrame):
    requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("commPanel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.language: Language = "zh"
        self.available = False
        self.runtime: WebRuntime | None = None
        self.saved = WebPreferences()
        self.dirty = False
        self.editable = True
        self.can_manage = True
        self.settings_worker_available = True
        self.saved_available = False
        self._address_error = ""
        self.operation_error = ""
        self._url_text = ""
        self._presentation: tuple[object, ...] | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(Style.space, Style.space, Style.space, Style.space)
        root.setSpacing(Style.small)
        header = QHBoxLayout()
        header.setSpacing(Style.small)
        self.title_icon = QLabel()
        header.addWidget(self.title_icon)
        self.title = QLabel()
        self.title.setStyleSheet("font-size: 18px; font-weight: 600;")
        header.addWidget(self.title)
        self.status_indicator = QLabel()
        header.addWidget(self.status_indicator)
        self.actual = QLabel()
        header.addWidget(self.actual)
        self.open_browser = QPushButton()
        self.open_browser.setLayoutDirection(LTR)
        self.open_browser.setMinimumHeight(Style.touch)
        self.open_browser.setMinimumWidth(0)
        self.open_browser.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.open_browser.clicked.connect(self._open_browser)
        self.open_browser.installEventFilter(self)
        url_area = QWidget()
        url_area.setMinimumWidth(0)
        url_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        url_row = QHBoxLayout(url_area)
        url_row.setContentsMargins(0, 0, 0, 0)
        url_row.addWidget(self.open_browser)
        header.addWidget(url_area, 1)
        self._secondary_action = ""
        self.apply_changes = QPushButton()
        self.apply_changes.setProperty("iconAlignment", "leading")
        self.apply_changes.setMinimumHeight(Style.touch)
        self.apply_changes.clicked.connect(
            lambda: self.requested.emit(self._secondary_action)
        )
        header.addWidget(self.apply_changes)
        self.power = QPushButton()
        self.power.setMinimumHeight(Style.touch)
        self.power.setObjectName("webPower")
        self.power.setProperty("compactAction", True)
        self.power.setProperty("iconAlignment", "leading")
        self.power.clicked.connect(lambda: self.requested.emit("power"))
        header.addWidget(self.power)
        root.addLayout(header)
        grid = QGridLayout()
        self.addresses = ChevronComboBox()
        self.addresses.setEditable(True)
        self.addresses.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.addresses.setObjectName("webAddress")
        line = self.addresses.lineEdit()
        assert line is not None
        self.host: QLineEdit = line
        self.host.setLayoutDirection(LTR)
        self.host.setMaxLength(15)
        self.address_refresh = QPushButton()
        self.address_refresh.setFixedSize(Style.touch, Style.touch)
        self.address_refresh.clicked.connect(self.refresh_addresses)
        address_row = QHBoxLayout()
        address_row.setContentsMargins(0, 0, 0, 0)
        address_row.setSpacing(Style.small)
        address_row.addWidget(self.addresses, 1)
        address_row.addWidget(self.address_refresh)
        self.port = QSpinBox()
        self.port.setLayoutDirection(LTR)
        self.port.setRange(1, 65535)
        self._captions: list[tuple[str, QLabel]] = []
        for column, (key, widget) in enumerate(
            (("web_bind", self.addresses), ("comm_port", self.port))
        ):
            label = QLabel()
            self._captions.append((key, label))
            grid.addWidget(label, 0, column)
            if column == 0:
                grid.addLayout(address_row, 1, column)
            else:
                grid.addWidget(widget, 1, column)
            grid.setColumnStretch(column, 2 if column == 0 else 1)
            widget.setMinimumHeight(Style.touch)
        root.addLayout(grid)
        self.actual.setTextFormat(Qt.TextFormat.PlainText)
        self.set_preferences(WebPreferences())
        self.host.textChanged.connect(self.refresh)
        self.port.valueChanged.connect(self.refresh)
        self.set_language("zh")
        self.refresh_addresses()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.open_browser and event.type() is QEvent.Type.Resize:
            self._render_url()
        return super().eventFilter(watched, event)

    def _render_url(self) -> None:
        width = (
            self.open_browser.width()
            - self.open_browser.iconSize().width()
            - 2 * Style.space
            - Style.small
        )
        self.open_browser.setText(
            self.open_browser.fontMetrics().elidedText(
                self._url_text, Qt.TextElideMode.ElideRight, max(0, width)
            )
        )

    def refresh_addresses(self) -> None:
        current = self.host.text()
        try:
            addresses = local_ipv4_addresses()
        except (OSError, ValueError) as exc:
            addresses = ("127.0.0.1",)
            self._address_error = f"{type(exc).__name__}: {exc}"
        else:
            self._address_error = ""
        # Enumeration never selects an adapter or discards an unavailable saved IP.
        self.addresses.blockSignals(True)
        self.host.blockSignals(True)
        self.addresses.clear()
        self.addresses.addItems(addresses)
        self.addresses.setEditText(current)
        self.host.blockSignals(False)
        self.addresses.blockSignals(False)
        self.refresh()

    def _open_browser(self) -> None:
        if self.runtime is not None:
            observed = self.runtime.snapshot()
            if observed.state is WebState.RUNNING and observed.url:
                QDesktopServices.openUrl(QUrl(observed.url))

    def set_preferences(self, value: WebPreferences) -> None:
        self.saved = value
        self.host.setText(value.host)
        self.port.setValue(value.port)

    def preferences(self) -> WebPreferences:
        return WebPreferences(
            self.saved.enabled,
            self.host.text().strip(),
            self.port.value(),
        )

    def set_language(self, language: Language) -> None:
        self.language = language
        self.title.setText("Web")
        self.title.setToolTip(text("web_observer", language))
        self.title.setAccessibleName(text("web_observer", language))
        for key, label in self._captions:
            label.setText("IPv4" if key == "web_bind" else text(key, language))
            label.setToolTip(text(key, language))
            label.setAccessibleName(text(key, language))
        for key, field in (
            ("web_bind", self.addresses),
            ("comm_port", self.port),
        ):
            field.setAccessibleName(text(key, language))
        self.host.setToolTip(text("web_boundary", language))
        self.refresh()

    def secondary_action(self, observed: WebRuntimeSnapshot | None) -> str:
        """Resolve the displayed command and recheck it at click admission."""
        if observed is None:
            return ""
        if (
            observed.state is WebState.FAILED
            and not observed.owned
            and self.saved_available
            and self.saved.enabled
        ):
            return "retry"
        if observed.state is WebState.RUNNING and observed.configuration != self.saved:
            return "apply"
        return ""

    def refresh(self) -> None:
        self.present(self.runtime.snapshot() if self.runtime else None)

    def present(self, observed: WebRuntimeSnapshot | None) -> None:
        colors = theme_colors(self)
        set_service_title(self.title_icon, self.title, "globe")
        presentation = (
            observed,
            self.saved,
            self.dirty,
            self.editable,
            self.can_manage,
            self.settings_worker_available,
            self.saved_available,
            self.operation_error,
            self._address_error,
            self.language,
            colors,
            self.host.text(),
            self.port.value(),
        )
        if presentation == self._presentation:
            return  # Keep an open address popup stable across unchanged bridge ticks.
        self._presentation = presentation
        self.available = observed is not None and observed.state is WebState.RUNNING
        key = "web_stopped"
        if observed is not None:
            key = (
                "STOPPING"
                if observed.state is WebState.STOPPING
                else "web_" + observed.state.name.lower()
            )
        set_service_status(
            self.status_indicator,
            self.actual,
            self.language,
            text(
                {"web_stopped": "service_off", "web_failed": "service_error"}.get(
                    key, key
                ),
                self.language,
            ),
            colors.secondary
            if key == "web_stopped"
            else colors.ok
            if self.available
            else colors.fault
            if key == "web_failed"
            else colors.warning,
        )
        self.actual.setAccessibleName(text(key, self.language))
        blocked = (
            not self.can_manage
            or not self.editable
            or observed is None
            or observed.busy
            or observed.closing
        )
        self.power.setIcon(production_icon("power", colors.primary))
        self._secondary_action = self.secondary_action(observed)
        retry = self._secondary_action == "retry"
        action = text(
            "web_turn_off"
            if retry or (observed is not None and observed.owned)
            else "web_turn_on",
            self.language,
        )
        set_button_caption(
            self.power,
            action,
            service_power_width(self.power, self.language),
        )
        for field in (self.addresses, self.port, self.address_refresh):
            field.setEnabled(self.can_manage and self.editable)
        self.power.setEnabled(not blocked and self.settings_worker_available)
        self.power.setToolTip(
            action
            + "\n"
            + text(
                "web_power_tip" if self.can_manage else "permission_engineer",
                self.language,
            )
        )
        self.power.setAccessibleDescription(self.operation_error)
        if self.operation_error:
            self.power.setToolTip(self.power.toolTip() + "\n" + self.operation_error)
        if retry:
            apply_key = "web_retry"
        else:
            apply_key = (
                "web_apply_changes" if self.saved.enabled else "web_apply_disabled"
            )
        self.apply_changes.setVisible(bool(self._secondary_action))
        self.apply_changes.setIcon(production_icon("reset", colors.primary))
        caption = text(apply_key, self.language)
        self.apply_changes.setText(caption)
        self.apply_changes.setAccessibleName(caption)
        self.apply_changes.setEnabled(
            bool(self._secondary_action)
            and not blocked
            and self.saved_available
            and (self.settings_worker_available if retry else not self.dirty)
        )
        tip = text(
            "permission_engineer"
            if not self.can_manage
            else "web_save_first"
            if self.dirty and not retry
            else apply_key,
            self.language,
        )
        endpoint = (
            f"{text('saved', self.language)} · {self.saved.host}:{self.saved.port}"
            if retry
            else ""
        )
        self.apply_changes.setToolTip("\n".join(filter(None, (tip, endpoint))))
        self.apply_changes.setAccessibleDescription(
            "\n".join(filter(None, (endpoint, self.operation_error)))
        )
        self.address_refresh.setIcon(
            production_icon(
                "reset", colors.warning if self._address_error else colors.secondary
            )
        )
        self.addresses.setToolTip(text("web_choose_address", self.language))
        self.address_refresh.setToolTip(
            text("web_addresses", self.language)
            + ("\n" + self._address_error if self._address_error else "")
        )
        self.address_refresh.setAccessibleName(text("web_addresses", self.language))
        running = (
            observed
            if observed is not None and observed.state is WebState.RUNNING
            else None
        )
        self._url_text = running.url if running is not None else ""
        if self._url_text and self._secondary_action:
            # Share the status slot's spare width with the running link.
            self.actual.setMinimumWidth(0)
        self.open_browser.setIcon(shell_icon("globe", colors.secondary))
        self.open_browser.setToolTip(
            text("web_open", self.language)
            + ("\n" + running.url if running is not None else "")
        )
        self.open_browser.setAccessibleName(text("web_open", self.language))
        self.open_browser.setAccessibleDescription(self._url_text)
        self.open_browser.setEnabled(running is not None)
        self.open_browser.setVisible(running is not None)
        self._render_url()
        self.actual.setToolTip("")
        self.actual.setAccessibleDescription("")
