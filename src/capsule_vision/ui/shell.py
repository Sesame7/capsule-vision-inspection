"""Shared navigation and compact status presentation, without runtime ownership."""

from itertools import groupby

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPaintEvent,
    QPalette,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyleOptionViewItem,
    QStylePainter,
    QWidget,
)

from capsule_vision.localization import languages as language_identity
from capsule_vision.localization.catalog import text

from .style import (
    Style,
    Theme,
    navigation_icon,
    shell_icon,
    show_keyboard_focus,
    theme_colors,
)

# The keys are the stable page stack identities, in navigation order.
PAGE_CAPTIONS = {
    "page_production": "nav_inspect",
    "page_recipe": "page_recipe",
    "page_communication": "nav_connections",
    "page_history": "nav_records",
    "page_vision": "nav_cameras",
}
PAGES = tuple(PAGE_CAPTIONS)
_PREFERRED_PAGE_WIDTHS = {
    "page_production": 110,
    "page_recipe": 124,
    "page_communication": 142,
    "page_history": 128,
    "page_vision": 128,
}


class ElidedLabel(QLabel):
    """Keep the full caption accessible while fitting the allocated width."""

    def __init__(self) -> None:
        super().__init__()
        self._full_text = ""

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setAccessibleName(text)
        self._elide()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        super().setText(
            self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, self.width()
            )
        )


class _LanguageItem(QStyledItemDelegate):
    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        # The native item style places the globe at the entry's leading edge.
        option.direction = (
            Qt.LayoutDirection.RightToLeft
            if option.displayAlignment & Qt.AlignmentFlag.AlignRight
            else Qt.LayoutDirection.LeftToRight
        )


