"""Shared navigation/status contracts, with existing controlled sessions and fake engines."""

from dataclasses import replace
from itertools import pairwise
from threading import Event
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QFont, QPalette, QScreen
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStyleOptionComplex,
    QStyleOptionViewItem,
    QStylePainter,
    QToolTip,
    QWidget,
)
from tests.support.application import WAIT, FakeSession, production
from tests.support.qt import (
    VISUAL_CASES,
    VISUAL_LANGUAGES,
    delete_widget,
    ensure_test_fonts,
    until,
)
from tests.support.qt import screen as screen

from capsule_vision.application import ApplicationError, ApplicationState
from capsule_vision.application.alarm_monitor import AlarmSnapshot
from capsule_vision.application.folder_replay import FolderSourceError
from capsule_vision.application.identity_models import AuthorizationError
from capsule_vision.communication.reporting import (
    ReportIdentity,
    ReportingSnapshot,
    ReportObservation,
    ReportOutcome,
)
from capsule_vision.configuration.communication_preferences import WebPreferences
from capsule_vision.inspection import CycleId
from capsule_vision.inspection.production import ProductJudgment, TechnicalStatus
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import (
    LANGUAGE_DISPLAY_ORDER,
    LANGUAGE_LABELS,
    LANGUAGE_NAMES,
    LANGUAGES,
    Language,
    layout_direction,
)
from capsule_vision.ui.main_window import MainWindow
from capsule_vision.ui.shell import PAGE_CAPTIONS, StatusBar
from capsule_vision.ui.style import (
    Style,
    apply_theme,
    production_icon,
    shell_icon,
    theme_colors,
)
from capsule_vision.web import ProductionSnapshotService
from capsule_vision.web.runtime import WebRuntime, WebRuntimeSnapshot, WebState


