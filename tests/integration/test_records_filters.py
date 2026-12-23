"""One shared, actually nullable range and persisted Batch selector in Records."""

from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import time
from unittest.mock import patch

import pytest
from PySide6.QtCore import QDate, QPoint, QRect, Qt, QTimeZone
from PySide6.QtGui import QColor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QCheckBox,
    QPushButton,
    QStyle,
    QStyleOption,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStylePainter,
    QTableView,
)
from tests.support.application import WAIT, close
from tests.support.business import mixed_result
from tests.support.qt import close_window, ensure_test_fonts, until
from tests.support.reports import event, offer
from tests.support.startup import authenticated_startup, saved_data
from tests.unit.test_durable_batches import RECIPE

from capsule_vision.application.alarm_records import AlarmEvent
from capsule_vision.application.audit import AuditAccount, AuditOperation, AuditQuery
from capsule_vision.application.history import HistoryContext
from capsule_vision.application.records_query import BatchChoice, BatchChoices
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import LANGUAGES
from capsule_vision.ui.audit_accounts import AuditAccounts
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.history_event_table import local_day_bounds
from capsule_vision.ui.records_filters import OptionalDate, RecordsFilters
from capsule_vision.ui.style import Style, Theme, apply_theme, theme_colors


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_tab_gutters_and_closed_filter_captions(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theme: Theme
) -> None:
    ensure_test_fonts()
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        window.set_theme(theme)
        window.set_language("so")  # Both default captions exceed the text field.
        window.show()
        window.navigate(3)
        tabs = window.history_tabs
        bar = tabs.tabBar()
        assert not bar.drawBase()
        image = bar.grab().toImage()
        dpr = image.devicePixelRatio()
        colors = theme_colors(bar)
        for i in range(bar.count()):
            rect = bar.tabRect(i)
            gap = round((rect.right() - 1) * dpr)
            assert all(
                image.pixel(gap, y) == image.pixel(gap, image.height() // 2)
                for y in range(image.height())
            )
            edge = colors.accent if i == tabs.currentIndex() else colors.border
            assert image.pixelColor(round(rect.center().x() * dpr), 0) == QColor(edge)

        captions: list[str] = []
        original = QStylePainter.drawControl

        def draw(
            painter: QStylePainter, element: QStyle.ControlElement, option: QStyleOption
        ) -> None:
            if element == QStyle.ControlElement.CE_ComboBoxLabel and isinstance(
                option, QStyleOptionComboBox
            ):
                captions.append(option.currentText)
            original(painter, element, option)

        monkeypatch.setattr(QStylePainter, "drawControl", draw)
        for page, combo, key, name in (
            (window.history, window.history.result, "history_all", "history_result"),
            (
                window.alarm_page,
                window.alarm_page.kind,
                "alarm_all_types",
                "alarm_type",
            ),
        ):
            tabs.setCurrentWidget(page)
            qapp.processEvents()
            assert Style.touch <= combo.width() <= 208
            # Exercise the same paint path under a constrained caption budget.
            combo.setFixedWidth(128)
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            field = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox,
                option,
                QStyle.SubControl.SC_ComboBoxEditField,
                combo,
            )
            assert 10 <= field.x() <= 12
            full = text(key, "so")
            expected = option.fontMetrics.elidedText(
                full, Qt.TextElideMode.ElideRight, field.width()
            )
            captions.clear()
            combo.grab()
            assert expected.endswith("…") and captions == [expected]
            assert combo.toolTip() == full and combo.accessibleName() == text(
                name, "so"
            )
    finally:
        close_window(window)
        delivery.detach()


def test_records_scope_captions_fit_and_stored_names_remain_literal(
    qapp: QApplication,
) -> None:
    ensure_test_fonts()
    filters = RecordsFilters(None)
    account = AuditAccounts(None)
    for control in (filters, account):
        apply_theme(control, "light")
        control.show()
    qapp.processEvents()

    def fits(button: QPushButton, caption: str) -> None:
        option = QStyleOptionButton()
        button.initStyleOption(option)
        contents = button.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, button
        )
        assert button.text() == button.toolTip() == caption
        assert button.accessibleName().endswith(caption)
        assert (
            button.fontMetrics().horizontalAdvance(caption)
            + button.iconSize().width()
            + 4
            <= contents.width()
        )

    try:
        for language in LANGUAGES:
            filters.set_language(language)
            account.set_language(language)
            filters.select_batch(None)
            fits(filters.batch, text("records_all_batches", language))
            fits(account, text("records_all_accounts", language))
            filters.select_batch(None, unbatched=True)
            fits(filters.batch, text("records_no_batch", language))
        for label in ("A&B", "A&B" * 32):
            filters.select_batch("saved", label)
            account.selected = AuditAccount("operator", label)
            account.set_language("en")
            for button in (filters.batch, account):
                assert button.width() <= 208
                assert button.text().startswith("A&&B")
                assert button.text().endswith("…") == (len(label) > 3)
                assert button.toolTip() == label
                assert button.accessibleName().endswith(label)
    finally:
        filters.close()
        account.close()


