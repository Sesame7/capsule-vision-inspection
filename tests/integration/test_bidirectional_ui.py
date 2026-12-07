"""Drive both window owners with the released RTL languages."""

import sys
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from types import FrameType

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QPalette, QTextLayout, QTextOption
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionTab,
    QStyleOptionViewItem,
    QTreeView,
    QWidget,
)
from tests.support.application import FakeSession
from tests.support.ng_capsules import sample
from tests.support.qt import close_window, delete_widget, ensure_test_fonts, until
from tests.support.qt import screen as screen
from tests.support.startup import authenticated_startup, saved_data
from tests.unit.test_alarm_report import event, offer

from capsule_vision.application import ApplicationState
from capsule_vision.application.history_review import open_history_review
from capsule_vision.application.identity_models import Account, Role
from capsule_vision.configuration.communication_preferences import (
    CommunicationPreferences,
)
from capsule_vision.localization import languages
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.direction import LTR, RTL, file_dialog_options, technical_run
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.history_review_window import HistoryReviewWindow
from capsule_vision.ui.identity_controls import DisableDialog
from capsule_vision.ui.main_window import MainWindow
from capsule_vision.ui.shell import LanguageSelector
from capsule_vision.ui.style import apply_theme, set_window_language, theme_colors


def select_popup_language(selector: LanguageSelector, language: Language) -> None:
    selector.setFocus()
    QTest.keyClick(selector, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    view = selector.view()
    until(view.window().isVisible)
    if languages.layout_direction(language) == "ltr":
        QTest.keyClick(view, Qt.Key.Key_Home)
        for _ in range(languages.LANGUAGE_DISPLAY_ORDER.index(language)):
            QTest.keyClick(view, Qt.Key.Key_Down)
    else:
        rtl = [
            code
            for code in languages.LANGUAGE_DISPLAY_ORDER
            if languages.layout_direction(code) == "rtl"
        ]
        QTest.keyClick(view, Qt.Key.Key_End)
        for _ in rtl:
            QTest.keyClick(view, Qt.Key.Key_Up)
        assert view.currentIndex().data(Qt.ItemDataRole.UserRole) == "my"
        for _ in range(rtl.index(language) + 1):
            QTest.keyClick(view, Qt.Key.Key_Down)
    assert view.currentIndex().data(Qt.ItemDataRole.UserRole) == language
    QTest.keyClick(view, Qt.Key.Key_Return)
    assert not view.window().isVisible() and selector.currentData() == language


def test_released_layout_directions() -> None:
    assert len(languages.LANGUAGES) == 71
    assert {
        code
        for code in languages.LANGUAGES
        if languages.layout_direction(code) == "rtl"
    } == {"ar", "fa", "he", "ur", "lzh"}


def assert_direction_filter(active: bool) -> None:
    # Send one real event. A detached QObject can still belong to QApplication.
    target = QObject()
    event = QEvent(QEvent.Type.User)
    calls = 0

    def observe(frame: FrameType, kind: str, _arg: object) -> None:
        nonlocal calls
        if (
            kind == "call"
            and frame.f_code.co_qualname == "_OwnedWindows.eventFilter"
            and frame.f_locals["watched"] is target
        ):
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        QApplication.sendEvent(target, event)
    finally:
        sys.setprofile(previous)
    assert calls == int(active)


@pytest.mark.parametrize(
    ("desktop", "matching", "other"), [(LTR, "en", "he"), (RTL, "he", "en")]
)
def test_direction_filter_follows_both_window_owners(
    qapp: QApplication,
    screen: tuple[MainWindow, FakeSession],
    tmp_path: Path,
    desktop: Qt.LayoutDirection,
    matching: Language,
    other: Language,
) -> None:
    main, _ = screen
    original = qapp.layoutDirection()
    try:
        qapp.setLayoutDirection(desktop)
        main.set_language(matching)
        with open_history_review(sample(tmp_path / "copy").root) as reader:
            for close_viewer in (True, False):
                viewer = HistoryReviewWindow(reader)
                try:
                    viewer.show()
                    viewer.set_language(matching)
                    assert_direction_filter(False)
                    main.set_language(other)
                    viewer.set_language(other)
                    assert_direction_filter(True)
                    main.set_language(matching)
                    assert_direction_filter(True)
                    viewer.language_selector.showPopup()
                    popup = viewer.language_selector.view().window()
                    assert popup.isVisible() and popup.layoutDirection() != desktop
                    viewer.language_selector.hidePopup()
                    if close_viewer:
                        assert viewer.close()
                        assert_direction_filter(False)
                    else:
                        main.set_language(other)
                finally:
                    viewer.dispose()
                    delete_widget(viewer)
                if not close_viewer:
                    assert_direction_filter(True)
                    main.set_language(matching)
                assert_direction_filter(False)
        assert qapp.layoutDirection() == desktop
    finally:
        qapp.setLayoutDirection(original)


def test_desktop_direction_changes_and_owner_destruction(qapp: QApplication) -> None:
    original = qapp.layoutDirection()
    owner = QWidget()
    try:
        qapp.setLayoutDirection(LTR)
        set_window_language(owner, "en")
        dialog = QDialog(owner)
        dialog.open()
        qapp.setLayoutDirection(RTL)
        assert_direction_filter(True)
        assert owner.layoutDirection() == dialog.layoutDirection() == LTR
        qapp.setLayoutDirection(LTR)
        assert_direction_filter(False)
        set_window_language(owner, "he")
        assert_direction_filter(True)
    finally:
        delete_widget(owner)
        qapp.setLayoutDirection(original)
    assert_direction_filter(False)


def test_cancelled_and_failed_close_keep_direction_coverage(
    screen: tuple[MainWindow, FakeSession], tmp_path: Path
) -> None:
    main, session = screen
    desktop = QApplication.layoutDirection()
    main.set_language("he" if desktop == LTR else "en")
    page = main.communication
    page.configure_preferences(
        tmp_path / "communication.json", CommunicationPreferences()
    )
    port = page.web_panel.port
    saved = port.value()
    port.setValue(saved + 1)
    assert not main.close()
    prompt = page.findChild(QMessageBox, "connectionsCloseDraft")
    assert prompt is not None and prompt.isVisible()
    prompt.reject()
    assert main.isVisible() and page.dirty
    assert_direction_filter(True)
    port.setValue(saved)

    session.ready.set_result(None)
    main.bridge.start()
    until(lambda: main.snapshot.state is ApplicationState.RUNNING)
    session.cleanup_safe = False
    try:
        assert not main.close()
        until(
            lambda: (
                main.snapshot.state is ApplicationState.FAULT
                and not main.bridge.closing
            )
        )
        assert_direction_filter(True)
        dialog = QDialog(main)
        dialog.open()
        assert dialog.layoutDirection() == main.layoutDirection() != desktop
        dialog.reject()
    finally:
        session.cleanup_safe = True
    main.close()
    until(lambda: main.bridge.closed and not main.isVisible())
    assert_direction_filter(False)


def test_lao_stacked_marks_fit_native_label_after_theme_change(
    qapp: QApplication,
) -> None:
    ensure_test_fonts()
    owner = QWidget()
    label = QLabel(text("display_name", "lo"), owner)
    apply_theme(owner, "dark")
    owner.show()

    def painted_rows() -> list[int]:
        image = label.grab().toImage()
        rows: list[int] = []
        for y in range(image.height()):
            background = image.pixel(image.width() - 1, y)
            ink = sum(image.pixel(x, y) != background for x in range(image.width()))
            if ink:
                rows.append(ink)
        return rows

    try:
        ordinary_families = label.font().families()
        set_window_language(owner, "lo")
        apply_theme(owner, "light")
        qapp.processEvents()
        assert label.font().families()[:2] == ["Lao UI", "Leelawadee UI"]
        hint = label.sizeHint()
        label.resize(hint.width() + 12, hint.height())
        compact = painted_rows()
        label.resize(label.width(), label.height() + 48)
        assert compact and compact == painted_rows()
        set_window_language(owner, "en")
        assert label.font().families() == ordinary_families
    finally:
        owner.close()
        delete_widget(owner)


@pytest.mark.parametrize("language", ["ar", "fa", "ur", "he"])
def test_embedded_technical_expressions_match_standalone_ltr_glyphs(
    qapp: QApplication, language: Language
) -> None:
    ensure_test_fonts()

    def glyph_positions(
        caption: str, expression: str, direction: Qt.LayoutDirection
    ) -> list[float]:
        layout = QTextLayout(caption, qapp.font())
        option = QTextOption()
        option.setTextDirection(direction)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(4000)
        layout.endLayout()
        start = caption.index(expression)
        runs = layout.glyphRuns(
            start, len(expression), QTextLayout.GlyphRunRetrievalFlag.RetrieveAll
        )
        positions = {
            index: point.x()
            for run in runs
            for index, point in zip(run.stringIndexes(), run.positions(), strict=True)
        }
        return [
            positions[i] - positions[start]
            for i in range(start, start + len(expression))
        ]

    hint = text("process_value_hint", language).format(
        name="RPM", minimum=-10, maximum=2048, addresses="D300–D301"
    )
    for caption, expression in (
        (text("comm_watch_auto", language), "1s"),
        (text("comm_watch_auto_short", language), "1s"),
        (text("comm_watch_stop_short", language), "1s"),
        (text("plc_modbus_base_hint", language), "0–65532"),
        (text("vision_dimensions_only", language).format(width=60, height=20), "60×20"),
        (hint.splitlines()[1], "-10–2048"),
    ):
        assert glyph_positions(caption, expression, RTL) == pytest.approx(
            glyph_positions(expression, expression, LTR), abs=0.1
        )


@pytest.mark.parametrize("language", ["ar", "fa", "ur", "he", "lzh"])
def test_window_direction_and_technical_edit_round_trip(
    qapp: QApplication, tmp_path: Path, language: Language
) -> None:
    data = saved_data(tmp_path / "normal")
    startup = authenticated_startup(data)
    delivery = FutureDelivery()
    main = create_window(startup, delivery)
    initial = main.bridge.application.snapshot()
    identity = main.bridge.application.identity
    assert identity is not None
    session = identity.snapshot()
    desktop = qapp.layoutDirection()
    try:
        main.resize(1080, 1920)
        main.show()
        with open_history_review(sample(tmp_path / "package").root) as reader:
            viewer = HistoryReviewWindow(reader)
            try:
                viewer.show()
                select_popup_language(main.language_selector, language)
                qapp.processEvents()
                assert main.layoutDirection() == RTL and viewer.layoutDirection() == LTR
                assert qapp.layoutDirection() == desktop
                assert all(a.x() > b.x() for a, b in pairwise(main.navigation))
                main.activateWindow()
                until(main.isActiveWindow)
                QTest.mouseClick(main.navigation[0], Qt.MouseButton.LeftButton)
                assert main.navigation[0].hasFocus()
                QTest.keyClick(main.navigation[0], Qt.Key.Key_Left)
                next_page = main.navigation[1]
                button = QStyleOptionButton()
                next_page.initStyleOption(button)
                assert main.pages.currentIndex() == 1 and next_page.hasFocus()
                assert button.state & QStyle.StateFlag.State_KeyboardFocusChange
                QTest.keyClick(next_page, Qt.Key.Key_Right)
                assert main.pages.currentIndex() == 0 and main.navigation[0].hasFocus()
                player = main.operation_group
                buttons = [main.buttons[k] for k in ("operation", "pause", "stop")]
                assert player.mapTo(main, QPoint()).x() > main.width() // 2
                assert all(a.geometry().right() < b.x() for a, b in pairwise(buttons))
                assert main.cards[0].x() < main.cards[1].x()
                assert all(a.x() < b.x() for a, b in pairwise(main.cards[0].indicators))
                host = main.communication.host
                host.setText("192.0.2.7")
                assert host.layoutDirection() == LTR
                assert (
                    technical_run("127.0.0.1:9600", language)
                    in main.communication.manual_endpoint.text()
                )
                assert (
                    main.recipe_page.metadata["product_code"].layoutDirection() == LTR
                )
                raw = "-12.5 / +3.0 mm"
                edit = main.communication.write_values
                edit.setText(raw)
                edit.selectAll()
                QTest.keyClick(edit, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
                assert qapp.clipboard().text() == raw
                edit.clear()
                QTest.keyClick(edit, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
                assert edit.text() == raw
                assert technical_run(raw, language) == "\u2066" + raw + "\u2069"

                saved = data.preferences.read_bytes()
                select_popup_language(viewer.language_selector, language)
                assert viewer.language_selector.currentData() == language
                assert data.preferences.read_bytes() == saved
                tabs = viewer.tabs.tabBar()
                viewer.activateWindow()
                until(viewer.isActiveWindow)
                tabs.setFocus()
                QTest.keyClick(tabs, Qt.Key.Key_Tab)
                following = qapp.focusWidget()
                assert following is not None and following is not tabs
                QTest.keyClick(following, Qt.Key.Key_Backtab)
                QTest.keyClick(tabs, Qt.Key.Key_Left)
                assert viewer.tabs.currentWidget() is viewer.ng_capsules
                assert tabs.tabRect(0).left() > tabs.tabRect(1).right()
                option = QStyleOptionTab()
                tabs.initStyleOption(option, 1)
                assert (
                    tabs.hasFocus() and option.state & QStyle.StateFlag.State_HasFocus
                )
                QTest.mouseClick(
                    tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(1).center()
                )
                tabs.initStyleOption(option, 1)
                assert (
                    tabs.hasFocus()
                    and not option.state & QStyle.StateFlag.State_HasFocus
                )
                QTest.keyClick(tabs, Qt.Key.Key_Right)
                QTest.keyClick(tabs, Qt.Key.Key_Left)
                tabs.initStyleOption(option, 1)
                assert option.state & QStyle.StateFlag.State_HasFocus
                assert viewer.tabs.currentWidget() is viewer.ng_capsules
                assert viewer.ng_capsules.gallery.layoutDirection() == LTR
                assert viewer.inspection.channels.layoutDirection() == LTR
                records = viewer.ng_capsules.table
                until(lambda: records.rowCount() > 0)
                left, right = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight
                for table, edges in (
                    (records, (left, right, right, left, left)),
                    (
                        viewer.inspection.cycles,
                        (left, Qt.AlignmentFlag.AlignHCenter, left, right, right),
                    ),
                    (viewer.alarms.table, (left, right, right, right, right)),
                ):
                    for column, edge in enumerate(edges):
                        heading = table.horizontalHeaderItem(column)
                        assert heading is not None and heading.textAlignment() & edge
                batch_heading = viewer.batches.table.headerItem()
                assert batch_heading.textAlignment(0) & right
                assert batch_heading.textAlignment(1) & left
                assert batch_heading.textAlignment(4) & right
                cell = records.model().index(0, 0)
                value = cell.data(Qt.ItemDataRole.DisplayRole)
                option = QStyleOptionViewItem()
                option.initFrom(records)
                delegate = records.itemDelegateForColumn(0)
                assert isinstance(delegate, QStyledItemDelegate)
                delegate.initStyleOption(option, cell)
                assert (
                    isinstance(value, str)
                    and option.text == value
                    and option.direction == LTR
                )
                assert "\u2066" not in value and "\u2069" not in value
                assert records.columnViewportPosition(
                    0
                ) > records.columnViewportPosition(1)
                picker = QFileDialog(viewer)
                picker.setOptions(file_dialog_options(viewer))
                assert picker.testOption(QFileDialog.Option.DontUseNativeDialog)
                picker.setViewMode(QFileDialog.ViewMode.Detail)
                picker.open()
                qapp.processEvents()
                assert picker.layoutDirection() == RTL
                files = picker.findChild(QTreeView, "treeView")
                assert files is not None and files.isVisible()
                palette = files.viewport().palette()
                colors = theme_colors(viewer)
                assert palette.color(QPalette.ColorRole.Base).name() == colors.surface
                assert palette.color(QPalette.ColorRole.Text).name() == colors.primary
                picker.reject()
                viewer.language_selector.showPopup()
                popup = viewer.language_selector.view().window()
                assert popup.isVisible() and popup.layoutDirection() == RTL
                available = viewer.language_selector.screen().availableGeometry()
                anchor = viewer.language_selector.mapToGlobal(QPoint())
                assert available.contains(popup.frameGeometry())
                assert popup.frameGeometry().left() == max(
                    available.left(),
                    min(anchor.x(), available.right() - popup.width() + 1),
                )
                QTest.keyClick(viewer.language_selector.view(), Qt.Key.Key_Escape)
                until(lambda: not popup.isVisible())
                confirmation = DisableDialog(
                    Account("shift", "Shift 1", Role.OPERATOR, True),
                    session.revision,
                    main,
                )
                confirmation.present(language)
                confirmation.open()
                qapp.processEvents()
                assert confirmation.testOption(QMessageBox.Option.DontUseNativeDialog)
                assert confirmation.layoutDirection() == RTL
                QTest.keyClick(confirmation, Qt.Key.Key_Escape)
                assert not confirmation.isVisible()
                dialog = QDialog(main)
                form = QFormLayout(dialog)
                field = QLineEdit("LOT-17")
                form.addRow("Lot", field)
                dialog.open()
                qapp.processEvents()
                label = form.labelForField(field)
                assert label is not None and label.x() > field.x()
                menu = QMenu(field)
                menu.addAction("Details")
                menu.popup(field.mapToGlobal(QPoint()))
                assert menu.layoutDirection() == RTL
                QTest.keyClick(menu, Qt.Key.Key_Escape)
                main.set_language("en")
                qapp.processEvents()
                assert main.layoutDirection() == dialog.layoutDirection() == LTR
                assert menu.layoutDirection() == LTR and label.x() < field.x()
                assert (
                    field.text() == "LOT-17"
                    and edit.text() == raw
                    and host.text() == "192.0.2.7"
                )
                assert viewer.layoutDirection() == RTL
                assert all(a.x() < b.x() for a, b in pairwise(main.navigation))
                QTest.keyClick(dialog, Qt.Key.Key_Escape)
                assert not dialog.isVisible()
                select_popup_language(viewer.language_selector, "en")
                for selector in (main.language_selector, viewer.language_selector):
                    select_popup_language(selector, language)
                    select_popup_language(selector, "en")
                assert (
                    viewer.tabs.currentWidget() is viewer.ng_capsules
                    and tabs.tabRect(0).x() < tabs.tabRect(1).x()
                )
                assert identity.snapshot() == session
                final = main.bridge.application.snapshot()
                assert (final.generation, final.counters, final.state) == (
                    initial.generation,
                    initial.counters,
                    initial.state,
                )
            finally:
                viewer.close()
                delete_widget(viewer)
    finally:
        close_window(main)
        delivery.detach()


def test_literary_chinese_records_select_and_restore_logical_rows(
    qapp: QApplication, tmp_path: Path
) -> None:
    data = saved_data(tmp_path)
    evidence = sample(data.history.parent)
    startup = authenticated_startup(data, select_basler_batch=False)
    delivery = FutureDelivery()
    main = create_window(startup, delivery)
    try:
        history = startup.application.history
        assert history is not None
        alarm = replace(
            event(),
            observed=evidence.observed,
            detail="First observation after a communication gap",
        )
        offer(history, [alarm])
        main.set_language("lzh")
        main.show()
        main.navigate(3)
        for page in (main.audit_page, main.alarm_page):
            main.history_tabs.setCurrentWidget(page)
            until(lambda page=page: bool(page.rows))
            assert page.table.currentRow() == 0
            assert len(page.table.selectedItems()) == page.table.columnCount()
        assert main.alarm_page.details.isVisible()
        assert main.alarm_page.details.toPlainText() == text("records_after_gap", "lzh")

        main.history_tabs.setCurrentWidget(main.history)
        cycles = main.history.cycles
        until(lambda: cycles.rowCount() > 1 and not main.history.busy)
        assert cycles.currentRow() == 0 and cycles.selectedItems()
        cycles.setCurrentCell(1, 0)
        selected = cycles.item(1, 1)
        assert selected is not None
        cycle_id = selected.text()
        for language in ("en", "lzh"):
            main.set_language(language)
            assert cycles.currentRow() == 1
            selected = cycles.item(1, 1)
            assert selected is not None and selected.text() == cycle_id
            assert len(cycles.selectedItems()) == cycles.columnCount()
    finally:
        close_window(main)
        delivery.detach()
