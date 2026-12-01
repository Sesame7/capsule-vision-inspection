"""Reporting-owned progress/timing and bounded fourth-frame display, no SDK."""

import json
import sys
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import FrameType
from typing import Literal, cast
from unittest.mock import patch

import numpy as np
import pytest
from numpy.typing import NDArray
from tests.support.application import prepared
from tests.support.business import mixed_result
from tests.support.fins_tcp import TcpPeer
from tests.support.production import source_frame
from tests.unit.test_batch_reporting import admit, owner, submit
from tests.unit.test_web_snapshots import Source

from capsule_vision.communication import batch_reporting
from capsule_vision.communication.reporting import (
    CompletedReportingBatch,
    FirstStationReport,
    ReportingGroupProgress,
    ReportingMode,
    ReportOutcome,
)
from capsule_vision.display import LatestDisplayFrameStore, matching_camera
from capsule_vision.inspection import CameraId, CycleId, Frame
from capsule_vision.inspection.production import ChannelId
from capsule_vision.web.publisher import SnapshotPublisher


def completed(first: int, generation: int = 1) -> CompletedReportingBatch:
    reports = tuple(
        FirstStationReport.from_result(generation, mixed_result(i))
        for i in range(first, first + 4)
    )
    return CompletedReportingBatch(
        reports[0].identity, first, reports, reports[0].reject_words, 125
    )


@pytest.mark.parametrize("hold", ["read", "sequence"])
def test_progress_admission_order_reset_invalidation_and_duration(
    monkeypatch: pytest.MonkeyPatch,
    hold: Literal["read", "sequence"],
) -> None:
    now = 10.0
    monkeypatch.setattr(batch_reporting, "perf_counter", lambda: now)
    events: list[CompletedReportingBatch] = []
    with TcpPeer() as peer, owner(peer, on_completed=events.append) as worker:
        admit(worker, 11)
        # The fourth admitted Cycle finishes first. Only its own lamp can advance.
        submit(worker, 14, count=1)
        progress = worker.snapshot().group_progress
        assert progress and progress.cycles == (11, 12, 13, 14)
        assert progress.channel_states(ChannelId(1)) == (
            "pending",
            "pending",
            "pending",
            "ok",
        )
        assert worker.snapshot().batch_observations[-1].completed_at is None
        for cycle in (11, 12):
            submit(worker, cycle, count=1)
            assert worker.snapshot().batch_observations[-1].completed_at is None
        assert not events
        peer.hold_next(hold)  # Neither pre-write attribution nor ACK extends duration.
        now = 10.125
        (future,) = submit(worker, 13, count=1)
        assert peer.entered.wait(3)
        assert worker.snapshot().batch_observations[-1].completed_at == 10.125
        assert len(events) == (0 if hold == "read" else 1)
        now = 12.0
        peer.release.set()
        outcome = future.result(3)
        assert outcome.outcome is ReportOutcome.ACKNOWLEDGED
        assert outcome.acknowledged_at == 12.0
        assert outcome.completion_to_ack_ms == 1875
        assert events[0].duration_ms == 125
        assert tuple(report.identity.cycle_id for report in events[0].reports) == (
            11,
            12,
            13,
            14,
        )
        progress = worker.snapshot().group_progress
        assert progress and progress.eligible
        assert (
            progress.channel_states(ChannelId(3)) == ("ng",) * 4
        )  # UNKNOWN -> reject.
        assert progress.channel_states(ChannelId(2)) == ("empty",) * 4
        peer.set_words(48, (1,))
        admit(worker, 15, count=1)
        assert worker.snapshot().group_progress == progress
        submit(worker, 15, count=1)
        next_progress = worker.snapshot().group_progress
        assert next_progress and next_progress.identity.cycle_id == 15
        assert next_progress.channel_states(ChannelId(1)) == (
            "ok",
            "pending",
            "pending",
            "pending",
        )
        with pytest.raises(RuntimeError):
            worker.admit_cycle(CycleId(15))
        invalid = worker.snapshot().group_progress
        assert invalid and invalid.invalidated
        assert invalid.channel_states(ChannelId(1)) == ("pending",) * 4
        assert len(events) == 1


def test_eligible_progress_survives_later_phase_loss() -> None:
    with TcpPeer() as peer, owner(peer) as worker:
        admit(worker, 1)
        submit(worker, 1)[-1].result(3)
        with pytest.raises(RuntimeError):
            worker.admit_cycle(CycleId(4))
        progress = worker.snapshot().group_progress
        assert progress and progress.eligible and not progress.invalidated


