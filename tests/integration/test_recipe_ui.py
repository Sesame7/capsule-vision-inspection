from collections.abc import Callable
from dataclasses import replace
from math import ceil
from pathlib import Path
from threading import Event, Thread, get_ident
from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QAccessible, QFontMetricsF, QTextDocument
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QToolTip,
)
from tests.support.qt import VISUAL_LANGUAGES, assert_full_caption, until
from tests.support.recipe_ui import (
    Screen,
    assert_inside,
    edit,
    select_production_recipe,
)
from tests.support.recipe_ui import configured_screen as configured_screen

from capsule_vision.application import (
    ApplicationState,
    ApplicationStateError,
    ModelPreparationState,
    PreparedConfiguration,
    StartBlocker,
)
from capsule_vision.application.image_archive import ArchiveSnapshot
from capsule_vision.application.models import ApplicationIssue, SelectedRecipe
from capsule_vision.configuration import (
    ConfigurationError,
    ConfigurationIOError,
    ImageArchiveSettings,
    ModelRegistry,
    RecipeDefinition,
    load_recipe,
    save_recipe,
)
from capsule_vision.configuration.catalog import RecipeEntry
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import LANGUAGES, Language
from capsule_vision.ui.recipe_page import DirtyDecision
from capsule_vision.ui.style import Style, Theme


def test_recipe_icons_follow_theme_and_tuning_disclosure(
    configured_screen: Screen,
) -> None:
    window, _, _ = configured_screen
    page = window.recipe_page
    icon_button = page.buttons["archive_open"]
    before = icon_button.icon()
    disclosure = page.expand_tuning["size"]
    closed = disclosure.icon().pixmap(QSize(24, 24), 1.0).toImage()
    for _ in range(3):
        window.bridge.snapshot_changed.emit(window.snapshot)
        window.bridge.frames_changed.emit(window.bridge.frames.snapshot())
    assert icon_button.icon().cacheKey() == before.cacheKey()
    page.open_preview("size")
    assert disclosure.isChecked()
    assert disclosure.icon().pixmap(QSize(24, 24), 1.0).toImage() != closed
    page.open_preview("color")
    assert not disclosure.isChecked()
    assert disclosure.icon().pixmap(QSize(24, 24), 1.0).toImage() == closed
    window.set_language("en")
    assert disclosure.accessibleName() == text("tune_size", "en")
    assert icon_button.icon().cacheKey() == before.cacheKey()
    window.set_theme("light")
    for dpr in (1.0, 1.25, 2.0):
        pixmap = icon_button.icon().pixmap(QSize(24, 24), dpr)
        assert pixmap.devicePixelRatio() == dpr
        assert pixmap.toImage() != before.pixmap(QSize(24, 24), dpr).toImage()


