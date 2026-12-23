"""Batch review is public, isolated from Production selection, and edits are fenced."""

import sqlite3
from concurrent.futures import Future
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QDate, QPoint, QRect, Qt, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QTreeWidgetItem,
)
from tests.support.application import WAIT, FakeSession, close
from tests.support.business import mixed_result
from tests.support.qt import close_window, delete_widget, ensure_test_fonts, until
from tests.support.startup import (
    TEST_PASSWORD,
    authenticated_startup,
    provision_account,
    saved_data,
)
from tests.unit.test_durable_batches import RECIPE
from tests.unit.test_four_cycle_presentation import completed
from tests.unit.test_history import finish

from capsule_vision.application import ProductionApplication
from capsule_vision.application.batch_review import (
    BatchDetail,
    BatchInformation,
    StartAccount,
)
from capsule_vision.application.history import HistoryContext, ProductionHistory
from capsule_vision.application.identity_models import Role
from capsule_vision.application.records_query import RecordsScope
from capsule_vision.application.report_scope import ReportRequest
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import (
    LANGUAGES,
    PRIMARY_LANGUAGES,
)
from capsule_vision.ui.batch_signing import BatchSigningDialog, position_count_hint
from capsule_vision.ui.batches_page import BatchesPage
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.history_event_table import local_day_bounds, record_time
from capsule_vision.ui.style import apply_theme, set_window_language, theme_colors


def cell(table: QTableWidget, row: int, column: int) -> QTableWidgetItem:
    item = table.item(row, column)
    assert item is not None
    return item


def parent(page: BatchesPage, row: int = 0) -> QTreeWidgetItem:
    item = page.table.topLevelItem(row)
    assert item is not None
    return item


def child(item: QTreeWidgetItem, row: int = 0) -> QTreeWidgetItem:
    result = item.child(row)
    assert result is not None
    return result


def test_batch_headings_and_counting_hint_fit_all_desktop_languages(
    qapp: QApplication,
) -> None:
    ensure_test_fonts()
    page = BatchesPage(None)
    try:
        apply_theme(page, "light")
        page.show()
        for language in LANGUAGES:
            set_window_language(page, language)
            page.set_language(language)
            for width in (1032, 1840):
                page.resize(width, 760)
                qapp.processEvents()
                table, item = page.table, page.table.headerItem()
                for col in range(table.columnCount()):
                    caption = item.text(col).replace("\n", " ")
                    assert item.data(col, Qt.ItemDataRole.AccessibleTextRole) == caption
                    if col in (4, 5, 6):
                        hint = position_count_hint(language)
                        assert (
                            item.toolTip(col) == hint == table.accessibleDescription()
                        )
                        assert (
                            item.data(col, Qt.ItemDataRole.AccessibleDescriptionRole)
                            == hint
                        )
                        assert (
                            "OK + NG" in hint
                            and text("pilot_channels_help", language) in hint
                        )
                    else:
                        assert item.toolTip(col) == caption
                    assert table.columnWidth(col) >= table.header().sectionSizeHint(
                        col
                    ), (language, width, col)
                    if width == 1840:
                        assert "\n" not in item.text(col)
                assert table.horizontalScrollBar().maximum() == 0
                assert page.metadata.isHidden()
                assert table.geometry().bottom() == page.contentsRect().bottom()
    finally:
        page.dispose()
        delete_widget(page)


def test_batch_count_help_on_tap_and_keyboard(qapp: QApplication) -> None:
    page = BatchesPage(None)
    page.resize(1056, 760)
    page.show()
    page.activateWindow()
    page.table.setFocus()
    try:
        for language in ("zh", "en", "ar"):
            set_window_language(page, language)
            page.set_language(language)
            qapp.processEvents()
            header = page.table.header()
            QTest.keyClick(page.table, Qt.Key.Key_F1)
            assert QToolTip.isVisible() and QToolTip.text() == position_count_hint(
                language
            )
            QToolTip.hideText()
            until(lambda: not QToolTip.isVisible())
            for column in (4, 5, 6):
                point = QPoint(
                    header.sectionViewportPosition(column)
                    + header.sectionSize(column) // 2,
                    header.height() // 2,
                )
                QTest.mouseClick(
                    header.viewport(), Qt.MouseButton.LeftButton, pos=point
                )
                assert QToolTip.isVisible() and QToolTip.text() == position_count_hint(
                    language
                )
                QToolTip.hideText()
            assert not page.table.selectedItems()
    finally:
        QToolTip.hideText()
        page.dispose()
        delete_widget(page)