def test_nullable_calendar_keyboard_clear_and_dst(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        QTimeZone, "systemTimeZone", lambda: QTimeZone(b"America/New_York")
    )
    date = OptionalDate("records_from")
    date.set_language("en")
    date.show()
    try:
        assert date.value is None and date.text() == ""
        assert date.placeholderText() == "Start date"
        assert (
            date.calendar.verticalHeaderFormat()
            == QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
        )
        date.open_calendar.trigger()
        until(date.calendar.isVisible)
        QTest.keyClick(date.calendar, Qt.Key.Key_Escape)
        until(lambda: not date.popup.isVisible())
        assert date.value is None
        date.set_date(QDate(2026, 11, 1))
        start, end = local_day_bounds(date.value or QDate())
        assert end is not None and end - start == 25 * 3600
        assert datetime.fromtimestamp(start, UTC).hour == 4
        date.open_calendar.trigger()
        until(date.calendar.isVisible)
        view = date.calendar.findChild(QTableView, "qt_calendar_calendarview")
        assert view
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_Right)
        QTest.keyClick(view, Qt.Key.Key_Return)
        until(lambda: not date.popup.isVisible())
        assert date.value == QDate(2026, 11, 2)
        date.setFocus()
        date.selectAll()
        QTest.keyClick(date, Qt.Key.Key_Backspace)
        assert date.value is None and date.text() == ""
        date.setText("2026-03-08")
        start, end = local_day_bounds(date.value or QDate())
        assert end is not None and end - start == 23 * 3600
    finally:
        date.popup.hide()
        date.close()
        date.deleteLater()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_blank_selected_cleared_dates_and_native_popup_bounds(
    qapp: QApplication, language: str
) -> None:
    for key in ("records_from", "records_to"):
        date = OptionalDate(key)
        date.set_language("zh" if language == "zh" else "en")
        available = date.screen().availableGeometry()
        date.move(
            available.right() - date.width(), available.bottom() - date.height() - 30
        )
        date.show()
        try:
            assert date.value is None and date.text() == ""
            assert date.placeholderText() in (
                "开始日期",
                "结束日期",
                "Start date",
                "End date",
            )
            for selected in (None, QDate(2026, 11, 5), None):
                date.set_date(selected)
                date.open_calendar.trigger()
                until(date.popup.isVisible)
                assert date.value == selected
                assert date.text() == ("2026-11-05" if selected else "")
                assert date.calendar.selectedDate() == (selected or QDate.currentDate())
                assert (
                    date.calendar.verticalHeaderFormat()
                    == QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
                )
                assert available.contains(date.popup.frameGeometry())
                QTest.keyClick(date.calendar, Qt.Key.Key_Escape)
                until(lambda date=date: not date.popup.isVisible())
        finally:
            date.popup.hide()
            date.close()
            date.deleteLater()


def test_unavailable_picker_preserves_selection_without_retrying(
    qapp: QApplication, tmp_path: Path
) -> None:
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    filters = RecordsFilters(None, startup.application.identity)
    try:
        filters.set_language("en")
        filters.show()
        filters.select_batch("known", "Selected Batch")
        filters.batch.click()
        until(filters.choices.isEnabled)
        assert filters.choices.count() == 2
        assert not filters.choices.item(1).flags()
        assert filters.scope.batch == "known"
    finally:
        filters.dispose()
        filters.close()
        close(startup.application)


