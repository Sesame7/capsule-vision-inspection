"""Offscreen shell tests, actual application commands and controlled session Futures."""

from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from threading import Event, Thread, get_ident
from unittest.mock import Mock, patch

import numpy as np
import pytest
from numpy.typing import NDArray
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QWidget,
)
from tests.support.application import WAIT, FakeSession, close, prepared, production
from tests.support.business import channel, mixed_result
from tests.support.production import source_frame
from tests.support.qt import VISUAL_LANGUAGES, close_window, ensure_test_fonts, until
from tests.support.qt import screen as screen

from capsule_vision.application import (
    ApplicationState,
    ApplicationStateError,
    ConfigurationIdentity,
    ModelPreparationRequest,
    ModelPreparationResult,
    ModelPreparationSnapshot,
    ProductionApplicationSnapshot,
    ProductionCounters,
    StartBlocker,
)
from capsule_vision.application.model_preparation import ModelPreparation
from capsule_vision.application.models import SelectedRecipe
from capsule_vision.application.source_control import (
    SourceControlSnapshot,
    SourceControlState,
)
from capsule_vision.configuration import load_recipe
from capsule_vision.display import DisplayFrame, LatestDisplayFrameStore
from capsule_vision.inference import ImageResult
from capsule_vision.inspection import CameraId, CycleId
from capsule_vision.inspection.production import (
    Assessment,
    FindingSource,
    OccupancyResult,
    OccupancyState,
    ProductJudgment,
    Reason,
    TechnicalStatus,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui.batch_dialog import BatchDialog
from capsule_vision.ui.camera_card import CameraCard
from capsule_vision.ui.main_window import MainWindow, PlayerButton
from capsule_vision.ui.production_bridge import QtProductionBridge
from capsule_vision.ui.production_presentation import Indicator
from capsule_vision.ui.style import (
    Style,
    camera_icon,
    indicator_icon,
    production_icon,
)


def test_snapshot_and_pixels_present_cards_once_per_refresh(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    calls: list[CameraId] = []
    original = CameraCard.present

    def present(
        card: CameraCard,
        frame: DisplayFrame | None,
        snapshot: ProductionApplicationSnapshot,
        language: Language,
    ) -> None:
        calls.append(card.camera_layout.camera_id)
        original(card, frame, snapshot, language)

    monkeypatch.setattr(CameraCard, "present", present)
    app = window.bridge.application
    receipt = app.begin_cycle(CycleId(1))
    session.cycles[-1].accepted.set_result(None)
    session.cycles[-1].result.set_result(production())
    assert receipt.result.done()
    for camera in window.bridge.frames.cameras:
        window.bridge.frames.publish(source_frame(camera), generation=1)
    window.bridge.refresh()
    assert calls == list(window.bridge.frames.cameras)
    assert all(
        card.result
        and card.result.frame_id == source_frame(card.camera_layout.camera_id).id
        for card in window.cards
    )
    assert window.snapshot.counters.cycles_completed == 1
    calls.clear()
    window.bridge.refresh()
    assert not calls  # Unchanged observation does no card work.
    styles: list[QWidget] = []
    apply_style = QWidget.setStyleSheet

    def stylesheet(widget: QWidget, value: str) -> None:
        styles.append(widget)
        apply_style(widget, value)

    monkeypatch.setattr(QWidget, "setStyleSheet", stylesheet)
    for card, frame in zip(
        window.cards, window.bridge.frames.snapshot().frames, strict=True
    ):
        card.present(frame, window.snapshot, window.language)
    assert not styles  # Identical live status must not repolish any card/button.


@pytest.mark.parametrize("pixels_first", [True, False])
def test_hidden_cards_resume_one_complete_observation_and_keep_accounting(
    screen: tuple[MainWindow, FakeSession], pixels_first: bool
) -> None:
    window, session = screen
    bridge = window.bridge
    session.ready.set_result(None)
    bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    window.navigate(2)
    cards = window.cards
    assert all(not card.isVisible() for card in cards)

    def publish(number: int) -> None:
        for camera in bridge.frames.cameras:
            frame = source_frame(camera, number)
            frame = replace(frame, image=np.full_like(frame.image, (0, 0, number)))
            assert bridge.frames.publish(frame, generation=window.snapshot.generation)

    def complete(number: int) -> None:
        receipt = bridge.application.begin_cycle(CycleId(number))
        session.cycles[-1].accepted.set_result(None)
        session.cycles[-1].result.set_result(production(number))
        assert receipt.result.done()
        bridge.refresh()

    for cycle in (1, 2):
        publish(cycle)
        complete(cycle)
    publish(3)
    if pixels_first:
        bridge.refresh()
        publish(4)
        complete(3)  # This observation delivers result 3 alongside pixels 4.
    else:
        complete(3)
        complete(4)
    window.set_theme("light")
    window.set_language("en")
    assert all(card.viewport.conversions == 0 for card in cards)
    assert window.snapshot.counters == bridge.application.snapshot().counters
    assert window.snapshot.counters.cycles_completed == (3 if pixels_first else 4)
    window.navigate(0)
    for card in cards:
        assert card.viewport.conversions == 1
        assert card.viewport.image.pixelColor(0, 0) == QColor(3, 0, 0)
        assert (
            card.result
            and card.result.frame_id == source_frame(card.camera_layout.camera_id, 3).id
        )
        assert card.viewport.toolTip().endswith("· #3 · 7")
    if pixels_first:
        complete(4)
    else:
        publish(4)
        bridge.refresh()
    assert all(
        card.result
        and card.result.frame_id is not None
        and card.result.frame_id.cycle_id == 4
        and card.viewport.conversions == 2
        and card.viewport.image.pixelColor(0, 0) == QColor(4, 0, 0)
        for card in cards
    )
    assert window.snapshot.counters == bridge.application.snapshot().counters
    assert window.snapshot.counters.cycles_completed == 4


def test_reentry_samples_a_complete_cycle_that_arrived_between_polls(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    bridge = window.bridge
    session.ready.set_result(None)
    bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    window.navigate(2)
    for number in (1, 2):
        receipt = bridge.application.begin_cycle(CycleId(number))
        session.cycles[-1].accepted.set_result(None)
        for camera in bridge.frames.cameras:
            assert bridge.frames.publish(
                source_frame(camera, number), generation=window.snapshot.generation
            )
        session.cycles[-1].result.set_result(production(number))
        assert receipt.result.done()
        if number == 1:
            bridge.refresh()
    assert window.snapshot.counters.cycles_completed == 1
    assert bridge.application.snapshot().counters.cycles_completed == 2
    window.navigate(0)
    assert window.snapshot.counters.cycles_completed == 2
    for card in window.cards:
        assert card.viewport.conversions == 1
        assert (
            card.result
            and card.result.frame_id == source_frame(card.camera_layout.camera_id, 2).id
        )


@pytest.mark.parametrize(
    "boundary", ["generation", "source", "shape", "sequence", "missing"]
)
def test_hidden_card_drops_incompatible_evidence(
    screen: tuple[MainWindow, FakeSession], boundary: str
) -> None:
    window, _ = screen
    card = window.cards[0]
    first = source_frame(card.camera_layout.camera_id)
    displayed = DisplayFrame(first.id, 1, 0.0, 1, first.image, "first source")
    snapshot = replace(
        window.snapshot,
        state=ApplicationState.RUNNING,
        generation=1,
        latest_production_result=production(),
    )
    card.present(displayed, snapshot, "en")
    assert card.result is not None
    conversions = card.viewport.conversions
    card.hide()
    newer = replace(
        displayed, revision=2, frame_id=replace(first.id, cycle_id=CycleId(2))
    )
    if boundary == "generation":
        snapshot = replace(snapshot, generation=2)
    elif boundary == "source":
        newer = replace(newer, source_key="different source")
    elif boundary == "shape":
        newer = replace(newer, image=first.image[:10])
    elif boundary == "sequence":
        newer = replace(
            newer, frame_id=replace(first.id, sequence=first.id.sequence + 1)
        )
    card.present(None if boundary == "missing" else newer, snapshot, "en")
    assert card.viewport.conversions == conversions
    card.show()
    assert card.result is None
    assert card.viewport.image.isNull() is (boundary in ("generation", "missing"))
    assert text("pending", "en") in card.indicators[0].accessibleName()


def test_camera_dpr_change_refreshes_icons_and_retains_pixels(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    card = window.cards[0]
    frame = source_frame(card.camera_layout.camera_id)
    card.present(
        DisplayFrame(frame.id, 1, 0.0, 1, frame.image),
        replace(window.snapshot, generation=1, latest_production_result=production()),
        "en",
    )
    result = card.result
    assert result is not None
    with (
        patch.object(
            card.camera_icon, "setPixmap", wraps=card.camera_icon.setPixmap
        ) as header,
        patch.object(
            card.indicators[0], "setPixmap", wraps=card.indicators[0].setPixmap
        ) as indicator,
    ):
        for scale in (2.0, 1.25, 1.0):
            monkeypatch.setattr(card, "devicePixelRatioF", Mock(return_value=scale))
            QApplication.sendEvent(card, QEvent(QEvent.Type.DevicePixelRatioChange))
            assert header.call_args.args[0].devicePixelRatio() == scale
            expected = indicator_icon(Indicator.OK).pixmap(QSize(24, 24), scale)
            assert (
                indicator.call_args.args[0].devicePixelRatio()
                == expected.devicePixelRatio()
            )
            assert card.viewport.conversions == 1 and card.result is result


class CommandReceiver(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.names: list[str] = []
        self.threads: list[int] = []

    @Slot(str)
    def receive(self, name: str) -> None:
        self.names.append(name)
        self.threads.append(get_ident())


def test_nonblocking_start_polling_commands_and_deferred_close(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    receiver = CommandReceiver()
    window.bridge.command_finished.connect(receiver.receive)
    assert window.buttons["operation"].isEnabled() and window.buttons[
        "operation"
    ].text() == text("replay_start", window.language)
    window.buttons["operation"].click()
    until(session.start_entered.is_set)
    assert window.snapshot.state is ApplicationState.STARTING
    assert (
        window.buttons["stop"].isEnabled()
        and not window.buttons["operation"].isEnabled()
    )
    page = window.pages.widget(0)
    assert page is not None
    assert page.findChildren(QComboBox) == [window.production_recipes.recipes]
    assert not window.production_recipes.recipes.isEnabled()
    tick = Event()
    QTimer.singleShot(0, tick.set)
    until(tick.is_set)
    assert not session.ready.done()  # Qt is alive while startup is held.
    session.ready.set_result(None)
    until(lambda: "start" in receiver.names)
    assert receiver.threads == [get_ident()]
    assert window.snapshot.state is ApplicationState.RUNNING
    assert window.snapshot.counters == ProductionCounters()
    assert window.snapshot.latest_production_result is None
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    session.cycles[0].result.set_result(production(judgment=ProductJudgment.NG))
    assert receipt.result.done()
    until(lambda: window.metrics["channel_ng"][0].text() == "36")
    session.join_gate = Event()
    window.close()
    until(session.join_entered.is_set)
    assert window.isVisible() and not window.bridge.closed
    assert window.snapshot.state is ApplicationState.STOPPING
    assert all(not button.isEnabled() for button in window.buttons.values())
    tick.clear()
    QTimer.singleShot(0, tick.set)
    until(tick.is_set)
    window.close()  # Repeated close does not drop ownership or block.
    session.join_gate.set()
    until(lambda: window.bridge.closed)
    assert not window.isVisible()


def _assert_viewport_color(card: CameraCard, color: QColor) -> None:
    painted = card.viewport.grab().toImage()
    assert not painted.isNull()
    expected = painted.copy()
    expected.fill(color)
    assert painted == expected


def test_frames_show_source_pixels_and_match_channel_results_by_identity(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    frame = source_frame()
    frame.image.setflags(write=True)
    frame.image[:] = (12, 34, 210)
    frame.image.setflags(write=False)
    store = window.bridge.frames
    store.publish(frame, generation=1)
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    # One effective finding and one unassigned finding on the same CAM1 frame.
    from capsule_vision.inference import BoundingRect
    from capsule_vision.inspection.production import (
        ChannelId,
        CheckPolicy,
        FindingAssignment,
        ViMoFinding,
    )
    from capsule_vision.inspection.production.evidence import check_result

    result = production()
    camera = result.cameras[0]
    finding = ViMoFinding(frame.id, 0, "label-0", 12, BoundingRect(2, 2, 3, 4), "fake")
    assigned = (FindingAssignment(finding, ChannelId(1), 12, 1),)
    row = replace(
        camera.channels[0],
        checks=(
            camera.channels[0].checks[0],
            check_result(FindingSource.VIMO, CheckPolicy(), matched=assigned),
        ),
        vimo_findings=assigned,
    )
    result = replace(
        result,
        cameras=(
            replace(
                camera,
                channels=(row, *camera.channels[1:]),
                unassigned_findings=(
                    replace(finding, bounding_rect=BoundingRect(58, 15, 2, 2)),
                ),
            ),
            *result.cameras[1:],
        ),
    )
    session.cycles[0].result.set_result(result)
    assert receipt.result.done()
    until(lambda: window.cards[0].result is not None)
    card = window.cards[0]
    assert card.result is not None and card.result.assigned_findings == assigned
    assert text("ng", window.language) in card.indicators[0].accessibleName()
    card.viewport.setFixedSize(360, 120)  # Exact aspect ratio of the 60×20 source.
    _assert_viewport_color(card, QColor(210, 34, 12))
    # A candidate layout change must not relabel the retained matching result.
    original_layout = card.camera_layout
    card.camera_layout = replace(
        original_layout,
        slots=tuple(
            replace(slot, channel_id=original_layout.slots[5 - i].channel_id)
            for i, slot in enumerate(original_layout.slots)
        ),
    )
    card.present(store.snapshot().frames[0], window.snapshot, window.language)
    assert "通道 1 ·" in card.indicators[0].accessibleName()
    card.camera_layout = original_layout
    original_result = card.result
    assert original_result is not None
    conversions = card.viewport.conversions
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    candidate = window.snapshot.candidate_prepared
    assert candidate is not None
    slot = original_layout.slots[0]
    changed_camera = replace(
        original_layout,
        slots=(
            replace(
                slot,
                rect=replace(slot.rect, x=slot.rect.x + 1, width=slot.rect.width - 1),
            ),
            *original_layout.slots[1:],
        ),
    )
    changed_layout = replace(
        candidate.configuration.layout,
        cameras=(changed_camera, *candidate.configuration.layout.cameras[1:]),
    )
    window.bridge.application.configure(
        replace(
            candidate,
            configuration=replace(candidate.configuration, layout=changed_layout),
        )
    )
    window.bridge.refresh()  # No synthetic Apply event or changed compact identity.
    assert window.snapshot.active == window.snapshot.candidate
    assert window.snapshot.has_pending_configuration
    assert card.camera_layout == changed_camera
    assert card.result is original_result
    assert original_result.layout.slots[0].rect != changed_camera.slots[0].rect
    assert card.viewport.conversions == conversions
    color = card.viewport.image.pixelColor(0, 0)
    assert (color.red(), color.green(), color.blue()) == (210, 34, 12)
    assert window.cards[1].viewport.image.isNull()
    count = card.viewport.conversions
    for _ in range(3):
        window.bridge.refresh()
    assert card.viewport.conversions == count
    store.publish(source_frame(cycle=2), generation=1)
    until(lambda: card.result is None)
    assert card.viewport.conversions == count + 1
    assert all(not button.pixmap().isNull() for button in card.indicators)
    # Correct camera address, independent of arrival ordering.
    store.publish(source_frame(CameraId("CAM6"), cycle=2), generation=1)
    until(lambda: not window.cards[5].viewport.image.isNull())
    assert window.cards[4].viewport.image.isNull()
    assert np.array_equal(frame.image[0, 0], (12, 34, 210))


def test_topology_snapshot_preserves_pixels_published_before_bridge_refresh(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    app, store = window.bridge.application, window.bridge.frames
    candidate = app.snapshot().candidate_prepared
    assert candidate is not None
    smaller = replace(
        candidate.configuration.layout,
        cameras=candidate.configuration.layout.cameras[:5],
    )
    store.reconfigure(smaller.camera_ids)
    window.bridge.timer.stop()
    app.configure(
        replace(
            candidate, configuration=replace(candidate.configuration, layout=smaller)
        )
    )
    started = app.start()
    session.ready.set_result(None)
    until(started.done)
    assert started.exception() is None
    store.publish(source_frame(), generation=app.snapshot().generation)
    window.bridge.refresh()
    assert (
        tuple(card.camera_layout.camera_id for card in window.cards)
        == smaller.camera_ids
    )
    assert not window.cards[0].viewport.image.isNull()
    assert window.cards[0].viewport.conversions == 1
    assert window.snapshot.counters == ProductionCounters()


@pytest.mark.parametrize("same_identity", [False, True])
def test_current_snapshot_clears_pending_when_running_was_not_observed(
    qapp: QApplication, tmp_path: Path, same_identity: bool
) -> None:
    from capsule_vision.application import ProductionApplication

    ensure_test_fonts()
    first = prepared(tmp_path)
    app = ProductionApplication(lambda _p, _g: FakeSession())
    app.configure(first)
    errors: list[BaseException] = []

    def generation() -> None:
        try:
            app.start().result(WAIT)
            app.stop().result(WAIT)
        except BaseException as exc:
            errors.append(exc)

    def finish_generation() -> None:
        thread = Thread(target=generation)
        thread.start()
        until(lambda: not thread.is_alive())
        thread.join(0)
        assert not errors

    window: MainWindow | None = None
    try:
        finish_generation()
        candidate = replace(
            first,
            configuration=replace(
                first.configuration,
                recipe_id=first.configuration.recipe_id if same_identity else "next",
                product_code="changed contents, same display name",
            ),
        )
        app.configure(candidate)
        bridge = QtProductionBridge(
            app, LatestDisplayFrameStore(first.configuration.layout.camera_ids)
        )
        window = MainWindow(bridge)
        window.show()
        bridge.timer.stop()
        QApplication.processEvents()
        # Even a new observer needs no historical choices to explain pending content.
        assert window.identity_label.isVisible()
        assert window.snapshot.active_prepared is first
        assert window.snapshot.candidate_prepared is candidate
        states: list[ApplicationState] = []
        applied: list[object] = []

        def observed(snapshot: ProductionApplicationSnapshot) -> None:
            states.append(snapshot.state)

        bridge.snapshot_changed.connect(observed)
        window.editing.applied.connect(applied.append)
        finish_generation()
        assert (
            window.identity_label.isVisible()
        )  # The bridge has not observed promotion.
        bridge.refresh()
        assert ApplicationState.RUNNING not in states and states == [
            ApplicationState.READY
        ]
        assert (
            window.snapshot.active_prepared
            is window.snapshot.candidate_prepared
            is candidate
        )
        assert not window.identity_label.isVisible() and not applied
        assert window.snapshot.counters == ProductionCounters()
    finally:
        if window is not None:
            close_window(window)
        else:
            close(app)


def test_fault_controls_and_operator_message_redaction(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    session.failure = RuntimeError("secret SDK path C:/private/internal.dll")
    session.finished.set_result(None)
    until(
        lambda: (
            window.snapshot.state is ApplicationState.FAULT
            and not window.snapshot.runtime_owned
        )
    )
    assert window.buttons["secondary"].isEnabled()
    assert window.buttons["secondary"].accessibleName() == text(
        "reset", window.language
    )
    page = window.pages.widget(0)
    assert page is not None
    assert page.findChildren(QComboBox) == [window.production_recipes.recipes]
    assert not window.production_recipes.recipes.isEnabled()
    assert "private" not in window.event_label.text()
    assert "SDK" not in window.event_label.text()
    reset = window.buttons["secondary"]
    window.language_selector.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window.language_selector, Qt.Key.Key_Tab)
    assert reset.hasFocus()
    QTest.keyClick(reset, Qt.Key.Key_Space)
    until(lambda: window.snapshot.state is ApplicationState.READY)
    candidate = window.snapshot.candidate_prepared
    assert candidate is not None
    window.bridge.application.configure(
        replace(
            candidate,
            configuration=replace(
                candidate.configuration, recipe_id="B", display_name="Recipe B"
            ),
        )
    )
    window.bridge.refresh()
    until(lambda: "Recipe B" in window.identity_label.toolTip())
    assert (
        "Recipe A" in window.identity_label.toolTip()
    )  # Last active differs from selected.
    window.bridge.start_batch("batch-X")
    until(lambda: "batch-X" in window.batch_label.text())


def test_reset_follows_model_preparation_cleanup(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    app = window.bridge.application
    candidate = app.snapshot().candidate_prepared
    assert candidate is not None
    settling, release = Event(), Event()

    def fail(owner: ModelPreparation) -> tuple[ModelPreparationResult, OSError]:
        return ModelPreparationResult(owner.request, False, False), OSError(
            "still owned"
        )

    def settle(_owner: ModelPreparation) -> bool:
        settling.set()
        return release.wait(WAIT)

    monkeypatch.setattr(ModelPreparation, "run", fail)
    monkeypatch.setattr(ModelPreparation, "settle", settle)
    reset = window.buttons["secondary"]
    guidance = text("fault_reset_available", window.language)
    try:
        app.prepare_model_cache(
            ModelPreparationRequest(candidate.configuration.model, candidate.model_path)
        )
        until(
            lambda: (
                settling.is_set() and window.snapshot.state is ApplicationState.FAULT
            )
        )
        fault = window.snapshot
        assert not fault.runtime_owned and app.preparation_snapshot().owns_resources
        with pytest.raises(ApplicationStateError, match="ownership"):
            app.reset_fault()
        assert not reset.isEnabled() and not reset.isVisible()
        assert guidance not in window.event_label.toolTip()
        assert guidance not in window.event_label.accessibleDescription()
        slot = window.context_control.geometry()
    finally:
        release.set()

    until(lambda: reset.isEnabled() and reset.isVisible())
    assert not app.preparation_snapshot().owns_resources
    assert app.snapshot() == fault
    assert window.context_control.geometry() == slot
    assert guidance in window.event_label.toolTip()
    assert guidance in window.event_label.accessibleDescription()
    QTest.keyClick(reset, Qt.Key.Key_Space)
    until(lambda: window.snapshot.state is ApplicationState.READY)
    assert app.snapshot().last_issue is None
    assert not reset.isVisible() and guidance not in window.event_label.toolTip()


def test_close_failure_does_not_quit_or_release_unsafe_runtime(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    session.cleanup_safe = False
    window.close()
    until(lambda: window.snapshot.state is ApplicationState.FAULT)
    assert window.isVisible() and not window.bridge.closed
    assert window.snapshot.runtime_owned
    until(lambda: not window.bridge.closing)
    assert window.state_label.text() == text("state_FAULT", window.language)
    assert window.event_label.text() == text("shutdown_error", window.language)
    assert window.snapshot.last_issue is not None
    assert window.snapshot.last_issue.exception_type in window.event_label.toolTip()
    assert (
        text("fault_reset_available", window.language)
        not in window.event_label.toolTip()
    )
    assert not window.buttons["secondary"].isEnabled()
    assert not window.buttons["operation"].isEnabled()
    session.cleanup_safe = True
    window.close()  # Explicit second attempt after safety has been restored.
    until(lambda: window.bridge.closed)


@pytest.mark.parametrize("scenario", ["normal", "ng", "warning", "fault"])
def test_demo_uses_real_application_runtime_and_exits(
    qapp: QApplication,
    tmp_path: Path,
    scenario: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from threading import enumerate as threads
    from typing import cast

    from run_demo import (
        DemoEngine,
        Scenario,
        compose,
        demo_images,
        demo_model_labels,
    )

    from capsule_vision.inspection.production import TechnicalStatus

    warm_entered, warm_release = Event(), Event()
    active_entered, active_release = Event(), Event()
    engines: list[DemoEngine] = []

    class ObservedEngine(DemoEngine):
        def __init__(self, scenario: Scenario, warmup_calls: int, delay: float) -> None:
            super().__init__(scenario, warmup_calls, delay)
            self.observed_calls, self.warmup_count = 0, warmup_calls
            engines.append(self)

        def infer(self, image_bgr: NDArray[np.generic]) -> ImageResult:
            if len(engines) > 1 and self is engines[1]:
                if self.observed_calls == 0:
                    warm_entered.set()
                    assert warm_release.wait(5)
                if self.observed_calls == self.warmup_count:
                    active_entered.set()
                    assert active_release.wait(5)
            self.observed_calls += 1
            return super().infer(image_bgr)

    monkeypatch.setattr("run_demo.DemoEngine", ObservedEngine)
    composition = compose(demo_images(), tmp_path, cast(Scenario, scenario), 0.001)
    bridge: QtProductionBridge | None = None
    window: MainWindow | None = None
    try:
        bridge = QtProductionBridge(
            composition.application, composition.store, poll_ms=10
        )
        window = MainWindow(
            bridge,
            label_reader=demo_model_labels,
            recipe_editor=composition.editor if scenario == "normal" else None,
        )
        window.resize(1920, 1080)
        window.show()
        first = composition.prepared
        second = load_recipe(tmp_path / "recipes" / "demo-B.json")
        next_recipe = composition.editor.prepare(second)
        assert len(composition.editor.registry.models) == 2
        active_a = ConfigurationIdentity.from_prepared(first)
        candidate_b = ConfigurationIdentity.from_prepared(next_recipe)
        bridge.start_batch("LOT-20261009-001")
        qapp.processEvents()
        assert window.snapshot.state is ApplicationState.READY
        assert window.snapshot.candidate == active_a
        assert window.snapshot.active is None
        assert window.snapshot.counters == ProductionCounters()
        assert window.metrics["cycles"][0].text() == "0"
        assert window.metrics["channel_ng"][0].text() == "0"
        assert (
            window.production_recipes.recipes.currentText()
            == first.configuration.display_name
        )
        assert not window.identity_label.isVisible()
        assert window.batch_label.text() == "LOT-20261009-001"
        assert window.batch_caption.text() == text("batch_id", window.language)
        if scenario == "normal":
            settings = composition.editor.draft.capsule
            composition.editor.draft.capsule = replace(
                settings, size=replace(settings.size, enabled=True)
            )
            before = composition.application.snapshot()
            window.navigate(1)
            page = window.recipe_page
            assert page.session is composition.editor
            page.open_preview("size")
            preview = page.preview
            assert preview is not None
            until(lambda: not preview.busy)
            camera = composition.editor.machine.layout.cameras[0]
            assert (
                preview.frame and preview.frame.frame_id.camera_id == camera.camera_id
            )
            assert len(preview.results) == 6 and all(preview.results)
            assert tuple(row.slot.channel_id for row in preview.measurements) == tuple(
                slot.channel_id for slot in camera.slots
            )
            assert composition.application.snapshot() == before
            composition.editor.discard()
            window.navigate(0)
            until(lambda: page.preview is None and window.pages.currentIndex() == 0)
        bridge.start()
        until(
            lambda: (
                window.snapshot.state is ApplicationState.FAULT
                or window.snapshot.counters.cycles_completed > 0
            )
        )
        snapshot = window.snapshot
        assert snapshot.active == snapshot.candidate == active_a
        assert (
            window.production_recipes.recipes.currentText()
            == first.configuration.display_name
        )
        assert not window.identity_label.isVisible()
        if scenario == "fault":
            assert snapshot.state is ApplicationState.FAULT
        else:
            result = snapshot.latest_production_result
            assert result is not None and len(result.channels) == 36
            assert result.assessment.judgment is (
                ProductJudgment.NG
                if scenario == "ng"
                else ProductJudgment.UNKNOWN
                if scenario == "warning"
                else ProductJudgment.OK
            )
            assert result.assessment.technical_status is (
                TechnicalStatus.ERROR
                if scenario == "warning"
                else TechnicalStatus.SUCCESS
            )
        assert len(composition.store.snapshot().frames) == 6
        if scenario != "fault":
            bridge.stop()
            until(lambda: window.snapshot.state is ApplicationState.READY)
            assert not any(t.name.startswith("ProductionSource-") for t in threads())
        if scenario == "normal":
            counters = window.snapshot.counters
            bridge.application.configure(next_recipe)
            bridge.refresh()
            for language in ("zh", "en"):
                window.set_language(language)
                qapp.processEvents()
                assert window.snapshot.state is ApplicationState.READY
                assert window.snapshot.active == active_a
                assert window.snapshot.candidate == candidate_b
                assert composition.application.snapshot().active == active_a
                assert window.snapshot.counters == counters
                assert (
                    window.production_recipes.recipes.currentText()
                    == next_recipe.configuration.display_name
                )
                assert window.identity_label.isVisible()
                assert (
                    window.identity_label.text().startswith(
                        text("active_recipe", language)
                    )
                    and window.production_recipes.recipes.currentText()
                    == next_recipe.configuration.display_name
                )
            bridge.start()
            until(warm_entered.is_set)
            assert window.snapshot.state is ApplicationState.STARTING
            assert composition.application.snapshot().active == active_a
            assert composition.application.snapshot().counters == counters
            warm_release.set()
            until(active_entered.is_set)
            until(lambda: window.snapshot.state is ApplicationState.RUNNING)
            assert window.snapshot.active == window.snapshot.candidate == candidate_b
            assert composition.application.snapshot().active == candidate_b
            for language in ("zh", "en"):
                window.set_language(language)
                qapp.processEvents()
                assert (
                    window.production_recipes.recipes.currentText()
                    == next_recipe.configuration.display_name
                )
                assert not window.identity_label.isVisible()
                assert window.snapshot.counters == replace(
                    counters, cycles_started=counters.cycles_started + 1
                )
            bridge.stop()
            active_release.set()
            until(lambda: window.snapshot.state is ApplicationState.READY)
            assert window.snapshot.active == candidate_b
            assert (
                window.snapshot.counters.cycles_completed
                == counters.cycles_completed + 1
            )
    finally:
        warm_release.set()
        active_release.set()
        composition.editor.discard()
        if window is not None and bridge is not None:
            window.close()
            until(lambda: bridge.closed)
            destroyed = Event()
            window.destroyed.connect(destroyed.set)
            window.deleteLater()
            until(destroyed.is_set)
        else:
            composition.application.close().result(5)
        assert composition.application.join(0)
    assert not any(
        t.name in ("ProductionDemoSource", "CapsulePreview")
        or t.name.startswith(("ProductionSource-", "InferenceWorker"))
        for t in threads()
    )


@pytest.mark.parametrize(
    "state, blocker, action, enabled",
    [
        (ApplicationState.UNCONFIGURED, StartBlocker.SETUP, "start", False),
        (ApplicationState.READY, None, "start", True),
        (ApplicationState.READY, StartBlocker.RECIPE_STALE, "start", False),
        (ApplicationState.STARTING, StartBlocker.LIFECYCLE, "stop", True),
        (ApplicationState.RUNNING, StartBlocker.LIFECYCLE, "stop", True),
        (ApplicationState.STOPPING, StartBlocker.LIFECYCLE, "STOPPING", False),
        (ApplicationState.FAULT, StartBlocker.LIFECYCLE, "reset", True),
        (ApplicationState.CLOSED, StartBlocker.LIFECYCLE, "CLOSED", False),
    ],
)
def test_fixed_player_controls_follow_application_state(
    screen: tuple[MainWindow, FakeSession],
    state: ApplicationState,
    blocker: StartBlocker | None,
    action: str,
    enabled: bool,
) -> None:
    window, _ = screen
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot, state=state, runtime_owned=False, start_blocker=blocker
        )
    )
    target = (
        "secondary"
        if action == "reset"
        else "stop"
        if action in ("stop", "STOPPING")
        else "operation"
    )
    assert window.buttons[target].isEnabled() == enabled
    assert not window.buttons[
        "pause"
    ].isEnabled()  # This fixture has no replay controller.
    assert all(
        window.buttons[key].isVisible() for key in ("operation", "pause", "stop")
    )
    player = tuple(window.buttons[key] for key in ("operation", "pause", "stop"))
    QApplication.processEvents()
    assert len({button.size().toTuple() for button in player}) == 1
    assert player[0].height() == 60
    assert len({button.y() for button in player}) == 1
    assert window.buttons["secondary"].isVisible() == (state is ApplicationState.FAULT)
    assert window.buttons["secondary"].text() == ""
    assert window.buttons["batch"].isEnabled() == (state is ApplicationState.READY)
    assert set(window.metrics) == {
        "cycles",
        "channel_ok",
        "channel_ng",
        "channel_empty",
        "processing",
    }
    if state is ApplicationState.FAULT:
        window.bridge.snapshot_changed.emit(
            replace(window.snapshot, runtime_owned=True)
        )
        assert not window.buttons["secondary"].isEnabled()


@pytest.mark.parametrize(
    "displayed_state", [ApplicationState.RUNNING, ApplicationState.FAULT]
)
def test_stale_operation_does_not_turn_stop_or_reset_into_start(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    displayed_state: ApplicationState,
) -> None:
    window, session = screen
    bridge = window.bridge
    ready = bridge.application.snapshot()
    displayed = replace(
        ready,
        state=displayed_state,
        runtime_owned=False,
        start_blocker=StartBlocker.LIFECYCLE,
    )
    with monkeypatch.context() as sampled:
        sampled.setattr(bridge.application, "snapshot", lambda: displayed)
        bridge.refresh()
    # The next observation is READY while the displayed button still offers Stop/Reset.
    button = window.buttons[
        "stop" if displayed_state is ApplicationState.RUNNING else "secondary"
    ]
    assert button.isEnabled()
    button.click()
    assert bridge.application.snapshot() == window.snapshot == ready
    assert not session.start_entered.is_set()
    assert window.buttons["operation"].isEnabled()


def test_stale_reset_rechecks_model_preparation_ownership(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = screen
    bridge = window.bridge
    app = bridge.application
    fault = replace(
        app.snapshot(),
        state=ApplicationState.FAULT,
        start_blocker=StartBlocker.LIFECYCLE,
    )
    monkeypatch.setattr(app, "snapshot", lambda: fault)
    bridge.refresh()
    reset = window.buttons["secondary"]
    assert reset.isVisible() and reset.isEnabled()

    # The owner observation changes before Qt's next refresh, in the same generation.
    held = replace(app.preparation_snapshot(), owns_resources=True)
    monkeypatch.setattr(app, "preparation_snapshot", lambda: held)
    dispatched: list[str] = []
    monkeypatch.setattr(bridge, "reset", lambda: dispatched.append("reset"))
    reset.click()
    assert not dispatched and not reset.isEnabled() and not reset.isVisible()
    assert (
        text("fault_reset_available", window.language)
        not in window.event_label.toolTip()
    )


@pytest.mark.parametrize(
    "generation_delta, blocker",
    [(0, StartBlocker.PROCESS_APPLYING), (1, None)],
    ids=["eligibility", "generation"],
)
def test_rejected_start_keeps_newer_bridge_delivery(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    generation_delta: int,
    blocker: StartBlocker | None,
) -> None:
    window, _ = screen
    bridge = window.bridge
    displayed = window.snapshot
    click_sample = replace(
        displayed,
        generation=displayed.generation + generation_delta,
        start_blocker=blocker,
    )
    latest = replace(
        click_sample,
        generation=click_sample.generation + generation_delta,
        start_blocker=None,
        batch_id="Current Batch",
    )
    observations = iter((click_sample, latest))
    deliveries: list[ProductionApplicationSnapshot] = []
    starts: list[bool] = []
    bridge.snapshot_changed.connect(deliveries.append)
    start = window.buttons["operation"]
    geometry = start.geometry()
    assert start.isVisible() and start.isEnabled()

    with monkeypatch.context() as sampled:
        sampled.setattr(
            bridge.application, "snapshot", lambda: next(observations, latest)
        )
        sampled.setattr(bridge, "start", lambda: starts.append(True))
        start.click()
        assert not starts
        assert deliveries == [latest]
        assert window.snapshot is bridge.snapshot is latest
        bridge.refresh()
        assert deliveries == [latest] and window.snapshot is latest
        assert start.isEnabled() and start.geometry() == geometry


def test_start_eligibility_does_not_depend_on_hint(
    screen: tuple[MainWindow, FakeSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, session = screen

    def displayed_hint(*_args: object, **_kwargs: object) -> str:
        return "start_vision_dirty"

    monkeypatch.setattr("capsule_vision.ui.main_window.start_hint", displayed_hint)
    assert window.bridge.application.snapshot().start_blocker is None
    window.set_language("en")
    start = window.buttons["operation"]
    assert start.toolTip() == text("start_vision_dirty", "en")
    assert start.isEnabled()
    session.ready.set_result(None)
    start.click()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)


def test_initial_reference_pixels_are_not_production_frames(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    for camera in window.bridge.frames.cameras:
        window.bridge.frames.publish(source_frame(camera), generation=0)
    window.bridge.refresh()
    assert len(window.bridge.frames.snapshot().frames) == 6
    for card in window.cards:
        assert card.viewport.image.isNull()
        assert card.result is None
        assert all(
            text("pending", window.language) in b.accessibleName()
            for b in card.indicators
        )
    assert not window.event_label.text()
    assert window.snapshot.counters == ProductionCounters()
    assert window.snapshot.latest_production_result is None


def test_retained_stop_frames_and_generation_suppression(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    window.bridge.frames.publish(source_frame(), generation=1)
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    session.cycles[0].result.set_result(production(judgment=ProductJudgment.NG))
    until(lambda: receipt.result.done() and window.cards[0].result is not None)
    card = window.cards[0]
    conversions = card.viewport.conversions
    pixels = card.viewport.image.copy()
    counts = window.snapshot.counters
    window.buttons["stop"].click()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    assert not pixels.isNull() and card.viewport.image == pixels
    assert card.result is not None
    assert window.snapshot.counters == counts
    # Immutable snapshot presentation: a new session never reuses old result indicators.
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            state=ApplicationState.STARTING,
            generation=2,
            latest_production_result=None,
        )
    )
    assert card.result is None
    assert all(
        text("pending", window.language) in b.accessibleName() for b in card.indicators
    )
    assert card.viewport.conversions == conversions
    assert (
        card.viewport.image.isNull()
    )  # New runtime work hides prior-generation pixels.
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            state=ApplicationState.RUNNING,
            latest_production_result=production(judgment=ProductJudgment.NG),
        )
    )
    assert (
        card.result is None
    )  # Even an identical cycle/sequence needs the new generation.
    window.bridge.frames.publish(source_frame(), generation=2)
    window.bridge.frames_changed.emit(window.bridge.frames.snapshot())
    assert card.result is not None


def test_active_recipe_name_and_unactivated_replacement(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    assert window.snapshot.active is None
    assert window.production_recipes.recipes.toolTip().startswith(
        f"{text('page_recipe', window.language)}: Recipe A"
    )
    assert not window.identity_label.isVisible()
    assert window.snapshot.counters == ProductionCounters()
    assert window.snapshot.latest_production_result is None
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    assert "Recipe A" in window.identity_label.toolTip()
    assert (
        text("pending_recipe", window.language) not in window.identity_label.toolTip()
    )
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    # Name edits retain recipe ID; don't promote the new display name before Start.
    original = window.snapshot.candidate_prepared
    assert original is not None
    replacement = replace(
        original,
        configuration=replace(original.configuration, display_name="Updated A"),
    )
    window.bridge.application.configure(replacement)
    window.bridge.refresh()
    assert "Recipe A" in window.identity_label.toolTip()
    assert (
        f"{text('pending_recipe', window.language)}: Updated A"
        in window.identity_label.toolTip()
    )
    window.bridge.application.configure(
        replace(
            original,
            configuration=replace(
                original.configuration, recipe_id="B", display_name="Recipe B"
            ),
        )
    )
    window.bridge.refresh()
    until(lambda: "Recipe B" in window.identity_label.toolTip())
    assert "Recipe A" in window.identity_label.toolTip()


@pytest.mark.parametrize(
    "language,theme,size",
    [
        ("zh", "dark", (1080, 1700)),
        ("en", "light", (1920, 1017)),
    ],
)
def test_activated_display_name_uses_application_and_available_header_width(
    screen: tuple[MainWindow, FakeSession],
    tmp_path: Path,
    language: Language,
    theme: str,
    size: tuple[int, int],
) -> None:
    window, session = screen
    name = "阿莫西林胶囊-规格B-灯检方案"
    prepared = window.snapshot.candidate_prepared
    assert prepared is not None
    configured = replace(
        prepared, configuration=replace(prepared.configuration, display_name=name)
    )
    window.bridge.application.configure(configured)
    window.bridge.refresh()
    window.set_language(language)
    window.set_theme("light" if theme == "light" else "dark")
    window.resize(*size)
    window.bridge.start_batch("LOT-20261020-003")
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    QApplication.processEvents()
    assert window.snapshot.active_prepared is configured
    window.grab()
    selector = window.production_recipes.recipes
    assert selector.currentText() == name
    assert name in selector.toolTip()
    assert not window.identity_label.isVisible()
    assert "LOT-20261020-003" in window.batch_label.text()
    assert window.snapshot.counters == ProductionCounters()
    assert window.snapshot.latest_production_result is None
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    next_config = replace(
        configured,
        configuration=replace(
            configured.configuration, display_name="下次启动的新名称"
        ),
    )
    window.bridge.application.configure(next_config)
    window.bridge.refresh()
    QApplication.processEvents()
    assert text("active_recipe", language) in window.identity_label.toolTip()
    assert window.production_recipes.recipes.currentText() == "下次启动的新名称"
    assert "下次启动的新名称" in window.identity_label.toolTip()
    assert window.snapshot.active_prepared is configured
    assert window.snapshot.candidate_prepared is next_config
    assert window.snapshot.counters == ProductionCounters()


@pytest.mark.parametrize(
    "action",
    [
        "enter",
        "set",
        "escape",
        "close",
        "keep_open",
        "confirm_enter",
        "confirm_escape",
        "confirm_close",
    ],
)
def test_batch_dialog_applies_only_submitted_input(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    window, session = screen
    language = "zh" if action == "set" else "ja" if action == "close" else "en"
    window.set_language(language)
    window.bridge.start_batch("batch-X")
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    session.cycles[0].result.set_result(production(judgment=ProductJudgment.NG))
    until(
        lambda: receipt.result.done() and window.snapshot.counters.cycles_completed == 1
    )
    counts = window.snapshot.counters
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    assert window.snapshot.counters == counts
    batch_uuid = window.snapshot.batch_uuid

    handled: list[str] = []

    def dismiss(prompt: QMessageBox) -> int:
        prompt.show()
        safe = prompt.defaultButton()
        assert safe is not None and safe.text() == "Keep Open"
        assert prompt.escapeButton() is safe
        if action == "keep_open":
            safe.click()
        elif action == "confirm_enter":
            QTest.keyClick(prompt, Qt.Key.Key_Return)
        elif action == "confirm_escape":
            QTest.keyClick(prompt, Qt.Key.Key_Escape)
        else:
            prompt.close()
        assert not prompt.isVisible()
        handled.append("confirmation")
        return prompt.result()

    monkeypatch.setattr(QMessageBox, "exec", dismiss)

    def answer(editor: BatchDialog) -> int:
        editor.open()
        current, field, submit, end = {
            "zh": ("当前批号", "批号", "设置批号", "结束批次"),
            "en": ("Current Batch ID", "Batch ID", "Set Batch ID", "End Batch"),
            "ja": ("現在のロット番号", "ロット", "ロット番号を設定", "ロットを終了"),
        }[language]
        assert {w.text() for w in editor.findChildren(QLabel) if w.text()} == {
            current,
            field,
            *(
                text(key, language)
                for key in ("batch_product", "batch_specification", "batch_notes")
            ),
        }
        assert [f.accessibleName() for f in editor.inputs] == [
            text(key, language)
            for key in ("batch_product", "batch_specification", "batch_notes")
        ]
        assert {w.text() for w in editor.findChildren(QPushButton)} == {end, submit}
        assert editor.label.accessibleName() == field and editor.select.isDefault()
        assert editor.secondary.geometry().right() < editor.select.geometry().left()
        if action == "enter":
            editor.label.setText("  ")
            QTest.keyClick(editor.label, Qt.Key.Key_Return)
            assert editor.isVisible() and not editor.select.isEnabled()
        editor.label.setText("batch-Y")
        if action == "enter":
            QTest.keyClick(editor.label, Qt.Key.Key_Return)
        elif action == "set":
            editor.select.click()
        elif action == "escape":
            QTest.keyClick(editor.label, Qt.Key.Key_Escape)
        else:
            if action != "close":
                editor.secondary.click()
                assert editor.isVisible() and editor.action == "select"
                assert editor.label.text() == "batch-Y"
            editor.close()
        assert not editor.isVisible()
        handled.append("editor")
        return editor.result()

    monkeypatch.setattr(BatchDialog, "exec", answer)
    window.buttons["batch"].click()
    window.bridge.refresh()
    assert handled == (
        ["confirmation", "editor"]
        if action.startswith("confirm_") or action == "keep_open"
        else ["editor"]
    )
    if action in {"enter", "set"}:
        assert window.snapshot.counters == ProductionCounters()
        assert window.snapshot.latest_production_result is None
        assert window.snapshot.batch_id == "batch-Y"
        assert all(
            window.metrics[key][0].text() == "0"
            for key in ("cycles", "channel_ok", "channel_ng", "channel_empty")
        )
        assert window.metrics["processing"][0].text() == "--"
    else:
        assert (
            window.snapshot.batch_id == "batch-X"
            and window.snapshot.batch_uuid == batch_uuid
        )
        assert window.snapshot.counters == counts
        assert window.snapshot.latest_production_result is not None


@pytest.mark.parametrize("language", ["zh", "en"])
def test_unbatched_clear_requires_confirmation_and_refreshes_counts(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    language: Language,
) -> None:
    window, session = screen
    window.resize(1080, 900)
    window.set_language(language)
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    session.cycles[0].result.set_result(mixed_result())
    until(
        lambda: receipt.result.done() and window.snapshot.counters.cycles_completed == 1
    )
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    before = window.snapshot
    caption = "清零统计" if language == "zh" else "Clear Statistics"

    def confirm(prompt: QMessageBox) -> int:
        prompt.show()
        assert prompt.windowTitle() == caption
        safe = prompt.defaultButton()
        assert safe is not None and safe.text() == text("cancel", language)
        assert prompt.escapeButton() is safe
        if approved:
            next(
                button for button in prompt.buttons() if button.text() == caption
            ).click()
        else:
            QTest.keyClick(prompt, Qt.Key.Key_Escape)
        return prompt.result()

    def answer(editor: BatchDialog) -> int:
        editor.open()
        assert editor.secondary.text() == caption and not editor.select.isEnabled()
        assert editor.secondary.geometry().right() < editor.select.geometry().left()
        editor.secondary.click()
        if not approved:
            assert editor.isVisible()
            editor.close()
        return editor.result()

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    monkeypatch.setattr(BatchDialog, "exec", answer)
    approved = False
    window.buttons["batch"].click()
    assert window.snapshot == before
    approved = True
    window.buttons["batch"].click()
    assert window.snapshot.batch_id is None and window.snapshot.batch_uuid is None
    assert window.snapshot.counters == ProductionCounters()
    assert window.snapshot.latest_production_result is None
    assert window.metrics["processing"][0].text() == "--"
    assert all(
        window.metrics[k][0].text() == "0"
        for k in ("cycles", "channel_ok", "channel_ng", "channel_empty")
    )


def test_five_metrics_follow_cumulative_business_counts_and_batch(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    window.set_language("en")
    assert window.metrics["processing"][0].text() == "--"
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    for cycle in (1, 2):
        receipt = window.bridge.application.begin_cycle(CycleId(cycle))
        result = mixed_result(cycle)
        if cycle == 2:
            result = replace(result, inspection_started_at=None)
        session.cycles[-1].accepted.set_result(None)
        session.cycles[-1].result.set_result(result)
        until(
            lambda receipt=receipt, cycle=cycle: (
                receipt.result.done()
                and window.snapshot.counters.cycles_completed == cycle
            )
        )
        assert window.metrics["cycles"][0].text() == str(cycle)
        assert window.metrics["channel_ok"][0].text() == str(6 * cycle)
        assert window.metrics["channel_ng"][0].text() == str(12 * cycle)
        assert window.metrics["channel_empty"][0].text() == str(6 * cycle)
        assert window.metrics["processing"][0].text() == (
            "25 ms" if cycle == 1 else "--"
        )
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    counts = window.snapshot.counters
    candidate = window.snapshot.candidate_prepared
    assert candidate is not None
    window.bridge.application.configure(
        replace(
            candidate,
            configuration=replace(
                candidate.configuration, recipe_id="B", display_name="Recipe B"
            ),
        )
    )
    window.bridge.refresh()
    assert window.snapshot.counters == counts
    assert window.metrics["channel_empty"][0].text() == "12"
    window.bridge.start_batch("new-batch")
    window.bridge.refresh()
    assert window.snapshot.counters == ProductionCounters()
    assert all(
        window.metrics[key][0].text() == "0"
        for key in ("cycles", "channel_ok", "channel_ng", "channel_empty")
    )
    assert window.metrics["processing"][0].text() == "--"


def test_ng_is_quiet_but_technical_errors_keep_fixed_status_geometry(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    window.bridge.frames.publish(source_frame(), generation=1)
    QApplication.processEvents()
    grid_geometry = tuple(card.geometry() for card in window.cards)
    strip_height = window.event_frame.height()
    for cycle, status in ((1, TechnicalStatus.SUCCESS), (2, TechnicalStatus.ERROR)):
        receipt = window.bridge.application.begin_cycle(CycleId(cycle))
        session.cycles[-1].accepted.set_result(None)
        session.cycles[-1].result.set_result(
            production(cycle, status, ProductJudgment.NG)
        )
        until(
            lambda receipt=receipt, cycle=cycle: (
                receipt.result.done()
                and window.snapshot.counters.cycles_completed == cycle
            )
        )
        QApplication.processEvents()
        assert window.metrics["channel_ng"][0].text() == str(36 * cycle)
        # This fixture has no matched frame; preserve the channel's identity.
        assert window.cards[0].indicators[0].toolTip().startswith("CAM1 · ")
        if status is TechnicalStatus.SUCCESS:
            assert not window.event_label.text()
        else:
            assert "CAM1" in window.event_label.text()
            assert (
                text("inspection_issue", window.language) in window.event_label.text()
            )
            assert "private" not in window.event_label.text()
        assert window.event_frame.height() == strip_height
        assert tuple(card.geometry() for card in window.cards) == grid_geometry


@pytest.mark.parametrize("language", ["zh", "en"])
def test_long_recipe_and_batch_keep_pending_activation_visible(
    screen: tuple[MainWindow, FakeSession],
    language: Language,
) -> None:
    window, session = screen
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    window.bridge.stop()
    until(lambda: window.snapshot.state is ApplicationState.READY)
    window.set_language(language)
    candidate = window.snapshot.candidate_prepared
    assert candidate is not None
    replacement = replace(
        candidate,
        configuration=replace(
            candidate.configuration, display_name="很长的配方名称 Long Recipe " * 12
        ),
    )
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            batch_id="long-batch-id-" * 12,
            candidate_prepared=replacement,
            selected_recipe=SelectedRecipe(
                replacement.configuration.recipe_id,
                replacement.configuration.display_name,
            ),
        )
    )
    QApplication.processEvents()
    assert window.identity_label.isVisible()
    assert text("active_recipe", language) in window.identity_label.text()
    assert "Long Recipe" in window.identity_label.toolTip()
    assert window.batch_label.toolTip().endswith("long-batch-id-" * 12)
    assert "Recipe A" in window.identity_label.toolTip()
    assert not window.buttons["batch"].text()
    assert window.buttons["operation"].text() == text("replay_start", language)


@pytest.mark.parametrize("failure", [False, True])
def test_empty_technical_error_and_failed_occupancy_remain_visible(
    screen: tuple[MainWindow, FakeSession],
    failure: bool,
) -> None:
    window, _ = screen
    window.bridge.frames.publish(source_frame(), generation=1)
    result = production()
    camera = result.cameras[0]
    first = channel(
        camera.channels[0],
        OccupancyState.EMPTY,
        TechnicalStatus.ERROR,
        ProductJudgment.UNKNOWN,
    )
    if failure:
        first = replace(
            first,
            traditional_skip=None,
            occupancy=OccupancyResult(
                error_code="occupancy.execution_error",
                exception_type="RuntimeError",
                message="C:/private/sdk.dll",
            ),
        )
    camera = replace(camera, channels=(first, *camera.channels[1:]))
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            state=ApplicationState.RUNNING,
            generation=1,
            latest_production_result=replace(
                result, cameras=(camera, *result.cameras[1:])
            ),
        )
    )
    window.bridge.frames_changed.emit(window.bridge.frames.snapshot())
    button = window.cards[0].indicators[0]
    state = Indicator.ERROR if failure else Indicator.EMPTY
    assert not button.pixmap().isNull()
    assert text(state.value, window.language) in button.accessibleName()
    assert Style.warning in button.styleSheet()
    assert button.toolTip() == button.accessibleName()
    assert "CAM1" in button.toolTip()
    assert window.cards[0].result is not None
    assert window.cards[0].result.channels[0].reasons
    assert (
        "private" not in button.toolTip() and "sdk.dll" not in button.accessibleName()
    )


@pytest.mark.parametrize("language", ["zh", "en"])
def test_recipe_summary_candidate_active_and_unconfigured(
    screen: tuple[MainWindow, FakeSession],
    language: Language,
) -> None:
    window, _ = screen
    window.set_language(language)
    baseline = window.snapshot
    a = baseline.candidate_prepared
    assert a is not None
    b = replace(
        a,
        configuration=replace(a.configuration, recipe_id="B", display_name="Recipe B"),
    )
    for active, candidate, name, pending in (
        (None, a, "Recipe A", False),
        (a, a, "Recipe A", False),
        (a, b, "Recipe A", True),
        (a, None, "Recipe A", True),
        (None, None, "--", False),
    ):
        window.bridge.snapshot_changed.emit(
            replace(
                baseline,
                active=ConfigurationIdentity.from_prepared(active) if active else None,
                candidate=ConfigurationIdentity.from_prepared(candidate)
                if candidate
                else None,
                active_prepared=active,
                candidate_prepared=candidate,
                selected_recipe=SelectedRecipe(
                    candidate.configuration.recipe_id,
                    candidate.configuration.display_name,
                )
                if candidate
                else None,
            )
        )
        QApplication.processEvents()
        selector = window.production_recipes.recipes
        assert selector.currentText() == (
            candidate.configuration.display_name if candidate else ""
        )
        assert (
            name in selector.toolTip()
            if active or candidate
            else selector.currentIndex() == -1
        )
        assert selector.accessibleName().startswith(
            text("select_saved_recipe", language)
        )
        assert window.identity_label.isVisible() == pending
        if pending:
            assert window.identity_label.text().startswith(
                text("active_recipe", language)
            ) and selector.currentText() == ("Recipe B" if candidate else "")
        else:
            assert (
                text("pending_recipe", language) not in window.identity_label.toolTip()
            )
    # Presentation snapshots never promote the application's initial candidate.
    assert window.bridge.application.snapshot().active is None
    assert window.bridge.application.snapshot().counters == ProductionCounters()


@pytest.mark.parametrize("language", ["zh", "en"])
def test_specific_error_and_long_source_status_are_single_row(
    screen: tuple[MainWindow, FakeSession], language: Language
) -> None:
    window, _ = screen
    window.set_language(language)
    failure = production(status=TechnicalStatus.ERROR, judgment=ProductJudgment.UNKNOWN)
    cameras = tuple(
        replace(
            camera,
            channels=tuple(
                replace(
                    channel,
                    checks=(
                        channel.checks[0],
                        replace(
                            channel.checks[1],
                            reasons=(
                                Reason(
                                    FindingSource.VIMO,
                                    "execution_error",
                                    exception_type="ValueError",
                                ),
                            ),
                        ),
                    ),
                )
                for channel in camera.channels
            ),
        )
        for camera in failure.cameras
    )
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot, latest_production_result=replace(failure, cameras=cameras)
        )
    )
    QApplication.processEvents()
    assert (
        "CAM1" in window.event_label.text()
        and "ValueError" in window.event_label.text()
    )
    assert text("execution_error", language) in window.event_label.text()
    assert text("technical_note", language) not in window.event_label.text()
    before = tuple(card.geometry() for card in window.cards)
    height = window.event_frame.height()
    assert height <= Style.touch and not window.event_label.wordWrap()
    error = "CAM6: unreadable image at C:/" + "long-folder/" * 30 + "sample.png"
    window.bridge.command_failed.emit("folder_source", ValueError(error))
    QApplication.processEvents()
    assert "CAM6" in window.event_label.text()
    assert "ValueError" in window.event_label.toolTip()
    assert "long-folder" not in window.event_label.toolTip()
    assert window.event_label.accessibleName() == window.event_label.toolTip()
    assert "\n" not in window.event_label.text()
    assert (
        window.event_label.fontMetrics().horizontalAdvance(window.event_label.text())
        <= window.event_label.width()
    )
    assert height == window.event_frame.height()
    assert before == tuple(card.geometry() for card in window.cards)
    window.navigate(1)
    QApplication.processEvents()
    assert window.event_frame.height() == height and not window.event_label.wordWrap()
    assert (
        "CAM6" in window.event_label.text()
    )  # Same short technical evidence on every page.
    window.navigate(0)
    QApplication.processEvents()
    assert height == window.event_frame.height()
    window.bridge.command_finished.emit("start")
    window.bridge.command_failed.emit(
        "start", RuntimeError("private SDK error details")
    )
    assert text("start", language) in window.event_label.text()
    assert "RuntimeError" in window.event_label.text()
    assert "private" not in window.event_label.toolTip()
    assert height == window.event_frame.height()


def test_running_and_disabled_batch_icons_are_distinct(qapp: QApplication) -> None:
    running = production_icon("RUNNING").pixmap(Style.icon, Style.icon).toImage()
    start = production_icon("start").pixmap(Style.icon, Style.icon).toImage()
    assert tuple(
        running.pixelColor(x, y).alpha() > 0
        for x in range(running.width())
        for y in range(running.height())
    ) != tuple(
        start.pixelColor(x, y).alpha() > 0
        for x in range(start.width())
        for y in range(start.height())
    )  # Different shapes, not merely different colors.
    icon = production_icon("batch")
    normal = icon.pixmap(Style.icon, Style.icon, QIcon.Mode.Normal).toImage()
    disabled = icon.pixmap(Style.icon, Style.icon, QIcon.Mode.Disabled).toImage()
    assert disabled != normal
    assert sum(
        disabled.pixelColor(x, y).alpha()
        for x in range(disabled.width())
        for y in range(disabled.height())
    ) < sum(
        normal.pixelColor(x, y).alpha()
        for x in range(normal.width())
        for y in range(normal.height())
    )


@pytest.mark.parametrize("language,size", [("zh", (1080, 1920)), ("en", (1920, 1080))])
def test_concise_lifecycle_text_and_center_identity_fit_summary(
    screen: tuple[MainWindow, FakeSession],
    tmp_path: Path,
    language: Language,
    size: tuple[int, int],
) -> None:
    window, _ = screen
    window.set_language(language)
    window.resize(*size)
    styles: list[str] = []
    for key, state in (
        ("READY", ApplicationState.READY),
        ("STARTING", ApplicationState.STARTING),
        ("RUNNING", ApplicationState.RUNNING),
        ("STOPPING", ApplicationState.STOPPING),
        ("FAULT", ApplicationState.FAULT),
    ):
        window.bridge.snapshot_changed.emit(replace(window.snapshot, state=state))
        QApplication.processEvents()
        label = window.state_label
        assert label.text() == text(
            "READY" if state is ApplicationState.READY else f"state_{key}", language
        )
        assert text(key, language) in label.accessibleName()
        assert not label.toolTip()
        assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
        styles.append(label.styleSheet())
        assert "background:" not in label.styleSheet()
        assert (
            sum(
                not child.pixmap().isNull()
                for child in window.identity_group.findChildren(QLabel)
            )
            == 0
        )
        for widget in (
            label,
            window.identity_group,
            window.batch_group,
            window.operation_group,
        ):
            position = widget.mapTo(window.summary, QPoint())
            assert window.summary.rect().contains(position)
            assert window.summary.rect().contains(
                position + QPoint(widget.width() - 1, widget.height() - 1)
            )
        window.grab()
    assert len(set(styles)) == 5


@pytest.mark.parametrize("language", ["zh", "en"])
def test_quiet_empty_canvas_does_not_misclassify_valid_dark_pixels(
    screen: tuple[MainWindow, FakeSession], language: Language
) -> None:
    window, _ = screen
    window.set_language(language)
    card = window.cards[0]
    card.viewport.setFixedSize(360, 120)
    assert card.viewport.image.isNull()
    assert text("no_display_frame", language) in card.viewport.accessibleName()
    _assert_viewport_color(card, QColor("#0d0f12"))
    # The shared seed is black; publish transfers an independent owned display copy.
    frame = source_frame()
    assert np.count_nonzero(frame.image) == 0
    window.bridge.frames.publish(frame, generation=1)
    window.bridge.snapshot_changed.emit(
        replace(window.snapshot, state=ApplicationState.RUNNING, generation=1)
    )
    window.bridge.frames_changed.emit(window.bridge.frames.snapshot())
    assert not card.viewport.image.isNull()
    assert card.viewport.image.pixelColor(0, 0) == QColor(0, 0, 0)
    assert text("no_display_frame", language) not in card.viewport.accessibleName()
    assert card.result is None
    _assert_viewport_color(card, QColor(0, 0, 0))
    assert text("pending", language) in card.indicators[0].accessibleName()
    assert window.snapshot.counters == ProductionCounters()
    # A new generation suppresses old pixels; lack of evidence alone did not.
    window.bridge.snapshot_changed.emit(
        replace(window.snapshot, state=ApplicationState.STARTING, generation=2)
    )
    assert card.viewport.image.isNull()
    _assert_viewport_color(card, QColor("#0d0f12"))
    assert text("no_display_frame", language) in card.viewport.accessibleName()


def test_production_focus_is_visible_and_keyboard_targets_stay_usable(
    screen: tuple[MainWindow, FakeSession],
) -> None:
    window, _ = screen
    window.activateWindow()
    QApplication.processEvents()
    batch = window.buttons["batch"]
    batch.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert batch.hasFocus()
    assert batch.accessibleName() and batch.toolTip()
    QTest.keyClick(batch, Qt.Key.Key_Tab)
    assert window.buttons["operation"].hasFocus()
    operation = window.buttons["operation"]
    # Read-only status symbols do not introduce 36 redundant keyboard actions.
    assert all(
        not item.focusPolicy() for card in window.cards for item in card.indicators
    )
    window.bridge.snapshot_changed.emit(
        replace(window.snapshot, state=ApplicationState.STOPPING)
    )
    operation = window.buttons["operation"]
    assert not operation.isEnabled() and operation.accessibleName() == operation.text()
    operation.setFocus(Qt.FocusReason.TabFocusReason)
    assert not operation.hasFocus()


def _assert_grid_and_navigation(
    screen: tuple[MainWindow, FakeSession],
    qapp: QApplication,
    size: tuple[int, int],
    columns: int,
    language: Language,
) -> None:
    window, _ = screen
    identities = tuple(id(card) for card in window.cards)
    window.set_language(language)
    window.resize(*size)
    qapp.processEvents()
    assert window.columns == columns and len(window.cards) == 6
    assert window.pages.currentIndex() == 0
    full_caption = text("page_production", language)
    navigation = window.navigation[0]
    assert navigation.accessibleName() == navigation.toolTip() == full_caption
    assert navigation.text() == text("nav_inspect", language)
    for index, card in enumerate(window.cards):
        number = str(card.camera_layout.camera_id).removeprefix("CAM")
        assert card.identity.text() == number
        name = f"{text('camera_number', language).format(number=number)} ({card.camera_layout.camera_id})"
        assert card.identity.toolTip() == card.identity.accessibleName() == name
        assert (
            card.camera_icon.pixmap().toImage()
            == camera_icon().pixmap(Style.icon, Style.icon).toImage()
        )
        assert card.camera_icon.size() == QSize(Style.icon, Style.icon)
        assert card.identity_group.rect().contains(card.camera_icon.geometry())
        assert card.identity_group.rect().contains(card.identity.geometry())
        item = window.grid.itemAtPosition(index // columns, index % columns)
        assert item is not None and item.widget() is card
        assert (
            card.isVisible()
            and card.viewport.width() > 100
            and card.viewport.height() > 100
        )
        parent = card.parentWidget()
        assert parent is not None and parent.rect().contains(card.geometry())
        for button in card.indicators:
            assert card.rect().contains(button.geometry())
    for button in (
        *window.navigation,
        *window.buttons.values(),
    ):
        parent = button.parentWidget()
        assert parent is not None and parent.rect().contains(button.geometry())
        assert (
            button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 15
        )
    window.navigation[2].click()
    assert window.pages.currentIndex() == 2
    assert window.pages.currentWidget() is window.communication
    assert window.communication.write_button.text() == text("comm_write", language)
    window.navigation[0].click()
    window.resize(size[1], size[0])
    qapp.processEvents()
    assert tuple(id(card) for card in window.cards) == identities


def _inspect_and_assert_business_presentation(
    screen: tuple[MainWindow, FakeSession],
    qapp: QApplication,
    tmp_path: Path,
    size: tuple[int, int],
    language: Language,
) -> None:
    from run_demo import demo_images

    from capsule_vision.inspection import Frame

    window, session = screen
    window.set_language(language)
    window.resize(*size)
    session.ready.set_result(None)
    window.bridge.start()
    until(lambda: window.snapshot.state is ApplicationState.RUNNING)
    result = mixed_result()
    # Existing fake pixels, independent owned display copies and matching FrameIds.
    images = demo_images()
    for image in images:
        # Test-specific EMPTY/EMPTY+NG pixels, before Frame ownership transfer.
        for slot in (1, 3):
            image[:, slot * image.shape[1] // 6 : (slot + 1) * image.shape[1] // 6] = 0
    result = replace(
        result,
        cameras=tuple(
            replace(camera, image_shape=(image.shape[0], image.shape[1], 3))
            for camera, image in zip(result.cameras, images, strict=True)
        ),
    )
    for camera, image in zip(result.cameras, images, strict=True):
        assert camera.frame_id is not None
        window.bridge.frames.publish(Frame(camera.frame_id, 0, image), generation=1)
    receipt = window.bridge.application.begin_cycle(CycleId(1))
    session.cycles[0].accepted.set_result(None)
    session.cycles[0].result.set_result(result)
    until(
        lambda: (
            receipt.result.done()
            and all(card.result is not None for card in window.cards)
        )
    )
    assert (
        window.snapshot.counters.channel_ok == 18
    )  # Original judgments, including EMPTY/UNKNOWN.
    assert window.metrics["channel_ok"][0].text() == "6"  # Business OK only.
    assert window.metrics["channel_ng"][0].text() == "12"
    assert window.metrics["channel_empty"][0].text() == "6"
    assert window.metrics["channel_ok"][1].text() == "OK"
    assert window.metrics["channel_ng"][1].text() == "NG"
    assert window.metrics["channel_empty"][1].text() == "EMPTY"
    assert set(window.metrics) == {
        "cycles",
        "channel_ok",
        "channel_ng",
        "channel_empty",
        "processing",
    }
    expected = (
        Indicator.OK,
        Indicator.EMPTY,
        Indicator.UNKNOWN,
        Indicator.ERROR_NG,
        Indicator.ERROR,
        Indicator.NG,
    )
    for camera, card in zip(result.cameras, window.cards, strict=True):
        for row, button, state in zip(
            camera.channels, card.indicators, expected, strict=True
        ):
            assert (
                f"{text('channel', language)} {row.channel_id} ·"
                in button.accessibleName()
            )
            assert not button.pixmap().isNull()
            assert text(state.value, language) in button.accessibleName()
            assert button.toolTip() == button.accessibleName()
            assert button.toolTip().startswith(f"{camera.layout.camera_id} · ")
            assert card.result == camera
            assert button.size() == QSize(Style.touch, Style.touch)
            if size != Style.minimum:
                assert card.indicator_group.rect().contains(button.geometry())
        empty, conflict = card.indicators[1], card.indicators[3]
        assert text("empty", language) in empty.toolTip()
        assert text("error_ng", language) in conflict.accessibleName()
        assert camera.channels[3].occupancy is not None
        assert camera.channels[3].assessment.technical_status is TechnicalStatus.ERROR
        assert Style.warning in conflict.styleSheet()
    neutral = indicator_icon(Indicator.EMPTY).pixmap(18, 18).toImage()
    assert neutral != indicator_icon(Indicator.DISABLED).pixmap(18, 18).toImage()
    assert neutral != indicator_icon(Indicator.PENDING).pixmap(18, 18).toImage()
    qapp.processEvents()
    for value, caption in window.metrics.values():
        for widget in (value, caption):
            assert widget.width() >= widget.fontMetrics().horizontalAdvance(
                widget.text()
            )
            position = widget.mapTo(window.summary, QPoint())
            assert window.summary.rect().contains(position)
            assert window.summary.rect().contains(
                position + QPoint(widget.width() - 1, widget.height() - 1)
            )
    counts = window.snapshot.counters
    for _ in range(3):
        window.bridge.refresh()
    assert window.snapshot.counters == counts
    window.grab()


def _assert_camera_header_stability(
    screen: tuple[MainWindow, FakeSession], size: tuple[int, int]
) -> None:
    window, _ = screen
    window.resize(*size)
    camera_id = CameraId("CAM6")
    # The preceding result stage already published this FrameId. A fresh display
    # generation preserves monotonic latest-only publication and matching evidence.
    generation = window.snapshot.generation + 1
    assert window.bridge.frames.publish(source_frame(camera_id), generation=generation)
    window.bridge.frames_changed.emit(window.bridge.frames.snapshot())
    baseline = production()
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            state=ApplicationState.RUNNING,
            generation=generation,
            latest_production_result=baseline,
        )
    )
    QApplication.processEvents()
    card = window.cards[-1]
    positions = tuple(button.mapTo(card, QPoint()) for button in card.indicators)
    group = card.indicator_group
    center = group.mapTo(card, QPoint()).x() + group.width() / 2
    assert abs(center - card.width() / 2) <= 1
    states = (
        (TechnicalStatus.SUCCESS, ProductJudgment.OK),
        (TechnicalStatus.SUCCESS, ProductJudgment.NG),
        (TechnicalStatus.ERROR, ProductJudgment.UNKNOWN),
        (TechnicalStatus.ERROR, ProductJudgment.NG),
        (TechnicalStatus.DISABLED, ProductJudgment.UNKNOWN),
        (TechnicalStatus.SUCCESS, ProductJudgment.OK),
    )
    camera = baseline.cameras[-1]
    mixed = replace(
        camera,
        channels=tuple(
            replace(
                channel,
                checks=(
                    channel.checks[0],
                    replace(
                        channel.checks[1],
                        assessment=Assessment(status, judgment),
                        reasons=(Reason(FindingSource.VIMO, "execution_error"),)
                        if status is TechnicalStatus.ERROR
                        or judgment is ProductJudgment.NG
                        else (),
                    ),
                ),
            )
            for channel, (status, judgment) in zip(camera.channels, states, strict=True)
        ),
    )
    window.bridge.snapshot_changed.emit(
        replace(
            window.snapshot,
            latest_production_result=replace(
                baseline, cameras=(*baseline.cameras[:-1], mixed)
            ),
        )
    )
    QApplication.processEvents()
    assert (
        tuple(button.mapTo(card, QPoint()) for button in card.indicators) == positions
    )
    for index, button in enumerate(card.indicators):
        assert button.size() == QSize(Style.touch, Style.touch)
        assert str(camera.layout.slots[index].channel_id) in button.accessibleName()
        assert group.rect().contains(button.geometry())
    assert text("execution_error", window.language) in window.event_label.text()


def _assert_batch_snapshots(
    window: MainWindow,
    tmp_path: Path,
    language: Language,
    size: tuple[int, int],
    batch_id: str | None,
    baseline: ProductionApplicationSnapshot,
) -> None:
    caption = text("batch_input" if language in ("zh", "en") else "batch_id", language)
    full_text = f"{caption} {batch_id or '—'}"
    operation_positions: list[QPoint] = []
    for state in (
        ApplicationState.READY,
        ApplicationState.RUNNING,
        ApplicationState.READY,
    ):
        window.bridge.snapshot_changed.emit(
            replace(
                baseline,
                state=state,
                batch_id=batch_id,
                active=baseline.candidate
                if state is ApplicationState.RUNNING or operation_positions
                else baseline.active,
                active_prepared=baseline.candidate_prepared
                if state is ApplicationState.RUNNING or operation_positions
                else baseline.active_prepared,
                generation=1 if operation_positions else baseline.generation,
            )
        )
        until(lambda state=state: window.snapshot.state is state)
        QApplication.processEvents()
        # Qt posts another layout request when a resize changes the text width.
        until(
            lambda: (
                window.buttons["batch"].x()
                == window.batch_label.x() + window.batch_label.width() + Style.small
            )
        )
        if batch_id is None or len(batch_id) < 100:
            assert window.batch_label.text() == (batch_id or "—")
        else:
            assert window.batch_label.text() != batch_id
            assert "…" in window.batch_label.text()
        assert window.batch_caption.text() == caption
        assert window.batch_caption.geometry().bottom() < window.batch_label.y()
        assert window.batch_caption.x() == window.batch_label.x()
        assert window.batch_caption.width() == window.batch_label.width() <= 180
        assert window.batch_caption.accessibleName() == caption
        assert (
            window.batch_caption.toolTip() == window.batch_group.toolTip() == full_text
        )
        assert window.batch_group.accessibleName() == full_text
        assert window.batch_label.toolTip() == full_text
        assert window.batch_label.accessibleName() == full_text
        assert window.batch_label.isEnabled()
        assert window.buttons["batch"].isEnabled() == (state is ApplicationState.READY)
        assert (
            window.batch_label.fontMetrics().horizontalAdvance(
                window.batch_label.text()
            )
            <= window.batch_label.width()
        )
        edit = window.buttons["batch"]
        assert (
            edit.x()
            == window.batch_label.x() + window.batch_label.width() + Style.small
        )
        assert edit.size() == QSize(Style.touch, Style.touch)
        group = window.batch_group
        assert (
            group.mapTo(window.summary, QPoint()).x()
            == window.summary.contentsRect().left()
            + window.summary_layout.contentsMargins().left()
        )
        identity = window.identity_group
        center = identity.mapTo(window.summary, QPoint()).x() + identity.width() / 2
        if (
            2 * window.operation_group.width() + identity.width() + 2 * Style.space
            <= window.summary.width()
        ):
            assert abs(center - window.summary.width() / 2) <= 1
        else:
            assert group.geometry().right() < identity.geometry().left()
            assert (
                identity.geometry().right() < window.operation_group.geometry().left()
            )
        operation_positions.append(
            window.buttons["operation"].mapTo(window.summary, QPoint())
        )
        if batch_id == "LOT-20261009-001":
            window.grab()
    assert operation_positions[0] == operation_positions[1] == operation_positions[2]


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
@pytest.mark.parametrize("language", ["zh", "en"])
def test_batch_and_summary_presentation(
    screen: tuple[MainWindow, FakeSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    language: Language,
) -> None:
    window, session = screen
    window.set_language(language)
    window.resize(*size)
    authoritative = window.bridge.application.snapshot()
    batch_ids = (
        (
            None,
            "121",
            "12313123",
            "1231312213123",
            "LOT-20261009-001",
            "long-batch-" * 100,
        )
        if size[0] == 1080
        else (None, "121", "LOT-20261009-001", "long-batch-" * 100)
    )
    # Freeze only the observation used by periodic presentation refresh. No real
    # session is started; independent command/accounting tests retain that seam.
    with monkeypatch.context() as patch:
        patch.setattr(window.bridge.application, "snapshot", lambda: window.snapshot)
        for batch_id in batch_ids:
            try:
                _assert_batch_snapshots(
                    window, tmp_path, language, size, batch_id, authoritative
                )
            except Exception as exc:
                exc.add_note(
                    f"Batch presentation: size={size}, language={language}, batch={batch_id!r}"
                )
                raise
        window.bridge.snapshot_changed.emit(authoritative)
    assert window.bridge.application.snapshot() == authoritative
    assert not session.cycles
    window.bridge.refresh()


@pytest.mark.parametrize(
    "size,columns",
    [((1080, 1920), 2), ((1920, 1080), 3)],
)
@pytest.mark.parametrize("language", ["zh", "en"])
def test_production_layout_indicators_and_header_stability(
    screen: tuple[MainWindow, FakeSession],
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    columns: int,
    language: Language,
) -> None:
    window, _ = screen
    try:
        _assert_grid_and_navigation(screen, qapp, size, columns, language)
        _inspect_and_assert_business_presentation(
            screen, qapp, tmp_path, size, language
        )
        actual = window.bridge.application.snapshot()
        # This original header stage was already presentation-only. Keep the real
        # mixed-result admission above and prevent refresh from replacing this view.
        with monkeypatch.context() as patch:
            patch.setattr(
                window.bridge.application, "snapshot", lambda: window.snapshot
            )
            _assert_camera_header_stability(screen, size)
        assert window.bridge.application.snapshot() == actual
        window.bridge.refresh()
    except Exception as exc:
        exc.add_note(f"Production stages: size={size}, language={language}")
        raise


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_multilingual_player_captions_fit_without_moving_camera_layout(
    screen: tuple[MainWindow, FakeSession],
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
) -> None:
    window, session = screen
    window.resize(*size)
    QApplication.processEvents()
    before = window.bridge.application.snapshot()
    buttons = tuple(window.buttons[key] for key in ("operation", "pause", "stop"))
    cameras = tuple(card.geometry() for card in window.cards)
    monkeypatch.setattr(
        type(window.bridge), "controls_enabled", property(lambda _: True)
    )
    for language in VISUAL_LANGUAGES:
        slots: tuple[QRect, ...] | None = None
        for paused in (False, True):
            actions = {
                "operation": "replay_continue" if paused else "start",
                "pause": "replay_step" if paused else "replay_pause",
                "stop": "stop",
                "secondary": None,
            }

            def selected_actions(
                _preparation: ModelPreparationSnapshot,
                value: dict[str, str | None] = actions,
            ) -> dict[str, str | None]:
                return value

            monkeypatch.setattr(window, "_actions", selected_actions)
            window.bridge.control_observation = SourceControlSnapshot(
                1, SourceControlState.PAUSED if paused else SourceControlState.AUTOMATIC
            )
            window.set_language(language)
            window.bridge.control_changed.emit(window.bridge.control_observation)
            assert window.metrics["cycles"][1].text() == text("short_cycles", language)
            assert window.metrics["cycles"][1].toolTip() == text("cycles", language)
            for key in ("channel_ok", "channel_ng", "channel_empty"):
                value, caption = window.metrics[key]
                assert value.toolTip() == text("channel_count_help", language)
                assert caption.toolTip() == caption.accessibleName()
            assert window.metrics["processing"][1].text() == "Δt"
            assert window.metrics["processing"][1].accessibleName() == text(
                "processing", language
            )
            keys = (
                "replay_continue" if paused else "replay_start",
                "replay_step" if paused else "replay_pause",
                "production_stop",
            )
            current = tuple(button.geometry() for button in buttons)
            assert all(a.right() < b.left() for a, b in pairwise(current))
            if slots is not None:
                assert current == slots
            slots = current
            assert window.size().toTuple() == size, (
                language,
                window.size().toTuple(),
                window.minimumSizeHint().toTuple(),
            )
            assert [card.geometry().x() for card in window.cards] == [
                rect.x() for rect in cameras
            ], language
            assert all(
                card.width() == rect.width()
                for card, rect in zip(window.cards, cameras, strict=True)
            )
            for button, key in zip(buttons, keys, strict=True):
                assert isinstance(button, PlayerButton)
                full = text(key, language)
                assert button.text() == full or (
                    button.text().endswith("…")
                    and full.startswith(button.text().removesuffix("…"))
                )
                if language in ("zh", "en", "ja", "it"):
                    assert button.text() == full
                icon, caption = button.content_rects()
                assert button.rect().contains(icon) and button.rect().contains(caption)
                assert icon.bottom() < caption.top()
                assert (
                    button.fontMetrics().horizontalAdvance(button.text())
                    <= caption.width()
                )
                assert (
                    button.fontMetrics().boundingRect(button.text()).height()
                    <= caption.height()
                )
                assert button.accessibleName() == text(key, language)
                assert button.toolTip() and not button.icon().isNull()
                assert window.operation_group.rect().contains(button.geometry())
            assert len({button.size().toTuple() for button in buttons}) == 1
            assert window.batch_caption.accessibleName() == text(
                "batch_input" if language in ("zh", "en") else "batch_id", language
            )
            assert window.batch_caption.geometry().bottom() < window.batch_label.y()
            assert window.summary.rect().contains(window.operation_group.geometry())
    assert window.bridge.application.snapshot() == before and not session.cycles
