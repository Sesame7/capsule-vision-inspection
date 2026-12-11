"""Passive continuous Basler acquisition, with no PLC connection or trigger writes.

One source thread owns pylon. Connection-lifetime acquisition ordinals associate the
configured cameras under the verified no-loss external-trigger condition; they are NOT
hardware trigger IDs. Observed gaps/duplicates/late inputs fail closed.
"""

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock
from time import monotonic

import numpy as np
from numpy.typing import NDArray

from capsule_vision.diagnostics import RunDiagnostics, RuntimeDiagnostics
from capsule_vision.inspection import CameraId, CycleId, Frame, FrameId

from .basler import (
    AcquisitionMetadata,
    CameraCleanup,
    CameraFailureEvidence,
    CameraReadiness,
    CameraSettings,
    initializing_camera,
    validate_serials,
)
from .basler_control import BaslerAdmissionControl


@dataclass(frozen=True, slots=True)
class ContinuousArmedAcquisition:
    serials: tuple[str, ...]
    armed_at: float
    readiness: tuple[CameraReadiness, ...]


class ContinuousBaslerSource:
    def __init__(
        self,
        cameras: tuple[CameraId, ...],
        serials: tuple[str, ...],
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._clock = clock
        self.cameras = cameras
        self.serials = validate_serials(serials)
        if len(cameras) != len(self.serials) or len(set(cameras)) != len(cameras):
            raise ValueError("Configured camera identities must match explicit serials")
        self.cleanup: tuple[CameraCleanup, ...] = ()
        self.cleanup_safe = True
        self.frames = 0
        self.received_frames = self.discarded_frames = 0
        self.control: BaslerAdmissionControl | None = None
        self.admission_ready: Callable[[], bool] = lambda: True
        self._backend = None
        self._identity_lock = Lock()
        self._ambiguous_from: int | None = None
        self.diagnostics: RuntimeDiagnostics | RunDiagnostics | None = None

    def attributable(self, cycle_id: CycleId) -> bool:
        """No observed association anomaly; not proof of a physical trigger ID."""
        with self._identity_lock:
            return self._ambiguous_from is None or cycle_id < self._ambiguous_from

    def _ambiguity(
        self, cycle: CycleId | None, camera: CameraId, reason: str, message: str
    ) -> RuntimeError:
        with self._identity_lock:
            self._ambiguous_from = int(cycle) if cycle is not None else 1
        if self.diagnostics:
            self.diagnostics.record(
                "basler.attribution_failed",
                last_observed_cycle_id=cycle,
                camera_id=camera,
                reason=reason,
            )
        return RuntimeError(message)

    def retry_cleanup(self) -> None:
        """Explicit retry on the original acquisition owner only."""
        if self._backend is not None:
            self.cleanup = self._backend.cleanup()
            self.cleanup_safe = all(row.safe for row in self.cleanup)

    def run(
        self,
        stop: Event,
        *,
        begin: Callable[[CycleId], None],
        submit: Callable[[Frame], None],
        on_armed: Callable[[ContinuousArmedAcquisition], None],
        on_frame: Callable[
            [CycleId, AcquisitionMetadata], None
        ] = lambda _cycle, _event: None,
        on_prepared: Callable[[tuple[CameraSettings, ...]], None] = lambda _: None,
        on_poll: Callable[[Callable[[], bool]], bool] = lambda _: False,
        on_idle_frame: Callable[
            [CameraId, AcquisitionMetadata, NDArray[np.uint8]], None
        ] = lambda _camera, _metadata, _pixels: None,
    ) -> None:
        from ._basler_sdk import PylonBackend

        if stop.is_set():
            return
        backend = self._backend = PylonBackend()
        self.cleanup_safe = False
        cycle: CycleId | None = None
        deadline = 0.0
        seen: set[str] = set()
        sequence: dict[str, tuple[int, int]] = {}
        admitted = False

        def clean_boundary() -> bool:
            return (cycle is None or len(seen) == len(self.serials)) and not any(
                backend.available(serial, 0) for serial in self.serials
            )

        def expire_capture() -> None:
            nonlocal admitted
            if stop.is_set():
                return
            if (
                admitted
                and cycle is not None
                and self._clock() >= deadline
                and len(seen) != len(self.serials)
            ):
                settling = self.control is not None and self.control.settling
                if self.diagnostics:
                    self.diagnostics.record(
                        "basler.capture_deadline",
                        cycle_id=cycle,
                        received=len(seen),
                        expected=len(self.serials),
                        deadline_at_s=deadline,
                        settling=settling,
                    )
                if self.control is None or not settling:
                    raise TimeoutError(
                        "Missing camera at observed-cycle deadline; restart required"
                    )
                # The early runtime owns the attributable partial result/deadline.
                # Retain the SDK ordinal until all peers arrive, discarding late
                # pixels; a later ordinal cannot silently fill this missing peer.
                admitted = False
                self.control.capture_finished(cycle)

        try:
            backend.inventory(self.serials)
            settings: list[CameraSettings] = []
            for serial in self.serials:
                if stop.is_set():
                    return
                with initializing_camera(serial):
                    settings.append(backend.prepare(serial))
            on_prepared(tuple(settings))
            if stop.is_set():
                return
            readiness = backend.arm()
            if tuple(row.serial for row in readiness) != self.serials:
                raise RuntimeError("Incomplete or unsuccessful camera readiness")
            unready = [
                row.serial
                for row in readiness
                if row.supported and row.ready is not True
            ]
            if unready:
                raise CameraFailureEvidence.attach(
                    RuntimeError("Incomplete or unsuccessful camera readiness"),
                    dict.fromkeys(unready, "initialization"),
                )
            for serial in self.serials:
                with initializing_camera(serial):
                    if backend.available(serial, 0):
                        raise RuntimeError(
                            "Pre-ARMED images make acquisition ordinals ambiguous"
                        )
            on_armed(ContinuousArmedAcquisition(self.serials, self._clock(), readiness))
            cursor = 0
            while not stop.is_set():
                if on_poll(clean_boundary):
                    # A stopped/detached session cannot consume late peers. Keep
                    # SDK ordinal continuity, but discard the rest of that group.
                    admitted = False
                found = False
                for index, serial in enumerate(self.serials):
                    if stop.is_set():
                        return
                    if not backend.available(serial, 0):
                        continue
                    found = True
                    trace = self.diagnostics
                    detailed = (
                        isinstance(trace, RunDiagnostics) and trace.writer.detailed
                    )
                    started = monotonic() if detailed else 0.0
                    try:
                        row, pixels = backend.retrieve(serial)
                    except Exception as exc:
                        if trace:
                            trace.record(
                                "basler.retrieve_failed",
                                camera_id=self.cameras[index],
                                error_type=type(exc).__name__,
                            )
                        raise
                    retrieved = monotonic() if detailed else 0.0
                    if stop.is_set():
                        return
                    if (
                        not row.succeeded
                        or pixels is None
                        or row.serial != serial
                        or row.skipped_images not in (0, None)
                    ):
                        raise self._ambiguity(
                            cycle,
                            self.cameras[index],
                            "invalid_result",
                            f"Invalid camera result: {serial}",
                        )
                    ordinal, block = row.image_number, row.block_id
                    if (
                        ordinal is None
                        or ordinal < 1
                        or block is None
                        or not 0 <= block < 2**64 - 1
                    ):
                        raise self._ambiguity(
                            cycle,
                            self.cameras[index],
                            "missing_counters",
                            f"Required acquisition counters unavailable: {serial}",
                        )
                    previous = sequence.get(serial)
                    if previous is not None and (block, ordinal) != (
                        previous[0] + 1,
                        previous[1] + 1,
                    ):
                        raise self._ambiguity(
                            cycle,
                            self.cameras[index],
                            "sequence_discontinuity",
                            f"Camera sequence discontinuity: {serial}",
                        )
                    expected = (
                        1
                        if cycle is None
                        else int(cycle) + (len(seen) == len(self.serials))
                    )
                    if ordinal != expected:
                        raise self._ambiguity(
                            cycle,
                            self.cameras[index],
                            "unexpected_ordinal",
                            f"Unexpected acquisition ordinal {ordinal}, expected {expected}; association unsafe: {serial}",
                        )
                    if cycle is None or len(seen) == len(self.serials):
                        cycle = CycleId(ordinal)
                        # Admission occurs only after actual valid, independently owned
                        # pixels exist. Idle armed time creates no cycles/deadlines.
                        seen.clear()
                        admitted = self.admission_ready() and (
                            self.control is None or self.control.claim(cycle)
                        )
                        if admitted:
                            begin(cycle)
                            deadline = self._clock() + 0.100
                    else:
                        expire_capture()
                    if serial in seen:
                        raise self._ambiguity(
                            cycle,
                            self.cameras[index],
                            "duplicate_frame",
                            f"Duplicate camera frame: {serial}",
                        )
                    sequence[serial] = block, ordinal
                    seen.add(serial)
                    self.received_frames += 1
                    if self.control is not None:
                        self.control.received(discarded=not admitted)
                    if not admitted:
                        self.discarded_frames += 1
                        on_idle_frame(self.cameras[index], row, pixels)
                        continue
                    frame = Frame(
                        FrameId(cycle, self.cameras[index], ordinal),
                        row.received_at,
                        pixels,
                    )
                    submit(
                        frame
                    )  # Eligible camera inspection need not wait for its peers.
                    self.frames += 1
                    if detailed and trace:
                        trace.record(
                            "basler.acquisition",
                            cycle_id=cycle,
                            camera_id=self.cameras[index],
                            frame_sequence=ordinal,
                            block_id=block,
                            device_timestamp_raw=row.camera_timestamp,
                            host_received_at_s=row.received_at,
                            retrieve_ms=(retrieved - started) * 1000,
                        )
                    on_frame(cycle, row)
                    if len(seen) == len(self.serials) and self.control is not None:
                        self.control.capture_finished(cycle)
                expire_capture()
                if not found:
                    if self.control is not None:
                        self.control.boundary(
                            clean=cycle is None or len(seen) == len(self.serials)
                        )
                    backend.available(self.serials[cursor], 1)
                    cursor = (cursor + 1) % len(self.serials)
        finally:
            try:
                self.cleanup = backend.cleanup()
                # Cleanup reports every device actually owned, including partial
                # initialization. Never require six fictional cleanup records.
                self.cleanup_safe = all(row.safe for row in self.cleanup)
            finally:
                if self.control is not None:
                    self.control.stop()