@pytest.mark.parametrize(
    "batch,unbatched", [(None, False), ("stored", False), (None, True)]
)
def test_failed_batch_lookup_only_activates_selectable_choices(
    qapp: QApplication, tmp_path: Path, batch: str | None, unbatched: bool
) -> None:
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    history = startup.application.history
    assert history is not None
    picker = RecordsFilters(history, startup.application.identity)
    try:
        picker.show()
        picker.set_language("en")
        picker.select_batch(batch, "Lot A" if batch else "", unbatched=unbatched)
        original = picker.scope
        changes = QSignalSpy(picker.changed)
        failed: Future[BatchChoices] = Future()
        recovered: Future[BatchChoices] = Future()
        with patch.object(
            history, "batch_choices", side_effect=(failed, recovered)
        ) as reads:
            picker.batch.click()
            assert not picker.choices.isEnabled()
            failed.set_exception(OSError("fixture Batch index unavailable"))
            until(picker.choices.isEnabled)
            status = picker.choices.item(1)
            assert not status.flags()
            assert (
                status.toolTip()
                == status.data(Qt.ItemDataRole.AccessibleDescriptionRole)
                == "fixture Batch index unavailable"
            )
            all_active = batch is None and not unbatched
            assert picker.choices.currentRow() == (0 if all_active else -1)
            assert picker.choices.selectedItems() == (
                [picker.choices.item(0)] if all_active else []
            )
            QTest.mouseClick(
                picker.choices.viewport(),
                Qt.MouseButton.LeftButton,
                pos=picker.choices.visualItemRect(status).center(),
            )
            # An activation signal identifies its target even if another row is current.
            picker.choices.itemActivated.emit(status)
            # An active QWidgetAction can otherwise consume Enter from its child list.
            picker.popup.setActiveAction(picker.popup.actions()[0])
            picker.choices.setCurrentItem(status)
            picker.choices.setFocus()
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                QTest.keyClick(picker.choices, key)
                assert picker.popup.isVisible() and picker.scope == original
            assert changes.count() == 0 and reads.call_count == 1

            picker.search.setText("Lot")
            recovered.set_result(
                BatchChoices((BatchChoice("stored", "Lot A", 1.0),), False, True, True)
            )
            until(picker.choices.isEnabled)
            assert reads.call_count == 2 and picker.scope == original
            assert picker.choices.currentRow() == (
                2 if batch else 1 if unbatched else 0
            )
            if all_active:
                choice = picker.choices.item(2)
                QTest.mouseClick(
                    picker.choices.viewport(),
                    Qt.MouseButton.LeftButton,
                    pos=picker.choices.visualItemRect(choice).center(),
                )
                assert picker.scope.batch == "stored" and picker.label == "Lot A"
            else:
                picker.choices.setFocus()
                QTest.keyClick(picker.choices, Qt.Key.Key_Up)
                assert picker.choices.currentRow() == (1 if batch else 0)
                QTest.keyClick(picker.choices, Qt.Key.Key_Return)
                assert picker.scope.batch is None and picker.scope.unbatched == (
                    batch is not None
                )
            assert changes.count() == 1 and not picker.popup.isVisible()
    finally:
        picker.dispose()
        picker.close()
        close(startup.application)