def test_batch_storage_unavailable_follows_current_language(qapp: QApplication) -> None:
    app = ProductionApplication(lambda _p, _g: FakeSession())
    page = BatchesPage(app)
    try:
        page.refresh()
        assert page.message.text() == text("history_unavailable", "zh")
        page.set_language("ja")
        assert page.message.text() == text("history_unavailable", "ja")
    finally:
        page.dispose()
        page.close()
        close(app)


def test_batch_search_and_paging_on_a_25_hour_local_day(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zone = QTimeZone(b"America/New_York")
    monkeypatch.setattr(QTimeZone, "systemTimeZone", lambda: zone)
    # 23:30 local time is still November 1, after more than 24 hours of this day.
    now = datetime(2026, 11, 2, 4, 30, tzinfo=UTC).timestamp()
    history = ProductionHistory(tmp_path / "history.sqlite3", clock=lambda: now)
    app = ProductionApplication(lambda _p, _g: FakeSession(), history=history)
    page = BatchesPage(app)
    try:
        for i in range(52):
            label = f"Line-{i:02}"
            if i == 51:
                now += 1800  # The following local midnight is exclusive.
            batch = history.select_batch(label).result(WAIT)
            assert batch
            history.start_run(batch.uuid, label, RECIPE, None).result(WAIT)
            history.finish_run(label, "stopped", False).result(WAIT)
        page.show()
        page.scope = RecordsScope(*local_day_bounds(QDate(2026, 11, 1)))
        page.refresh()
        until(lambda: page.detail is not None and page.detail.batch.label == "Line-50")
        assert page.table.topLevelItemCount() == 50 and page.older.isEnabled()
        page.older.click()
        assert page.selected_batch is None
        until(lambda: page.detail is not None and page.detail.batch.label == "Line-00")
        assert page.table.topLevelItemCount() == 1 and page.newer.isEnabled()
        page.newer.click()
        assert page.selected_batch is None
        until(lambda: page.detail is not None and page.detail.batch.label == "Line-50")
        page.table.setCurrentItem(parent(page, 2))
        until(lambda: page.detail is not None and page.detail.batch.label == "Line-48")
        page.refresh_button.click()
        until(lambda: page.older.isEnabled() and page.detail is not None)
        assert page.detail and page.detail.batch.label == "Line-48"
        page.scope = RecordsScope(*local_day_bounds(QDate(2026, 11, 2)))
        page.refresh()
        until(lambda: page.detail is not None and page.detail.batch.label == "Line-51")
        assert page.table.topLevelItemCount() == 1
    finally:
        page.dispose()
        page.close()
        close(app)


def test_public_readonly_batch_metadata_and_export_context(
    qapp: QApplication, tmp_path: Path
) -> None:
    data = saved_data(tmp_path)
    day = QDate.currentDate().addDays(-4)
    first, _ = local_day_bounds(day)
    later, _ = local_day_bounds(day.addDays(2))
    now = first + 10
    history = ProductionHistory(data.history, clock=lambda: now)
    try:
        batch = history.select_batch("Lot A").result(WAIT)
        assert batch
        for i in range(2):
            now = (later if i else first) + 20
            run = f"run-{i}"
            actor = StartAccount("shift-1", "Lin") if i else None
            history.start_run(batch.uuid, run, RECIPE, None, actor).result(WAIT)
            now += 1
            ctx = HistoryContext(now, batch.uuid, batch.label, run, RECIPE, "Sample")
            for cycle in range(11, 15):
                assert history.offer(ctx, mixed_result(cycle))
            history.offer_group(run, completed(11))
            history.finish_run(run, "stopped", False).result(WAIT)
        other = history.select_batch("lot a").result(WAIT)
        assert other
        history.start_run(other.uuid, "other", RECIPE, None).result(WAIT)
        assert history.offer(
            HistoryContext(now, other.uuid, other.label, "other", RECIPE, "Sample"),
            mixed_result(11),
        )
        history.finish_run("other", "stopped", False).result(WAIT)
        empty_batch = history.select_batch("Empty lot").result(WAIT)
        assert empty_batch
        history.select_batch(other.label).result(WAIT)
    finally:
        finish(history)

    startup = authenticated_startup(data, select_basler_batch=False)
    app = startup.application
    identity = app.identity
    assert identity is not None
    provision_account(identity, "Shift", Role.OPERATOR, TEST_PASSWORD)
    identity.logout()
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        window.resize(1080, 1920)
        window.show()
        window.set_language("en")
        window.navigate(3)
        tabs, page = window.history_tabs, window.batches_page
        assert tabs.currentWidget() is page
        assert [tabs.tabText(i) for i in range(5)] == [
            "Batches",
            "NG",
            "Cycles",
            "Audit",
            "Alarms",
        ]
        assert [tabs.isTabEnabled(i) for i in range(5)] == [
            True,
            True,
            True,
            False,
            False,
        ]
        assert (
            window.records_export.isVisible() and not window.records_export.isEnabled()
        )
        until(lambda: page.detail is not None)
        assert page.detail is not None and page.detail.batch.uuid == other.uuid
        assert all(parent(page).text(c) == "—" for c in range(4, 8))
        assert not parent(page).isExpanded()
        assert not hasattr(page, "edit")
        assert page.metadata.isVisible()
        assert 60 <= page.metadata.height() <= 90
        assert all(not label.text() for label in page.metadata_labels)
        filters = window.records_filters
        assert filters.start.value is filters.end.value is None
        filters.start.set_date(day)
        filters.end.set_date(day)
        until(lambda: page.detail is not None and page.detail.batch.uuid == batch.uuid)
        assert page.table.topLevelItemCount() == 1
        assert parent(page).text(1) == record_time(first + 20)[0][5:]
        assert parent(page).text(2) == record_time(later + 21)[0][5:]
        assert "Stopped" in parent(page).toolTip(2)
        filters.start.set_date(day.addDays(1))
        filters.end.set_date(day.addDays(1))
        until(lambda: page.table.topLevelItemCount() == 0 and page.detail is None)
        filters.start.set_date(day)
        filters.end.set_date(day)
        until(lambda: page.detail is not None and page.detail.batch.uuid == batch.uuid)
        parent(page).setExpanded(True)
        until(lambda: parent(page).childCount() == 2)
        assert page.table.columnCount() == 8
        assert sorted(child(parent(page), i).text(3) for i in range(2)) == ["Lin", "—"]
        assert page.detail
        for i, run in enumerate(page.detail.runs):
            assert run.totals is not None
            row = child(parent(page), i)
            assert "Stopped" not in row.text(0) and "Stopped" in row.toolTip(0)
            assert [row.text(c) for c in range(4, 8)] == [
                str(run.totals.inspected),
                str(run.totals.channel_ok),
                str(run.totals.channel_ng),
                f"{100 * run.totals.channel_ok / run.totals.inspected:.2f}%",
            ]
            assert all(
                row.textAlignment(c) & Qt.AlignmentFlag.AlignRight for c in range(4, 8)
            )
        totals = page.detail.batch.totals
        assert totals.batches_completed == 2
        assert [parent(page).text(c) for c in range(4, 8)] == [
            str(totals.inspected),
            str(totals.channel_ok),
            str(totals.channel_ng),
            f"{100 * totals.channel_ok / totals.inspected:.2f}%",
        ]
        assert (
            sum(page.table.columnWidth(i) for i in range(8))
            == page.table.viewport().width()
        )
        assert page.table.horizontalScrollBar().maximum() == 0
        assert page.table.geometry().bottom() < page.metadata.geometry().top()
        assert page.metadata.geometry().bottom() == page.contentsRect().bottom()

        identity.login("Shift", TEST_PASSWORD).result(WAIT)
        window.identity_controls.refresh()
        until(window.records_export.isEnabled)
        row = parent(page)
        QTest.mouseClick(
            page.table.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
            page.table.visualItemRect(row).center(),
        )
        assert page.table.currentItem() is row and not page.table.selectedItems()
        assert page.selected_batch is None and window.records_export.request is None
        assert not window.records_export.isEnabled()
        window.records_export.click()
        assert window.records_export.chooser is None
        page.table.setCurrentItem(child(parent(page)))
        assert page.selected_batch == (batch.uuid, batch.label)
        assert window.records_export.request == ReportRequest("batch", batch=batch.uuid)
        window.records_export.click()
        chooser = window.records_export.chooser
        assert chooser and batch.label in chooser.selectedFiles()[0]
        chooser.reject()
        assert app.history is not None
        app.update_batch_information(
            batch.uuid,
            BatchInformation(),
            BatchInformation("Capsules A", "Size 0", "Long notes " * 30 + "end"),
        ).result(WAIT)
        page.refresh()
        until(
            lambda: page.detail is not None and page.detail.info.product == "Capsules A"
        )
        height = page.metadata.height()
        for language in ("zh", "en", "de"):
            page.set_language(language)
            qapp.processEvents()
            assert page.metadata.height() == height
            assert page.metadata_labels[0].accessibleName().endswith("Capsules A")
            assert page.metadata_labels[2].toolTip().endswith("end")
            assert page.metadata_labels[2].text() != page.metadata_labels[2].toolTip()
        assert "Size 0" in parent(page).toolTip(0)
        assert app.snapshot().batch_uuid == other.uuid
        tabs.setCurrentWidget(page)
        filters.start.clear()
        filters.end.clear()
        filters.select_batch(None)
        until(lambda: page.table.topLevelItemCount() == 3)
        item = next(
            parent(page, i)
            for i in range(3)
            if parent(page, i).text(0) == empty_batch.label
        )
        page.table.setCurrentItem(item)
        until(
            lambda: (
                page.detail is not None and page.detail.batch.uuid == empty_batch.uuid
            )
        )
        assert item.childCount() == 0 and [item.text(c) for c in (1, 2)] == ["—", "—"]
        assert all(not label.text() for label in page.metadata_labels)
        assert page.metadata.height() == height
        assert app.snapshot().batch_uuid == other.uuid
        filters.start.set_date(day.addDays(10))
        until(lambda: page.table.topLevelItemCount() == 0)
        assert page.metadata.isHidden() and page.message.isVisible()
        filters.start.clear()
        until(lambda: page.table.topLevelItemCount() == 3)
        assert page.metadata.isVisible() and page.metadata.height() == height
    finally:
        close_window(window)
        delivery.detach()


@pytest.mark.parametrize("count", [0, 1, 10, 50, 100])
def test_all_runs_expand_without_changing_batch_selection(
    qapp: QApplication, tmp_path: Path, count: int
) -> None:
    now = 2_000_000_000.0
    history = ProductionHistory(tmp_path / "history.sqlite3", clock=lambda: now)
    app = ProductionApplication(lambda _p, _g: FakeSession(), history=history)
    page = BatchesPage(app)
    try:
        lot = history.select_batch("Many Runs").result(WAIT)
        assert lot
        for n in range(count):
            now += 1
            history.start_run(
                lot.uuid, f"run-{n}", RECIPE, None, StartAccount("actor", "Lin")
            ).result(WAIT)
            history.offer_group(f"run-{n}", completed(11))
            history.finish_run(
                f"run-{n}", "interrupted" if n == 0 else "stopped", n == 0
            ).result(WAIT)
        other = history.select_batch("Other").result(WAIT)
        assert other
        history.start_run(other.uuid, "other", RECIPE, None).result(WAIT)
        history.finish_run("other", "stopped", False).result(WAIT)
        page.resize(1056, 900)
        page.set_language("en")
        page.show()
        page.refresh()
        until(lambda: page.detail is not None)
        many = next(
            parent(page, i) for i in range(2) if parent(page, i).text(0) == lot.label
        )
        other_item = next(
            parent(page, i) for i in range(2) if parent(page, i) is not many
        )
        page.table.setCurrentItem(other_item)
        assert page.selected_batch == (other.uuid, other.label)
        assert not many.isExpanded() and not other_item.isExpanded()
        widths = [page.table.columnWidth(i) for i in range(8)]
        if count:
            # Actual branch-click behavior, independent of the selected Batch.
            rect = page.table.visualItemRect(many)
            QTest.mouseClick(
                page.table.viewport(),
                Qt.MouseButton.LeftButton,
                pos=QPoint(rect.left() - 11, rect.center().y()),
            )
            until(lambda: many.childCount() == count)
            assert page.selected_batch == (other.uuid, other.label)
            assert many.isExpanded() and not other_item.isExpanded()
            assert [page.table.columnWidth(i) for i in range(8)] == widths
            assert [
                child(many, i).data(0, Qt.ItemDataRole.UserRole + 1)
                for i in range(count)
            ] == [f"run-{n}" for n in range(count - 1, -1, -1)]
            assert "Interrupted" in child(many, count - 1).text(0)
            assert "incomplete" in child(many, count - 1).toolTip(4)
            for lang in ("zh", "en", "de", "it", "pt-PT", "uk", "sw", "bn", "ti"):
                page.set_language(lang)
                qapp.processEvents()
                assert many.childCount() == count
                headings = [page.table.header().sectionSizeHint(i) for i in range(8)]
                if sum(headings) <= page.table.viewport().width():
                    assert all(
                        page.table.columnWidth(i) >= hint
                        for i, hint in enumerate(headings)
                    )
                assert (
                    sum(page.table.columnWidth(i) for i in range(8))
                    == page.table.viewport().width()
                )
                assert page.table.horizontalScrollBar().maximum() == 0
            if count >= 50:
                assert page.table.verticalScrollBar().maximum() > 0
                page.table.scrollToItem(child(many, count - 1))
                assert page.table.visualItemRect(child(many, count - 1)).intersects(
                    page.table.viewport().rect()
                )
            page.table.setCurrentItem(child(many, 0))
            until(
                lambda: page.detail is not None and page.detail.batch.uuid == lot.uuid
            )
            assert page.selected_batch == (lot.uuid, lot.label)
            assert page.detail and page.detail.batch.totals.batches_completed == count
            # Expanding another Batch collapses the first without selecting it.
            other_item.setExpanded(True)
            until(lambda: other_item.childCount() == 1)
            assert not many.isExpanded() and many.childCount() == 0
            assert page.selected_batch == (lot.uuid, lot.label)
            page.table.setCurrentItem(other_item)
            page.table.setFocus()
            QTest.keyClick(page.table, Qt.Key.Key_Left)
            assert not other_item.isExpanded()
            QTest.keyClick(page.table, Qt.Key.Key_Right)
            until(lambda: other_item.isExpanded() and other_item.childCount() == 1)
        else:
            assert (
                many.childIndicatorPolicy()
                == QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator
            )
            assert [many.text(c) for c in (1, 2)] == ["—", "—"]
        assert page.table.topLevelItemCount() == 2
    finally:
        page.dispose()
        page.close()
        close(app)


def test_legacy_run_counts_unavailable_without_moving_columns(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    owner = ProductionHistory(path)
    try:
        lot = owner.select_batch("Historical lot").result(WAIT)
        assert lot
        owner.start_run(lot.uuid, "old", RECIPE, None).result(WAIT)
        owner.offer_group("old", completed(11))
        owner.finish_run("old", "stopped", False).result(WAIT)
    finally:
        finish(owner)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE run_positions")
        db.execute("UPDATE runs SET detail_expired=1")
    owner = ProductionHistory(path)
    app = ProductionApplication(lambda _p, _g: FakeSession(), history=owner)
    page = BatchesPage(app)
    try:
        page.resize(1056, 900)
        page.show()
        page.refresh()
        until(lambda: page.detail is not None)
        parent(page).setExpanded(True)
        until(lambda: parent(page).childCount() == 1)
        for language in ("zh", "en", "de", "it"):
            page.set_language(language)
            qapp.processEvents()
            row = child(parent(page))
            assert [row.text(c) for c in range(4, 8)] == ["—"] * 4
            assert text("run_statistics_unavailable", language) in row.toolTip(4)
            assert row.data(4, Qt.ItemDataRole.AccessibleTextRole) == row.toolTip(4)
            assert (
                sum(page.table.columnWidth(c) for c in range(8))
                == page.table.viewport().width()
            )
        assert page.detail and page.detail.batch.totals.batches_completed == 1
    finally:
        page.dispose()
        page.close()
        close(app)


def test_failed_child_page_requires_explicit_retry(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = ProductionHistory(tmp_path / "history.sqlite3")
    app = ProductionApplication(lambda _p, _g: FakeSession(), history=history)
    page = BatchesPage(app)
    try:
        lot = history.select_batch("Many Runs").result(WAIT)
        assert lot
        for n in range(51):
            history.start_run(lot.uuid, f"run-{n}", RECIPE, None).result(WAIT)
            history.finish_run(f"run-{n}", "stopped", False).result(WAIT)
        read = history.batch_detail
        pending: list[Future[BatchDetail]] = []
        requests: list[tuple[str, int, int | None]] = []

        def delayed(
            batch: str, offset: int = 0, run_anchor: int | None = None
        ) -> Future[BatchDetail]:
            if offset == 0:
                return read(batch, offset, run_anchor)
            requests.append((batch, offset, run_anchor))
            future: Future[BatchDetail] = Future()
            pending.append(future)
            return future

        monkeypatch.setattr(history, "batch_detail", delayed)
        page.show()
        page.refresh()
        until(lambda: page.detail is not None)
        parent(page).setExpanded(True)
        until(lambda: len(pending) == 1)
        assert parent(page).childCount() == 50
        pending[0].set_exception(OSError("Summary read unavailable"))
        until(lambda: page.message.isVisible())
        assert "Summary read unavailable" in page.message.text()
        for language in ("en", "zh"):
            page.set_language(language)
            qapp.processEvents()
        assert len(pending) == 1  # No continuous retry from rendering/status updates.
        parent(page).setExpanded(False)
        parent(page).setExpanded(True)
        until(lambda: len(pending) == 2)
        assert requests[0] == requests[1] and requests[1][1] == 50
        result = read(*requests[1]).result(WAIT)
        pending[1].set_result(result)
        until(lambda: parent(page).childCount() == 51)
        assert not page.message.isVisible()
        assert (
            len(
                {
                    child(parent(page), i).data(0, Qt.ItemDataRole.UserRole + 1)
                    for i in range(51)
                }
            )
            == 51
        )
    finally:
        page.dispose()
        page.close()
        close(app)


def test_stale_child_reads_collapse_and_close_do_not_change_context(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 2_000_000_000.0
    history = ProductionHistory(tmp_path / "history.sqlite3", clock=lambda: now)
    app = ProductionApplication(lambda _p, _g: FakeSession(), history=history)
    page = BatchesPage(app)
    try:
        older = history.select_batch("Older").result(WAIT)
        assert older
        history.start_run(older.uuid, "older", RECIPE, None).result(WAIT)
        history.finish_run("older", "stopped", False).result(WAIT)
        now += 100
        active = history.select_batch("Active").result(WAIT)
        assert active
        history.start_run(active.uuid, "active", RECIPE, None).result(WAIT)
        facts = {
            lot.uuid: history.batch_detail(lot.uuid).result(WAIT)
            for lot in (older, active)
        }
        pending: list[tuple[str, Future[BatchDetail]]] = []

        def delayed(
            batch: str, offset: int = 0, run_anchor: int | None = None
        ) -> Future[BatchDetail]:
            assert offset == 0 and run_anchor is None
            assert not pending or pending[-1][1].done()  # One admitted read at a time.
            future: Future[BatchDetail] = Future()
            pending.append((batch, future))
            return future

        monkeypatch.setattr(history, "batch_detail", delayed)
        page.set_language("en")
        page.show()
        page.refresh()
        until(lambda: len(pending) == 1)
        assert pending[0][0] == active.uuid
        page.table.setCurrentItem(parent(page, 1))
        parent(page, 1).setExpanded(True)
        pending[0][1].set_result(facts[active.uuid])
        until(lambda: len(pending) == 2)
        assert page.detail is None and pending[1][0] == older.uuid
        old_item = parent(page, 1)
        page.refresh()
        until(lambda: parent(page, 1) is not old_item)
        pending[1][1].set_result(facts[older.uuid])
        until(lambda: len(pending) == 3)
        assert page.detail is None and parent(page, 1).childCount() == 0
        pending[2][1].set_result(facts[older.uuid])
        until(lambda: parent(page, 1).childCount() == 1)
        parent(page).setExpanded(True)
        until(lambda: len(pending) == 4)
        parent(page).setExpanded(False)
        pending[3][1].set_result(facts[active.uuid])
        qapp.processEvents()
        assert parent(page).childCount() == 0 and len(pending) == 4
        assert page.selected_batch == (older.uuid, older.label)
        parent(page).setExpanded(True)
        until(lambda: len(pending) == 5)
        pending[4][1].set_result(facts[active.uuid])
        until(lambda: parent(page).childCount() == 1)
        assert "Running" in child(parent(page)).text(0)
        assert child(parent(page)).text(2) == "—"  # No fabricated Run end.
        assert parent(page).text(2) == record_time(now)[0][5:]
        assert "Running" in parent(page).toolTip(2)
        page.table.setCurrentItem(child(parent(page)))
        assert page.selected_batch == (active.uuid, active.label)
        page.refresh()
        until(lambda: len(pending) == 6)
        page.dispose()
        page.close()
        pending[5][1].set_result(facts[active.uuid])
        qapp.processEvents()
        assert len(pending) == 6 and parent(page).childCount() == 0
    finally:
        page.dispose()
        page.close()
        close(app)


def test_localized_review_uses_translated_summary_and_actionable_feedback(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_test_fonts()
    # Exercise the portrait field profile even on the small offscreen display.
    screen = Mock()
    screen.availableGeometry.return_value = QRect(0, 0, 1080, 1920)
    monkeypatch.setattr(BatchSigningDialog, "screen", Mock(return_value=screen))
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    app = startup.application
    history = app.history
    assert history
    page = BatchesPage(app)
    try:
        batch = history.select_batch("Review-A").result(WAIT)
        assert batch
        history.start_run(batch.uuid, "run-a", RECIPE, None).result(WAIT)
        history.finish_run("run-a", "interrupted", True).result(WAIT)
        page.show()
        page.refresh()
        until(page.review.isEnabled)
        for language in LANGUAGES:
            for theme in (
                ("dark", "light") if language in PRIMARY_LANGUAGES else ("light",)
            ):
                apply_theme(page, theme)
                set_window_language(page, language)
                page.set_language(language)
                page.review.click()
                until(lambda: page.signing is not None)
                dialog = page.signing
                assert dialog and not dialog.sign.isEnabled()
                qapp.processEvents()
                assert dialog.status.text() == text(
                    "batch_review_name_required", language
                )
                assert dialog.meaning.text() == text(
                    "batch_review_confirmation", language
                )
                assert dialog.sign.text() == text("batch_review_sign", language)
                assert page.table.headerItem().toolTip(4) == dialog.count_basis.text()
                assert dialog.count_basis.isVisible()
                assert (
                    text("pilot_channels_help", language) in dialog.count_basis.text()
                )
                assert "OK + NG" in dialog.count_basis.text()
                table = dialog.table
                assert dialog.width() <= 1056, language
                assert table.horizontalScrollBar().maximum() == 0, language
                assert table.sizeHintForRow(1) <= table.rowHeight(1), language
                for col, key in (
                    (3, "batch_start_account"),
                    (4, "report_inspected"),
                    (7, "report_pass_rate"),
                ):
                    for role in (
                        Qt.ItemDataRole.DisplayRole,
                        Qt.ItemDataRole.ToolTipRole,
                        Qt.ItemDataRole.AccessibleTextRole,
                    ):
                        heading = table.model().headerData(
                            col, Qt.Orientation.Horizontal, role
                        )
                        assert isinstance(heading, str)
                        if role == Qt.ItemDataRole.DisplayRole:
                            heading = heading.replace("\n", " ")
                        assert heading == text(key, language), (language, key)
                assert (
                    table.palette().base().color().name() == theme_colors(page).surface
                )
                assert table.accessibleName() == text("report_summary", language)
                assert table.model().index(0, 0).data() == text(
                    "customer_batch_total", language
                )
                header = table.horizontalHeader()
                assert table.model().headerData(2, Qt.Orientation.Horizontal) == text(
                    "customer_end", language
                )
                for i in range(header.count()):
                    assert header.sectionSize(i) >= header.sectionSizeHint(i), (
                        language,
                        i,
                    )
                dialog.reject()
    finally:
        page.dispose()
        page.close()
        delete_widget(page)
        close(app)


def test_optional_review_credentials_and_stale_dialog(
    tmp_path: Path, qapp: QApplication
) -> None:
    startup = authenticated_startup(saved_data(tmp_path), select_basler_batch=False)
    app = startup.application
    identity, history = app.identity, app.history
    assert identity and history
    page = BatchesPage(app)
    try:
        current = identity.snapshot()
        assert current.account
        operator = provision_account(identity, "Line", Role.OPERATOR, TEST_PASSWORD)
        batch = history.select_batch("Review-A").result(WAIT)
        assert batch
        history.start_run(batch.uuid, "run-a", RECIPE, None).result(WAIT)
        page.set_language("en")
        page.show()
        page.refresh()
        until(lambda: page.detail is not None)
        assert page.review.isVisible() and not page.review.isEnabled()
        history.finish_run("run-a", "stopped", True).result(WAIT)
        page.refresh()
        until(page.review.isEnabled)
        page.review.click()
        until(lambda: page.signing is not None)
        missing = page.signing
        assert missing and not missing.sign.isEnabled()
        assert text("batch_review_name_required", "en") == missing.status.text()
        missing.reject()
        identity.set_full_name(
            current.account.account_id, "Casey Doe", password=TEST_PASSWORD
        ).result(WAIT)
        page.review.click()
        until(lambda: page.signing is not None)
        dialog = page.signing
        assert dialog and dialog.sign.isEnabled()
        dialog.username.setText("TestAdmin")
        dialog.password.setText("wrong")
        dialog.sign.click()
        until(lambda: dialog.status.text() == text("identity_invalid", "en"))
        assert not dialog.password.text()
        identity.login(operator.username, TEST_PASSWORD).result(WAIT)
        page.refresh_state()
        assert page.signing is None and not page.review.isVisible()
        identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        page.refresh_state()
        page.review.click()
        until(lambda: page.signing is not None)
        final = page.signing
        assert final
        final.username.setText("TestAdmin")
        final.password.setText(TEST_PASSWORD)
        final.sign.click()
        until(
            lambda: (
                page.signing is None
                and page.review_label.isVisible()
                and "Casey Doe" in page.review_label.accessibleName()
            )
        )
    finally:
        page.dispose()
        page.close()
        close(app)