class LanguageSelector(QComboBox):
    """The shell's native-language picker, also used in portable review."""

    def __init__(self, *, preferred_width: int = Style.touch) -> None:
        super().__init__()
        self._preferred_width = preferred_width
        self._popup_anchor: QRect | None = None
        self.setObjectName("language")
        self.setMinimumHeight(Style.touch)
        self.setIconSize(QSize(20, 20))
        view = self.view()
        entry = _LanguageItem(view)
        for direction, languages in groupby(
            language_identity.LANGUAGE_DISPLAY_ORDER,
            key=language_identity.layout_direction,
        ):
            if self.count():
                self.insertSeparator(self.count())
            edge = (
                Qt.AlignmentFlag.AlignRight
                if direction == "rtl"
                else Qt.AlignmentFlag.AlignLeft
            )
            for language in languages:
                row = self.count()
                self.addItem(language_identity.LANGUAGE_NAMES[language], language)
                self.setItemData(
                    row,
                    edge
                    | Qt.AlignmentFlag.AlignAbsolute
                    | Qt.AlignmentFlag.AlignVCenter,
                    Qt.ItemDataRole.TextAlignmentRole,
                )
                view.setItemDelegateForRow(row, entry)
        view.viewport().installEventFilter(self)
        self.setMaxVisibleItems(self.count())
        self._size_caption()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Qt commits the highlighted row on release even when the pointer
        # lands on the disabled divider and the highlight stayed on a name.
        if event.type() == QEvent.Type.MouseButtonRelease and isinstance(
            event, QMouseEvent
        ):
            view = self.view()
            if watched is view.viewport():
                index = view.indexAt(event.position().toPoint())
                if index.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "separator":
                    return True
        return super().eventFilter(watched, event)

    def _size_caption(self) -> None:
        self.ensurePolished()
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        field = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            self,
        )
        caption = language_identity.LANGUAGE_LABELS.get(
            str(self.currentData()), self.currentText()
        )
        width = (
            self.width()
            - field.width()
            + self.iconSize().width()
            + self.fontMetrics().horizontalAdvance(caption)
            + 10
        )
        self.setMinimumWidth(max(Style.touch, width))
        self.setMaximumWidth(max(self._preferred_width, self.minimumWidth()))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._size_caption()

    def present(self, language: language_identity.Language) -> None:
        self.setCurrentIndex(self.findData(language))
        self._size_caption()
        icon = shell_icon("globe", theme_colors(self).primary)
        for index in range(self.count()):
            if self.itemData(index) is not None:
                self.setItemIcon(index, icon)
        caption = text("interface_language", language)
        self.setToolTip(f"{caption} · {language_identity.LANGUAGE_NAMES[language]}")
        self.setAccessibleName(caption)

    def initStyleOption(self, option: QStyleOptionComboBox) -> None:
        super().initStyleOption(option)
        if self._popup_anchor is not None:
            option.rect = self._popup_anchor

    def showPopup(self) -> None:
        if not self.count():
            return
        # A keyboard reopen can precede the header's pending RTL layout pass.
        parent = self.parentWidget()
        if parent is not None and (layout := parent.layout()) is not None:
            layout.activate()
        view = self.view()
        popup = view.window()
        anchor = QRect(self.mapToGlobal(QPoint()), self.size())
        screen = QGuiApplication.screenAt(anchor.center()) or self.screen()
        work = screen.availableGeometry()
        names_width = max(
            self.fontMetrics().horizontalAdvance(self.itemText(i))
            for i in range(self.count())
        )
        width = min(work.width(), max(anchor.width(), names_width + 60))
        margins = popup.contentsMargins() + view.contentsMargins()
        height = (
            sum(view.sizeHintForRow(i) for i in range(self.count()))
            + margins.top()
            + margins.bottom()
        )

        below = QRect(work)
        below.setTop(max(work.top(), anchor.bottom() + 1))
        above = QRect(work)
        above.setBottom(min(work.bottom(), anchor.top() - 1))
        open_below = below.height() >= height or below.height() >= above.height()
        space = below if open_below else above
        if space.isEmpty():
            space = work
        height = min(height, space.height())
        top = space.top() if open_below else space.bottom() - height + 1
        left = anchor.left() if self.isRightToLeft() else anchor.right() - width + 1
        left = max(work.left(), min(left, work.right() - width + 1))
        # Give Qt the final viewport before it scrolls to the highlighted row.
        popup.setFixedSize(width, height)
        # Qt starts its popup and opening animation at the style rectangle's
        # inclusive lower edge, in selector coordinates.
        self._popup_anchor = QRect(
            QPoint(left, top) - anchor.topLeft(), QSize(width, 1)
        )
        try:
            super().showPopup()
        finally:
            self._popup_anchor = None

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        # Only the closed label is compact; the native popup/model retains full
        # language names, item identities and keyboard selection behavior.
        option.currentText = language_identity.LANGUAGE_LABELS.get(
            str(self.currentData()), self.currentText()
        )
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxArrow,
            self,
        )
        field = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            self,
        )
        globe = QRect(QPoint(field.left() + 2, 0), option.iconSize)
        globe.moveCenter(QPoint(globe.center().x(), field.center().y()))
        option.currentIcon.paint(
            painter, QStyle.visualRect(option.direction, field, globe)
        )
        rect = field.adjusted(option.iconSize.width() + 4, 0, -2, 0)
        painter.drawItemText(
            QStyle.visualRect(option.direction, field, rect),
            Qt.AlignmentFlag.AlignCenter,
            option.palette,
            self.isEnabled(),
            option.currentText,
            QPalette.ColorRole.ButtonText,
        )
        chevron = QRect(0, 0, 16, 16)
        chevron.moveCenter(arrow.center())
        shell_icon("chevron", theme_colors(self).primary).paint(painter, chevron)
        painter.end()