@pytest.mark.parametrize("kind", ["alarm", "audit"])
def test_records_pagers_require_rows_after_cursor_reads(
    qapp: QApplication, tmp_path: Path, kind: str
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    app = startup.application
    history, identity = app.history, app.identity
    assert history is not None and identity is not None
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        if kind == "alarm":
            offer(history, [replace(event(i), observed=time() - i) for i in range(55)])
            page, source = window.alarm_page, app
        else:
            for i in range(55):
                identity.audit.record(
                    AuditOperation("user", "Shift", "recipe.save", str(i)), "success"
                )
            identity.audit_page(AuditQuery()).result(WAIT)
            page, source = window.audit_page, identity
        window.show()
        window.navigate(3)
        window.history_tabs.setCurrentWidget(page)
        until(page.older.isEnabled)
        for button in (page.older, page.newer):
            for failure in (False, True):
                if button is page.newer:
                    page.older.click()
                    until(page.newer.isEnabled)
                assert page.rows and button.isEnabled()
                pending: Future[tuple[()]] = Future()
                with patch.object(source, f"{kind}_page", return_value=pending) as read:
                    button.click()
                    assert not page.older.isEnabled() and not page.newer.isEnabled()
                    if failure:
                        pending.set_exception(OSError("fixture cursor read failed"))
                    else:
                        pending.set_result(())
                    until(lambda: page.table.rowCount() == 0)
                    assert (
                        not page.rows
                        and not page.older.isEnabled()
                        and not page.newer.isEnabled()
                    )
                    assert (
                        text("history_unavailable", page.language)
                        in page.message.text()
                    ) == failure
                    page.newer.click()
                    page.older.click()
                    read.assert_called_once()
                assert page.refresh_button.isEnabled()
                page.refresh_button.click()
                until(page.older.isEnabled)
                assert len(page.rows) == 50 and not page.newer.isEnabled()
    finally:
        close_window(window)
        delivery.detach()


def test_shared_scope_search_tabs_exact_association_and_pager_geometry(
    qapp: QApplication, tmp_path: Path
) -> None:
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    app = startup.application
    history, identity = app.history, app.identity
    assert history and identity
    today = QDate.currentDate()
    start, end = local_day_bounds(today)
    assert end is not None
    batch = history.select_batch("Lot Alpha").result(WAIT)
    assert batch
    history.start_run(batch.uuid, "recorded-run", RECIPE, None).result(WAIT)
    assert history.offer(
        HistoryContext(
            datetime.now().timestamp(), batch.uuid, batch.label, "recorded-run", RECIPE
        ),
        mixed_result(1),
    )
    history.finish_run("recorded-run", "stopped", False).result(WAIT)
    other = history.select_batch("Lot Beta").result(WAIT)
    assert other
    history.start_run(other.uuid, "other-run", RECIPE, None).result(WAIT)
    assert history.offer(
        HistoryContext(
            datetime.now().timestamp(), other.uuid, other.label, "other-run", RECIPE
        ),
        mixed_result(2),
    )
    history.finish_run("other-run", "stopped", False).result(WAIT)
    for i, stored in enumerate((batch, other, None)):
        if stored is None:
            assert history.offer(
                HistoryContext(
                    start + 22, "unbatched-segment", None, "unbatched", RECIPE
                ),
                mixed_result(3),
            )
        history.offer_alarms(
            (
                AlarmEvent(
                    start + 20 + i,
                    f"alarm-{i}",
                    "observed_active",
                    "startup",
                    "气压",
                    "Air",
                    "PLC",
                    1,
                    18,
                    0,
                    "fixture",
                    stored.uuid if stored else None,
                    stored.label if stored else None,
                ),
            )
        )
    identity.audit.record(
        AuditOperation("a", "Shift", "production.start", "recorded-run"), "success"
    )
    identity.audit.record(
        AuditOperation("a", "Shift", "session.login", "recorded-run"), "success"
    )
    identity.audit_page(AuditQuery()).result(WAIT)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        window.resize(1080, 1920)
        window.show()
        window.set_language("en")
        window.navigate(3)
        filters = window.records_filters
        assert filters.start.value is filters.end.value is None
        assert not window.history_tabs.findChildren(QCheckBox)
        filters.start.set_date(today)
        filters.end.set_date(today)
        filters.batch.click()
        until(lambda: filters.choices.isEnabled() and filters.choices.count() == 4)
        filters.search.setText("alpha")
        until(lambda: filters.choices.isEnabled() and filters.choices.count() == 3)
        choice = filters.choices.item(2)
        assert choice.text() == "Lot Alpha" and isinstance(
            choice.data(Qt.ItemDataRole.UserRole), BatchChoice
        )
        filters.choices.setCurrentRow(2)
        QTest.keyClick(filters.choices, Qt.Key.Key_Return)
        until(lambda: not filters.popup.isVisible())
        assert filters.scope.batch == batch.uuid
        pages = (
            window.batches_page,
            window.ng_capsules,
            window.history,
            window.audit_page,
            window.alarm_page,
        )
        assert all(page.scope == filters.scope for page in pages)
        pager_positions: set[tuple[int, int, int, int]] = set()
        for index, page in enumerate(pages):
            window.history_tabs.setCurrentIndex(index)
            until(lambda page=page: page.isVisible())
            qapp.processEvents()
            assert page.scope == filters.scope
            assert page.filter_bar.indexOf(filters) == 0
            assert filters.batch.isVisible() and filters.batch.text() == "Lot Alpha"
            rect = QRect(
                page.refresh_button.mapTo(window.history_tabs, QPoint()),
                page.refresh_button.size(),
            )
            pager_positions.add((rect.x(), rect.y(), rect.width(), rect.height()))
        until(lambda: len(window.alarm_page.rows) == 1)
        assert window.alarm_page.rows[0].event.signal == "alarm-0"
        assert len(pager_positions) == 1
        window.history_tabs.setCurrentWidget(window.audit_page)
        until(lambda: len(window.audit_page.rows) == 1)
        assert window.audit_page.rows[0].operation.action == "production.start"
        window.history_tabs.setCurrentWidget(window.history)
        until(lambda: not window.history.busy)
        assert window.history.cycles.rowCount() == 1, (
            window.history.warning.text(),
            window.history.status.text(),
            window.history.scope,
            history.query().result(WAIT),
        )
        assert window.history.scope.since == start and window.history.scope.until == end
        filters.end.clear()
        assert filters.scope.since == start and filters.scope.until is None
        filters.start.clear()
        filters.end.set_date(today)
        assert filters.scope.since is None and filters.scope.until == end
        filters.start.set_date(today.addDays(1))
        filters.end.set_date(today.addDays(1))
        until(lambda: filters.scope.batch is None)
        assert filters.batch.text() == "All batches"
        until(lambda: not window.history.busy and not window.history.cycles.rowCount())
        identity.logout()
        window.identity_controls.refresh()
        assert filters.start.value == filters.end.value == today.addDays(1)
        until(
            lambda: (
                not window.history_tabs.isTabEnabled(
                    window.history_tabs.indexOf(window.audit_page)
                )
                and not window.history_tabs.isTabEnabled(
                    window.history_tabs.indexOf(window.alarm_page)
                )
            )
        )
    finally:
        close_window(window)
        delivery.detach()