def test_fourth_display_delayed_publication_missing_camera_and_newer_frames(
    tmp_path: Path,
) -> None:
    result = mixed_result(4)
    cameras = result.layout.camera_ids
    store = LatestDisplayFrameStore(cameras)
    store.begin_generation(1, four_cycle=True)
    assert not store.publish(source_frame(cameras[0], cycle=1), generation=1)
    store.select_fourth(1, CycleId(4))
    store.publish(
        source_frame(cameras[0], cycle=4), generation=1, source_key="fixed-source"
    )
    assert not store.snapshot().frames
    store.retain_fourth_result(1, result)
    store.complete_group(completed(1))
    source = Source()
    config = prepared(tmp_path)
    source.value = replace(
        source.value,
        pilot_counting=True,
        reporting_mode=ReportingMode.FOUR_CYCLE,
        latest_production_result=mixed_result(5),
        active_prepared=config,
        group_progress=ReportingGroupProgress(
            completed(1).identity,
            tuple(CycleId(i) for i in range(1, 5)),
            completed(1).reports,
            eligible=True,
        ),
        batch_duration_ms=125,
    )
    frame = store.snapshot().frames[0]
    assert (
        frame.frame_id.cycle_id == 4
        and matching_camera(frame, source.value) == result.cameras[0]
    )
    assert (
        matching_camera(
            replace(frame, frame_id=replace(frame.frame_id, sequence=8)), source.value
        )
        is None
    )
    assert matching_camera(frame, replace(source.value, generation=2)) is None
    assert not store.publish(source_frame(cameras[0], cycle=5), generation=1)
    # A legitimate late callback can fill exactly the missing fourth identity.
    assert store.publish(source_frame(cameras[1], cycle=4), generation=1)
    assert len(store.snapshot().frames) == 2
    publisher = SnapshotPublisher(source, store)
    publisher.publish()
    publication = publisher.latest()
    assert publication is not None
    rows = json.loads(publication.metadata)["cameras"]
    assert rows[0]["image_identity"]["cycle_id"] == 4
    assert rows[0]["result_status"] == "matched"
    assert rows[2]["image_status"] == "unavailable"
    assert rows[2]["group_channels"][2]["states"] == ["ng"] * 4
    # Pending next group keeps the eligible fourth frame and its matching result.
    store.select_fourth(1, CycleId(8))
    store.retain_fourth_result(1, mixed_result(8))
    store.publish(source_frame(cameras[2], cycle=8), generation=1)
    assert store.snapshot().frames[0] is frame
    store.complete_group(completed(5))
    assert [f.frame_id.camera_id for f in store.snapshot().frames] == [cameras[2]]
    assert not store.publish(source_frame(cameras[0], cycle=4), generation=1)
    publisher.publish()
    publication = publisher.latest()
    assert publication is not None
    rows = json.loads(publication.metadata)["cameras"]
    assert (
        rows[0]["image_status"] == "unavailable" and rows[0]["image_identity"] is None
    )
    assert rows[2]["image_identity"]["cycle_id"] == 8
    assert len(publication.deliveries) == 1  # Blank retires previous JPEGs.
    # Per-cycle launch preserves retained pixels; the new generation hides their evidence.
    store.begin_generation(2, four_cycle=False)
    assert all(
        matching_camera(frame, replace(source.value, generation=2)) is None
        for frame in store.snapshot().frames
    )
    assert not store.publish(source_frame(cameras[0], cycle=8), generation=1)
    assert store.publish(source_frame(cameras[0], cycle=1), generation=2)


def test_fourth_full_frame_identity_shape_and_bounded_cleanup() -> None:
    result = mixed_result(4)
    store = LatestDisplayFrameStore(result.layout.camera_ids)
    store.begin_generation(1, four_cycle=True)
    for first in range(1, 41, 4):
        cycle = CycleId(first + 3)
        store.select_fourth(1, cycle)
        store.retain_fourth_result(1, mixed_result(cycle))
        for camera in result.cameras:
            frame = source_frame(camera.camera_id, cycle=cycle)
            if camera is result.cameras[0]:
                frame = replace(frame, id=replace(frame.id, sequence=8))
            store.publish(frame, generation=1)
        store.complete_group(completed(first))
        assert len(store.snapshot().frames) == 5
        assert all(f.frame_id.cycle_id == cycle for f in store.snapshot().frames)
    store.select_fourth(1, CycleId(44))
    store.publish(source_frame(result.cameras[0].camera_id, cycle=44), generation=1)
    store.discard_candidate(1)
    assert not store.publish(
        source_frame(result.cameras[0].camera_id, cycle=44), generation=1
    )
    assert len(store.snapshot().frames) == 5


