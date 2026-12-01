"""The five native page actions and their utilities share one stable row."""

from collections.abc import Iterator
from threading import Event

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QAccessible, QCursor, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QPushButton,
    QStyle,
    QStyleOption,
    QStyleOptionButton,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)
from tests.support.qt import VISUAL_CASES, VISUAL_LANGUAGES, ensure_test_fonts, until

from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui import shell
from capsule_vision.ui.shell import PAGE_CAPTIONS, PAGES, NavigationBar
from capsule_vision.ui.style import Style, apply_theme, set_window_language


@pytest.fixture
def bar(qapp: QApplication) -> Iterator[NavigationBar]:
    ensure_test_fonts()
    host = QWidget()
    font = QFont()
    font.setFamilies(["Microsoft YaHei UI", "Segoe UI", "sans-serif"])
    host.setFont(font)
    apply_theme(host, "dark")
    row = QVBoxLayout(host)
    row.setContentsMargins(0, 0, 0, 0)
    widget = NavigationBar()
    row.addWidget(widget)
    widget.present("en", "dark", 0)
    host.show()
    yield widget
    destroyed = Event()
    host.destroyed.connect(destroyed.set)
    host.close()
    host.deleteLater()
    until(destroyed.is_set)


def bounds(widget: QWidget, parent: QWidget) -> QRect:
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


def assert_fit(bar: NavigationBar) -> None:
    controls = (*bar.buttons, bar.user, bar.theme, bar.language)
    rects = [bounds(control, bar) for control in controls]
    for rect in rects:
        assert bar.rect().contains(rect)
        assert min(rect.width(), rect.height()) >= Style.touch
        assert abs(rect.center().y() - rects[0].center().y()) <= 1
    assert all(a.right() < b.left() for a, b in zip(rects, rects[1:], strict=False))
    assert rects[-1].right() == bar.contentsRect().right() - 12
    assert Style.touch <= bar.user.width() <= 192


@pytest.mark.parametrize("width", [1056, 1896])  # MainWindow has 12px shell margins.
def test_current_language_slots_fit_and_stay_still_on_page_selection(
    bar: NavigationBar, qapp: QApplication, width: int
) -> None:
    bar.window().resize(width, bar.sizeHint().height())
    controls = (*bar.buttons, bar.user, bar.theme, bar.language)
    assert (
        len(bar.buttons) == len(PAGES) == 5 and len(bar.findChildren(QPushButton)) == 7
    )
    assert bar.minimumSizeHint().width() <= Style.minimum[0] - 24
    qapp.processEvents()
    initial = tuple(bounds(c, bar) for c in controls)
    assert all(b.width() >= b.minimumSizeHint().width() for b in bar.buttons)
    assert bar.user.x() - initial[4].right() - 1 >= 2 * Style.small
    for language, theme in VISUAL_CASES:
        apply_theme(bar.window(), theme)
        current: tuple[QRect, ...] | None = None
        for page in (0, 4):
            bar.present(language, theme, page)
            qapp.processEvents()
            assert_fit(bar)
            positions = tuple(bounds(c, bar) for c in controls)
            if current is not None:
                assert current == positions
            current = positions
            assert bar.buttons[page].isChecked()
            for key, button in zip(PAGES, bar.buttons, strict=True):
                assert not button.icon().isNull()
                caption = text(PAGE_CAPTIONS[key], language)
                assert button.text() == caption
                destination = "nav_connections" if key == "page_communication" else key
                assert (
                    button.accessibleName()
                    == button.toolTip()
                    == text(destination, language)
                )
                assert caption in (
                    button.accessibleName(),
                    button.accessibleDescription(),
                )
    for username in (
        None,
        "TestAdmin",
        "Morgan Alvarez",
        "An exceptionally long account name " * 3,
    ):
        bar.present_user(username, "Operator")
        qapp.processEvents()
        assert_fit(bar)
        if username and len(username) > 30:
            assert bar.user.text().endswith("…")
            assert (
                bar.user.accessibleName()
                == bar.user.toolTip()
                == f"{username} · Operator"
            )
        else:
            assert bar.user.text() == (username or "Guest")


