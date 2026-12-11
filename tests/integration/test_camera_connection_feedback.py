from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.integration.test_basler_production import SERIALS, Engine, save_basler
from tests.support.qt import close_window, ensure_test_fonts, until
from tests.support.startup import authenticated_startup, saved_data
from tests.unit.test_pylon_backend import SDK, Camera, Genicam, Info

from capsule_vision.application import ApplicationState, _basler_sdk
from capsule_vision.application.basler_connection import ConnectionState
from capsule_vision.application.production_application import (
    SourceProductionApplication,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.ui.bootstrap import create_window
from capsule_vision.ui.future_delivery import FutureDelivery


class FieldCameras(SDK):
    def __init__(self) -> None:
        super().__init__()
        self.discoveries = 0

    def EnumerateDevices(self) -> tuple[Info, ...]:
        self.discoveries += 1
        return super().EnumerateDevices()

    def InstantCamera(self) -> Camera:
        camera = super().InstantCamera()
        camera.features.update(Width=60, Height=20)
        return camera


@pytest.fixture
def field_cameras(monkeypatch: pytest.MonkeyPatch) -> FieldCameras:
    sdk = FieldCameras()
    modules: dict[str, object] = {"pypylon.pylon": sdk, "pypylon.genicam": Genicam}
    monkeypatch.setattr(_basler_sdk, "import_module", modules.__getitem__)
    return sdk


@pytest.mark.parametrize(("manual", "language"), [(False, "en"), (True, "zh")])
def test_missing_cam5_survives_disconnect_and_clears_on_reconnect(
    qapp: QApplication,
    tmp_path: Path,
    field_cameras: FieldCameras,
    manual: bool,
    language: Language,
) -> None:
    ensure_test_fonts()
    sdk = field_cameras
    sdk.infos = [info for info in sdk.infos if info.serial != SERIALS[4]]
    data = saved_data(tmp_path)
    save_basler(data.sources)
    engine = Engine()
    engine.release_warm.set()
    startup = authenticated_startup(data, engine_factory=lambda _: engine)
    app = startup.application
    assert isinstance(app, SourceProductionApplication)
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        window.resize(1080, 1080)
        window.show()
        window.set_language(language)
        window.navigate(4)
        vision = window.vision_workspace
        assert vision is not None
        until(lambda: not window.editing.busy)
        if manual:
            vision.connect_source.click()
        else:
            window.navigate(0)
            window.buttons["operation"].click()
        label = window.event_label
        caption = f"CAM5 · {text('source_not_discovered', language)}"
        until(lambda: label.accessibleName() == caption and not window.editing.busy)
        assert caption == label.text()
        assert (
            SERIALS[4] in label.toolTip()
            and SERIALS[4] in label.accessibleDescription()
        )
        assert text("source_check_serials", language) in label.toolTip()
        if not manual:
            until(lambda: "ApplicationError" in label.toolTip())
        assert "RuntimeError" in label.accessibleDescription()
        assert "CAM6" not in label.accessibleName()
        assert sdk.discoveries == 1 and not sdk.cameras and not engine.calls
        state = app.source_snapshot()
        assert app.snapshot().state is ApplicationState.READY
        assert state.state is ConnectionState.FAULT and state.cleanup_safe
        window.navigate(4)
        vision = window.vision_workspace
        assert vision is not None
        until(lambda: not window.editing.busy and vision.disconnect_source.isEnabled())
        vision.disconnect_source.click()
        until(
            lambda: (
                app.source_snapshot().state is ConnectionState.DISCONNECTED
                and not window.editing.busy
            )
        )
        assert label.accessibleName() == caption
        assert SERIALS[4] in label.accessibleDescription()
        sdk.infos.append(Info(SERIALS[4]))
        if manual:
            window.navigate(0)
            window.buttons["operation"].click()
            until(lambda: window.snapshot.state is ApplicationState.RUNNING)
        else:
            vision.connect_source.click()
        until(
            lambda: (
                app.source_snapshot().state is ConnectionState.CONNECTED
                and not window.editing.busy
            )
        )
        for page in (4, 0):
            window.navigate(page)
            until(
                lambda: (
                    caption not in label.accessibleName()
                    and SERIALS[4] not in label.toolTip()
                )
            )
            assert text("startup_error", language) not in label.accessibleName()
        assert sdk.discoveries == 2 and app.source_snapshot().failure is None
    finally:
        close_window(window)
        delivery.detach()


@pytest.mark.parametrize(
    ("case", "positions", "caption_key", "diagnostic"),
    [
        (
            "mixed",
            (2, 3, 5),
            "source_not_discovered",
            "Required serials missing or duplicated",
        ),
        ("duplicate", (3,), "source_multiple_matches", "duplicated"),
        ("access", (4,), "source_control_unavailable", "unavailable for control"),
        ("open", (6,), "source_init_failed", "OSError: Camera open failed"),
        ("unknown", (), "source_connection_error", "OSError: Discovery unavailable"),
    ],
)
def test_connection_observations_follow_saved_ids_and_current_language(
    qapp: QApplication,
    tmp_path: Path,
    field_cameras: FieldCameras,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    positions: tuple[int, ...],
    caption_key: str,
    diagnostic: str,
) -> None:
    sdk = field_cameras
    if case == "mixed":
        sdk.infos = [i for i in sdk.infos if i.serial not in (SERIALS[1], SERIALS[4])]
    if case in ("mixed", "duplicate"):
        sdk.infos.append(Info(SERIALS[2]))
    elif case == "access":
        sdk.inaccessible = SERIALS[3]
    elif case == "open":
        sdk.open_failure = SERIALS[5]
    else:

        def unavailable() -> tuple[Info, ...]:
            raise OSError("Discovery unavailable")

        monkeypatch.setattr(sdk, "EnumerateDevices", unavailable)
    data = saved_data(tmp_path)
    save_basler(data.sources)
    startup = authenticated_startup(data, engine_factory=lambda _: Engine())
    delivery = FutureDelivery()
    window = create_window(startup, delivery)
    try:
        window.show()
        window.buttons["operation"].click()
        label = window.event_label
        for language in ("en", "zh"):
            window.set_language(language)
            ids = ", ".join(f"CAM{i}" for i in positions)
            caption = (ids + " · " if ids else "") + text(caption_key, language)
            if case == "mixed":
                caption += " / " + text("source_multiple_matches", language)
            until(
                lambda caption=caption: (
                    label.accessibleName() == caption
                    and "ApplicationError" in label.toolTip()
                )
            )
            for detail in (label.toolTip(), label.accessibleDescription()):
                assert diagnostic in detail
                for i in positions:
                    row = f"CAM{i} · {text('source_serial', language)} {SERIALS[i - 1]}"
                    if case == "mixed":
                        reason = (
                            "source_multiple_matches"
                            if i == 3
                            else "source_not_discovered"
                        )
                        row += f" · {text(reason, language)}"
                    assert row in detail
                hint = (
                    "source_check_serials"
                    if case in ("mixed", "duplicate")
                    else "source_check_control"
                )
                assert text(hint, language) in detail
            if not positions:
                assert "CAM" not in label.toolTip()
    finally:
        close_window(window)
        delivery.detach()