def test_fourth_copy_gate_validates_rejections_and_owns_accepted_views() -> None:
    result = mixed_result(14)
    cameras = result.layout.camera_ids
    frame_id = source_frame(cameras[0], cycle=14).id
    store = LatestDisplayFrameStore(cameras)
    store.begin_generation(1, four_cycle=True)
    backing = np.arange(20 * 60 * 3, dtype=np.uint8).reshape(20, 60, 3)
    pixels = backing[:, ::-1]
    pixels.setflags(write=False)
    expected = pixels.copy()

    with (
        patch.object(
            np, "ascontiguousarray", side_effect=AssertionError("packed pixels")
        ),
        patch.object(np, "frombuffer", side_effect=AssertionError("copied pixels")),
    ):
        for cycle in (11, 12, 13):
            assert not store.publish_pixels(
                replace(frame_id, cycle_id=CycleId(cycle)), 0, pixels, generation=1
            )
        unknown = replace(frame_id, camera_id=CameraId("removed"))
        with pytest.raises(ValueError, match="Timestamp"):
            store.publish_pixels(unknown, float("nan"), pixels[:, :0], generation=-1)
        with pytest.raises(TypeError, match="Expected uint8"):
            store.publish_pixels(
                unknown,
                0,
                cast(NDArray[np.uint8], pixels.astype(np.int16)),
                generation=-1,
            )
        with pytest.raises(ValueError, match="nonempty H x W x 3"):
            store.publish_pixels(unknown, 0, pixels[:, :0], generation=-1)
        with pytest.raises(ValueError, match="Unknown display camera"):
            store.publish_pixels(unknown, 0, pixels, generation=-1)
        with pytest.raises(ValueError, match="Invalid generation"):
            store.publish_pixels(frame_id, 0, pixels, generation=False)

    store.select_fourth(1, frame_id.cycle_id)
    before_copy = store.snapshot()
    with (
        patch.object(np, "frombuffer", side_effect=MemoryError),
        pytest.raises(MemoryError),
    ):
        store.publish_pixels(frame_id, 0, pixels, generation=1)
    assert store.snapshot() == before_copy
    assert store.publish_pixels(frame_id, 0, pixels, generation=1, source_key="camera")
    backing.fill(0)
    store.retain_fourth_result(1, result)
    store.complete_group(completed(11))
    (frame,) = store.snapshot().frames
    assert frame.result is result.cameras[0] and frame.source_key == "camera"
    assert np.array_equal(frame.image, expected) and not np.shares_memory(
        frame.image, pixels
    )
    with pytest.raises(ValueError):
        frame.image.setflags(write=True)

    missing = replace(frame_id, camera_id=cameras[1])
    revision = store.snapshot().revision
    with patch.object(np, "frombuffer", side_effect=AssertionError("copied pixels")):
        assert not store.publish_pixels(frame_id, 0, pixels, generation=1)
        assert not store.publish_pixels(missing, 0, pixels, generation=0)
        assert store.snapshot().revision == revision
        assert not store.publish_pixels(
            replace(missing, sequence=8), 0, pixels, generation=1
        )
        assert not store.publish_pixels(missing, 0, pixels[:, :-1], generation=1)
    assert (
        store.snapshot().frames == (frame,)
        and store.snapshot().revision == revision + 2
    )
    assert store.publish_pixels(missing, 0, pixels, generation=1)
    assert store.snapshot().frames[1].result is result.cameras[1]


@contextmanager
def copying_fourth(
    store: LatestDisplayFrameStore, frame: Frame
) -> Generator[Future[bool]]:
    """Pause only the publishing thread at the call to the native pixel copy."""
    entered, release = Event(), Event()

    def on_copy(_frame: FrameType, event: str, method: object) -> None:
        if event == "c_call" and getattr(method, "__name__", None) == "tobytes":
            entered.set()
            assert release.wait(3)

    def publish() -> bool:
        sys.setprofile(on_copy)
        try:
            return store.publish(frame, generation=1)
        finally:
            sys.setprofile(None)

    with ThreadPoolExecutor(max_workers=1) as pool:
        publication = pool.submit(publish)
        try:
            assert entered.wait(3)
            yield publication
        finally:
            release.set()


@pytest.mark.parametrize(
    "change",
    [
        "promote",
        "discard",
        "select_next",
        "generation",
        "reconfigure",
        "remove_camera",
        "newer_frame",
    ],
)
def test_fourth_rechecks_current_state_after_copy(change: str) -> None:
    result = mixed_result(14)
    cameras = result.layout.camera_ids
    frame = source_frame(cameras[0], cycle=14)
    store = LatestDisplayFrameStore(cameras)
    store.begin_generation(1, four_cycle=True)
    store.select_fourth(1, frame.id.cycle_id)
    store.retain_fourth_result(1, result)
    copying = (
        replace(frame, id=replace(frame.id, sequence=6))
        if change == "newer_frame"
        else frame
    )
    with copying_fourth(store, copying) as publication:
        if change == "promote":
            store.complete_group(completed(11))
            store.select_fourth(1, CycleId(18))
        elif change == "discard":
            store.discard_candidate(1)
        elif change == "select_next":
            store.select_fourth(1, CycleId(18))
        elif change == "generation":
            store.begin_generation(2, four_cycle=False)
        elif change == "reconfigure":
            store.reconfigure(cameras[:-1])
        elif change == "remove_camera":
            store.reconfigure(cameras[1:])
        else:
            assert store.publish(frame, generation=1, source_key="newer")
        assert not store.snapshot().frames

    if change == "remove_camera":
        with pytest.raises(ValueError, match="Unknown display camera"):
            publication.result()
    else:
        assert publication.result() is (change == "promote")
    if change == "newer_frame":
        store.complete_group(completed(11))
        assert store.snapshot().frames[0].source_key == "newer"
    if change in ("promote", "newer_frame"):
        (visible,) = store.snapshot().frames
        assert visible.frame_id == frame.id and visible.result is result.cameras[0]
    else:
        assert not store.snapshot().frames