def test_status_strip_artwork_matches_observed_state(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    colors = theme_colors(window)
    snapshot = window.snapshot
    bar = window.event_frame
    alarm = AlarmSnapshot()
    monkeypatch.setattr(window.bridge.application, "alarm_snapshot", lambda: alarm)
    window.bridge.snapshot_changed.emit(
        replace(snapshot, state=ApplicationState.UNCONFIGURED)
    )
    assert (
        bar.state_icon.pixmap().toImage()
        == production_icon("unknown", colors.secondary).pixmap(20, 20).toImage()
    )
    assert (
        bar.alarm_icon.pixmap().toImage()
        == shell_icon("status", colors.secondary).pixmap(20, 20).toImage()
    )
    card_icon = window.communication.alarm_panel.title_icon
    assert (
        card_icon.pixmap().toImage()
        == shell_icon("status", colors.secondary)
        .pixmap(Style.icon, Style.icon)
        .toImage()
    )
    window.production_recipes.feedback = ("preparing", "")
    window.production_recipes.feedback_changed.emit()
    assert (
        window.event_icon.pixmap().toImage()
        == production_icon("STARTING", colors.secondary)
        .pixmap(Style.icon, Style.icon)
        .toImage()
    )
    alarm = replace(alarm, state="partial", read_ok=True, issue="Heartbeat failed")
    window.production_recipes.feedback_changed.emit()
    assert (
        bar.alarm_icon.pixmap().toImage()
        == shell_icon("status", colors.secondary).pixmap(20, 20).toImage()
    )
    alarm = replace(alarm, state="unavailable", issue="unavailable", read_ok=False)
    window.bridge.snapshot_changed.emit(replace(snapshot, state=ApplicationState.FAULT))
    assert (
        bar.state_icon.pixmap().toImage()
        == production_icon("FAULT", colors.fault).pixmap(20, 20).toImage()
    )
    assert (
        bar.alarm_icon.pixmap().toImage()
        == shell_icon("alarm", colors.secondary).pixmap(20, 20).toImage()
    )
    assert (
        card_icon.pixmap().toImage()
        == shell_icon("alarm", colors.secondary)
        .pixmap(Style.icon, Style.icon)
        .toImage()
    )


def test_status_strip_roles_fit_and_only_feedback_stretches(qapp: QApplication) -> None:
    ensure_test_fonts()
    host = QWidget()
    host.resize(1056, 44)
    bar = StatusBar()
    font = QFont()
    font.setFamilies(Style.font_families)
    host.setFont(font)
    bar.setParent(host)
    labels = (bar.state, bar.plc, bar.alarm)
    parents: list[QWidget] = []
    for label in (*labels, bar.event_label):
        parent = label.parentWidget()
        assert parent is not None
        parents.append(parent)
    status_groups, event_group = parents[:3], parents[3]
    fixed_geometry: dict[Language, tuple[int, ...]] = {}
    bar.resize(1056, bar.height())
    apply_theme(host, "dark")
    host.show()
    qapp.processEvents()
    try:
        for language, theme in VISUAL_CASES:
            apply_theme(host, theme)
            qapp.processEvents()
            bar.refresh_icons(language)
            for source, plc, alarm in (
                ("source_folder_status", "—", "alarm_off"),
                ("UNCONFIGURED", "0", "alarm_waiting"),
                ("state_RUNNING", "9999", "alarm_online"),
                ("state_FAULT", "65535", "alarm_unavailable"),
            ):
                captions = (
                    text(source, language),
                    f"HR 65532 · {plc}",
                    text(alarm, language),
                )
                for label, caption in zip(labels, captions, strict=True):
                    label.setText(caption)
                qapp.processEvents()
                geometry = tuple(
                    value
                    for group in status_groups
                    for value in (group.x(), group.width())
                )
                assert fixed_geometry.setdefault(language, geometry) == geometry, (
                    language,
                    theme,
                    plc,
                )
                assert event_group.width() >= bar.width() // 4
                assert (bar.width(), bar.height()) == (1056, 44)
                for label, caption in zip(labels, captions, strict=True):
                    assert label.accessibleName() == label.text() == caption
                    assert not label.toolTip()
                    assert label.fontMetrics().horizontalAdvance(caption) <= (
                        label.width()
                    )
                for a, b in zip(parents[:-1], parents[1:], strict=True):
                    assert a.geometry().right() < b.geometry().left()
        narrow = bar.event_label.width()
        positions = tuple(group.geometry() for group in status_groups)
        for width in (1896, 1056):
            host.resize(width, host.height())
            bar.resize(width, bar.height())
            qapp.processEvents()
            assert bar.event_label.width() - narrow == width - 1056
            assert tuple(group.geometry() for group in status_groups) == positions
        long_caption = "Long source observation " * 20
        bar.state.setText(long_caption)
        qapp.processEvents()
        assert bar.state.text().endswith("…")
        assert bar.state.accessibleName() == long_caption
        assert not bar.state.toolTip()
        assert event_group.width() >= bar.width() // 4
    finally:
        host.close()
        delete_widget(host)


def test_global_feedback_keeps_error_details_and_strip_geometry(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    before = window.bridge.application.snapshot()
    window.set_language("en")
    window.resize(1080, 1920)
    QApplication.processEvents()
    bar = window.event_frame
    groups = tuple(label.parentWidget() for label in (bar.state, bar.plc, bar.alarm))
    assert all(group is not None for group in groups)
    geometry = tuple(group.geometry() for group in groups if group is not None)
    for theme in ("dark", "light"):
        window.set_theme(theme)
        window.bridge.command_failed.emit("stop", TimeoutError())
        QApplication.processEvents()
        assert "TimeoutError" in window.event_label.toolTip()
        assert window.event_label.accessibleName() == window.event_label.toolTip()
        assert window.event_icon.isVisible()
        assert theme_colors(window).warning in window.event_label.styleSheet()
        assert (
            tuple(group.geometry() for group in groups if group is not None) == geometry
        )
    window.bridge.command_finished.emit("stop")
    assert "TimeoutError" not in window.event_label.toolTip()
    assert window.bridge.application.snapshot() == before


@pytest.mark.parametrize("language,size", [("zh", (1080, 1920)), ("en", (1920, 1080))])
def test_web_runtime_status_is_compact_and_keeps_details_and_global_errors(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
    size: tuple[int, int],
) -> None:
    window, _ = screen
    window.set_language(language)
    window.resize(*size)
    QApplication.processEvents()
    before = window.bridge.application.snapshot()
    timers = window.findChildren(QTimer)
    panel = window.communication.web_panel
    assert panel.runtime is None and not panel.available
    assert not hasattr(window.event_frame, "web")
    assert panel.actual.text() == text("service_off", language)
    assert not panel.power.isEnabled()
    assert panel.apply_changes.isHidden() and not panel.apply_changes.isEnabled()
    assert panel.open_browser.isHidden() and not panel.open_browser.isEnabled()

    def forbidden(_settings: WebPreferences) -> ProductionSnapshotService:
        raise AssertionError("Presentation must not start a Web service")

    runtime = WebRuntime(forbidden)
    observed = [WebRuntimeSnapshot()]
    try:
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "snapshot", lambda: observed[0])
            window.bind_web_runtime(runtime)
            window.bridge.command_failed.emit("stop", TimeoutError("native shutdown"))
            feedback = window.event_label.toolTip()
            assert "TimeoutError" in feedback
            for state, _key in (
                (WebState.STARTING, "web_starting"),
                (WebState.RUNNING, "web_running"),
                (WebState.STOPPING, "STOPPING"),
                (WebState.STOPPED, "service_off"),
                (WebState.FAILED, "technical_error"),
            ):
                observed[0] = WebRuntimeSnapshot(
                    state=state,
                    configuration=WebPreferences(port=8876),
                    url="http://127.0.0.1:8876/",
                    error="bind failed" if state is WebState.FAILED else "",
                )
                window.bridge.timer.timeout.emit()
                label = panel.actual
                assert label.accessibleName() == text(
                    "web_" + state.name.lower()
                    if state is not WebState.STOPPING
                    else "STOPPING",
                    language,
                )
                assert "ms" not in label.text() and "http" not in label.text()
                assert not label.toolTip()
                assert not window.communication.web_panel.actual.toolTip()
                assert runtime.snapshot() == observed[0]
                assert (
                    label.fontMetrics().horizontalAdvance(label.text()) <= label.width()
                )
                assert window.event_frame.height() == 44
                assert window.event_label.toolTip().startswith(feedback)
                if state is WebState.FAILED:
                    assert "bind failed" in window.event_label.accessibleDescription()
                else:
                    assert window.event_label.toolTip() == feedback
                assert window.event_icon.isVisible()
                assert window.bridge.application.snapshot() == before
            # A failed restart may restore a running owner and retain its error.
            observed[0] = replace(observed[0], state=WebState.RUNNING, restored=True)
            window.bridge.timer.timeout.emit()
            assert panel.actual.accessibleName() == text("web_running", language)
            assert not panel.actual.toolTip()
            assert (
                runtime.snapshot().restored
                and runtime.snapshot().error == "bind failed"
            )
            window.bridge.command_finished.emit("stop")
            assert window.event_label.accessibleName() == text(
                "web_restart_restored", language
            )
            assert "bind failed" in window.event_label.accessibleDescription()
            assert not window.communication.web_panel.actual.toolTip()
            # Even without an error string, FAILED must not look disabled.
            observed[0] = WebRuntimeSnapshot(state=WebState.FAILED)
            window.bridge.timer.timeout.emit()
            assert panel.actual.text() == text("service_error", language)
            window.bridge.command_finished.emit("stop")
            assert text("web_failed", language) in window.event_label.toolTip()
            observed[0] = WebRuntimeSnapshot()
            window.bridge.timer.timeout.emit()
            assert not window.event_label.toolTip()
            assert set(window.findChildren(QTimer)) == set(timers)
    finally:
        runtime.request_close()
        assert runtime.join(2)


def test_command_completion_shows_current_service_failure_without_clearing_feedback(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    label = window.event_label
    changes: list[str] = []

    class TooltipChanges(QObject):
        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if event.type() == QEvent.Type.ToolTipChange:
                changes.append(label.toolTip())
            return False

    observer = TooltipChanges()
    runtime = WebRuntime(lambda _: pytest.fail("Unexpected Web startup"))
    try:
        window.bind_web_runtime(runtime)
        window.bridge.command_failed.emit("stop", TimeoutError())
        assert "TimeoutError" in label.toolTip()
        # Web failed between the last poll and completion of the Stop command.
        failed = WebRuntimeSnapshot(state=WebState.FAILED, error="bind failed")
        monkeypatch.setattr(runtime, "snapshot", lambda: failed)
        label.installEventFilter(observer)
        window.bridge.command_finished.emit("stop")
        assert label.accessibleName() == text("web_failed", window.language)
        assert changes == [f"{label.accessibleName()}\nbind failed"]
    finally:
        label.removeEventFilter(observer)
        runtime.request_close()
        assert runtime.join(2)


def test_shell_and_web_card_share_the_observation_for_one_refresh(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    panel = window.communication.web_panel
    runtime = WebRuntime(lambda _: pytest.fail("Unexpected Web startup"))
    try:
        window.bind_web_runtime(runtime)
        failed = WebRuntimeSnapshot(state=WebState.FAILED, error="bind failed")
        with patch.object(
            runtime, "snapshot", side_effect=(failed, WebRuntimeSnapshot())
        ) as reads:
            window.bridge.reporting_changed.emit(window.bridge.reporting_snapshot)
            reads.assert_called_once_with()
            assert "bind failed" in window.event_label.accessibleDescription()
            assert panel.actual.accessibleName() == text("web_failed", window.language)
            panel.refresh()
            assert reads.call_count == 2
            assert panel.actual.accessibleName() == text("web_stopped", window.language)
    finally:
        runtime.request_close()
        assert runtime.join(2)


def test_page_navigation_preserves_language_selector_icons(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    selector = window.language_selector
    for language, theme in (("he", "light"), ("en", "dark")):
        selector.activated.emit(selector.findData(language))
        window.theme_button.click()
        QApplication.processEvents()
        assert window.theme == theme and selector.currentData() == language
        globe = shell_icon("globe", theme_colors(selector).primary)
        expected = globe.pixmap(selector.iconSize()).toImage()
        assert all(
            selector.itemIcon(row).pixmap(selector.iconSize()).toImage() == expected
            for row in range(selector.count())
            if selector.itemData(row) is not None
        )
        changes = QSignalSpy(selector.model().dataChanged)
        for page in (1, 2, 3, 4, 0):
            window.navigation[page].click()
            QApplication.processEvents()
            assert window.pages.currentIndex() == page
        assert changes.count() == 0


@pytest.mark.parametrize("size", [(1080, 1857), (1920, 1017)])
def test_language_switch_fits_shell_and_preserves_active_inspection(
    screen: tuple[MainWindow, FakeSession],
    size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, session = screen
    window.resize(*size)
    window.set_language("zh")
    QApplication.processEvents()
    ready = window.bridge.application.snapshot()
    assert ready.state is ApplicationState.READY and window.buttons["batch"].isEnabled()
    timers = set(window.findChildren(QTimer))
    localized_navigation: dict[Language, tuple[QRect, ...]] = {}
    row = window.navbar.layout()
    assert row is not None
    assert window.navigation[0].mapTo(window.navbar, QPoint()).x() == (
        window.navbar.contentsRect().left() + row.contentsMargins().left()
    )
    # The active traversal checks fit in the representative visual locales below.
    for page, button in enumerate(window.navigation):
        button.click()
        QApplication.processEvents()
        assert window.pages.currentIndex() == page
        assert window.windowTitle() == "Capsule Vision Inspection"
        assert tuple(b.isChecked() for b in window.navigation) == tuple(
            i == page for i in range(5)
        )
        assert window.event_frame.isVisible()
        assert window.event_frame.state.text() == window.state_label.text()
        assert window.event_frame.plc.text() == "— · —"
        assert not hasattr(window.event_frame, "web")
        assert not window.event_label.text() and not window.event_label.wordWrap()
        assert window.bridge.application.snapshot() == ready
        if page == 2:
            assert window.pages.currentWidget() is window.communication
            assert window.communication.write_button.text() == text("comm_write", "zh")
    for theme in ("light", "dark"):
        window.theme_button.click()
        assert window.theme == theme
        for language in ("zh", "en"):
            window.language_selector.activated.emit(
                window.language_selector.findData(language)
            )
            QApplication.processEvents()
            assert window.language == language and window.navigation[4].isChecked()
            assert window.pages.currentWidget() is window.vision_page
            positions = tuple(button.geometry() for button in window.navigation)
            assert localized_navigation.setdefault(language, positions) == positions
            palette = window.recipe_page.metadata["display_name"].palette()
            assert palette.color(
                QPalette.ColorGroup.Active, QPalette.ColorRole.Text
            ) != palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Base)
            for widget in (
                window.event_frame.state_icon,
                window.event_frame.state,
                window.event_frame.plc_icon,
                window.event_frame.plc,
                window.event_frame.alarm_icon,
                window.event_frame.alarm,
                window.event_label,
            ):
                assert window.event_frame.rect().contains(
                    QRect(widget.mapTo(window.event_frame, QPoint()), widget.size())
                )
            assert window.columns == (2 if size[0] < size[1] else 3)
            assert window.buttons["batch"].isEnabled()
            assert window.bridge.application.snapshot() == ready
    assert set(window.findChildren(QTimer)) == timers
    window.set_language("zh")
    window.navigate(0)
    QApplication.processEvents()
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    complete_cycle(window, session, 1, TechnicalStatus.SUCCESS, ProductJudgment.NG)
    before = window.bridge.application.snapshot()
    assert before.generation == 1 and before.counters.cycles_completed == 1
    assert not window.buttons["batch"].isEnabled()
    icon_keys = tuple(button.icon().cacheKey() for button in window.navigation)
    player = tuple(window.buttons[key] for key in ("operation", "pause", "stop"))
    painted: list[str] = []
    original = QStylePainter.drawComplexControl

    def draw_control(
        painter: QStylePainter,
        element: QStyle.ComplexControl,
        option: QStyleOptionComplex,
    ) -> None:
        if isinstance(option, QStyleOptionComboBox):
            painted.append(option.currentText)
        original(painter, element, option)

    monkeypatch.setattr(QStylePainter, "drawComplexControl", draw_control)
    for language in VISUAL_LANGUAGES:
        window.language_selector.activated.emit(
            window.language_selector.findData(language)
        )
        QApplication.processEvents()
        window.language_selector.repaint()
        assert painted[-1] == LANGUAGE_LABELS[language]
        assert not window.buttons["batch"].isEnabled()
        assert window.language_selector.currentText() == LANGUAGE_NAMES[language]
        assert LANGUAGE_NAMES[language] in window.language_selector.toolTip()
        assert window.width() == size[0], (language, window.minimumSizeHint())
        assert all(button.width() >= Style.touch for button in window.navigation)
        geometry = tuple(button.geometry() for button in window.navigation)
        assert all(window.navbar.rect().contains(rect) for rect in geometry), language
        assert (
            tuple(button.icon().cacheKey() for button in window.navigation) == icon_keys
        )
        for key, button in zip(
            (
                "page_production",
                "page_recipe",
                "page_communication",
                "page_history",
                "page_vision",
            ),
            window.navigation,
            strict=True,
        ):
            assert button.text() == text(PAGE_CAPTIONS[key], language)
            assert not button.icon().isNull() and button.height() >= Style.touch
            assert window.navbar.rect().contains(
                QRect(button.mapTo(window.navbar, QPoint()), button.size())
            ), language
            destination = "nav_connections" if key == "page_communication" else key
            assert (
                button.accessibleName()
                == button.toolTip()
                == text(destination, language)
            )
            assert button.property("iconAlignment") == "center"
        assert window.navbar.rect().contains(
            QRect(
                window.language_selector.mapTo(window.navbar, QPoint()),
                window.language_selector.size(),
            )
        ), language
        assert all(
            a.geometry().right() < b.geometry().left()
            for a, b in zip(window.navigation[:-1], window.navigation[1:], strict=True)
        )
        assert window.navigation[-1].geometry().right() < window.navbar.user.x()
        assert (
            window.navigation[0].geometry().center().y()
            == window.navbar.user.geometry().center().y()
        )
        assert window.theme_button.geometry().right() < window.language_selector.x()
        option = QStyleOptionComboBox()
        window.language_selector.initStyleOption(option)
        field = window.language_selector.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            window.language_selector,
        )
        assert (
            window.language_selector.fontMetrics().horizontalAdvance(
                LANGUAGE_LABELS[language]
            )
            + option.iconSize.width()
            + Style.small
            <= field.width()
        ), language
        for button in player:
            assert window.rect().contains(
                button.mapTo(window, button.rect().bottomRight())
            ), language
        stop = player[-1]
        assert (
            stop.mapTo(window.summary, stop.rect().topRight()).x()
            == window.summary_layout.contentsRect().right()
        )
        assert all(a.geometry().right() < b.x() for a, b in pairwise(player))
        window.navigate(2)
        page = window.communication
        QApplication.processEvents()
        assert page.body.width() <= page.scroll_area.viewport().width(), language
        assert page.write_button.text() == text("comm_write", language)
        window.navigate(3)
        window.history_tabs.setCurrentWidget(window.history)
        QApplication.processEvents()
        assert window.history.workspace.width() <= window.history.width(), language
        for control in (
            window.records_filters.batch,
            window.history.result,
            window.history.refresh_button,
        ):
            assert window.history.rect().contains(
                control.mapTo(window.history, control.rect().bottomRight())
            ), language
        window.navigate(0)
        assert window.bridge.application.snapshot() == before, language

    # A previous wide layout must not raise the window's minimum width and
    # prevent the same navigation from returning to the supported portrait size.
    for width, height in ((1920, 1017), (1080, 1857), (1920, 1017)):
        window.resize(width, height)
        QApplication.processEvents()
        assert window.width() == width
        assert all(button.width() >= Style.touch for button in window.navigation)
        assert window.navbar.rect().contains(
            QRect(
                window.language_selector.mapTo(window.navbar, QPoint()),
                window.language_selector.size(),
            )
        )
        assert window.bridge.application.snapshot() == before


@pytest.mark.parametrize("width", [1080, 1920])
def test_language_popup_retains_all_native_names_within_available_screen(
    screen: tuple[MainWindow, FakeSession],
    width: int,
) -> None:
    window, _ = screen
    window.resize(width, 1017)
    window.set_language("lzh" if width == 1080 else "en")
    QApplication.processEvents()
    selector = window.language_selector
    selected = selector.currentData()
    application = window.bridge.application.snapshot()
    divider = next(
        i
        for i, code in enumerate(LANGUAGE_DISPLAY_ORDER)
        if layout_direction(code) == "rtl"
    )
    assert selector.count() == selector.maxVisibleItems() == len(LANGUAGES) + 1
    entries: list[tuple[str, str | None]] = [
        (LANGUAGE_NAMES[language], language) for language in LANGUAGE_DISPLAY_ORDER
    ]
    entries.insert(divider, ("", None))
    assert [
        (selector.itemText(i), selector.itemData(i)) for i in range(selector.count())
    ] == entries
    separator = selector.model().index(divider, 0)
    assert separator.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "separator"
    assert not separator.flags() & (
        Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    )
    assert selector.itemIcon(divider).isNull()
    selector.showPopup()
    try:
        QApplication.processEvents()
        view = selector.view()
        popup = view.window()
        assert popup.isVisible()
        assert popup.screen().availableGeometry().contains(popup.frameGeometry())
        for row in range(selector.count()):
            index = selector.model().index(row, 0)
            if row != divider:
                delegate = view.itemDelegateForIndex(index)
                assert isinstance(delegate, QStyledItemDelegate)
                option = QStyleOptionViewItem()
                option.initFrom(view)
                delegate.initStyleOption(option, index)
                rtl = layout_direction(selector.itemData(row)) == "rtl"
                assert (option.direction == Qt.LayoutDirection.RightToLeft) == rtl
                edge = (
                    Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
                )
                assert option.displayAlignment & edge
                assert option.displayAlignment & Qt.AlignmentFlag.AlignAbsolute
                assert (
                    option.text == selector.itemText(row) and not option.icon.isNull()
                )
            view.scrollTo(index)
            QApplication.processEvents()
            rect = view.visualRect(index)
            assert 0 <= rect.top() <= rect.bottom() < view.viewport().height()
            # Native menu delegates can reserve extra blank trailing space in
            # their row rect; require the actual name/icon to fit the viewport.
            assert (
                view.fontMetrics().horizontalAdvance(selector.itemText(row))
                + selector.iconSize().width()
                + 2 * Style.space
                <= view.viewport().width()
            )
        rows_height = sum(view.sizeHintForRow(i) for i in range(selector.count()))
        assert (view.verticalScrollBar().maximum() == 0) == (
            rows_height <= view.viewport().height()
        )
        assert selector.currentData() == selected
    finally:
        selector.hidePopup()
    selector.showPopup()
    QTest.keyClick(selector.view(), Qt.Key.Key_End)
    view = selector.view()
    hit = view.visualRect(separator).center()
    assert view.indexAt(hit) == separator
    QTest.mouseMove(view.viewport(), hit)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=hit)
    assert view.window().isVisible() and selector.currentData() == selected
    QTest.keyClick(selector.view(), Qt.Key.Key_Return)
    QApplication.processEvents()
    assert selector.currentData() == "lzh" and window.language == "lzh"
    assert window.bridge.application.snapshot() == application


def set_work_area(monkeypatch: pytest.MonkeyPatch, bounds: QRect) -> None:
    def available_geometry(_screen: QScreen) -> QRect:
        return bounds

    monkeypatch.setattr(QScreen, "availableGeometry", available_geometry)


@pytest.mark.parametrize("height", [500, 1040, 1857])
def test_language_popup_uses_available_work_area_before_scrolling(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    height: int,
) -> None:
    window, _ = screen
    selector = window.language_selector
    bounds = QRect(0, 0, selector.screen().availableGeometry().width(), height)

    with monkeypatch.context() as patch:
        set_work_area(patch, bounds)
        selector.showPopup()
        QApplication.processEvents()
        try:
            view = selector.view()
            assert bounds.contains(view.window().frameGeometry())
            rows_height = sum(view.sizeHintForRow(i) for i in range(selector.count()))
            if height == 1857:
                assert view.viewport().height() >= rows_height
                assert view.verticalScrollBar().maximum() == 0
            elif height == 500:
                assert view.verticalScrollBar().maximum() > 0
            assert (view.verticalScrollBar().maximum() == 0) == (
                rows_height <= view.viewport().height()
            )
            for row in range(selector.count()):
                index = selector.model().index(row, 0)
                view.scrollTo(index)
                QApplication.processEvents()
                assert view.viewport().rect().contains(view.visualRect(index)), row
        finally:
            selector.hidePopup()


def test_language_popup_follows_the_selector_after_switches_and_window_moves(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    selector = window.language_selector
    work = selector.screen().availableGeometry().adjusted(50, 35, -50, -35)
    set_work_area(monkeypatch, work)
    window.resize(1080, 800)
    window.set_language("en")
    for language, choice, position, below in (
        ("en", "lzh", work.topRight() + QPoint(-160, 55), True),
        ("lzh", "en", work.topLeft() + QPoint(70, 55), True),
        ("en", None, work.bottomRight() + QPoint(-220, -110), False),
    ):
        QApplication.processEvents()
        window.move(window.pos() + position - selector.mapToGlobal(QPoint()))
        QApplication.processEvents()
        anchor = QRect(selector.mapToGlobal(QPoint()), selector.size())
        for repeat in range(2):
            assert window.language == language
            selector.showPopup()
            QApplication.processEvents()
            view = selector.view()
            popup = view.window()
            frame = popup.frameGeometry()
            assert popup.isVisible() and work.contains(frame)
            if language == "en":
                assert frame.right() == anchor.right()
            else:
                assert frame.left() == anchor.left()
            if below:
                assert frame.top() == anchor.bottom() + 1
            else:
                assert frame.bottom() == anchor.top() - 1
            if repeat and choice:
                QTest.keyClick(view, Qt.Key.Key_Home)
                for _ in range(LANGUAGE_DISPLAY_ORDER.index(choice)):
                    QTest.keyClick(view, Qt.Key.Key_Down)
                QTest.keyClick(view, Qt.Key.Key_Return)
                assert window.language == selector.currentData() == choice
            else:
                QTest.keyClick(view, Qt.Key.Key_End)
                last = selector.model().index(selector.count() - 1, 0)
                assert view.currentIndex() == last
                assert view.viewport().rect().contains(view.visualRect(last).center())
                QTest.keyClick(view, Qt.Key.Key_Escape)
                assert selector.currentData() == language
            assert not popup.isVisible()


def test_language_popup_can_reopen_before_the_language_layout_event(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    selector = window.language_selector
    work = selector.screen().availableGeometry()
    window.resize(*Style.minimum)
    for language in ("en", "lzh", "en"):
        # Keep the selector on screen even when the test screen is narrower
        # than the application's minimum window width.
        x = (
            work.left() + 35
            if language == "lzh"
            else work.right() - window.width() - 35
        )
        window.move(x, work.top() + 35)
        QApplication.processEvents()
        window.set_language(language)
        QTest.keyClick(selector, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
        QApplication.processEvents()
        popup = selector.view().window()
        frame = popup.frameGeometry()
        anchor = QRect(selector.mapToGlobal(QPoint()), selector.size())
        assert work.contains(anchor)
        assert popup.isVisible() and work.contains(frame)
        if language == "lzh":
            assert frame.left() == anchor.left()
        else:
            assert frame.right() == anchor.right()
        assert frame.top() == anchor.bottom() + 1
        QTest.keyClick(selector.view(), Qt.Key.Key_Escape)


@pytest.mark.parametrize("language", ["en", "lzh"])
def test_language_popup_clamps_at_the_work_area_edge(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
) -> None:
    window, _ = screen
    window.set_language(language)
    QApplication.processEvents()
    selector = window.language_selector
    work = selector.screen().availableGeometry().adjusted(50, 35, -50, -35)
    x = (
        work.right() - selector.width() - 6
        if selector.isRightToLeft()
        else work.left() + 6
    )
    position = QPoint(x, work.top() + 65)
    window.move(window.pos() + position - selector.mapToGlobal(QPoint()))
    QApplication.processEvents()
    anchor = QRect(selector.mapToGlobal(QPoint()), selector.size())
    set_work_area(monkeypatch, work)
    selector.showPopup()
    try:
        QApplication.processEvents()
        frame = selector.view().window().frameGeometry()
        assert work.contains(frame) and frame.top() == anchor.bottom() + 1
        if selector.isRightToLeft():
            assert frame.right() == work.right()
        else:
            assert frame.left() == work.left()
    finally:
        selector.hidePopup()


@pytest.mark.parametrize("outcome", [ReportOutcome.ACKNOWLEDGED, ReportOutcome.FAILED])
def test_reporting_observation_is_not_a_connectivity_or_application_state_claim(
    screen: tuple[MainWindow, FakeSession], outcome: ReportOutcome
) -> None:
    window, _ = screen
    before = window.bridge.application.snapshot()
    observation = ReportObservation(ReportIdentity(1, CycleId(1)), outcome, sequence=42)
    window.bridge.reporting_snapshot = ReportingSnapshot(
        generation=1,
        accepting=False,
        thread_alive=False,
        pending=0,
        peak_pending=1,
        active=None,
        queued_count=1,
        attempted_count=1,
        acknowledged_count=int(outcome is ReportOutcome.ACKNOWLEDGED),
        failed_count=int(outcome is ReportOutcome.FAILED),
        skipped_count=0,
        rejected_count=0,
        next_sequence=43,
        last_queued=observation.identity,
        last_attempted=observation,
        last_acknowledged=observation
        if outcome is ReportOutcome.ACKNOWLEDGED
        else None,
        last_outcome=observation,
        last_failed=observation if outcome is ReportOutcome.FAILED else None,
        last_skipped=None,
        last_rejected=None,
        failure_issue=None,
        cleanup_issue=None,
    )
    for language in ("zh", "en"):
        window.event_frame.plc.setToolTip("stale ACK 42 / failed report")
        window.event_frame.plc_icon.setToolTip("stale PLC diagnostics")
        window.set_language(language)
        message = window.event_frame.plc.text()
        assert "42" not in message and "ACK" not in message
        assert "connected" not in message.lower() and "已连接" not in message
        assert not window.event_frame.plc.toolTip()
        assert not window.event_frame.plc_icon.toolTip()
        assert (
            window.event_frame.plc.accessibleName() == "— · —"
            # A synthetic ACK with no frozen target cannot be labeled or guessed.
            and window.event_frame.plc.accessibleDescription()
            == text("plc_commit_observation", language)
        )
        assert window.snapshot.state is ApplicationState.READY
        assert window.bridge.application.snapshot() == before


def complete_cycle(
    window: MainWindow,
    session: FakeSession,
    number: int,
    status: TechnicalStatus,
    judgment: ProductJudgment,
) -> None:
    receipt = window.bridge.application.begin_cycle(CycleId(number))
    session.cycles[-1].accepted.set_result(None)
    session.cycles[-1].result.set_result(production(number, status, judgment))
    until(
        lambda: (
            receipt.result.done()
            and window.snapshot.counters.cycles_completed == number
        )
    )


@pytest.mark.parametrize("language", ["zh", "en"])
def test_latest_technical_evidence_is_global_and_historical_counts_do_not_warn(
    screen: tuple[MainWindow, FakeSession],
    language: Language,
) -> None:
    window, session = screen
    window.set_language(language)
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    complete_cycle(window, session, 1, TechnicalStatus.ERROR, ProductJudgment.NG)
    error = window.event_label.toolTip()
    assert "CAM1" in error and text("inspection_issue", language) in error
    before = window.bridge.application.snapshot()
    for page in range(5):
        window.navigate(page)
        assert window.event_label.toolTip() == error
        assert window.event_icon.isVisible()
        assert window.event_frame.event_separator.isVisible()
        assert Style.warning in window.event_label.styleSheet()
        assert window.bridge.application.snapshot() == before
    complete_cycle(window, session, 2, TechnicalStatus.SUCCESS, ProductJudgment.NG)
    healthy = window.bridge.application.snapshot()
    assert healthy.counters.technical_error_cycles == 1
    assert healthy.counters.channel_ng > 0
    assert healthy.latest_production_result is not None
    for page in range(5):
        window.navigate(page)
        assert window.event_frame.isVisible()
        assert not window.event_label.text() and not window.event_label.toolTip()
        assert not window.event_icon.isVisible()
        assert not window.event_frame.event_separator.isVisible()
        assert Style.secondary in window.event_label.styleSheet()
        assert window.bridge.application.snapshot() == healthy


def test_failed_start_shows_its_stage_after_safe_settlement(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    language = window.language
    window.bridge.start()
    until(session.start_entered.is_set)
    session.ready.set_exception(ValueError("private startup details"))
    until(lambda: "ApplicationError" in window.event_label.toolTip())
    assert window.snapshot.state is ApplicationState.READY
    assert window.snapshot.last_issue and window.snapshot.last_issue.stage == "startup"
    assert (
        window.state_label.text()
        == window.event_frame.state.text()
        == text("READY", language)
    )
    assert (
        window.event_label.text()
        == window.event_label.accessibleName()
        == text("startup_error", language)
    )
    assert "ValueError" in window.event_label.accessibleDescription()
    assert "private" not in window.event_label.toolTip()
    assert text("fault_reset_available", language) not in window.event_label.toolTip()
    # A new denied command has its own feedback even with the startup issue on record.
    window.bridge.command_failed.emit("start", AuthorizationError("Operator required"))
    assert window.event_label.text() == text("permission_operator", language)
    window.bridge.command_failed.emit("start", TypeError("separate admission error"))
    assert "TypeError" in window.event_label.toolTip()
    assert "ValueError" not in window.event_label.toolTip()


def test_settled_stop_failure_cannot_reappear_after_an_observed_reset(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    bridge = window.bridge
    session.ready.set_result(None)
    bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    session.failure = RuntimeError("controlled stop failure")
    session.join_gate = Event()
    try:
        bridge.stop()
        until(session.join_entered.is_set)
        stopped = bridge.application.stop()  # Same in-flight Stop.
    finally:
        session.join_gate.set()
    assert isinstance(stopped.exception(WAIT), ApplicationError)
    # Observe settlement and Reset before Qt delivers the queued Stop result.
    bridge.refresh()
    assert window.snapshot.state is ApplicationState.FAULT
    bridge.reset()
    assert window.snapshot.state is ApplicationState.READY
    QApplication.processEvents()
    assert not window.event_label.toolTip()
    bridge.start()  # This new request receives the fixture's already finished session.
    until(lambda: "ApplicationError" in window.event_label.accessibleDescription())
    assert window.event_label.text() == text("startup_error", window.language)


@pytest.mark.parametrize("language", ["zh", "en", "de"])
def test_fault_and_authoritative_reset_across_pages(
    screen: tuple[MainWindow, FakeSession],
    language: Language,
) -> None:
    window, session = screen
    window.set_language(language)
    bar = window.event_frame
    groups = [
        label.parentWidget()
        for label in (bar.state, bar.plc, bar.alarm, bar.event_label)
    ]
    QApplication.processEvents()
    geometry = [group.geometry() for group in groups if group is not None]
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    session.join_gate = Event()
    try:
        session.failure = RuntimeError("private SDK details C:/internal/model.dll")
        session.finished.set_result(None)
        until(lambda: window.snapshot.state is ApplicationState.FAULT)
        assert window.snapshot.runtime_owned
        assert window.event_label.text() == text("runtime_error", language)
        assert "RuntimeError" in window.event_label.accessibleDescription()
        assert not window.buttons["secondary"].isEnabled()
        assert (
            text("fault_reset_available", language) not in window.event_label.toolTip()
        )
        assert window.buttons["operation"].toolTip() == text("FAULT", language)
    finally:
        session.join_gate.set()
    until(
        lambda: (
            window.snapshot.state is ApplicationState.FAULT
            and not window.snapshot.runtime_owned
        )
    )
    window.bridge.command_failed.emit("stop", RuntimeError("old command details"))
    before = window.bridge.application.snapshot()
    assert before.last_issue is not None and before.last_issue.stage == "shutdown"
    window.bridge.command_finished.emit("reset")
    for page in (0, 1, 2, 3, 4, 0):
        window.navigate(page)
        QApplication.processEvents()
        assert bar.state.text() == ("" if page == 0 else text("state_FAULT", language))
        assert bar.state.accessibleName() == text("state_FAULT", language)
        assert bar.state_icon.isVisible() and not bar.state_icon.pixmap().isNull()
        assert bar.state_icon.toolTip() == (
            text("FAULT", language) if page == 0 else ""
        )
        if page == 0:
            assert window.state_label.isVisible()
            assert window.state_label.text() == text("state_FAULT", language)
            assert (
                bar.state_icon.accessibleName() == window.state_label.accessibleName()
            )
        assert (
            window.event_label.text()
            == window.event_label.accessibleName()
            == text("shutdown_error", language)
        )
        assert (
            before.last_issue.exception_type
            in window.event_label.accessibleDescription()
        )
        assert text("fault_reset_available", language) in window.event_label.toolTip()
        assert "private" not in window.event_label.toolTip()
        assert window.event_icon.isVisible()
        assert Style.fault in window.event_label.styleSheet()
        assert window.bridge.application.snapshot() == before
        assert [group.geometry() for group in groups if group is not None] == geometry
    # Reset through the application, not a synthetic successful command signal.
    window.bridge.command_failed.emit("batch", AuthorizationError("other operation"))
    QToolTip.showText(
        bar.state_icon.mapToGlobal(bar.state_icon.rect().center()),
        bar.state_icon.toolTip(),
        bar.state_icon,
    )
    assert QToolTip.isVisible()
    window.bridge.application.reset_fault()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    until(lambda: not QToolTip.isVisible(), timeout_ms=1500)
    for page in range(5):
        window.navigate(page)
        assert (
            bar.state.text() == text("READY", language) and not bar.state_icon.toolTip()
        )
        assert window.event_label.text() == (
            text("permission_operator", language) if page == 0 else ""
        )
        assert window.event_icon.isVisible() == (page == 0)
        assert (
            text("fault_reset_available", language) not in window.event_label.toolTip()
        )
        assert before.last_issue.exception_type not in window.event_label.toolTip()
    assert window.bridge.application.snapshot().counters == before.counters


@pytest.mark.parametrize("command,pages", [("recipe", (1, 4)), ("batch", (0,))])
def test_local_command_feedback_stays_with_owning_pages(
    screen: tuple[MainWindow, FakeSession],
    command: str,
    pages: tuple[int, ...],
) -> None:
    window, _ = screen
    before = window.bridge.application.snapshot()
    window.bridge.command_failed.emit(
        command, ValueError("private configuration detail")
    )
    for page in range(5):
        window.navigate(page)
        assert bool(window.event_label.text()) == (page in pages)
        assert "private" not in window.event_label.toolTip()
        assert window.bridge.application.snapshot() == before
    window.bridge.command_finished.emit(command)
    for page in pages:
        window.navigate(page)
        assert not window.event_label.text()


def test_unrelated_completion_does_not_clear_scoped_admission_failure(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    window.bridge.command_failed.emit("batch", AuthorizationError("private reason"))
    expected = text("permission_operator", window.language)
    assert window.event_label.accessibleName() == expected
    window.bridge.command_finished.emit("stop")
    assert window.event_label.accessibleName() == expected
    window.navigate(2)
    assert not window.event_label.text()
    window.navigate(0)
    assert window.event_label.accessibleName() == expected
    window.bridge.command_finished.emit("batch")
    assert not window.event_label.text()


def test_queued_batch_success_does_not_clear_newer_rejection(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    window.bridge.start_batch("LOT-1")  # Successful completion is queued for Qt.
    window.bridge.start_batch("")  # This newer request is rejected synchronously.
    failure = window.event_label.accessibleName()
    assert "ApplicationError" in failure
    QApplication.processEvents()
    assert window.snapshot.batch_id == "LOT-1"
    assert window.event_label.accessibleName() == failure
    window.bridge.start_batch("LOT-2")
    until(lambda: not window.event_label.accessibleName())
    assert window.snapshot.batch_id == "LOT-2"


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("prefix", ["CAM5:", "CAM5 / frame2.png:"])
def test_source_failure_is_short_global_and_cleared_by_successful_start(
    screen: tuple[MainWindow, FakeSession],
    language: Language,
    prefix: str,
) -> None:
    window, session = screen
    window.set_language(language)
    window.bridge.command_failed.emit(
        "folder_source",
        FolderSourceError(f"{prefix} Decode C:/private/sample.png: SDK details"),
    )
    for page in range(5):
        window.navigate(page)
        assert "CAM5" in window.event_label.text()
        assert text("source_error", language) in window.event_label.text()
        assert "private" not in window.event_label.toolTip()
        assert "SDK" not in window.event_label.toolTip()
    session.ready.set_result(None)
    startup = window.bridge.application.start()
    until(lambda: startup.done() and window.snapshot.state is ApplicationState.RUNNING)
    assert not window.event_label.text()
    # A current technical command error still reaches every page during RUNNING.
    window.bridge.command_failed.emit("stop", TimeoutError("private native timeout"))
    message = window.event_label.toolTip()
    for page in range(5):
        window.navigate(page)
        assert window.event_label.toolTip() == message
        assert window.event_label.accessibleName() == message
        assert "TimeoutError" in message
        assert "TimeoutError" in window.event_label.text()
        assert "private" not in message
        assert text("stop", language) in window.event_label.text()
        assert text("operation_error", language) in window.event_label.text()
        assert theme_colors(window).warning in window.event_label.styleSheet()
    # A narrow row keeps the action and failure visible; detailed exception text
    # remains accessible and becomes fully visible when more space is available.
    window.resize(1920, 1080)
    QApplication.processEvents()
    assert "TimeoutError" in window.event_label.text()
    assert window.event_label.toolTip() == message
    window.bridge.command_finished.emit("stop")
    assert not window.event_label.text()