class _NavigationButton(QPushButton):
    """Keep the page's preferred footprint and make room for its current caption."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self._preferred_width = _PREFERRED_PAGE_WIDTHS.get(page, 116)
        self.setMinimumHeight(Style.touch)
        self.setCheckable(True)
        self.setProperty("iconAlignment", "center")
        self.setIconSize(QSize(20, 20))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        size.setWidth(max(self._preferred_width, size.width() + 2 * Style.small))
        return size

    def minimumSizeHint(self) -> QSize:
        # Allow elision below the workstation widths without raising the shell minimum.
        return QSize(Style.touch, max(Style.touch, self.sizeHint().height()))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        super().keyPressEvent(event)
        # Switching pages can move focus to another button with OtherFocusReason.
        target = self.window().focusWidget()
        if event.isAccepted() and isinstance(target, _NavigationButton):
            show_keyboard_focus(target)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        if not option.state & QStyle.StateFlag.State_KeyboardFocusChange:
            option.state &= ~QStyle.StateFlag.State_HasFocus
        contents = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self
        )
        budget = contents.width() - option.iconSize.width() - Style.icon_text_gap
        option.text = self.fontMetrics().elidedText(
            option.text, Qt.TextElideMode.ElideRight, max(0, budget)
        )
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        painter.end()


class _AccountButton(QPushButton):
    def __init__(self) -> None:
        super().__init__()
        self._caption = ""
        self.setObjectName("current_user")
        self.setMinimumHeight(Style.touch)
        self.setIconSize(QSize(20, 20))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(192, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(Style.touch, self.sizeHint().height())

    def set_caption(self, caption: str) -> None:
        self._caption = caption
        self._elide()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        # Leave room for the account icon, native menu indicator and padding.
        self.setText(
            self.fontMetrics().elidedText(
                self._caption, Qt.TextElideMode.ElideRight, max(0, self.width() - 64)
            )
        )


class NavigationBar(QFrame):
    page_selected = Signal(int)
    language_selected = Signal(str)
    theme_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._presentation: tuple[language_identity.Language, Theme, int] | None = None
        self._username: str | None = None
        self._user_detail = ""
        self.setObjectName("navigation")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(6)
        self._pages = QButtonGroup(self)
        self._pages.idClicked.connect(self._select_page)
        self.buttons: list[_NavigationButton] = []
        for index, page in enumerate(PAGES):
            button = _NavigationButton(page)
            self._pages.addButton(button, index)
            row.addWidget(button)
            self.buttons.append(button)
        row.addStretch()
        self.user = _AccountButton()
        row.addWidget(self.user)
        self.theme = QPushButton()
        self.theme.setFixedSize(Style.touch, Style.touch)
        self.theme.setIconSize(QSize(22, 22))
        self.theme.clicked.connect(self._request_theme)
        row.addWidget(self.theme)
        self.language = LanguageSelector(preferred_width=112)
        self.language.activated.connect(self._select_language)
        row.addWidget(self.language)

    @Slot(int)
    def _select_page(self, index: int) -> None:
        self.page_selected.emit(index)

    @Slot()
    def _request_theme(self) -> None:
        self.theme_requested.emit()

    @Slot(int)
    def _select_language(self, index: int) -> None:
        self.language_selected.emit(str(self.language.itemData(index)))

    def present(
        self, language: language_identity.Language, theme: Theme, page: int
    ) -> None:
        identity = language, theme, page
        previous = self._presentation
        if identity == previous:
            return
        self._presentation = identity
        colors = theme_colors(self)
        # Resolve the inherited stylesheet font before the first width calculation.
        self.ensurePolished()
        for index, (key, button) in enumerate(zip(PAGES, self.buttons, strict=True)):
            caption = text(PAGE_CAPTIONS[key], language)
            # Connections is the full operator-facing name. The Communication
            # category also names historical Audit targets independently.
            destination = (
                caption if key == "page_communication" else text(key, language)
            )
            button.setText(caption)
            button.setToolTip(destination)
            button.setAccessibleName(destination)
            button.setAccessibleDescription(caption if caption != destination else "")
            button.setChecked(index == page)
            button.setIcon(
                navigation_icon(
                    index, colors.accent if index == page else colors.secondary
                )
            )
        self.theme.setIcon(
            shell_icon("sun" if theme == "dark" else "moon", colors.primary)
        )
        target = text("theme_light" if theme == "dark" else "theme_dark", language)
        self.theme.setToolTip(target)
        self.theme.setAccessibleName(target)
        if previous is None or previous[:2] != (language, theme):
            self.language.present(language)
        self.present_user(self._username, self._user_detail)

    def present_user(self, username: str | None, detail: str) -> None:
        self._username, self._user_detail = username, detail
        self.user.ensurePolished()
        language = self._presentation[0] if self._presentation else "en"
        if username is None:
            caption = "Guest"
            full = detail or text("identity_guest", language)
        else:
            caption = username
            full = f"{caption} · {detail}" if detail else caption
        self.user.set_caption(caption)
        self.user.setToolTip(full)
        self.user.setAccessibleName(full)
        self.user.setIcon(shell_icon("user", theme_colors(self).primary))


class StatusBar(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self._appearance: (
            tuple[str, language_identity.Language, tuple[str, ...]] | None
        ) = None
        self.setObjectName("event")
        self.setFixedHeight(44)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 4, 12, 4)
        row.setSpacing(8)
        self.state_icon, self.state = self._item(row)
        self.plc_icon, self.plc = self._item(row)
        self.alarm_icon, self.alarm = self._item(row)
        self.event_icon, self.event_label = self._item(row, flexible=True)

    def _item(
        self, row: QHBoxLayout, *, flexible: bool = False
    ) -> tuple[QLabel, QLabel]:
        if row.count():
            separator = QFrame()
            separator.setFrameShape(QFrame.Shape.VLine)
            separator.setFixedHeight(18)
            row.addWidget(separator)
            if flexible:
                self.event_separator = separator
                # Keep the feedback slot fixed when a fault appears or clears.
                policy = separator.sizePolicy()
                policy.setRetainSizeWhenHidden(True)
                separator.setSizePolicy(policy)
                separator.hide()
        group = QWidget()
        group.setSizePolicy(
            QSizePolicy.Policy.Expanding if flexible else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Preferred,
        )
        content = QHBoxLayout(group)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(6)
        icon = QLabel()
        icon.setFixedSize(20, 20)
        content.addWidget(icon)
        label = QLabel() if flexible else ElidedLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        # Translation length must not redistribute the icon/text groups.
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        content.addWidget(label, 1)
        row.addWidget(group, 1 if flexible else 0)
        return icon, label

    def refresh_icons(self, language: language_identity.Language) -> None:
        colors = theme_colors(self)
        for label in (self.state, self.plc, self.alarm):
            label.ensurePolished()
        appearance = (
            colors.background,
            language,
            tuple(label.font().key() for label in (self.state, self.plc, self.alarm)),
        )
        if self._appearance == appearance:
            return
        self._appearance = appearance
        metrics = self.plc.fontMetrics()
        # Reserve the full supported HR address and 16-bit commit value using
        # the widest actual digit, independently of the retained observation.
        self.plc.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.plc.setFixedWidth(
            max(metrics.horizontalAdvance("W"), metrics.horizontalAdvance("HR "))
            + 10 * max(metrics.horizontalAdvance(str(digit)) for digit in range(10))
            + metrics.horizontalAdvance(" · ")
            + 2
        )
        self.alarm.setFixedWidth(
            max(
                self.alarm.fontMetrics().horizontalAdvance(
                    text(key, language).format(count=16)
                )
                for key in (
                    "alarm_off",
                    "alarm_waiting",
                    "alarm_unavailable",
                    "alarm_online",
                    "alarm_count",
                )
            )
            + 2
        )
        # Reserve this language's concise role captions across states. Using
        # English clips translations; reserving every language's longest caption
        # wastes feedback space. Recalculate on language/font changes, not status.
        for label, prefix, keys in (
            (
                self.state,
                "",
                (
                    "source_folder_status",
                    "UNCONFIGURED",
                    "READY",
                    "report_stopped",
                    "state_STARTING",
                    "state_RUNNING",
                    "state_STOPPING",
                    "state_FAULT",
                    "state_closing",
                ),
            ),
        ):
            label.setFixedWidth(
                max(
                    label.fontMetrics().horizontalAdvance(prefix + text(key, language))
                    for key in keys
                )
                + 2
            )
        for label in (self.state, self.plc, self.alarm):
            group = label.parentWidget()
            if group is not None and (layout := group.layout()) is not None:
                layout.invalidate()
                layout.activate()
                group.updateGeometry()
        if (layout := self.layout()) is not None:
            layout.invalidate()
            layout.activate()
        self.plc_icon.setPixmap(shell_icon("plc", colors.secondary).pixmap(20, 20))
