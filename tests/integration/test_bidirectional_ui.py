"""Drive both window owners with a process-local, unshipped language identity."""

from itertools import pairwise
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)
from tests.support.ng_capsules import sample
from tests.support.qt import close_window, delete_widget, until
from tests.support.startup import authenticated_startup, saved_data

from capsule_vision.application.history_review import open_history_review
from capsule_vision.application.identity_models import Account, Role
from capsule_vision.localization import languages
from capsule_vision.localization.languages import Language
from capsule_vision.localization.translations import EXTRA_STRINGS
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.direction import LTR, RTL, file_dialog_options, technical_run
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.history_review_window import HistoryReviewWindow
from capsule_vision.ui.identity_controls import DisableDialog


def test_released_languages_and_reserved_directions() -> None:
    assert len(languages.LANGUAGES) == 64
    assert all(
        languages.layout_direction(code) == "ltr" for code in languages.LANGUAGES
    )
    for code in ("ar", "lzh"):
        assert (
            not languages.is_language(code)
            and languages.layout_direction(code) == "rtl"
        )
        assert code not in languages.LANGUAGE_DISPLAY_ORDER


@pytest.mark.parametrize("code", ["ar", "lzh"])
def test_window_direction_and_technical_edit_round_trip(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    language = cast(Language, code)
    monkeypatch.setattr(languages, "LANGUAGES", (*languages.LANGUAGES, language))
    monkeypatch.setattr(
        languages,
        "LANGUAGE_DISPLAY_ORDER",
        (*languages.LANGUAGE_DISPLAY_ORDER, language),
    )
    monkeypatch.setitem(languages.LANGUAGE_NAMES, language, code)
    monkeypatch.setitem(languages.LANGUAGE_LABELS, code, code)
    monkeypatch.setitem(EXTRA_STRINGS, language, {})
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
                main.language_selector.activated.emit(
                    main.language_selector.findData(language)
                )
                qapp.processEvents()
                assert main.layoutDirection() == RTL and viewer.layoutDirection() == LTR
                assert qapp.layoutDirection() == desktop
                assert all(a.x() > b.x() for a, b in pairwise(main.navigation))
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

                viewer.set_language(language)
                tabs = viewer.tabs.tabBar()
                tabs.setFocus()
                QTest.keyClick(tabs, Qt.Key.Key_Left)
                assert viewer.tabs.currentWidget() is viewer.ng_capsules
                assert tabs.tabRect(0).left() > tabs.tabRect(1).right()
                assert viewer.ng_capsules.gallery.layoutDirection() == LTR
                assert viewer.inspection.channels.layoutDirection() == LTR
                records = viewer.ng_capsules.table
                until(lambda: records.rowCount() > 0)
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
                picker.open()
                qapp.processEvents()
                assert picker.layoutDirection() == RTL
                picker.reject()
                viewer.language_selector.showPopup()
                popup = viewer.language_selector.view().window()
                assert popup.isVisible() and popup.layoutDirection() == RTL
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
                viewer.set_language("en")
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