def test_resizing_keeps_focus_selection_and_keyboard_actions(
    bar: NavigationBar, qapp: QApplication
) -> None:
    bar.window().activateWindow()
    bar.present("en", "dark", 2)
    bar.buttons[2].setFocus(Qt.FocusReason.TabFocusReason)
    selected: list[int] = []
    themes: list[bool] = []
    languages: list[str] = []
    bar.page_selected.connect(selected.append)
    bar.theme_requested.connect(lambda: themes.append(True))
    bar.language_selected.connect(languages.append)
    geometries: dict[int, tuple[QRect, ...]] = {}
    for width in (1056, 1896, 1056, 1896):
        bar.window().resize(width, bar.sizeHint().height())
        qapp.processEvents()
        geometry = tuple(bounds(c, bar) for c in (*bar.buttons, bar.user, bar.language))
        assert geometry == geometries.setdefault(width, geometry)
        assert_fit(bar)
        assert (
            bar.buttons[2].hasFocus() and bar.buttons[2].isChecked() and selected == []
        )
    narrow, wide = geometries[1056], geometries[1896]
    assert narrow[:5] == wide[:5]
    assert wide[5].x() - narrow[5].x() == 1896 - 1056
    QTest.keyClick(bar.buttons[2], Qt.Key.Key_Right)
    assert bar.buttons[3].hasFocus() and selected == [3]
    QTest.keyClick(bar.buttons[3], Qt.Key.Key_Tab)
    assert bar.user.hasFocus()
    QTest.keyClick(bar.user, Qt.Key.Key_Tab)
    assert bar.theme.hasFocus()
    QTest.keyClick(bar.theme, Qt.Key.Key_Space)
    assert themes == [True]
    QTest.keyClick(bar.theme, Qt.Key.Key_Tab)
    assert bar.language.hasFocus()
    bar.language.setCurrentIndex(bar.language.findData("ti"))
    bar.language.activated.emit(bar.language.currentIndex())
    assert languages == ["ti"]


def test_preferred_widths_accommodate_long_captions_and_a_narrow_window(
    bar: NavigationBar, qapp: QApplication
) -> None:
    host = bar.window()
    host.resize(1896, bar.sizeHint().height())
    bar.present_user("Morgan Alvarez", "Operator")
    qapp.processEvents()
    widths = tuple(button.width() for button in bar.buttons)
    assert all(
        width >= preferred
        for width, preferred in zip(widths, (110, 124, 142, 128, 128), strict=True)
    )
    assert bar.user.width() == 192
    assert bar.language.width() == 112
    button = bar.buttons[1]
    button.setText("An unusually long localized destination")
    qapp.processEvents()
    assert button.width() > widths[1]
    host.resize(760, host.height())
    qapp.processEvents()
    assert bar.user.width() < 192 and bar.user.text().endswith("…")
    assert bar.language.minimumWidth() <= bar.language.width() < 112
    assert bar.user.accessibleName() == "Morgan Alvarez · Operator"
    host.resize(1896, host.height())
    qapp.processEvents()
    assert bar.user.text() == "Morgan Alvarez"


