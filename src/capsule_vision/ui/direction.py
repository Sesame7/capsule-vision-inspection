"""Window-local Qt presentation of the interface and its technical values."""

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    Qt,
    Slot,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QMenu,
    QMessageBox,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from capsule_vision.localization.languages import Language, layout_direction

LTR = Qt.LayoutDirection.LeftToRight
RTL = Qt.LayoutDirection.RightToLeft


def _owning_window(widget: QWidget) -> QWidget | None:
    parent = widget.parentWidget()
    while parent is not None:
        if parent.property("interfaceWindow"):
            return parent
        parent = parent.parentWidget()
    return None


def _align_owned_windows(owner: QWidget | None = None) -> None:
    for child in QApplication.topLevelWidgets():
        if not child.property("interfaceWindow"):
            parent = _owning_window(child)
            if parent is not None and (owner is None or parent is owner):
                child.setLayoutDirection(parent.layoutDirection())


class _OwnedWindows(QObject):
    """Qt child windows, including combo popups, start with the application direction."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._installed = False
        app.layoutDirectionChanged.connect(self._desktop_changed)

    @Slot()
    def _desktop_changed(self) -> None:
        self.update_filter()
        _align_owned_windows()

    @Slot(QObject)
    def update_filter(
        self, owner: QObject | None = None, needs_correction: bool = False
    ) -> None:
        # The changing owner supplies its incoming need. A destroyed widget can
        # still appear in topLevelWidgets() during its destroyed signal.
        desktop = QApplication.layoutDirection()
        needed = needs_correction or any(
            window is not owner
            and window.property("interfaceWindow")
            and window.layoutDirection() != desktop
            for window in QApplication.topLevelWidgets()
        )
        if self._installed != needed:
            self._installed = needed
            app = self.parent()
            assert app is not None
            if needed:
                app.installEventFilter(self)
            else:
                app.removeEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() in (QEvent.Type.Polish, QEvent.Type.Show)
            and isinstance(watched, QWidget)
            and watched.isWindow()
            and not watched.property("interfaceWindow")
        ):
            owner = _owning_window(watched)
            if (
                owner is not None
                and watched.layoutDirection() != owner.layoutDirection()
            ):
                watched.setLayoutDirection(owner.layoutDirection())
        return False


def _shared_filter() -> _OwnedWindows:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    observer = app.findChild(
        _OwnedWindows, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    return observer if observer is not None else _OwnedWindows(app)


def set_window_direction(window: QWidget, language: Language) -> None:
    direction = RTL if layout_direction(language) == "rtl" else LTR
    previous = window.layoutDirection()
    registered = window.property("interfaceWindow")
    if not registered or previous != direction:
        observer = _shared_filter()
        if not registered:
            window.setProperty("interfaceWindow", True)
            window.destroyed.connect(observer.update_filter)
        observer.update_filter(window, direction != QApplication.layoutDirection())
    window.setLayoutDirection(direction)
    if previous != direction:
        _align_owned_windows(window)


def release_window_direction(window: QWidget) -> None:
    if window.property("interfaceWindow"):
        observer = _shared_filter()
        window.destroyed.disconnect(observer.update_filter)
        window.setProperty("interfaceWindow", None)
        observer.update_filter(window)


def file_dialog_options(
    parent: QWidget, *, directory: bool = False
) -> QFileDialog.Option:
    options = QFileDialog.Option.ShowDirsOnly if directory else QFileDialog.Option(0)
    # A platform file picker can use the desktop's language and geometry.
    if parent.window().isRightToLeft():
        return options | QFileDialog.Option.DontUseNativeDialog
    return options


def message_box(parent: QWidget) -> QMessageBox:
    dialog = QMessageBox(parent)
    if parent.window().isRightToLeft():
        dialog.setOption(QMessageBox.Option.DontUseNativeDialog)
        dialog.setLayoutDirection(RTL)
    return dialog


def popup_below(menu: QMenu, anchor: QWidget) -> None:
    owner = _owning_window(anchor) or anchor.window()
    menu.setLayoutDirection(owner.layoutDirection())
    x = anchor.width() - menu.sizeHint().width() if owner.isRightToLeft() else 0
    origin = anchor.mapToGlobal(QPoint(x, anchor.height()))
    if menu.isVisible():
        # An asynchronous list of choices can widen an already open menu.
        area = anchor.screen().availableGeometry()
        menu.move(
            max(area.left(), min(origin.x(), area.right() - menu.width() + 1)),
            max(area.top(), min(menu.y(), area.bottom() - menu.height() + 1)),
        )
    else:
        menu.popup(origin)


def technical_run(value: str, language: Language) -> str:
    """Isolate an entire technical expression only when composing translated display text."""
    return f"\u2066{value}\u2069" if layout_direction(language) == "rtl" else value


class _TechnicalCell(QStyledItemDelegate):
    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        option.direction = LTR


def technical_columns(view: QAbstractItemView, *columns: int) -> None:
    for column in columns:
        view.setItemDelegateForColumn(column, _TechnicalCell(view))


def column_heading_alignment(view: QAbstractItemView, column: int) -> Qt.AlignmentFlag:
    # Header labels take a physical edge. Match the leading edge used by the
    # column's item delegate, including columns whose values always read LTR.
    rtl = view.isRightToLeft() and not isinstance(
        view.itemDelegateForColumn(column), _TechnicalCell
    )
    edge = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
    return edge | Qt.AlignmentFlag.AlignVCenter