def test_archive_draft_save_discard_browse_and_runtime_locks(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window, session, runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    assert session.entry is not None
    before = app.snapshot()
    session.load(
        next(
            entry
            for entry in session.catalog.discover().entries
            if entry.recipe.recipe_id == "product-b"
        )
    )
    page.show_draft()
    original = session.entry.recipe
    assert not original.image_archive.enabled
    page.archive_checks["ng"].click()
    assert session.dirty
    with pytest.raises(ConfigurationError, match="absolute"):
        session.draft.to_recipe()
    directory = str(tmp_path / "archives")

    def choose_directory(*_args: object) -> str:
        return directory

    monkeypatch.setattr(
        "capsule_vision.ui.recipe_page.QFileDialog.getExistingDirectory",
        choose_directory,
    )
    page.buttons["archive_browse"].click()
    assert session.draft.image_archive.root_directory == directory
    page.archive_checks["error"].click()
    page.archive_checks["empty"].click()
    session.save()
    assert session.entry.recipe.image_archive == ImageArchiveSettings(
        directory, False, True, True, True
    )
    assert session.entry.recipe.defaults == original.defaults
    assert app.snapshot() == before and not runtimes
    page.archive_checks["ok"].click()
    page.archive_checks["empty"].click()
    edit(page.archive_directory, str(tmp_path / "discarded"))
    session.discard()
    page.show_draft()
    assert not session.dirty and page.archive_directory.text() == directory
    assert not page.archive_checks["ok"].isChecked()
    assert (
        page.archive_checks["ng"].isChecked()
        and page.archive_checks["error"].isChecked()
        and page.archive_checks["empty"].isChecked()
    )
    assert not Path(directory).exists()  # Draft/save never creates archive directories.
    directory_path = Path(directory)
    directory_path.mkdir()
    opened: list[str] = []

    def open_directory(url: object) -> bool:
        opened.append(str(url))
        return True

    monkeypatch.setattr(
        "capsule_vision.ui.recipe_page.QDesktopServices.openUrl", open_directory
    )
    page.buttons["archive_open"].click()
    assert len(opened) == 1 and not session.dirty
    app.start()
    window.bridge.refresh()
    assert not page.archive_directory.isEnabled()
    assert not any(check.isEnabled() for check in page.archive_checks.values())
    assert not page.buttons["archive_browse"].isEnabled()
    assert not page.buttons["archive_open"].isEnabled()
    runtimes[0].ready.set_result(None)
    until(lambda: app.snapshot().state is ApplicationState.RUNNING)
    app.stop().result(3)
    window.bridge.refresh()
    assert page.archive_directory.isEnabled() and not session.dirty


def test_archive_first_show_uses_final_section_geometry(
    configured_screen: Screen,
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    # The fixture shows/navigates once. Do not resize, switch language or force layout.
    until(
        lambda: (
            page.archive_directory.mapTo(page.archive_section, QPoint()).y()
            == page.archive_checks["ok"].mapTo(page.archive_section, QPoint()).y()
        )
    )
    assert window.height() > window.width()
    assert_inside(page.archive_directory, page.archive_section)
    assert_inside(page.buttons["archive_open"], page.archive_section)
    assert not session.dirty and not runtimes


def test_recipe_choice_buttons_keyboard_persistence_and_separate_disclosure(
    configured_screen: Screen, tmp_path: Path
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    controls = (
        *page.label_checks.values(),
        *page.archive_checks.values(),
        *page.capsule_enabled.values(),
    )
    assert all(isinstance(b, QPushButton) and b.isCheckable() for b in controls)
    assert all(b.height() >= Style.touch and b.accessibleName() for b in controls)
    label, button = next(iter(page.label_checks.items()))
    included = button.isChecked()
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert button.isChecked() is not included
    assert (label in session.draft.defaults.vimo.disabled_labels) is included
    expected_labels = session.draft.defaults.vimo.disabled_labels
    edit(page.archive_directory, str(tmp_path / "archive"))
    for button in page.archive_checks.values():
        if not button.isChecked():
            button.setFocus()
            QTest.keyClick(button, Qt.Key.Key_Space)
    assert all(b.isChecked() for b in page.archive_checks.values())
    for button in page.capsule_enabled.values():
        if button.isChecked():
            button.click()
        button.setFocus()
        QTest.keyClick(button, Qt.Key.Key_Space)
    assert session.draft.capsule.size.enabled and session.draft.capsule.color.enabled
    assert page.preview is None
    before = window.bridge.application.snapshot()
    page.expand_tuning["size"].setFocus()
    QTest.keyClick(page.expand_tuning["size"], Qt.Key.Key_Space)
    preview = page.preview
    assert preview is not None
    until(lambda: not preview.busy)
    frozen, camera = preview.frame, preview.camera_tabs.currentIndex()
    page.expand_tuning["color"].setFocus()
    QTest.keyClick(page.expand_tuning["color"], Qt.Key.Key_Space)
    assert page.preview is preview and preview.frame is frozen
    assert preview.camera_tabs.currentIndex() == camera
    assert session.draft.capsule.size.enabled and session.draft.capsule.color.enabled
    page.expand_tuning["color"].click()
    until(lambda: page.preview is None)
    page.save()
    until(lambda: not page.busy)
    assert session.entry is not None and not session.dirty
    saved = load_recipe(session.entry.path)
    assert saved.defaults.vimo.disabled_labels == expected_labels
    assert saved.capsule.size.enabled and saved.capsule.color.enabled
    assert saved.image_archive == ImageArchiveSettings(
        str(tmp_path / "archive"), True, True, True, True
    )
    assert window.bridge.application.snapshot() == replace(
        before,
        candidate_requires_preparation=True,
        start_blocker=StartBlocker.RECIPE_STALE,
    )
    select_production_recipe(window)
    until(lambda: not page.busy)
    refreshed = window.bridge.application.snapshot()
    assert refreshed.candidate_prepared is not None
    assert refreshed.candidate_prepared.configuration.capsule == saved.capsule
    assert (
        refreshed.candidate_prepared.configuration.image_archive == saved.image_archive
    )
    assert refreshed.active == before.active and not runtimes
    assert not refreshed.candidate_requires_preparation
    page.show_draft()
    assert all(b.isChecked() for b in page.archive_checks.values())


@pytest.mark.parametrize("language,theme", [("zh", "light"), ("en", "dark")])
def test_archive_row_label_hit_targets_and_locks(
    configured_screen: Screen, language: Language, theme: Theme
) -> None:
    window, session, runtimes = configured_screen
    window.set_language(language)
    window.set_theme(theme)
    page = window.recipe_page
    assert tuple(page.archive_checks) == ("ok", "ng", "error", "empty")

    def stacked() -> bool:
        return page.archive_directory.mapTo(page.archive_section, QPoint()).y() > (
            page.archive_checks["ok"].mapTo(page.archive_section, QPoint()).y()
        )

    # The first visible portrait page already has room; no resize is needed.
    until(lambda: not stacked())
    heights: list[int] = []
    for width, height in ((1080, 1920), (1920, 1080), (1080, 1920)):
        window.resize(width, height)
        QApplication.processEvents()
        until(lambda: not stacked())
        heights.append(page.archive_section.height())
        for widget in (
            page.archive_directory,
            *page.archive_checks.values(),
            page.buttons["archive_browse"],
            page.buttons["archive_open"],
        ):
            assert_inside(widget, page.archive_section)
        assert (
            page.buttons["archive_browse"].toolTip()
            != page.buttons["archive_open"].toolTip()
        )
        assert (
            page.buttons["archive_browse"].icon().pixmap(24, 24).toImage()
            != page.buttons["archive_open"].icon().pixmap(24, 24).toImage()
        )
    assert heights[0] == heights[1] == heights[2]
    assert_inside(page.buttons["save"], page)
    for check in page.archive_checks.values():
        # Click in the label/padded right edge, away from the indicator.
        point = QPoint(check.width() - 5, check.height() // 2)
        QTest.mouseClick(check, Qt.MouseButton.LeftButton, pos=point)
        assert check.isChecked()
        QTest.mouseClick(check, Qt.MouseButton.LeftButton, pos=point)
        assert not check.isChecked()
    assert not session.dirty
    app = window.bridge.application
    app.start()
    window.bridge.refresh()
    for check in page.archive_checks.values():
        QTest.mouseClick(
            check,
            Qt.MouseButton.LeftButton,
            pos=QPoint(check.width() - 5, check.height() // 2),
        )
        assert not check.isChecked()
    assert not session.dirty
    runtimes[0].ready.set_result(None)
    until(lambda: app.snapshot().state is ApplicationState.RUNNING)
    app.stop().result(3)


def test_archive_failures_are_observable_without_changing_production(
    configured_screen: Screen,
) -> None:
    window, _session, runtimes = configured_screen
    app = window.bridge.application
    before = app.snapshot()

    class Observation:
        def archive_snapshot(self) -> ArchiveSnapshot:
            return ArchiveSnapshot(
                1, 0, 1, 1, 0, 0, 0, "PermissionError: denied", False
            )

    window.bridge.archive = Observation()
    window.bridge.refresh()
    assert text("archive_issue", window.language) == window.event_label.accessibleName()
    assert "PermissionError" in window.event_label.toolTip()
    window.navigate(0)
    window.production_recipes.feedback = ("preparing", "")
    window.production_recipes.feedback_changed.emit()
    assert window.event_label.accessibleName() == text("archive_issue", window.language)
    window.bridge.command_failed.emit("stop", TimeoutError())
    assert "TimeoutError" in window.event_label.accessibleName()
    assert "PermissionError" in window.event_label.accessibleDescription()
    assert app.snapshot() == before and not runtimes


@pytest.mark.parametrize("language", ["zh", "en"])
def test_model_cache_preparation_is_queued_identity_bound_and_draft_independent(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, language: Language
) -> None:
    from run_demo import DemoEngine

    window, session, runtimes = configured_screen
    app, page = window.bridge.application, window.recipe_page
    entered, release = Event(), Event()

    def factory(_request: object) -> DemoEngine:
        entered.set()
        assert release.wait(5)
        return DemoEngine("normal", 0, 0)

    monkeypatch.setattr(app, "_preparation_factory", factory)
    window.set_language(language)
    before = app.snapshot()
    assert session.entry is not None
    original_file = session.entry.path.read_bytes()
    try:
        assert (
            not page.cache_status.toolTip()
            and page.cache_status.accessibleName().endswith(text("unknown", language))
        )
        page.buttons["cache_prepare"].click()
        until(entered.is_set)
        assert app.preparation_snapshot().state is ModelPreparationState.PREPARING
        assert (
            not page.cache_status.toolTip()
            and page.cache_status.accessibleName().endswith(text("preparing", language))
        )
        assert not page.buttons["cache_prepare"].isEnabled()
        assert not window.buttons["operation"].isEnabled()
        assert window.buttons["operation"].toolTip() == text("preparing", language)
        assert app.snapshot() == replace(
            before, start_blocker=StartBlocker.MODEL_PREPARATION
        )
        with pytest.raises(ApplicationStateError, match="owns resources"):
            app.start()
        assert not session.dirty and not runtimes
        # GUI dispatch stays live while native initialization would be blocked.
        dispatch = Event()
        QTimer.singleShot(0, dispatch.set)
        until(dispatch.is_set)
        index = page.model.currentIndex()
        other = 1 + next(
            i for i, m in enumerate(session.registry.models) if m.model_id == "special"
        )
        assert other != index  # These fixtures intentionally share a display name/hash.
        page.model.setCurrentIndex(other)
        page.model.activated.emit(other)
        assert (
            not page.cache_status.toolTip()
            and page.cache_status.accessibleName().endswith(text("unknown", language))
        )
        release.set()
        until(lambda: not app.preparation_snapshot().owns_resources)
        window.bridge.refresh()
        assert (
            not page.cache_status.toolTip()
            and page.cache_status.accessibleName().endswith(text("unknown", language))
        )
        page.model.setCurrentIndex(index)
        page.model.activated.emit(index)
        assert (
            not page.cache_status.toolTip()
            and page.cache_status.accessibleName().endswith(
                text("technical_success", language)
            )
        )
        assert page.buttons["cache_prepare"].isEnabled()
        assert window.buttons["operation"].isEnabled()
        assert not session.dirty and not runtimes and app.snapshot() == before
        assert session.entry.path.read_bytes() == original_file
    finally:
        release.set()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_model_cache_failure_is_presented_only_for_its_requested_model(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, language: Language
) -> None:
    from run_demo import DemoEngine

    window, session, runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    local, footer = page.cache_failure, window.event_label
    window.set_language(language)
    message = "<b>M&1</b> unavailable\n" + "Model initialization detail. " * 12
    details = f"ValueError: {message}"
    before = app.snapshot()
    recipe_status = page.status.text()

    def broken(_request: object) -> None:
        raise ValueError(message)

    monkeypatch.setattr(app, "_preparation_factory", broken)
    page.buttons["cache_prepare"].click()
    until(lambda: local.isVisible() and local.accessibleDescription() == details)
    failed = app.preparation_snapshot()
    assert failed.state is ModelPreparationState.FAILED and failed.issue is not None
    assert (failed.issue.exception_type, failed.issue.message) == (
        "ValueError",
        message,
    )
    caption = text("cache_failed", language)
    assert local.text() == caption and local.textFormat() is Qt.TextFormat.PlainText
    assert_inside(local, page.model_section)
    accessible = QAccessible.queryAccessibleInterface(local)
    assert accessible and accessible.text(QAccessible.Text.Name) == caption
    assert accessible.text(QAccessible.Text.Description) == details
    assert page.cache_status.accessibleName().endswith(caption)
    tooltip = QTextDocument()
    tooltip.setHtml(local.toolTip())
    assert tooltip.toPlainText() == details
    assert not footer.text() and not footer.toolTip()
    assert not session.dirty and app.snapshot() == before and not runtimes
    assert page.status.text() == recipe_status
    assert page.buttons["cache_prepare"].isEnabled()
    window.set_language("de")
    assert local.text() == text("cache_failed", "de")
    assert local.accessibleDescription() == details
    window.set_language(language)
    assert app.preparation_snapshot() == failed and not session.dirty

    QToolTip.showText(local.mapToGlobal(local.rect().center()), local.toolTip(), local)
    assert QToolTip.isVisible()
    window.navigate(0)
    assert not local.isVisible() and details not in footer.toolTip()
    until(lambda: not QToolTip.isVisible(), timeout_ms=1500)
    window.navigate(1)
    assert local.isVisible() and local.accessibleDescription() == details

    original = page.model.currentIndex()
    other = 1 + next(
        i for i, m in enumerate(session.registry.models) if m.model_id == "special"
    )
    assert other != original
    page.model.setCurrentIndex(other)
    page.model.activated.emit(other)
    assert page.cache_status.accessibleName().endswith(text("unknown", language))
    assert (
        not local.isVisible()
        and not local.toolTip()
        and not local.accessibleDescription()
    )

    session.discard()
    page.show_draft()
    assert page.model.currentIndex() == original
    assert local.isVisible() and local.accessibleDescription() == details

    assert failed.request is not None
    for observed, expected in (
        (replace(failed, issue=None), caption),
        (
            replace(
                failed,
                request=replace(failed.request, device_id=failed.request.device_id + 1),
            ),
            "",
        ),
    ):
        with patch.object(app, "preparation_snapshot", return_value=observed):
            window.bridge.refresh()
            assert local.text() == expected and local.isVisible() == bool(expected)
            assert not local.accessibleDescription() and not local.toolTip()
    window.bridge.refresh()

    entered, release = Event(), Event()

    def successful(_request: object) -> DemoEngine:
        entered.set()
        assert release.wait(5)
        return DemoEngine("normal", 0, 0)

    monkeypatch.setattr(app, "_preparation_factory", successful)
    try:
        page.buttons["cache_prepare"].click()
        until(entered.is_set)
        assert not local.isVisible() and not local.accessibleDescription()
    finally:
        release.set()
    until(
        lambda: page.cache_status.accessibleName().endswith(
            text("technical_success", language)
        )
    )
    assert not local.isVisible() and not local.toolTip()
    assert app.snapshot() == before and not session.dirty and not runtimes


def test_late_model_cache_failure_does_not_follow_changed_model(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    entered, release = Event(), Event()

    def broken(_request: object) -> None:
        entered.set()
        assert release.wait(5)
        raise ValueError("Late initialization failure")

    monkeypatch.setattr(app, "_preparation_factory", broken)
    page.buttons["cache_prepare"].click()
    try:
        until(entered.is_set)
        other = 1 + next(
            i for i, m in enumerate(session.registry.models) if m.model_id == "special"
        )
        page.model.setCurrentIndex(other)
        page.model.activated.emit(other)
        delivered = QSignalSpy(window.bridge.model_preparation_changed)
        release.set()
        until(lambda: delivered.count() > 0)
        assert app.preparation_snapshot().state is ModelPreparationState.FAILED
        assert page.selected_model() == session.registry.get("special")
        assert not page.cache_failure.isVisible() and not page.cache_failure.toolTip()
        assert not window.event_label.text() and not window.event_label.toolTip()
        assert not window.event_label.accessibleDescription()
        assert page.cache_status.accessibleName().endswith(
            text("unknown", page.language)
        )
    finally:
        release.set()


def test_rejected_cache_request_keeps_model_status_and_reports_command_error(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _session, _runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    before = app.preparation_snapshot()

    def reject(_request: object) -> None:
        raise ApplicationStateError("An engine owner is already admitted")

    monkeypatch.setattr(app, "prepare_model_cache", reject)
    page.buttons["cache_prepare"].click()
    assert app.preparation_snapshot() == before and not page.cache_failure.isVisible()
    assert page.status.text() == text("model_action_error", page.language)
    assert "already admitted" in page.status.accessibleDescription()


def test_model_cache_failure_and_global_operational_faults_have_independent_feedback(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _session, _runtimes = configured_screen
    page, bridge = window.recipe_page, window.bridge
    app, footer = bridge.application, window.event_label
    message = "Local model initialization error"
    details = f"ValueError: {message}"

    def broken(_request: object) -> None:
        raise ValueError(message)

    monkeypatch.setattr(app, "_preparation_factory", broken)
    page.buttons["cache_prepare"].click()
    local = page.cache_failure
    until(lambda: local.isVisible() and local.accessibleDescription() == details)
    ready = app.snapshot()

    class FailingArchive:
        def archive_snapshot(self) -> ArchiveSnapshot:
            return ArchiveSnapshot(
                ready.generation, 0, 0, 1, 0, 0, 0, "Archive blocked", False
            )

    with monkeypatch.context() as status:
        status.setattr(bridge, "archive", FailingArchive())
        bridge.refresh()
        assert footer.accessibleName() == text("archive_issue", page.language)
        assert footer.accessibleDescription() == "Archive blocked"
        assert local.accessibleDescription() == details
        assert message not in footer.toolTip()
    bridge.refresh()
    assert not footer.accessibleDescription()

    issue = ApplicationIssue("shutdown", "cleanup_failed", "OSError", "Runtime issue")
    bridge.snapshot_changed.emit(
        replace(ready, state=ApplicationState.FAULT, last_issue=issue)
    )
    assert footer.accessibleName() == text("shutdown_error", page.language)
    assert "OSError" in footer.accessibleDescription()
    assert local.isVisible() and local.accessibleDescription() == details
    assert message not in footer.toolTip()
    with monkeypatch.context() as held:
        retained = replace(app.preparation_snapshot(), owns_resources=True)
        held.setattr(app, "preparation_snapshot", lambda: retained)
        bridge.snapshot_changed.emit(
            replace(
                ready,
                state=ApplicationState.FAULT,
                last_issue=replace(issue, stage="model_preparation"),
            )
        )
        assert footer.text() == text("cache_failed", page.language)
        assert text("fault_reset_available", page.language) not in footer.toolTip()
    bridge.snapshot_changed.emit(ready)
    assert local.accessibleDescription() == details and not footer.text()

    assert not window.close()
    assert window.state_label.text() == text("state_closing", page.language)
    assert message not in footer.text() + footer.toolTip()
    assert not footer.accessibleDescription()


def test_recipe_cache_action_respects_production_editing_lock(
    configured_screen: Screen,
) -> None:
    window, _session, runtimes = configured_screen
    started = window.bridge.application.start()
    until(lambda: bool(runtimes))
    window.bridge.refresh()
    assert not window.recipe_page.buttons["cache_prepare"].isEnabled()
    runtimes[0].ready.set_result(None)
    until(started.done)
    window.bridge.refresh()
    assert not window.recipe_page.buttons["cache_prepare"].isEnabled()


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_compact_recipe_layout(
    configured_screen: Screen, language: Language, size: tuple[int, int]
) -> None:
    window, session, runtimes = configured_screen
    window.set_language(language)
    window.resize(*size)
    QApplication.processEvents()
    # Qt honors the shell's effective minimum even if resize requests less.
    effective_width = window.width()
    assert effective_width == max(size[0], window.minimumWidth())
    page = window.recipe_page
    assert page.recipes.count() == 2 and not session.dirty and not runtimes
    assert set(page.metadata) == {"display_name", "product_code"}
    assert page.findChildren(QComboBox) == [page.recipes, page.model]
    assert page.findChildren(QScrollArea) == [page.summary_scroll]
    assert not page.findChildren(QCheckBox)
    for before, after in (
        (page.metadata["product_code"], page.archive_checks["ok"]),
        (page.buttons["archive_open"], page.process_parameters.expand),
        (page.process_parameters.expand, page.model),
        (tuple(page.label_checks.values())[-1], tuple(page.area_fields.values())[-1]),
        (tuple(page.area_fields.values())[-1], page.capsule_enabled["size"]),
        (page.capsule_enabled["size"], page.expand_tuning["size"]),
        (page.expand_tuning["size"], page.capsule_enabled["color"]),
    ):
        before.setFocus()
        QTest.keyClick(before, Qt.Key.Key_Tab)
        assert after.hasFocus()
    assert not page.findChildren(QGroupBox)
    assert set(page.findChildren(QLineEdit)) == {
        *page.metadata.values(),
        page.archive_directory,
        *page.process_parameters.fields.values(),
        *page.area_fields.values(),
    }
    assert len(page.process_parameters.fields) == 17
    assert not page.process_parameters.details.isVisible()
    assert set(page.buttons) == {
        "model_import",
        "model_rename",
        "model_delete",
        "new_recipe",
        "duplicate_recipe",
        "delete_recipe",
        "reload",
        "recipe_discard",
        "save",
        "cache_prepare",
        "archive_browse",
        "archive_open",
    }
    assert window.navigation[1].text() == text("page_recipe", language)
    for button in page.buttons.values():
        assert page.rect().contains(button.mapTo(page, QPoint(0, 0)))
        assert (
            button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 15
        )
    assert session.entry is not None
    model = session.registry.get("general")
    assert (
        page.model.currentText()
        == f"{model.display_name} · {model.expected_sha256[:8]}"
    )
    assert (
        model.model_id in page.model.toolTip()
        and model.expected_sha256 in page.model.toolTip()
    )
    assert (
        "Configured SHA-256" in page.model.toolTip()
        if language == "en"
        else "配置 SHA-256" in page.model.toolTip()
    )
    assert not hasattr(page, "model_more") and not hasattr(page, "advanced")
    assert not hasattr(page, "label_filter")
    assert_inside(page.label_choices, page)
    color = session.draft.capsule.color
    assert (
        page.expand_tuning["color"].text()
        == f"H {color.target_hue} ± {color.hue_tolerance}"
    )
    size_settings = session.draft.capsule.size
    assert page.expand_tuning["size"].text() == (
        f"L {size_settings.target_length} ± {size_settings.length_tolerance} px"
    )
    assert page.labels["image_archive"].text() == text("archive_save_images", language)
    assert "PNG" in page.labels["image_archive"].toolTip()
    assert "PNG" in page.labels["image_archive"].accessibleDescription()
    assert page.archive_directory.placeholderText() == text("archive_folder", language)
    positions = [
        button.mapTo(page, QPoint()).y()
        for button in (*page.capsule_enabled.values(), *page.expand_tuning.values())
    ]
    assert len(set(positions)) == 1
    widths = [
        page.capsule_enabled[mode].width()
        + Style.small
        + page.expand_tuning[mode].width()
        for mode in ("size", "color")
    ]
    assert abs(widths[0] - widths[1]) <= 1
    assert window.vision_workspace is None

    sections = (
        page.recipe_section,
        page.archive_section,
        page.process_parameters,
        page.model_section,
        page.inspection_section,
    )
    for above, below in zip(sections, sections[1:], strict=False):
        assert (
            below.mapTo(page, QPoint()).y()
            - above.mapTo(page, QPoint(0, above.height())).y()
            == Style.space
        )
    for section in sections:
        layout = section.layout()
        assert layout is not None
        margins = layout.contentsMargins()
        assert (
            margins.left()
            == margins.top()
            == margins.right()
            == margins.bottom()
            == Style.space
        )
    assert (
        len(
            {
                control.mapTo(page.model_section, control.rect().center()).y()
                for control in (
                    page.model,
                    page.cache_status,
                    *(
                        page.buttons[key]
                        for key in (
                            "cache_prepare",
                            "model_import",
                            "model_rename",
                            "model_delete",
                        )
                    ),
                )
                if control.isVisible()
            }
        )
        == 1
    )
    for control in (
        *sections,
        page.recipes,
        page.model,
        *page.metadata.values(),
        *page.buttons.values(),
    ):
        assert_inside(control, page)
    name, product = page.metadata.values()
    assert abs(name.width() - product.width()) <= 1
    assert page.model.width() > page.width() // 2
    assert page.buttons["save"].geometry().right() >= page.width() - 2 * Style.space
    before = window.bridge.application.snapshot()
    page.expand_tuning["size"].click()
    preview = page.preview
    assert preview is not None and page.tuning_section.isVisible()
    assert page.tuning_section.parentWidget() is page.inspection_section
    assert not page.summary_scroll.isAncestorOf(preview)
    assert_inside(preview, page.inspection_section)
    assert not preview.findChildren(QScrollArea)
    assert (
        page.expand_tuning["size"].isChecked()
        and not page.expand_tuning["color"].isChecked()
    )
    assert_inside(preview, page)
    assert preview.canvas.height() >= 240
    assert window.width() == effective_width
    page.expand_tuning["color"].click()
    assert page.preview is preview and preview.mode == "color"
    assert (
        not session.dirty
        and not runtimes
        and window.bridge.application.snapshot() == before
    )
    page.expand_tuning["color"].click()
    until(lambda: page.preview is None)

    # Vision creates its editor lazily; keep navigation after structural/tuning checks.
    window.navigate(4)
    assert (
        window.vision_workspace is not None
        and window.vision_workspace.isVisible()
        and window.pages.currentWidget() is window.vision_page
    )
    window.navigate(1)
    assert (
        not session.dirty
        and not runtimes
        and window.bridge.application.snapshot() == before
    )


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_multilingual_recipe_vision_actions_and_tuning_keep_stable_slots(
    configured_screen: Screen, size: tuple[int, int]
) -> None:
    window, session, runtimes = configured_screen
    window.resize(*size)
    page = window.recipe_page
    page.open_preview("size")
    preview = page.preview
    assert preview is not None
    until(lambda: not preview.busy)
    QApplication.processEvents()
    before = window.bridge.application.snapshot()
    draft = session.draft.to_recipe()
    fields = tuple(spin.geometry() for spin in preview.spins.values())
    save = page.buttons["save"]
    save_size = save.size()
    assert (
        save.width()
        <= ceil(
            max(
                QFontMetricsF(save.font()).horizontalAdvance(text("save", language))
                for language in LANGUAGES
            )
        )
        + Style.space
    )
    for language in VISUAL_LANGUAGES:
        window.set_language(language)
        QApplication.processEvents()
        assert save.size() == save_size
        assert_full_caption(save, text("save", language))
        assert save.accessibleName() == save.toolTip() == text("save", language)
        for key, compact in (
            ("display_name", "display_name"),
            ("product_code", "recipe_product_code"),
        ):
            assert page.labels[key].text() == text(compact, language)
            assert (
                page.labels[key].toolTip()
                == page.labels[key].accessibleName()
                == text(key, language)
            )
        for mode in ("size", "color"):
            assert page.capsule_enabled[mode].text() == text(mode, language)
            assert page.expand_tuning[mode].accessibleDescription() == (
                text(mode, language) + " · " + page.expand_tuning[mode].text()
            )
            assert page.expand_tuning[mode].toolTip() == text("tune_" + mode, language)
        assert not preview.controls.toolTip()
        assert text("preview_scope_tip", language) in preview.canvas.toolTip()
        assert tuple(spin.geometry() for spin in preview.spins.values()) == fields
        for key, label in preview.labels.items():
            assert label.text() in ("L", "±")
            assert label.fontMetrics().horizontalAdvance(label.text()) <= label.width()
            assert text(key, language) in label.toolTip() == label.accessibleName()
        assert_inside(preview.controls, preview)
    page.open_preview("color")
    QApplication.processEvents()
    sample_size = preview.sample.size()
    hue_size = preview.hue.size()
    tolerance_size = preview.tolerance_label.size()
    for language in VISUAL_LANGUAGES:
        window.set_language(language)
        QApplication.processEvents()
        assert preview.sample.size() == sample_size
        assert preview.hue.size() == hue_size
        assert text("target_color", language) in preview.hue.toolTip()
        assert preview.hue.accessibleName() == preview.hue.lineEdit().accessibleName()
        assert preview.hue_label.geometry().right() < preview.hue.geometry().left()
        assert preview.hue.geometry().right() < preview.swatch.geometry().left()
        assert preview.swatch.geometry().right() < preview.sample.geometry().left()
        assert (
            preview.sample.geometry().right()
            < preview.tolerance_label.geometry().left()
        )
        assert preview.sample.text() == "" and not preview.sample.icon().isNull()
        assert preview.sample.width() == preview.sample.height() == Style.touch
        assert preview.tolerance_label.size() == tolerance_size
        assert text("color_tolerance", language) in preview.tolerance_label.toolTip()
        assert preview.sample.accessibleName() == preview.sample.toolTip()
        assert_inside(preview.controls, preview)
    page.leave_preview(lambda: None)
    until(lambda: page.preview is None)
    window.navigate(4)
    workspace = window.vision_workspace
    assert workspace is not None
    QApplication.processEvents()
    primary = workspace.buttons["save"]
    assert (
        primary.width()
        <= ceil(
            max(
                QFontMetricsF(primary.font()).horizontalAdvance(text("save", language))
                for language in LANGUAGES
            )
        )
        + Style.space
        + primary.iconSize().width()
        + Style.icon_text_gap
    )
    assert workspace.geometry_toolbar.height() == Style.touch
    assert all(line.width() == 72 for line in workspace.coordinates.values())
    sizes = tuple(workspace.buttons[key].size() for key in ("roi_set_rect", "save"))
    for language in VISUAL_LANGUAGES:
        window.set_language(language)
        QApplication.processEvents()
        for key, expected in zip(("roi_set_rect", "save"), sizes, strict=True):
            button = workspace.buttons[key]
            assert button.size() == expected
            if key == "roi_set_rect":
                assert not button.icon().isNull() and button.height() == Style.touch
                assert_full_caption(button, text("roi_apply", language))
            else:
                assert_full_caption(button, text(key, language))
            assert button.accessibleName() == button.text()
            assert button.toolTip() == text(key, language)
            assert_inside(button, workspace)
        for mode, button in workspace.source_modes.items():
            caption = (
                text("source_folder_status", language) if mode == "folder" else "Basler"
            )
            assert_full_caption(button, caption)
            assert (
                button.toolTip()
                == button.accessibleName()
                == text(
                    "vision_folder_mode" if mode == "folder" else "vision_basler_mode",
                    language,
                )
            )
    assert session.draft.to_recipe() == draft and not session.dirty and not runtimes
    assert window.bridge.application.snapshot() == before


def test_metadata_model_and_shared_policy_preserved(
    configured_screen: Screen,
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    index = next(
        i
        for i, e in enumerate(session.catalog.discover().entries)
        if e.recipe.recipe_id == "product-b"
    )
    page.recipes.activated.emit(index)
    assert session.entry is not None
    original = session.entry.recipe
    edit(page.metadata["display_name"], "新产品")
    edit(page.metadata["product_code"], "SKU-中文")
    page.buttons["save"].click()
    until(lambda: not page.busy)
    saved = load_recipe(session.entry.path)
    assert saved == replace(original, display_name="新产品", product_code="SKU-中文")
    assert window.bridge.application.snapshot().active is None
    candidate = window.bridge.application.snapshot().candidate_prepared
    assert candidate is not None
    assert candidate.configuration.recipe_id == "product-a"
    # Model IDs survive unrelated edits; selection uses the exact registry identity.
    default_index = 1 + next(
        i for i, m in enumerate(session.registry.models) if m.model_id == "general"
    )
    page.model.setCurrentIndex(default_index)
    page.model.activated.emit(default_index)
    page.save()
    until(lambda: not page.busy)
    assert load_recipe(session.entry.path).model_id == "general"
    index = next(
        i
        for i, e in enumerate(session.catalog.discover().entries)
        if e.recipe.recipe_id == "product-a"
    )
    page.recipes.activated.emit(index)
    assert session.draft.defaults == session.entry.recipe.defaults


@pytest.mark.parametrize("action", ["exclude", "all", "unknown"])
def test_default_model_labels_edit_only_defaults_and_persist(
    configured_screen: Screen,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    target = next(
        i
        for i, e in enumerate(session.catalog.discover().entries)
        if e.recipe.recipe_id == "product-b"
    )
    page.recipes.activated.emit(target)
    assert session.entry is not None
    catalog = ("Dent", "dent", "黑点", "压痕", "A&B")
    calls: list[int] = []

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        calls.append(get_ident())
        assert module_id == "2" and len(expected_sha256) == 64
        return catalog

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    disabled = (
        ("Retired",)
        if action == "unknown"
        else ("黑点", "Dent")
        if action == "all"
        else ()
    )
    session.draft.defaults = replace(
        session.draft.defaults,
        vimo=replace(
            session.draft.defaults.vimo,
            enabled=False,
            required=False,
            disabled_labels=disabled,
        ),
    )
    original = session.draft.to_recipe()
    before = window.bridge.application.snapshot()
    saved_bytes = session.entry.path.read_bytes()
    window.navigate(0)
    window.navigate(1)
    until(lambda: not page.labels_loading)
    assert page.findChild(QDialog) is None
    checks = page.label_checks
    assert tuple(checks) == catalog and calls and calls[0] != get_ident()
    assert all(
        check.isChecked() == (label not in disabled) for label, check in checks.items()
    )
    if action == "all":
        for check in checks.values():
            check.setChecked(True)
    else:
        checks["Dent"].setChecked(False)
        assert checks["dent"].isChecked()  # Exact, case-sensitive identity.
    QApplication.processEvents()
    expected = (
        ()
        if action == "all"
        else ("Dent", "Retired")
        if action == "unknown"
        else ("Dent",)
    )
    result = session.draft.to_recipe()
    assert result.defaults.vimo.disabled_labels == expected
    assert (
        result.defaults.vimo.enabled is False and result.defaults.vimo.required is False
    )
    assert result.model_id == original.model_id and result.capsule == original.capsule
    assert (
        session.entry.path.read_bytes() == saved_bytes
        and window.bridge.application.snapshot() == before
        and not runtimes
    )
    resolved = session.resolve()
    assert resolved.checks.vimo == result.defaults.vimo
    assert resolved.checks.vimo.disabled_labels == expected
    assert resolved.checks.vimo.required is False
    page.save()
    until(lambda: not page.busy)
    saved = load_recipe(session.entry.path)
    assert saved == result
    session.draft.defaults = replace(
        saved.defaults,
        vimo=replace(saved.defaults.vimo, disabled_labels=("temporary",)),
    )
    page.show_draft()
    page.request_discard()
    confirm = page.findChild(QMessageBox)
    assert confirm is not None
    next(
        b
        for b in confirm.buttons()
        if b.text() == text("recipe_discard", page.language)
    ).click()
    assert session.draft.to_recipe() == saved


def test_mask_area_edits_are_per_label_drafts_until_save_and_preparation(
    configured_screen: Screen,
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    assert session.entry
    original = session.entry.path.read_bytes()
    prior = window.bridge.application.snapshot().candidate_prepared
    session.draft.defaults = replace(
        session.draft.defaults,
        vimo=replace(
            session.draft.defaults.vimo, minimum_areas={"Retired": 900}, required=False
        ),
    )
    page.show_draft()
    name, other = tuple(page.area_fields)[:2]
    field = page.area_fields[name]
    caption = page.labels["recipe_min_area"]
    captions: dict[Language, str] = {"en": "Min area · px²", "zh": "最小面积 · px²"}
    for language, wording in captions.items():
        window.set_language(language)
        assert [
            label
            for label in page.model_section.findChildren(QLabel)
            if label.isVisible() and label.text() == wording
        ] == [caption]
        assert caption.accessibleName() == wording
        assert caption.focusPolicy() == Qt.FocusPolicy.NoFocus
        for label, area in page.area_fields.items():
            full = f"{label} · {text('recipe_min_mask_area', language)} (px²)"
            assert area.accessibleName() == full and area.toolTip() == f"{full} · 0"
    QTest.keyClicks(field, "4294967297")
    QTest.keyClicks(field, "x-")
    QTest.keyClicks(page.area_fields[other], "8")
    page.label_checks[name].click()
    assert session.draft.defaults.vimo.minimum_areas == {
        name: 4294967297,
        other: 8,
        "Retired": 900,
    }
    assert session.entry.path.read_bytes() == original and not runtimes
    assert window.bridge.application.snapshot().candidate_prepared is prior
    page.save()
    until(lambda: not page.busy)
    saved = load_recipe(session.entry.path)
    assert (
        saved.defaults == session.draft.defaults
        and saved.defaults.vimo.required is False
    )
    assert name in saved.defaults.vimo.disabled_labels
    assert session.prepare(saved).configuration.checks.vimo == saved.defaults.vimo
    field.selectAll()
    QTest.keyClicks(field, "0")
    assert name not in session.draft.defaults.vimo.minimum_areas
    session.discard()
    page.show_draft()
    assert field.text() == "4294967297"


def test_model_reselection_restores_labels_and_preserves_exclusions(
    configured_screen: Screen,
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    catalog = tuple(page.label_checks)
    session.draft.defaults = replace(
        session.draft.defaults,
        vimo=replace(
            session.draft.defaults.vimo, disabled_labels=(catalog[0], "Retired")
        ),
    )
    page.show_draft()
    before = session.draft.to_recipe()
    application_before = window.bridge.application.snapshot()
    assert session.entry is not None
    saved = session.entry.path.read_bytes()
    model_ids = (None,) + tuple(model.model_id for model in session.registry.models)
    page.model.setCurrentIndex(model_ids.index(None))
    page.model.activated.emit(model_ids.index(None))
    assert not page.label_checks and not page.label_choices.isVisible()
    assert not page.labels["recipe_min_area"].isVisible()
    page.model.setCurrentIndex(model_ids.index(before.model_id))
    page.model.activated.emit(model_ids.index(before.model_id))
    until(lambda: not page.labels_loading and tuple(page.label_checks) == catalog)
    assert not page.label_checks[catalog[0]].isChecked()
    assert all(page.label_checks[label].isChecked() for label in catalog[1:])
    assert session.draft.to_recipe() == before
    assert session.entry.path.read_bytes() == saved
    assert window.bridge.application.snapshot() == application_before and not runtimes


@pytest.mark.parametrize("latest", [None, "general", "special"])
def test_model_labels_in_flight_follow_latest_selection(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, latest: str | None
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    session.registry = ModelRegistry(
        tuple(
            replace(model, module_id="3") if model.model_id == "special" else model
            for model in session.registry.models
        )
    )
    session.draft.defaults = replace(
        session.draft.defaults,
        vimo=replace(
            session.draft.defaults.vimo,
            disabled_labels=("Excluded", "Retired"),
            minimum_areas={"Excluded": 91, "Retired": 420},
        ),
    )
    page.show_draft()
    before = session.draft.to_recipe()
    model_ids = (None,) + tuple(model.model_id for model in session.registry.models)
    application_before = window.bridge.application.snapshot()
    first_entered, first_release = Event(), Event()
    second_entered, second_release = Event(), Event()
    calls: list[str] = []

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        calls.append(module_id)
        if len(calls) == 1:
            first_entered.set()
            assert first_release.wait(5)
        elif module_id == "3":
            second_entered.set()
            assert second_release.wait(5)
        return ("Excluded", "A" if module_id == "2" else "B")

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    window.navigate(0)
    window.navigate(1)
    try:
        until(first_entered.is_set)
        for identity in (None, "special", latest):
            page.model.setCurrentIndex(model_ids.index(identity))
            page.model.activated.emit(model_ids.index(identity))
            assert not page.label_checks
        first_release.set()
        if latest == "special":
            until(second_entered.is_set)
            # The old A completion must not be published as B's catalog.
            assert page.labels_loading and not page.label_checks
            second_release.set()
        if latest is None:
            until(lambda: not page.labels_loading)
            assert not page.label_checks and not page.label_choices.isVisible()
            page.model.setCurrentIndex(model_ids.index("general"))
            page.model.activated.emit(model_ids.index("general"))
        expected = ("Excluded", "B" if latest == "special" else "A")
        until(lambda: not page.labels_loading and tuple(page.label_checks) == expected)
        assert calls == (
            ["2", "3"]
            if latest == "special"
            else ["2", "2"]
            if latest is None
            else ["2"]
        )
        assert not page.label_checks["Excluded"].isChecked()
        assert page.area_fields["Excluded"].text() == "91"
        assert page.label_checks[expected[1]].isChecked()
        assert session.draft.to_recipe() == replace(
            before, model_id=session.draft.model_id
        )
        assert (
            window.bridge.application.snapshot() == application_before and not runtimes
        )
    finally:
        first_release.set()
        second_release.set()
        until(lambda: not page.labels_loading)


@pytest.mark.parametrize("failure", ["sdk", "empty", "stale"])
def test_label_catalog_failure_or_stale_model_keeps_draft(
    configured_screen: Screen,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    session.draft.defaults = replace(
        session.draft.defaults,
        vimo=replace(session.draft.defaults.vimo, disabled_labels=("Saved",)),
    )
    before = session.draft.to_recipe()
    calls: list[str] = []

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        if failure == "sdk":
            raise RuntimeError("SDK metadata unavailable")
        calls.append("read")
        return () if failure == "empty" else ("Old" if len(calls) == 1 else "Current",)

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    window.navigate(0)
    window.navigate(1)
    if failure == "stale":
        session.draft.model_id = "special"
    until(
        lambda: (
            not page.labels_loading
            and (failure != "stale" or "Current" in page.label_checks)
        )
    )
    if failure == "stale":
        assert tuple(page.label_checks) == ("Current",) and len(calls) == 2
    else:
        assert not page.label_checks
        assert page.status.text() == text("recipe_labels_error", page.language)
    assert page.labels["recipe_min_area"].isVisible() == bool(page.area_fields)
    assert session.draft.defaults == before.defaults
    assert window.bridge.application.snapshot().active is None


@pytest.mark.parametrize("hidden", [False, True])
def test_pending_registry_metadata_follows_editor_settlement_and_visibility(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, hidden: bool
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    original = page.selected_model()
    assert original is not None and page.label_checks
    calls: list[str] = []

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        assert (path, expected_sha256) == (
            session.base_directory / original.model_path,
            original.expected_sha256,
        )
        calls.append(module_id)
        return ("Latest",)

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    release = Event()
    assert window.editing.run_io(lambda: release.wait(5), lambda _value, _error: None)
    try:
        for module in ("3", "4"):
            session.registry = ModelRegistry((replace(original, module_id=module),))
            page.show_draft()
            assert not page.label_checks and not page.area_fields
        if hidden:
            window.navigate(0)
        QApplication.processEvents()
        with patch.object(page, "_ensure_model_labels") as check:
            page.refresh_state()
            QApplication.processEvents()
            check.assert_not_called()
        assert not calls
    finally:
        release.set()
    until(lambda: not page.busy)
    if hidden:
        assert not calls and not page.labels_loading
        window.navigate(1)
    until(lambda: tuple(page.label_checks) == ("Latest",))
    assert calls == ["4"]


def test_failed_metadata_retries_on_reload_and_reopen(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    assert session.entry is not None
    saved = session.entry.path.read_bytes()
    calls: list[str] = []

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        calls.append(module_id)
        if len(calls) == 1:
            raise RuntimeError()
        if len(calls) == 2:
            raise RuntimeError("Metadata unavailable")
        return ("Recovered",)

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    window.navigate(0)
    window.navigate(1)
    error = text("recipe_labels_error", page.language)
    until(lambda: not page.labels_loading and page.status.text() == error)
    page.refresh_state()
    QApplication.processEvents()
    assert len(calls) == 1 and not page.label_checks
    page.buttons["reload"].click()
    until(
        lambda: (
            len(calls) == 2 and not page.labels_loading and page.status.text() == error
        )
    )
    window.navigate(0)
    window.navigate(1)
    until(lambda: tuple(page.label_checks) == ("Recovered",))
    assert len(calls) == 3 and page.status.text() != error
    assert session.entry.path.read_bytes() == saved and not session.dirty


def test_cancelled_close_resumes_labels_after_actual_reader_exit(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = configured_screen
    page = window.recipe_page
    delivered, release, closed = Event(), Event(), Event()

    class HeldExit(Thread):
        def run(self) -> None:
            super().run()
            if not delivered.is_set():
                delivered.set()
                assert release.wait(5)

    monkeypatch.setattr("capsule_vision.ui.recipe_page.Thread", HeldExit)
    edit(page.metadata["display_name"], "Unsaved draft")
    window.navigate(0)
    window.navigate(1)
    try:
        until(delivered.is_set)
        QApplication.processEvents()
        window.request_editing_close(closed.set)
        assert page.labels_loading and not page.label_checks and not closed.is_set()
        assert page.findChild(QMessageBox) is None
    finally:
        release.set()
    until(lambda: page.findChild(QMessageBox) is not None)
    dialog = page.findChild(QMessageBox)
    assert dialog is not None and not page.labels_loading
    dialog.reject()
    until(lambda: not page.labels_loading and bool(page.label_checks))
    assert (
        not closed.is_set() and page.metadata["display_name"].text() == "Unsaved draft"
    )


def test_inline_labels_wrap_and_cards_follow_content(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    labels = [tuple(f"Defect label {i:02d}" for i in range(40))]

    def metadata(
        path: Path, *, module_id: str, expected_sha256: str
    ) -> tuple[str, ...]:
        return labels[0]

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", metadata)
    window.navigate(0)
    window.navigate(1)
    until(lambda: not page.labels_loading)
    heights: list[int] = []
    for width in (1920, 1080):
        window.resize(width, 1200)
        until(
            lambda: (
                page.label_choices.width()
                == page.model_section.contentsRect().width() - 2 * Style.space
            )
        )
        QApplication.processEvents()
        assert (
            len(
                {
                    check.mapTo(page.label_choices, QPoint()).y()
                    for check in page.label_checks.values()
                }
            )
            > 1
        )
        caption = page.labels["recipe_min_area"]
        first = next(iter(page.label_checks.values()))
        assert_inside(caption, page.label_choices)
        assert (
            caption.mapTo(page.label_choices, caption.rect().center()).y()
            == first.mapTo(page.label_choices, first.rect().center()).y()
        )
        assert (
            caption.mapTo(page.label_choices, QPoint(caption.width(), 0)).x()
            <= first.mapTo(page.label_choices, QPoint()).x()
        )
        for name, check in page.label_checks.items():
            assert_inside(check, page.label_choices)
            field = page.area_fields[name]
            assert_inside(field, page.label_choices)
            end = check.mapTo(page.label_choices, QPoint(check.width(), 0))
            start = field.mapTo(page.label_choices, QPoint())
            assert end.y() == start.y() and 0 <= start.x() - end.x() <= Style.small
        assert (window.width(), window.height()) == (width, 1200)
        heights.append(page.model_section.height())
        for card in (page.recipe_section, page.model_section, page.inspection_section):
            assert card.minimumHeight() == 0 and card.maximumHeight() > card.height()
        assert page.summary_scroll.horizontalScrollBar().maximum() == 0
        until(lambda: page.summary_scroll.verticalScrollBar().maximum() == 0)
    assert heights[1] > heights[0]
    before = session.draft.to_recipe()
    labels[0] = tuple(f"Defect label {i:03d}" for i in range(120))
    window.resize(1080, 800)
    window.navigate(0)
    window.navigate(1)
    until(lambda: not page.labels_loading)
    until(lambda: page.summary_scroll.verticalScrollBar().maximum() > 0)
    assert_inside(page.buttons["save"], page)
    for language in ("zh", "en"):
        window.set_language(language)
        QApplication.processEvents()
        for check in page.label_checks.values():
            assert_inside(check, page.label_choices)
    # Replacing expanded content with a short catalog shrinks both card and area.
    labels[0] = ("Dent", "dent")
    window.resize(1080, 1920)
    window.navigate(0)
    window.navigate(1)
    until(lambda: not page.labels_loading)
    until(lambda: page.summary_scroll.verticalScrollBar().maximum() == 0)
    assert page.model_section.height() < heights[0]
    assert session.draft.to_recipe() == before


def test_inline_labels_recheck_runtime_lock_and_metadata_close_is_observed(
    configured_screen: Screen,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, session, runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    before = session.draft.to_recipe()
    future = app.start()
    until(lambda: bool(runtimes))
    runtimes[0].ready.set_result(None)
    until(future.done)
    # An already delivered click is rechecked, even before the next UI refresh.
    page.label_checks["黑点"].setChecked(False)
    edit(page.area_fields["黑点"], "100")
    assert session.draft.to_recipe() == before
    window.bridge.refresh()
    assert all(not check.isEnabled() for check in page.label_checks.values())
    assert all(field.isReadOnly() for field in page.area_fields.values())
    stopped = app.stop()
    until(stopped.done)
    window.bridge.refresh()
    entered, release = Event(), Event()
    closed: list[bool] = []

    def blocked(path: Path, *, module_id: str, expected_sha256: str) -> tuple[str, ...]:
        entered.set()
        assert release.wait(5)
        return ("黑点",)

    monkeypatch.setattr("capsule_vision.ui.recipe_page.read_model_labels", blocked)
    window.navigate(0)
    window.navigate(1)
    until(entered.is_set)
    assert not page.labels["recipe_min_area"].isVisible()
    # Catalog IO does not claim readiness or block the unrelated setup slot.
    assert not page.busy and page.editable()
    try:
        window.request_editing_close(lambda: closed.append(True))
        assert not closed and page.labels_loading
    finally:
        release.set()
    until(lambda: bool(closed))
    assert not page.labels_loading and session.draft.to_recipe() == before


def test_save_reselect_start_and_running_view_only(configured_screen: Screen) -> None:
    window, session, runtimes = configured_screen
    page, app = window.recipe_page, window.bridge.application
    assert session.entry is not None
    original = session.entry.recipe
    edit(page.metadata["display_name"], "Updated")
    page.save()
    until(lambda: not page.busy)
    assert load_recipe(session.entry.path).display_name == "Updated"
    assert app.snapshot().active is None
    assert "next successful Start" in text("roi_applied", "en")
    assert page.status.text() == text("saved", page.language)
    assert not window.buttons["operation"].isEnabled()
    select_production_recipe(window)
    until(lambda: not page.busy)
    candidate = app.snapshot().candidate_prepared
    assert candidate is not None and candidate.configuration.display_name == "Updated"
    model_identity = page.model.toolTip()
    window.bridge.start()
    until(lambda: len(runtimes) == 1)
    window.bridge.refresh()
    assert page.model.toolTip() == model_identity
    runtimes[0].ready.set_result(None)
    until(lambda: app.snapshot().state is ApplicationState.RUNNING)
    window.bridge.refresh()
    assert page.model.toolTip() == model_identity
    assert all(not check.isEnabled() for check in page.label_checks.values())
    active = app.snapshot().active
    assert active is not None and active.recipe_id == original.recipe_id
    assert not page.buttons["save"].isEnabled()
    assert page.recipes.isEnabled() and not page.metadata["display_name"].isEnabled()
    before = session.draft.to_recipe()
    page.save()
    assert session.draft.to_recipe() == before
    window.bridge.stop()
    until(lambda: app.snapshot().state is ApplicationState.READY)
    window.bridge.refresh()
    assert page.model.toolTip() == model_identity


@pytest.mark.parametrize(
    "outcome", ["cancel", "delete", "candidate_changed", "failure"]
)
def test_recipe_delete_confirmation_identity_and_live_protection(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    assert not page.buttons["delete_recipe"].isEnabled()  # Current candidate.
    index = next(
        i
        for i, e in enumerate(session.catalog.discover().entries)
        if e.recipe.recipe_id == "product-b"
    )
    page.recipes.activated.emit(index)
    entry = session.entry
    assert entry is not None
    original = entry.path.read_bytes()
    before = window.bridge.application.snapshot()
    page.buttons["delete_recipe"].click()
    dialog = next(d for d in page.findChildren(QMessageBox) if d.isVisible())
    assert (
        entry.recipe.recipe_id in dialog.text()
        and entry.recipe.display_name in dialog.text()
    )
    assert dialog.defaultButton() is not None and dialog.defaultButton().text() == text(
        "cancel", page.language
    )
    if outcome == "candidate_changed":
        window.bridge.application.configure(session.prepare(entry.recipe))
    if outcome == "failure":

        def denied(
            *, protected_ids: frozenset[str], revision: int | None = None
        ) -> None:
            raise ConfigurationIOError("Delete denied")

        monkeypatch.setattr(session, "delete", denied)
    caption = text("cancel" if outcome == "cancel" else "delete_recipe", page.language)
    next(b for b in dialog.buttons() if b.text() == caption).click()
    until(lambda: not page.busy)
    if outcome == "delete":
        assert not entry.path.exists() and session.entry is None
        assert page.recipes.currentIndex() == -1 and not session.dirty
        assert window.bridge.application.snapshot() == before
    else:
        assert entry.path.read_bytes() == original and session.entry == entry
        if outcome != "cancel":
            assert page.status.text() == text("recipe_delete_error", page.language)
    assert not runtimes


@pytest.mark.parametrize("outcome", ["cancel", "reload", "failure"])
def test_recipe_discard_reads_disk_and_preserves_other_domains(
    configured_screen: Screen, outcome: str
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    assert session.entry is not None
    entry = session.entry
    assert not page.buttons["recipe_discard"].isEnabled()
    assert not page.buttons["save"].isEnabled()
    edit(page.metadata["display_name"], "Unsaved")
    page.capsule_enabled["size"].click()
    draft = replace(session.draft)
    machine = session.machine_editor.definition
    before = window.bridge.application.snapshot()
    persisted = replace(
        entry.recipe, display_name="Changed on disk", product_code="disk-code"
    )
    save_recipe(entry.path, persisted)
    if outcome == "failure":
        entry.path.write_text("{", encoding="utf8")
    payload = entry.path.read_bytes()
    page.buttons["recipe_discard"].click()
    dialog = next(d for d in page.findChildren(QMessageBox) if d.isVisible())
    assert entry.recipe.recipe_id in dialog.text()
    caption = text("cancel" if outcome == "cancel" else "recipe_discard", page.language)
    next(b for b in dialog.buttons() if b.text() == caption).click()
    if outcome == "reload":
        assert session.entry.recipe == persisted and not session.dirty
        assert page.metadata["display_name"].text() == "Changed on disk"
    else:
        assert session.draft == draft and session.entry == entry
        if outcome == "failure":
            assert page.status.text() == text("recipe_discard_error", page.language)
            save_recipe(
                entry.path, entry.recipe
            )  # Restore this test's file for teardown.
    assert page.buttons["save"].isEnabled() == (outcome != "reload")
    if outcome != "failure":
        assert entry.path.read_bytes() == payload
    assert session.machine_editor.definition == machine
    assert window.bridge.application.snapshot() == before and not runtimes


def test_active_recipe_stays_protected_without_candidate(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    assert session.entry is not None
    snapshot = window.bridge.application.snapshot()
    assert snapshot.candidate is not None
    payload = session.entry.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(
            window.bridge.application,
            "snapshot",
            lambda: replace(
                snapshot,
                active=snapshot.candidate,
                candidate=None,
                active_prepared=snapshot.candidate_prepared,
                candidate_prepared=None,
            ),
        )
        window.recipe_page.refresh_state()
        assert not window.recipe_page.buttons["delete_recipe"].isEnabled()
        window.recipe_page.request_delete()
        assert not any(
            d.isVisible() for d in window.recipe_page.findChildren(QMessageBox)
        )
    assert session.entry.path.read_bytes() == payload


def test_rule_rows_expand_and_collapse_without_toggling_checks(
    configured_screen: Screen,
) -> None:
    from dataclasses import replace

    window, session, _ = configured_screen
    page = window.recipe_page
    session.draft.capsule = replace(
        session.draft.capsule,
        size=replace(session.draft.capsule.size, enabled=True),
        color=replace(
            session.draft.capsule.color, enabled=True, target_hue=14, hue_tolerance=1
        ),
    )
    page.show_draft()
    assert page.expand_tuning["color"].text().endswith("H 14 ± 1")
    page.expand_tuning["size"].click()
    preview = page.preview
    assert preview is not None
    until(lambda: not preview.busy)
    assert 2 * Style.touch < page.expand_tuning["size"].width() < page.width() // 2
    assert not hasattr(preview, "back")
    assert session.draft.capsule.size.enabled and session.draft.capsule.color.enabled
    page.expand_tuning["color"].click()
    assert page.preview is preview and preview.mode == "color"
    assert session.draft.capsule.size.enabled and session.draft.capsule.color.enabled
    page.expand_tuning["color"].click()
    until(lambda: page.preview is None)
    page.capsule_enabled["size"].click()
    assert page.preview is None and not session.draft.capsule.size.enabled
    page.expand_tuning["size"].click()
    assert page.preview is not None and not session.draft.capsule.size.enabled


def test_blank_recipe_draft_allows_initial_save_and_reload_restores_saved_state(
    configured_screen: Screen,
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    original = session.entry
    assert original is not None
    session.new()
    page.show_draft()
    assert session.entry is None and not session.dirty
    assert page.buttons["save"].isEnabled()
    page.buttons["reload"].click()
    assert session.entry == original
    assert not page.buttons["save"].isEnabled()


@pytest.mark.parametrize("duplicate", [False, True])
def test_new_duplicate_dialog_and_save(
    configured_screen: Screen, duplicate: bool
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    if duplicate:
        page.recipes.activated.emit(
            next(
                i
                for i, e in enumerate(session.catalog.discover().entries)
                if e.recipe.recipe_id == "product-b"
            )
        )
    assert session.entry is not None
    assert not page.buttons["save"].isEnabled()
    original = session.entry
    page.buttons["duplicate_recipe" if duplicate else "new_recipe"].click()
    dialog = page.findChildren(QDialog)[-1]
    lines = dialog.findChildren(QLineEdit)
    assert len(lines) == 1  # IDs are generated, never an operator form field.
    name = lines[0]
    box = dialog.findChild(QDialogButtonBox)
    assert box is not None
    name.setText("")
    box.button(QDialogButtonBox.StandardButton.Ok).click()
    assert dialog.isVisible() and session.entry == original
    name.setText("新品种")
    box.button(QDialogButtonBox.StandardButton.Ok).click()
    assert not dialog.isVisible() and session.entry is None and session.dirty
    new = session.draft.to_recipe()
    assert new.recipe_id != original.recipe.recipe_id
    expected = (
        replace(original.recipe, recipe_id=new.recipe_id, display_name="新品种")
        if duplicate
        else RecipeDefinition(new.recipe_id, "新品种")
    )
    assert new == expected
    assert (
        len(session.catalog.discover().entries) == 2
    )  # Draft only until Save and apply.
    assert page.buttons["save"].isEnabled()
    page.buttons["save"].click()
    until(lambda: not page.busy)
    assert session.entry is not None and load_recipe(session.entry.path) == expected
    assert not page.buttons["save"].isEnabled()
    assert load_recipe(original.path) == original.recipe
    assert len(session.catalog.discover().entries) == 3
    assert window.bridge.application.snapshot().active is None


@pytest.mark.parametrize(
    "action", ["select", "new_recipe", "duplicate_recipe", "close"]
)
@pytest.mark.parametrize("decision", ["save", "discard", "cancel"])
def test_dirty_decisions(
    configured_screen: Screen,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    decision: DirtyDecision,
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    assert session.entry is not None
    original = session.entry
    edit(page.metadata["display_name"], "有修改")

    def confirm(callback: Callable[[DirtyDecision], None]) -> None:
        callback(decision)

    monkeypatch.setattr(page, "confirm_dirty", confirm)
    if action == "select":
        target = next(
            i
            for i, e in enumerate(session.catalog.discover().entries)
            if e.path != original.path
        )
        page.recipes.activated.emit(target)
    elif action == "close":
        window.close()
    else:
        page.buttons[action].click()
    until(lambda: not page.busy)
    if decision == "cancel":
        assert session.dirty and session.entry == original and window.isVisible()
    elif action == "select":
        assert session.entry is not None and session.entry.path != original.path
    elif action == "close":
        until(lambda: window.bridge.closed)
    else:
        dialogs = [d for d in page.findChildren(QDialog) if d.isVisible()]
        assert len(dialogs) == 1
        dialogs[0].reject()
    assert load_recipe(original.path).display_name == (
        "有修改" if decision == "save" else original.recipe.display_name
    )


def test_invalid_save_blocks_navigation(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    original = session.entry
    edit(page.metadata["display_name"], "")

    def confirm(callback: Callable[[DirtyDecision], None]) -> None:
        callback("save")

    monkeypatch.setattr(page, "confirm_dirty", confirm)
    page.buttons["new_recipe"].click()
    until(lambda: not page.busy)
    assert session.entry == original and session.dirty
    assert page.buttons["save"].isEnabled()
    assert page.status.text() == text("recipe_validation_error", page.language)
    assert "display_name" in page.status.toolTip()
    assert not page.findChildren(QDialog)


def test_async_preparation_close_wait_and_no_late_apply(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    entered, release, heartbeat = Event(), Event(), Event()
    prepare = session.prepare
    thread_ids: list[int] = []
    before = window.bridge.application.snapshot().candidate

    def held_saved(_self: object, entry: RecipeEntry) -> PreparedConfiguration:
        thread_ids.append(get_ident())
        entered.set()
        assert release.wait(5)
        return prepare(entry.recipe)

    monkeypatch.setattr(type(session), "prepare_saved", held_saved)
    try:
        window.production_recipes.select(
            window.production_recipes.recipes.findData("product-a")
        )
        until(entered.is_set)
        QTimer.singleShot(0, heartbeat.set)
        until(heartbeat.is_set)
        assert page.busy and thread_ids != [get_ident()]
        window.close()
        assert window.isVisible() and not window.bridge.closed
        release.set()
        until(lambda: window.bridge.closed)
        assert window.bridge.application.snapshot().candidate == before
    finally:
        release.set()


@pytest.mark.parametrize("field", ["camera_overrides", "channel_overrides"])
def test_retired_policy_fields_do_not_replace_candidate_or_saved_recipe(
    configured_screen: Screen, field: str
) -> None:
    window, session, runtimes = configured_screen
    assert session.entry is not None
    before = window.bridge.application.snapshot()
    draft = session.draft.to_recipe()
    original = session.entry.path.read_bytes()
    try:
        session.entry.path.write_text(
            f'{{"display_name":"External","{field}":[]}}', encoding="utf-8"
        )
        external = session.entry.path.read_bytes()
        page = window.recipe_page
        page.save()
        until(lambda: not page.busy)
        window.navigate(0)
        assert field in window.event_label.toolTip()
        assert window.production_recipes.feedback is not None
        assert session.entry.path.read_bytes() == external
        assert session.draft.to_recipe() == draft
        assert window.bridge.application.snapshot() == before and not runtimes
    finally:
        session.entry.path.write_bytes(original)


def test_prepare_failure_preserves_saved_edits_but_not_promoted(
    configured_screen: Screen,
) -> None:
    window, session, runtimes = configured_screen
    page = window.recipe_page
    before = window.bridge.application.snapshot()
    assert session.entry is not None
    Path(session.registry.get("general").model_path).write_bytes(b"wrong SHA")
    edit(page.metadata["display_name"], "Saved before preparation")
    page.save()
    until(lambda: not page.busy)
    assert page.status.text() == text("saved", page.language)
    assert window.bridge.application.snapshot() == replace(
        before,
        candidate_requires_preparation=True,
        start_blocker=StartBlocker.RECIPE_STALE,
    )
    window.production_recipes.select(
        window.production_recipes.recipes.findData("product-a")
    )
    until(lambda: not window.editing.busy)
    assert window.production_recipes.feedback is not None
    assert "SHA-256" in window.production_recipes.feedback[1]
    assert (
        window.bridge.application.snapshot()
        == replace(
            before,
            state=ApplicationState.UNCONFIGURED,
            candidate_requires_preparation=True,
            start_blocker=StartBlocker.SETUP,
            selected_recipe=SelectedRecipe(
                session.entry.recipe.recipe_id, "Saved before preparation"
            ),
        )
        and not runtimes
    )
    assert (
        not session.dirty
        and load_recipe(session.entry.path).display_name == "Saved before preparation"
    )
    assert page.metadata["display_name"].isEnabled()


@pytest.mark.parametrize(
    "state",
    [
        ApplicationState.STARTING,
        ApplicationState.RUNNING,
        ApplicationState.STOPPING,
        ApplicationState.FAULT,
        ApplicationState.CLOSED,
    ],
)
def test_locked_state_mapping(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch, state: ApplicationState
) -> None:
    window, _, _ = configured_screen
    app, page = window.bridge.application, window.recipe_page
    snapshot = replace(app.snapshot(), state=state)
    with monkeypatch.context() as patch:
        patch.setattr(app, "snapshot", lambda: snapshot)
        page.refresh_state()
        assert page.recipes.isEnabled()
        assert not page.metadata["display_name"].isEnabled()
        assert all(
            not page.buttons[k].isEnabled()
            for k in (
                "save",
                "new_recipe",
                "duplicate_recipe",
                "recipe_discard",
                "delete_recipe",
            )
        )
        page.request_discard()
        page.request_delete()
        assert not any(box.isVisible() for box in page.findChildren(QMessageBox))
    page.refresh_state()


def test_unknown_model_preserved_on_unrelated_edit(configured_screen: Screen) -> None:
    window, session, _ = configured_screen
    before = window.bridge.application.snapshot()
    assert session.entry is not None
    save_recipe(
        session.entry.path,
        replace(session.entry.recipe, model_id="unknown-model"),
    )
    page = window.recipe_page
    page.reload()
    assert page.model.currentText() == text("unavailable_model", page.language)
    edit(page.metadata["display_name"], "名称")
    assert session.draft.model_id == "unknown-model"
    page.save()
    until(lambda: not page.busy)
    assert page.status.text() == text("saved", page.language) and not session.dirty
    assert load_recipe(session.entry.path).model_id == "unknown-model"
    assert load_recipe(session.entry.path).display_name == "名称"
    assert window.bridge.application.snapshot() == replace(
        before,
        candidate_requires_preparation=True,
        start_blocker=StartBlocker.RECIPE_STALE,
    )


@pytest.mark.parametrize("decision", ["save", "discard", "cancel"])
def test_actual_dirty_dialog(
    configured_screen: Screen, decision: DirtyDecision
) -> None:
    window, session, _ = configured_screen
    page = window.recipe_page
    assert session.entry is not None
    original = session.entry
    edit(page.metadata["display_name"], "未保存")
    page.buttons["reload"].click()
    dialog = page.findChildren(QMessageBox)[-1]
    caption = text("save" if decision == "save" else decision, page.language)
    next(b for b in dialog.buttons() if b.text() == caption).click()
    until(lambda: not page.busy)
    assert not any(d.isVisible() for d in page.findChildren(QMessageBox))
    assert session.dirty == (decision == "cancel")
    assert page.buttons["save"].isEnabled() == (decision == "cancel")
    assert load_recipe(original.path).display_name == (
        "未保存" if decision == "save" else original.recipe.display_name
    )


@pytest.mark.parametrize("explicit", [False, True])
def test_single_model_and_unrelated_edit_preserve_model_semantics(
    configured_screen: Screen, explicit: bool
) -> None:
    window, session, _ = configured_screen
    before = window.bridge.application.snapshot()
    assert session.entry is not None
    session.registry = ModelRegistry((session.registry.get("general"),))
    baseline = replace(
        session.entry.recipe,
        model_id="general" if explicit else None,
    )
    save_recipe(session.entry.path, baseline)
    page = window.recipe_page
    page.reload()
    assert page.model.count() == 2 and page.model.isEnabled()
    if explicit:
        assert (
            page.model.currentText()
            == f"{session.registry.models[0].display_name} · {session.registry.models[0].expected_sha256[:8]}"
        )
    else:
        assert page.model.currentText() == text("unavailable_model", page.language)
    edit(page.metadata["product_code"], "new-code")
    page.save()
    until(lambda: not page.busy)
    assert load_recipe(session.entry.path) == replace(baseline, product_code="new-code")
    assert page.status.text() == text("saved", page.language)
    assert window.bridge.application.snapshot() == replace(
        before,
        candidate_requires_preparation=True,
        start_blocker=StartBlocker.RECIPE_STALE,
    )


def test_save_failure_keeps_draft_file_and_application(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    assert session.entry is not None
    original = session.entry.path.read_bytes()
    before = window.bridge.application.snapshot()

    def fail(revision: int | None = None) -> None:
        raise ConfigurationIOError("Recipe file is read-only")

    monkeypatch.setattr(session, "save", fail)
    page = window.recipe_page
    edit(page.metadata["display_name"], "Keep draft")
    save_button = page.buttons["save"]
    assert save_button.isEnabled()
    save_button.click()
    assert not save_button.isEnabled()
    until(lambda: not page.busy)
    assert page.status.text() == text("recipe_save_error", page.language)
    assert "read-only" in page.status.toolTip() and session.dirty and not page.busy
    assert save_button.isEnabled()
    assert session.entry.path.read_bytes() == original
    assert window.bridge.application.snapshot() == before


def test_dirty_save_switch_leaves_production_selection_unchanged(
    configured_screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session, _ = configured_screen
    assert session.entry is not None
    original = session.entry
    page = window.recipe_page
    before = window.bridge.application.snapshot()

    def forbidden(_session: object, _saved: object) -> PreparedConfiguration:
        pytest.fail("Dirty Save must not prepare")

    def save(callback: Callable[[DirtyDecision], None]) -> None:
        callback("save")

    monkeypatch.setattr(type(session), "prepare_saved", forbidden)
    monkeypatch.setattr(page, "confirm_dirty", save)
    edit(page.metadata["display_name"], "Persisted")
    target = next(
        i
        for i, e in enumerate(session.catalog.discover().entries)
        if e.path != original.path
    )
    page.recipes.activated.emit(target)
    until(lambda: not page.busy)
    assert session.entry is not None and session.entry.path != original.path
    assert not page.buttons["save"].isEnabled()
    assert load_recipe(original.path).display_name == "Persisted"
    assert page.status.text() != text("recipe_prepare_error", page.language)
    assert window.bridge.application.snapshot() == replace(
        before,
        candidate_requires_preparation=True,
        start_blocker=StartBlocker.RECIPE_STALE,
    )
