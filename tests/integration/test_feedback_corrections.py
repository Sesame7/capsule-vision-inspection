"""Feedback regressions using isolated files and controlled engines."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.support.application import WAIT, ControlledEngine
from tests.support.qt import close_window, ensure_test_fonts, until
from tests.support.recipe_ui import Screen, edit, select_production_recipe
from tests.support.recipe_ui import camera_screen as camera_screen
from tests.support.recipe_ui import configured_screen as configured_screen
from tests.support.startup import authenticated_startup, saved_data

from capsule_vision.application import (
    ApplicationError,
    ApplicationState,
    ProductionCounters,
    StartBlocker,
)
from capsule_vision.application.editing import VisionSaveResult
from capsule_vision.application.folder_replay import FolderSourceError
from capsule_vision.configuration import (
    CameraFolder,
    CameraSources,
    ConfigurationIOError,
    ConfigurationPublication,
    RecipeDefinition,
    load_camera_sources,
    save_camera_sources,
    save_recipe,
)
from capsule_vision.configuration.drafts import CameraSourceDraft
from capsule_vision.inspection import CameraId
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui import bootstrap
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.main_window import MainWindow
from capsule_vision.ui.vision_page import VisionPage


@pytest.fixture(autouse=True)
def screen_fonts(qapp: QApplication) -> None:
    # Match existing screenshot fixtures; offscreen Qt has no native font discovery.
    ensure_test_fonts()


def show(window: MainWindow, language: Language) -> None:
    window.set_language(language)
    window.resize(1080, 1920) if language == "zh" else window.resize(1920, 1080)
    window.show()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_folder_warning_survives_preparation_and_source_save_until_start(
    qapp: QApplication, tmp_path: Path, language: Language
) -> None:
    data = saved_data(tmp_path)
    missing = str(tmp_path / "unavailable-images")
    save_camera_sources(
        data.sources,
        CameraSources(
            tuple(CameraFolder(CameraId(f"CAM{i}"), missing) for i in range(1, 7))
        ),
    )
    engine = ControlledEngine()
    startup = authenticated_startup(data, engine_factory=lambda _: engine)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    show(window, language)
    try:
        window.navigate(1)
        select_production_recipe(window)
        until(lambda: not window.recipe_page.busy)
        assert text("startup_source_unavailable", language) in window.event_label.text()
        assert missing in window.event_label.toolTip()
        assert missing in window.recipe_page.status.toolTip()
        assert (
            text("startup_source_unavailable", language)
            not in window.recipe_page.status.text()
        )
        assert not engine.calls
        assert startup.application.snapshot().state is ApplicationState.READY
        assert startup.application.snapshot().counters == ProductionCounters()
        QApplication.processEvents()

        window.navigate(4)
        workspace = window.vision_workspace
        assert workspace is not None
        until(lambda: not window.recipe_page.busy)
        for card in workspace.camera_cards.values():
            card.click()
            until(lambda: not window.recipe_page.busy)
            workspace.folder.setText(str(tmp_path / "frames"))
            workspace.source_edited(str(tmp_path / "frames"))
            workspace.refresh_frame()
            until(lambda: not window.recipe_page.busy)
        # A single reference or a path edit is not proof that all saved sources work.
        assert missing in window.event_label.toolTip()
        workspace.save_setup()
        until(lambda: not window.recipe_page.busy)
        assert missing in window.recipe_page.status.toolTip()
        assert startup.application.snapshot().candidate_requires_preparation
        select_production_recipe(window)
        until(lambda: not window.recipe_page.busy)
        assert not startup.application.snapshot().candidate_requires_preparation
        assert missing in window.event_label.accessibleDescription()
        assert startup.application.snapshot().state is ApplicationState.READY
        assert startup.application.snapshot().active is None and not engine.calls
    finally:
        if startup.editor is not None:
            startup.editor.machine_editor.discard()
            if startup.editor.camera_sources is not None:
                startup.editor.camera_sources.discard()
        close_window(window)
        delivery.detach()


def test_successful_start_clears_source_warning_but_not_manifest_recovery(
    qapp: QApplication, tmp_path: Path
) -> None:
    data = saved_data(tmp_path)
    preferences = json.loads(data.preferences.read_text(encoding="utf-8"))
    preferences["language"] = "invalid"
    data.preferences.write_text(json.dumps(preferences), encoding="utf-8")
    original = data.preferences.read_bytes()
    images = {p: p.read_bytes() for p in (tmp_path / "frames").glob("*.png")}
    for path in images:
        path.unlink()
    engine = ControlledEngine()
    engine.release_warm.set()
    engine.release_active.set()
    startup = authenticated_startup(data, engine_factory=lambda _: engine)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    window.show()
    try:
        select_production_recipe(window)
        until(lambda: not window.recipe_page.busy)
        source_caption = text("startup_source_unavailable", window.language)
        assert source_caption in window.recipe_page.status.text()
        with pytest.raises(ApplicationError) as failure:
            startup.application.start().result(WAIT)
        assert (
            isinstance(failure.value.__cause__, FolderSourceError) and not engine.calls
        )
        for path, contents in images.items():
            path.write_bytes(contents)
        window.bridge.start()
        until(lambda: window.snapshot.state is ApplicationState.RUNNING)
        assert source_caption not in window.recipe_page.status.text()
        assert (
            text("startup_language", window.language)
            in window.recipe_page.status.text()
        )
        assert text("preferences_error", "zh") in window.event_label.text()
        assert "invalid language" in window.event_label.toolTip()
        assert data.preferences.read_bytes() == original
        assert engine.calls
    finally:
        close_window(window)
        delivery.detach()
    assert engine.closed


@pytest.mark.parametrize("language", ["zh", "en"])
def test_invalid_language_apply_preserves_both_outcomes_and_recovery(
    qapp: QApplication, tmp_path: Path, language: Language
) -> None:
    data = saved_data(tmp_path)
    preferences = json.loads(data.preferences.read_text(encoding="utf-8"))
    preferences["language"] = "invalid"
    data.preferences.write_text(json.dumps(preferences), encoding="utf-8")
    original = data.preferences.read_bytes()
    save_recipe(
        data.recipes / "second.json",
        RecipeDefinition("second", "Second", model_id="general"),
    )
    startup = authenticated_startup(data)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    show(window, language)
    window.resize(1920, 1080) if language == "zh" else window.resize(1080, 1920)

    def assert_preferences_feedback(current_language: Language) -> None:
        QApplication.processEvents()
        expected = text("preferences_error", current_language)
        label = window.event_label
        full = label.accessibleName()
        visible = label.text()
        # The single row may elide; recovery text must remain fully accessible.
        assert full.startswith(expected)
        assert label.toolTip().splitlines()[0] == full
        assert visible and "\n" not in visible and not label.wordWrap()
        assert visible == full or (
            visible.endswith("…") and full.startswith(visible.removesuffix("…"))
        )
        assert label.fontMetrics().horizontalAdvance(visible) <= label.width()

    try:
        window.navigate(1)
        window.recipe_page.recipes.activated.emit(
            window.recipe_page.recipes.findText("Second")
        )
        select_production_recipe(window)
        until(lambda: not window.recipe_page.busy)
        snapshot = startup.application.snapshot()
        assert (
            snapshot.candidate is not None and snapshot.candidate.recipe_id == "second"
        )
        assert snapshot.active is None and snapshot.state is ApplicationState.READY
        assert snapshot.counters == ProductionCounters() and not snapshot.runtime_owned
        assert text("startup_language", language) in window.recipe_page.status.text()
        assert text("startup_language", language) in window.recipe_page.status.text()
        assert_preferences_feedback(language)
        assert "app.json" in window.event_label.toolTip()
        assert "Repair app.json externally and restart" in window.event_label.toolTip()
        assert "invalid language" in window.event_label.toolTip()
        assert data.preferences.read_bytes() == original
        finished: list[str] = []
        window.bridge.command_finished.connect(finished.append)
        window.bridge.stop()  # An unrelated successful command cannot repair the manifest.
        until(lambda: "stop" in finished)
        assert_preferences_feedback(language)
        QApplication.processEvents()
        other: Language = "en" if language == "zh" else "zh"
        window.set_language(other)
        assert_preferences_feedback(other)
        assert data.preferences.read_bytes() == original
    finally:
        close_window(window)
        delivery.detach()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_recipe_summaries_keep_full_diagnostics_and_failure_semantics(
    configured_screen: Screen,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
) -> None:
    window, session, runtimes = configured_screen
    show(window, language)
    window.navigate(1)
    page = window.recipe_page
    assert session.entry is not None
    original = session.entry.path.read_bytes()
    snapshot = window.bridge.application.snapshot()
    edit(page.metadata["display_name"], "")
    page.save()
    until(lambda: not page.busy)
    assert page.status.text() == text("recipe_validation_error", language)
    assert "display_name" in page.status.toolTip()
    assert session.dirty and session.entry.path.read_bytes() == original
    assert window.bridge.application.snapshot() == snapshot
    if language == "zh":
        QApplication.processEvents()
    session.discard()
    page.reload()
    assert not page.status.toolTip()

    detail = f"Save {session.entry.path}: [WinError 5] Access is denied"

    def fail_save(revision: int | None = None) -> None:
        raise ConfigurationIOError(detail)

    with monkeypatch.context() as patch:
        patch.setattr(session, "save", fail_save)
        edit(page.metadata["display_name"], "Unsaved")
        page.save()
        until(lambda: not page.busy)
    assert page.status.text() == text("recipe_save_error", language)
    assert page.status.toolTip() == detail and detail not in page.status.text()
    assert page.status.accessibleDescription() == detail
    assert session.dirty and session.entry.path.read_bytes() == original
    assert window.bridge.application.snapshot() == snapshot
    session.discard()
    page.reload()

    artifact = Path(session.registry.get("general").model_path)
    contents = artifact.read_bytes()
    try:
        artifact.write_bytes(b"mismatched isolated fake model")
        page.save()
        select_production_recipe(window)
        until(lambda: not page.busy)
        feedback = window.production_recipes.feedback
        assert feedback is not None and feedback[0] == "recipe_prepare_error"
        assert str(artifact) in feedback[1]
        assert "SHA-256" in feedback[1] and "observed" in feedback[1]
        assert window.bridge.application.snapshot() == replace(
            snapshot,
            state=ApplicationState.UNCONFIGURED,
            candidate_requires_preparation=True,
            start_blocker=StartBlocker.SETUP,
        )
        assert not runtimes
        QApplication.processEvents()
    finally:
        artifact.write_bytes(contents)
    page.save()
    until(lambda: not page.busy)
    assert page.status.text() == text("saved", language)
    assert not page.status.toolTip()


def test_preferences_retry_clears_its_own_error_without_clearing_recipe_error(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = saved_data(tmp_path)
    startup = authenticated_startup(data)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        original = data.preferences.read_bytes()
        detail = f"Save {data.preferences}: [WinError 5] Access is denied"

        def fail(*_args: object) -> None:
            raise ConfigurationIOError(detail)

        with monkeypatch.context() as patch:
            patch.setattr(bootstrap, "save_preferences", fail)
            window.set_language("zh")
        assert text("preferences_error", "zh") in window.event_label.toolTip()
        assert detail in window.event_label.toolTip()
        assert data.preferences.read_bytes() == original
        window.set_language("en")
        assert not window.event_label.text() and not window.event_label.toolTip()
        window.navigate(1)
        window.bridge.command_failed.emit("recipe", ValueError("isolated command"))
        with monkeypatch.context() as patch:
            patch.setattr(bootstrap, "save_preferences", fail)
            window.set_language("zh")
        assert detail in window.event_label.toolTip()
        window.set_language("en")
        assert text("recipe", "en") in window.event_label.text()
        assert "ValueError" in window.event_label.toolTip()
        window.bridge.command_finished.emit("recipe")
        assert not window.event_label.text()
    finally:
        close_window(window)
        delivery.detach()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_vision_folder_unavailability_does_not_block_save_or_apply(
    configured_screen: Screen, tmp_path: Path, language: Language
) -> None:
    window, session, _ = configured_screen
    folder = str(tmp_path / ("unavailable-folder-" * 6))
    sources = CameraSources(
        tuple(CameraFolder(c, folder) for c in session.machine.layout.camera_ids)
    )
    path = tmp_path / "camera_sources.json"
    save_camera_sources(path, sources)
    session.camera_sources = CameraSourceDraft(sources, path)
    snapshot = window.bridge.application.snapshot()
    show(window, language)
    window.navigate(4)
    until(lambda: not window.recipe_page.busy)
    workspace = window.vision_workspace
    assert workspace is not None and workspace.frame is None
    assert window.event_label.accessibleName() == text(
        "folder_reference_error", language
    )
    assert folder in window.event_label.toolTip()
    workspace.loop.click()
    assert workspace.buttons["save"].isEnabled()
    workspace.buttons["save"].click()
    until(lambda: not window.recipe_page.busy)
    assert not window.event_label.text()
    assert workspace.status.accessibleName() == text("saved", language)
    assert not workspace.status.toolTip()
    assert workspace.status.text() == "" and workspace.status.pixmap() is not None
    assert load_camera_sources(path) == replace(sources, loop=not sources.loop)
    assert window.bridge.application.snapshot() == snapshot
    workspace.refresh_frame()
    until(lambda: not window.recipe_page.busy)
    assert window.event_label.accessibleName() == text(
        "folder_reference_error", language
    )
    assert (
        folder in window.event_label.toolTip()
        and folder not in window.event_label.text()
    )
    assert workspace.frame is None and not workspace.vision_dirty
    QApplication.processEvents()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_vision_save_and_partial_save_keep_diagnostics_and_clear_after_retry(
    camera_screen: tuple[MainWindow, VisionPage, ControlledEngine],
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
) -> None:
    window, workspace, _ = camera_screen
    show(window, language)
    sources = workspace.sources
    assert sources is not None
    candidate = window.bridge.application.snapshot().candidate
    geometry = workspace.draft.definition
    workspace.coordinates["X"].setText("99999")
    workspace.apply_geometry()
    assert workspace.draft.definition == geometry
    assert window.event_label.accessibleName() == text("roi_geometry_error", language)
    assert "rejected" in window.event_label.toolTip()
    if language == "en":
        QApplication.processEvents()
    rect = geometry.layout.cameras[0].slots[0].rect
    workspace.operation(lambda: workspace.set_rect(replace(rect, width=rect.width - 1)))
    assert not window.event_label.text() and not window.event_label.toolTip()
    workspace.loop.click()
    assert workspace.draft.dirty and sources.dirty
    details = f"Write {sources.path}: [WinError 5] Access is denied"

    def fail(
        *, publish: Callable[[ConfigurationPublication], None] | None = None
    ) -> None:
        raise ConfigurationIOError(details)

    with monkeypatch.context() as patch:
        patch.setattr(workspace.draft, "save", fail)
        workspace.buttons["save"].click()
        until(lambda: not window.recipe_page.busy)
    assert workspace.draft.dirty and not sources.dirty
    assert window.event_label.accessibleName() == text(
        "vision_sources_only_saved", language
    )
    assert (
        window.event_label.toolTip()
        == f"{text('vision_sources_only_saved', language)}\nMachineLayout: ConfigurationIOError: {details}"
    )
    workspace.channel.activated.emit(1)
    assert workspace.selected_index == 1
    window.set_theme("light")
    other = "en" if language == "zh" else "zh"
    window.set_language(other)
    assert window.event_label.accessibleName() == text(
        "vision_sources_only_saved", other
    )
    assert details in window.event_label.accessibleDescription()
    window.set_language(language)
    workspace.loop.click()
    with monkeypatch.context() as patch:
        patch.setattr(sources, "save", fail)
        workspace.buttons["save"].click()
        until(lambda: not window.recipe_page.busy)
    assert not workspace.draft.dirty and sources.dirty
    assert window.event_label.accessibleName() == text("source_partial_save", language)
    assert (
        window.event_label.toolTip()
        == f"{text('source_partial_save', language)}\nCameraSources: ConfigurationIOError: {details}"
    )
    assert window.bridge.application.snapshot().candidate == candidate
    assert workspace.buttons["save"].isEnabled()
    workspace.buttons["save"].click()
    until(lambda: not window.recipe_page.busy)
    assert not workspace.buttons["save"].isEnabled()
    assert not window.event_label.text() and not window.event_label.toolTip()


def test_vision_partial_save_retranslates_saved_part_of_failure(
    camera_screen: tuple[MainWindow, VisionPage, ControlledEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, workspace, _ = camera_screen
    show(window, "en")
    failure = "CameraSources: write confirmation interrupted"
    result = VisionSaveResult(
        True, False, (failure,), unconfirmed=frozenset(("CameraSources",))
    )

    def save_vision(*_args: object) -> VisionSaveResult:
        return result

    monkeypatch.setattr(workspace.session, "save_vision", save_vision)
    workspace.loop.click()
    assert workspace.buttons["save"].isEnabled()
    workspace.buttons["save"].click()
    until(
        lambda: (
            window.event_label.accessibleName()
            == text("configuration_confirmation_incomplete", "en")
        )
    )
    languages: tuple[Language, ...] = (
        "zh-TW",
        "pt-PT",
        "sr-Latn",
        "az-Latn",
        "bn",
        "si",
        "sw",
        "ti",
        "en",
    )
    draft = workspace.draft.definition
    for language in languages:
        window.set_language(language)
        expected = "\n".join(
            (
                text("configuration_confirmation_incomplete", language),
                f"{text('saved', language)}: {text('records_layout', language)}",
                failure,
            )
        )
        assert window.event_label.toolTip() == expected
        assert workspace.status.accessibleDescription() == expected
        assert workspace.draft.definition == draft
