"""Application and Qt pilot accounting; isolated files, fake SDK, local TCP only."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.integration.test_basler_production import (
    SERIALS,
    Engine,
    PassiveBackend,
    save_basler,
)
from tests.support.application import FakeSession
from tests.support.business import mixed_result
from tests.support.fins_tcp import TcpPeer
from tests.support.qt import VISUAL_LANGUAGES, until
from tests.support.qt import screen as screen
from tests.support.startup import authenticated_startup, close, saved_data

from capsule_vision.application import ApplicationError, ProductionCounters, _basler_sdk
from capsule_vision.application.models import PilotCounters, PreparedConfiguration
from capsule_vision.application.production_application import (
    SourceProductionApplication,
)
from capsule_vision.communication import FinsTcpEndpoint
from capsule_vision.communication.reporting import (
    CompletedReportingBatch,
    ReportingMode,
    ReportingSelection,
    ReportingSettings,
)
from capsule_vision.display import matching_camera
from capsule_vision.localization.catalog import text
from capsule_vision.ui.main_window import MainWindow


@pytest.mark.parametrize("cameras", [5, 6])
def test_retention_reset_stale_completion_and_separate_mode_units(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cameras: int
) -> None:
    backend = PassiveBackend()
    backend.serials = SERIALS[:cameras]
    monkeypatch.setattr(_basler_sdk, "PylonBackend", lambda: backend)
    data = saved_data(tmp_path, camera_count=cameras)
    save_basler(data.sources)
    fail_warmup = False

    def engine_factory(_: PreparedConfiguration) -> Engine:
        engine = Engine()
        engine.release_warm.set()
        engine.fail_warmup = fail_warmup
        return engine

    with TcpPeer() as peer:
        startup = authenticated_startup(data, engine_factory=engine_factory)
        app = startup.application
        assert isinstance(app, SourceProductionApplication)
        events: list[CompletedReportingBatch] = []
        observe = app.observe_pilot_batch

        def capture(batch: CompletedReportingBatch) -> None:
            events.append(batch)
            observe(batch)

        monkeypatch.setattr(app, "observe_pilot_batch", capture)
        settings = ReportingSettings(
            endpoint=FinsTcpEndpoint(port=peer.port), mode=ReportingMode.FOUR_CYCLE
        )
        ordinal = 0

        def expose(count: int, *, pilot: bool) -> None:
            nonlocal ordinal
            raw = app.snapshot().counters.cycles_completed
            for index in range(count):
                ordinal += 1
                backend.expose(ordinal, tuple(range(cameras)))
                until(
                    lambda index=index: (
                        app.snapshot().counters.cycles_completed == raw + index + 1
                    )
                )
                if pilot and index == 0:
                    until(
                        lambda: bool(
                            (s := app.reporting_snapshot())
                            and s.batch_observations
                            and s.batch_observations[-1].reads
                        )
                    )

        try:
            app.set_reporting_selection(ReportingSelection(True, settings))
            initial = app.snapshot()
            assert initial.reporting_mode is ReportingMode.PER_CYCLE
            assert not initial.pilot_counting
            app.connect_source()
            app.start().result(3)
            expose(3, pilot=True)
            assert app.snapshot().pilot_counters == PilotCounters()
            assert not startup.frames.snapshot().frames
            assert app.snapshot().group_progress is not None
            app.stop().result(3)
            assert not events  # Partial batches never resume in the next session.
            app.start().result(3)
            expose(4, pilot=True)
            until(lambda: app.snapshot().pilot_counters.batches_completed == 1)
            until(lambda: len(startup.frames.snapshot().frames) == cameras)
            fourth = startup.frames.snapshot().frames
            assert all(
                frame.frame_id.cycle_id == events[0].reports[-1].identity.cycle_id
                for frame in fourth
            )
            assert all(frame.result is not None for frame in fourth)
            assert app.snapshot().batch_duration_ms == events[0].duration_ms
            counts = app.snapshot().pilot_counters
            assert counts.channel_empty + counts.channel_ok == cameras * 6
            assert counts.channel_unknown == counts.channel_ng == 0
            assert app.snapshot().counters.cycles_completed == 7
            observe(events[0])  # Duplicate current-generation event.
            assert app.snapshot().pilot_counters == counts
            app.stop().result(3)
            observe(events[0])  # Stopped owner cannot publish again.
            stopped = app.snapshot()
            assert (
                stopped.pilot_counting
                and stopped.reporting_mode is ReportingMode.FOUR_CYCLE
            )
            assert stopped.pilot_counters == counts
            assert app.history is not None
            records = app.history.query().result(3).records
            assert len(records) == 7 and all(
                len(row.channels) == cameras * 6 for row in records
            )

            prepared = app.snapshot().candidate_prepared
            assert prepared is not None
            app.configure(
                replace(
                    prepared,
                    configuration=replace(
                        prepared.configuration,
                        recipe_id="second",
                        display_name="Second",
                    ),
                )
            )
            assert app.snapshot().pilot_counters == counts
            app.set_reporting_selection(
                ReportingSelection(
                    True, replace(settings, mode=ReportingMode.PER_CYCLE)
                )
            )
            assert (
                app.snapshot().pilot_counting
            )  # Draft settings cannot relabel retained facts.
            fail_warmup = True
            with pytest.raises(ApplicationError):
                app.start().result(3)
            failed = app.snapshot()
            assert (
                failed.pilot_counting
                and failed.reporting_mode is ReportingMode.FOUR_CYCLE
                and failed.pilot_counters == counts
            )
            fail_warmup = False
            app.start().result(3)
            until(lambda: not app.snapshot().pilot_counting)
            assert app.snapshot().reporting_mode is ReportingMode.PER_CYCLE
            expose(1, pilot=False)
            observe(events[0])
            assert app.snapshot().pilot_counters == counts
            app.stop().result(3)

            app.set_reporting_selection(
                ReportingSelection(
                    True, replace(settings, mode=ReportingMode.FOUR_CYCLE)
                )
            )
            peer.set_words(48, (12,))
            peer.fail_next("sequence", "drop_after")
            app.start().result(3)
            observe(events[0])  # Stale generation in a new pilot session.
            assert app.snapshot().pilot_counters == counts
            expose(4, pilot=True)
            until(lambda: bool((s := app.reporting_snapshot()) and s.failed_count))
            assert app.snapshot().pilot_counters.batches_completed == 2
            assert app.snapshot().counters.cycles_completed == 12
            app.stop().result(3)

            label = app.snapshot().batch_id
            assert label is not None
            app.start_batch(label).result(5)
            assert app.snapshot().pilot_counters.batches_completed == 2
            assert app.snapshot().counters.cycles_completed == 12

            app.start_batch("New operator batch").result(5)
            empty_batch = app.snapshot()
            assert empty_batch.pilot_counting
            assert empty_batch.reporting_mode is ReportingMode.FOUR_CYCLE
            assert empty_batch.pilot_counters == PilotCounters()
            assert empty_batch.counters == ProductionCounters()
            assert empty_batch.group_progress is None
            assert empty_batch.batch_duration_ms is None
            assert all(
                matching_camera(frame, app.snapshot()) is None
                for frame in startup.frames.snapshot().frames
            )
            observe(events[-1])
            assert app.snapshot().pilot_counters == PilotCounters()
            assert len(app.history.query().result(3).records) == 12
            app.set_reporting_selection(ReportingSelection(False, settings))
            app.start().result(3)
            until(lambda: not app.snapshot().pilot_counting)
            expose(1, pilot=False)
            assert app.snapshot().counters.cycles_completed == 1
            assert app.snapshot().pilot_counters == PilotCounters()
            app.stop().result(3)
            assert app.snapshot().reporting_mode is ReportingMode.PER_CYCLE
            app.start_batch(label).result(5)
            resumed = app.snapshot()
            assert (
                resumed.pilot_counting
                and resumed.reporting_mode is ReportingMode.FOUR_CYCLE
            )
            assert resumed.pilot_counters.batches_completed == 2
        finally:
            close(startup)


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_group_metrics_use_group_duration_and_language_accessibility(
    screen: tuple[MainWindow, FakeSession], size: tuple[int, int]
) -> None:
    window, _ = screen
    window.resize(*size)
    raw = ProductionCounters(
        cycles_completed=8,
        business_ok=24,
        business_ng=96,
        business_empty=48,
        business_unknown=120,
    )
    snapshot = replace(
        window.snapshot,
        pilot_counting=True,
        reporting_mode=ReportingMode.FOUR_CYCLE,
        pilot_counters=PilotCounters(2, 6, 54, 12, 0),
        batch_duration_ms=125,
        counters=raw,
        latest_production_result=mixed_result(),
    )
    window.bridge.snapshot_changed.emit(snapshot)
    for language in VISUAL_LANGUAGES:
        window.set_language(language)
        QApplication.processEvents()
        assert len(window.metrics) == 5
        assert window.metrics["cycles"][0].text() == "2"
        assert window.metrics["cycles"][1].text() == text("pilot_batches", language)
        assert window.metrics["cycles"][1].accessibleDescription() == text(
            "pilot_batches_help", language
        )
        assert window.metrics["processing"][0].accessibleDescription() == text(
            "batch_duration_help", language
        )
        if language in ("zh", "en"):
            groups, duration = (
                ("检测组数", "组耗时")
                if language == "zh"
                else ("Inspection groups", "Group time")
            )
            assert window.metrics["cycles"][1].text() == groups
            assert window.metrics["processing"][1].text() == duration
        assert (
            text("pilot_raw_cycles", language).format(count="8")
            in window.metrics["cycles"][0].toolTip()
        )
        assert window.metrics["channel_ok"][0].text() == "6"
        assert window.metrics["channel_ng"][0].text() == "54"
        assert (
            window.metrics["channel_ng"][0].accessibleDescription()
            == window.metrics["channel_ng"][0].toolTip()
            == text("pilot_channels_help", language)
        )
        assert window.summary_layout.count() == 2
        assert window.metrics["channel_empty"][0].text() == "12"
        assert window.metrics["channel_ng"][1].text() == "NG"
        assert window.metrics["processing"][1].text() == text(
            "batch_duration", language
        )
        assert window.metrics["processing"][0].text() == "125 ms"
        for value, caption in window.metrics.values():
            assert (
                value.isVisible()
                and value.accessibleName()
                and caption.accessibleName()
            )
            assert (
                caption.fontMetrics().horizontalAdvance(caption.text())
                <= caption.width()
            )
        assert window.size().toTuple() == size
    window.set_language("en")
    window.bridge.snapshot_changed.emit(
        replace(snapshot, reporting_mode=ReportingMode.SINGLE_CYCLE)
    )
    assert window.metrics["cycles"][1].text() == "Inspection groups"
    assert window.metrics["processing"][1].text() == "Group time"
    assert window.batch_caption.text() == "Batch ID"
    window.bridge.snapshot_changed.emit(
        replace(snapshot, pilot_counting=False, reporting_mode=ReportingMode.PER_CYCLE)
    )
    assert window.metrics["cycles"][0].text() == "8"
    assert window.metrics["cycles"][1].text() == "Cycles"
    assert (
        window.metrics["channel_ng"][0].accessibleDescription()
        == window.metrics["channel_ng"][0].toolTip()
        == text("channel_count_help", "en")
    )
    assert window.metrics["processing"][1].text() == "Δt"
    assert not window.metrics["processing"][0].accessibleDescription()
    assert window.metrics["channel_ok"][0].text() == "24"
    assert window.metrics["channel_ng"][1].text() == "NG"
