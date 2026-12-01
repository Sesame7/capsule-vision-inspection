"""Window-local Qt presentation of the interface and its technical values."""

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    Qt,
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


class _OwnedWindows(QObject):
    """Qt child windows, including combo popups, start with the application direction."""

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


def set_window_direction(window: QWidget, language: Language) -> None:
    direction = RTL if layout_direction(language) == "rtl" else LTR
    app = QApplication.instance()
    if (
        app is not None
        and direction != QApplication.layoutDirection()
        and app.findChild(
            _OwnedWindows, options=Qt.FindChildOption.FindDirectChildrenOnly
        )
        is None
    ):
        app.installEventFilter(_OwnedWindows(app))
    previous = window.layoutDirection()
    window.setProperty("interfaceWindow", True)
    window.setLayoutDirection(direction)
    if previous != direction:
        for child in QApplication.topLevelWidgets():
            if (
                not child.property("interfaceWindow")
                and _owning_window(child) is window
            ):
                child.setLayoutDirection(direction)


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