@pytest.mark.parametrize(("language", "selected"), [("zh", 0), ("en", 2), ("lzh", 3)])
def test_painted_icon_and_caption_are_centered_together(
    bar: NavigationBar, qapp: QApplication, language: Language, selected: int
) -> None:
    bar.window().resize(1056, bar.sizeHint().height())
    set_window_language(bar.window(), language)
    bar.present(language, "dark", selected)
    qapp.processEvents()
    for button in bar.buttons:
        image = button.grab().toImage()
        # Measure the painted group inside the flat fill, excluding rounded corners.
        inset = round(6 * image.devicePixelRatio())
        background = image.pixel(image.width() // 2, inset)
        ink_columns = [
            x
            for x in range(inset, image.width() - inset)
            if any(
                image.pixel(x, y) != background
                for y in range(inset, image.height() - inset)
            )
        ]
        assert ink_columns
        left = ink_columns[0]
        right = image.width() - 1 - ink_columns[-1]
        assert abs(left - right) <= 4 * image.devicePixelRatio(), button.text()


def test_workstation_navigation_paints_localized_captions(
    bar: NavigationBar, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    bar.window().resize(1056, bar.sizeHint().height())
    original = QStylePainter.drawControl
    painted: list[str] = []

    def draw(
        painter: QStylePainter, element: QStyle.ControlElement, option: QStyleOption
    ) -> None:
        if isinstance(option, QStyleOptionButton):
            painted.append(option.text)
        original(painter, element, option)

    monkeypatch.setattr(QStylePainter, "drawControl", draw)
    connections = bar.buttons[2]
    accessible = QAccessible.queryAccessibleInterface(connections)
    assert accessible is not None
    for language in VISUAL_LANGUAGES:
        bar.present(language, "dark", 2)
        qapp.processEvents()
        for button in bar.buttons:
            button.grab()
            assert painted[-1] == button.text(), (language, button.text(), painted[-1])
        assert accessible.text(QAccessible.Text.Name) == text(
            "nav_connections", language
        )


def test_pointer_leaves_no_focus_border_but_tab_and_check_remain_visible(
    bar: NavigationBar, qapp: QApplication
) -> None:
    bar.window().resize(1056, bar.sizeHint().height())
    bar.window().activateWindow()
    bar.buttons[0].setFocus()
    qapp.processEvents()
    button = bar.theme
    QCursor.setPos(bar.mapToGlobal(QPoint(-20, -20)))
    ordinary = button.grab().toImage()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QTest.mouseMove(bar.buttons[0])
    qapp.processEvents()
    assert button.hasFocus() and button.grab().toImage() == ordinary
    bar.user.setFocus()
    QTest.keyClick(bar.user, Qt.Key.Key_Tab)
    assert button.hasFocus() and button.grab().toImage() != ordinary
    # A pointer click on the already keyboard-focused action removes only its focus cue.
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QTest.mouseMove(bar.buttons[0])
    qapp.processEvents()
    assert button.hasFocus() and button.grab().toImage() == ordinary
    page = bar.buttons[1]
    # Exercise styles that draw a border for any supplied HasFocus state.
    host = bar.window()
    host.setStyleSheet(
        host.styleSheet()
        + 'QFrame#navigation QPushButton[iconAlignment="center"]:focus'
        + " { border: 2px solid magenta; }"
    )
    unchecked = page.grab().toImage()
    QTest.mouseClick(page, Qt.MouseButton.LeftButton)
    QTest.mouseMove(bar.buttons[0])
    pointer = page.grab().toImage()
    assert page.hasFocus() and page.isChecked() and pointer != unchecked
    bar.user.setFocus()
    assert page.grab().toImage() == pointer
    QTest.keyClick(bar.user, Qt.Key.Key_Backtab)
    assert page.hasFocus() and page.grab().toImage() != pointer
    QTest.mouseClick(page, Qt.MouseButton.LeftButton)
    QTest.mouseMove(bar.buttons[0])
    assert page.isChecked() and page.grab().toImage() == pointer
    QTest.keyClick(page, Qt.Key.Key_Right)
    QTest.keyClick(bar.buttons[2], Qt.Key.Key_Left)
    assert page.hasFocus() and page.isChecked() and page.grab().toImage() != pointer


def test_short_dropdown_shows_all_choices_and_long_list_still_scrolls(
    qapp: QApplication,
) -> None:
    panel = QWidget()
    combo = QComboBox()
    QVBoxLayout(panel).addWidget(combo)
    combo.addItems([f"Choice {i}" for i in range(14)])
    apply_theme(panel, "dark")
    panel.show()
    qapp.processEvents()
    try:
        for long_list in (False, True):
            if long_list:
                combo.addItems([f"Extra {i}" for i in range(80)])
            combo.showPopup()
            qapp.processEvents()
            view = combo.view()
            assert (
                view.isVisible()
                and (view.verticalScrollBar().maximum() > 0) is long_list
            )
            if not long_list:
                assert all(
                    view.viewport()
                    .rect()
                    .contains(view.visualRect(combo.model().index(i, 0)))
                    for i in range(combo.count())
                )
            QTest.keyClick(view, Qt.Key.Key_End)
            QTest.keyClick(view, Qt.Key.Key_Return)
            assert combo.currentIndex() == combo.count() - 1 and not view.isVisible()
    finally:
        combo.hidePopup()
        panel.close()


def test_shared_action_distinguishes_hover_press_touch_and_keyboard_focus(
    qapp: QApplication,
) -> None:
    panel = QWidget()
    row = QVBoxLayout(panel)
    first = QPushButton("First")
    action = QPushButton("Refresh")
    for button in (first, action):
        row.addWidget(button)
    apply_theme(panel, "light")
    panel.show()
    try:
        panel.activateWindow()
        first.setFocus()
        qapp.processEvents()
        QTest.mouseMove(action)
        hover = action.grab().toImage()
        QTest.mousePress(action, Qt.MouseButton.LeftButton)
        assert action.grab().toImage() != hover
        QTest.mouseRelease(action, Qt.MouseButton.LeftButton)
        assert action.grab().toImage() == hover
        first.setFocus()
        QTest.mouseMove(first)
        ordinary = action.grab().toImage()
        assert ordinary != hover
        QTest.keyClick(first, Qt.Key.Key_Tab)
        assert action.hasFocus() and action.grab().toImage() != ordinary
        clicks: list[bool] = []
        action.clicked.connect(lambda: clicks.append(True))
        touch = QTest.touchEvent(panel, QTest.createTouchDevice(), False)
        point = action.rect().center()
        touch.press(0, point, action).commit()
        touch.release(0, point, action).commit()
        # Send a real pointer exit so the comparison excludes the Qt hover state.
        QTest.mouseMove(action)
        QTest.mouseMove(first)
        qapp.processEvents()
        assert clicks == [True] and action.hasFocus()
        assert action.grab().toImage() == ordinary
    finally:
        panel.close()


def test_extra_test_slot_reuses_native_selection_group(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The capacity fixture is isolated; the real application still has five pages.
    monkeypatch.setattr(shell, "PAGES", (*PAGES, "test_extra"))
    monkeypatch.setitem(PAGE_CAPTIONS, "test_extra", "nav_records")

    def translated(key: str, language: Language) -> str:
        return "Extra" if key == "test_extra" else text(key, language)

    monkeypatch.setattr(shell, "text", translated)
    widget = NavigationBar()
    apply_theme(widget, "dark")
    widget.present("en", "dark", 0)
    widget.resize(1056, widget.sizeHint().height())
    widget.show()
    try:
        qapp.processEvents()
        assert_fit(widget)
        assert len(widget.findChildren(QPushButton)) == 8
        selected: list[int] = []
        widget.page_selected.connect(selected.append)
        widget.buttons[5].click()
        assert selected == [5] and widget.buttons[5].isChecked()
    finally:
        widget.close()
