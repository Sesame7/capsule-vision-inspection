"""Explicit application-owned camera lifetime, separate from inspection sessions.

Blocking connect/disconnect belong on an application IO owner, never Qt dispatch.
Only the acquisition thread touches SDK objects or changes its session binding.
"""

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum, auto
from math import isfinite
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import monotonic
from typing import Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

from capsule_vision.diagnostics import RunDiagnostics, RuntimeDiagnostics
from capsule_vision.inference._validation import validate_image
from capsule_vision.inspection import CameraId, CycleId, Frame
from capsule_vision.runtime import CoordinatorStoppedError

from .basler import (
    AcquisitionMetadata,
    CameraFailureEvidence,
    CameraSettings,
    ConnectionFailureReason,
)
from .basler_control import BaslerAdmissionControl
from .continuous_basler import ContinuousArmedAcquisition, ContinuousBaslerSource
from .models import ApplicationCapacityError, ApplicationStateError
from .session import startup_interrupted


class ConnectionState(Enum):
    DISCONNECTED = auto()
    CONNECTING = auto()
    CONNECTED = auto()
    DISCONNECTING = auto()
    FAULT = auto()


@dataclass(frozen=True, slots=True)
class ConnectedCamera:
    camera_id: CameraId
    serial: str
    width: int
    height: int
    model: str = ""


@dataclass(frozen=True, slots=True)
class CameraConnectionFailure:
    camera_id: CameraId
    serial: str
    reason: ConnectionFailureReason


@dataclass(frozen=True, slots=True)
class ConnectionFailure:
    cameras: tuple[CameraConnectionFailure, ...]
    exception_type: str
    message: str

    @classmethod
    def capture(
        cls, source: ContinuousBaslerSource, error: Exception
    ) -> ConnectionFailure:
        evidence = CameraFailureEvidence.from_error(error)
        if evidence is None:
            # The connection stage is known even when the SDK names no device.
            CameraFailureEvidence.attach(error, {})
        cameras = tuple(
            CameraConnectionFailure(camera, serial, evidence.reasons[serial])
            for camera, serial in zip(source.cameras, source.serials, strict=True)
            if evidence is not None and serial in evidence.reasons
        )
        return cls(cameras, type(error).__name__, str(error))


@dataclass(frozen=True, slots=True)
class SourceConnectionSnapshot:
    state: ConnectionState
    cameras: tuple[ConnectedCamera, ...]
    thread_alive: bool
    cleanup_safe: bool
    error: str
    inspection_generation: int | None
    received_frames: int
    discarded_frames: int
    capture_camera: CameraId | None
    capture_waiting: bool
    failure: ConnectionFailure | None = None

    @property
    def locked(self) -> bool:
        return self.state is not ConnectionState.DISCONNECTED or self.thread_alive


@dataclass(frozen=True, slots=True)
class InspectionBinding:
    control: BaslerAdmissionControl
    stop: Event
    begin: Callable[[CycleId], None]
    submit: Callable[[Frame], None]
    failed: Callable[[BaseException], None]
    admitting: Callable[[], bool]
    diagnostics: RunDiagnostics | None = None


@dataclass(frozen=True, slots=True, eq=False)
class CameraSnapshot:
    """Temporary idle image, never a Production Frame or display publication."""

    camera_id: CameraId
    metadata: AcquisitionMetadata
    pixels: NDArray[np.uint8]


@dataclass(slots=True)
class _Capture:
    camera: CameraId
    deadline: float | None
    future: Future[CameraSnapshot]
    armed: bool = False


@runtime_checkable
class SourceConnectionCommands(Protocol):
    def source_snapshot(self) -> SourceConnectionSnapshot: ...
    def connect_source(self, *, revision: int | None = None) -> None: ...
    def disconnect_source(self, *, revision: int | None = None) -> None: ...
    def capture_image(
        self,
        camera: CameraId,
        *,
        timeout: float | None = 10.0,
        revision: int | None = None,
    ) -> Future[CameraSnapshot]: ...


@dataclass(frozen=True, slots=True)
class _Command:
    binding: InspectionBinding
    attach: bool
    completed: Future[None]


class BaslerConnection:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        diagnostics: RuntimeDiagnostics | None = None,
    ) -> None:
        self._clock = clock
        self._diagnostics = diagnostics
        self._capture: _Capture | None = None
        self._lock = Lock()
        self._state = ConnectionState.DISCONNECTED
        self._cameras: tuple[ConnectedCamera, ...] = ()
        self._error = ""
        self._failure: ConnectionFailure | None = None
        self._thread: Thread | None = None
        self._source: ContinuousBaslerSource | None = None
        self._binding: InspectionBinding | None = None
        self._stop, self._retry_cleanup = Event(), Event()
        self._cleanup_observed = Event()
        self._ready: Future[None] = Future()
        self._commands: Queue[_Command] = Queue(maxsize=4)

    def snapshot(self) -> SourceConnectionSnapshot:
        with self._lock:
            return SourceConnectionSnapshot(
                self._state,
                self._cameras,
                self._thread is not None and self._thread.is_alive(),
                self._source is None or self._source.cleanup_safe,
                self._error,
                self._binding.control.generation if self._binding else None,
                self._source.received_frames if self._source else 0,
                self._source.discarded_frames if self._source else 0,
                self._capture.camera
                if self._capture and not self._capture.future.done()
                else None,
                self._capture is not None
                and self._capture.armed
                and not self._capture.future.done(),
                self._failure,
            )

    def begin_connect(
        self,
        cameras: tuple[CameraId, ...],
        serials: tuple[str, ...],
        *,
        diagnostics: RunDiagnostics | None = None,
    ) -> Future[None]:
        with self._lock:
            if self._state is not ConnectionState.DISCONNECTED:
                raise ApplicationStateError("Disconnect the previous source first")
            source = ContinuousBaslerSource(cameras, serials)
            source.diagnostics = diagnostics or self._diagnostics
            inactive = BaslerAdmissionControl(0)
            inactive.stop()
            source.control = inactive
            self._source = source
            self._cameras, self._error = (), ""
            self._state = ConnectionState.CONNECTING
            self._stop, self._retry_cleanup = Event(), Event()
            self._cleanup_observed = Event()
            self._ready = Future()
            self._thread = Thread(
                target=self._run,
                args=(source,),
                name="BaslerSourceOwner",
                daemon=False,
            )
            self._thread.start()
            return self._ready

    def wait_connected(self) -> None:
        try:
            self._ready.result()
        except BaseException:
            # Failed connect is not finished while a safe cleanup thread is alive.
            source, thread = self._source, self._thread
            if source is not None and source.cleanup_safe and thread is not None:
                thread.join()
            raise

    def request_disconnect(self) -> None:
        with self._lock:
            if self._binding is not None:
                raise ApplicationStateError("Stop inspection before disconnecting")
            thread = self._thread
            if thread is None:
                return
            self._state = ConnectionState.DISCONNECTING
            self._cleanup_observed.clear()
            self._stop.set()
            self._retry_cleanup.set()
        self.cancel_capture()

    def cancel_connect(self) -> bool:
        """Cancel before CONNECTED, atomically with the SDK owner's ARMED publication.

        A valid connection is retained. This signals initial cleanup, not a retry
        of failed native cleanup; the original SDK owner remains responsible.
        """
        with self._lock:
            if self._state is not ConnectionState.CONNECTING:
                return False
            self._state = ConnectionState.DISCONNECTING
            self._stop.set()
            return True

    def disconnect(self) -> None:
        self.request_disconnect()
        self.wait_disconnected()

    def wait_disconnected(self) -> None:
        thread = self._thread
        if thread is None:
            return
        # A failed cleanup remains owned on the same SDK thread for an explicit
        # later disconnect attempt. It is never retried automatically.
        if thread.is_alive():
            self._cleanup_observed.wait()
        if self._source is not None and not self._source.cleanup_safe:
            raise ApplicationStateError("Camera cleanup still owns resources")
        thread.join()
        with self._lock:
            source = self._source
            if source is not None and not source.cleanup_safe:
                raise ApplicationStateError("Camera cleanup still owns resources")
            self._state = ConnectionState.DISCONNECTED
            self._cameras, self._source = (), None
            self._thread = None

    def command(self, binding: InspectionBinding, *, attach: bool) -> Future[None]:
        completed: Future[None] = Future()
        completed.set_running_or_notify_cancel()
        with self._lock:
            if self._state is not ConnectionState.CONNECTED:
                if attach:
                    completed.set_exception(
                        ApplicationStateError("Basler source is not connected")
                    )
                else:
                    completed.set_result(None)
                return completed
            try:
                self._commands.put_nowait(_Command(binding, attach, completed))
            except Full:
                completed.set_exception(
                    ApplicationCapacityError("Source command capacity reached")
                )
        return completed

    def attributable(self, cycle: CycleId) -> bool:
        source = self._source
        return source is not None and source.attributable(cycle)

    def capture_image(
        self, camera: CameraId, *, timeout: float | None = 10.0
    ) -> Future[CameraSnapshot]:
        """One idle request for an owned copy of a matching external frame.

        Timed captures require an empty complete SDK boundary. Preview requests
        have no deadline and observe the idle stream without waiting for peers.
        """
        if timeout is not None and (not isfinite(timeout) or not 0 < timeout <= 120):
            raise ValueError("Capture timeout must be finite and in (0,120]")
        future: Future[CameraSnapshot] = Future()
        with self._lock:
            if self._state is not ConnectionState.CONNECTED or self._binding:
                raise ApplicationStateError("Capture requires connected idle cameras")
            if camera not in {row.camera_id for row in self._cameras}:
                raise ValueError("Unknown capture camera")
            if self._capture is not None and not self._capture.future.done():
                raise ApplicationCapacityError("One camera capture is already pending")
            deadline = self._clock() + timeout if timeout is not None else None
            self._capture = _Capture(camera, deadline, future)
        return future

    def cancel_capture(self) -> None:
        with self._lock:
            capture, self._capture = self._capture, None
        if capture is not None:
            capture.future.cancel()

    def _poll_capture(self, clean: Callable[[], bool]) -> None:
        error: Exception | None = None
        deliver = False
        with self._lock:
            capture = self._capture
            if capture is None:
                return
            if capture.future.done():
                self._capture = None
                return
            if capture.deadline is not None and self._clock() >= capture.deadline:
                error = TimeoutError(
                    "No matching external camera frame before deadline"
                )
            elif not capture.armed:
                if capture.deadline is None or clean():
                    capture.armed = True
                else:
                    error = ApplicationStateError(
                        "Capture requires an idle complete SDK boundary"
                    )
            if error is not None:
                self._capture = None
                deliver = capture.future.set_running_or_notify_cancel()
        if error is not None and deliver:
            capture.future.set_exception(error)

    def _capture_frame(
        self, camera: CameraId, metadata: AcquisitionMetadata, pixels: NDArray[np.uint8]
    ) -> None:
        with self._lock:
            capture = self._capture
            if (
                self._state is not ConnectionState.CONNECTED
                or capture is None
                or not capture.armed
                or capture.camera != camera
            ):
                return
            self._capture = None
            if not capture.future.set_running_or_notify_cancel():
                return
        if capture.deadline is not None and self._clock() >= capture.deadline:
            capture.future.set_exception(TimeoutError("Camera capture timed out"))
            return
        try:
            pixels = validate_image(pixels)
            if pixels.shape != (metadata.height, metadata.width, 3):
                raise ValueError("Camera snapshot dimensions differ from metadata")
            owned = np.frombuffer(pixels.tobytes(), dtype=np.uint8).reshape(
                pixels.shape
            )
            capture.future.set_result(CameraSnapshot(camera, metadata, owned))
        except Exception as exc:
            capture.future.set_exception(exc)

    def _poll(self, clean: Callable[[], bool]) -> bool:
        self._poll_capture(clean)
        changed = False
        while True:
            try:
                command = self._commands.get_nowait()
            except Empty:
                return changed
            try:
                if command.attach:
                    self.cancel_capture()
                with self._lock:
                    changes_binding = command.attach or self._binding is command.binding
                    if command.attach:
                        if self._binding is not None:
                            raise ApplicationStateError(
                                "Inspection binding is unavailable"
                            )
                        if command.binding.stop.is_set():
                            raise ApplicationStateError(
                                "Inspection binding is unavailable",
                                startup_cancelled=True,
                            )
                        if not clean():
                            raise ApplicationStateError(
                                "Basler Start requires an idle complete SDK boundary"
                            )
                        self._binding = command.binding
                    elif self._binding is command.binding:
                        self._binding = None
                    if changes_binding:
                        assert self._source is not None
                        control = command.binding.control
                        if not command.attach:
                            control.stop()
                        self._source.control = control
                        self._source.diagnostics = (
                            command.binding.diagnostics
                            if command.attach
                            else self._diagnostics
                        )
                        self._source.admission_ready = (
                            command.binding.admitting
                            if command.attach
                            else lambda: False
                        )
                        changed = True
                command.completed.set_result(None)
            except Exception as exc:
                command.completed.set_exception(exc)
            finally:
                self._commands.task_done()

    def _begin(self, cycle: CycleId) -> None:
        binding = self._binding
        if binding is not None and not binding.stop.is_set():
            try:
                binding.begin(cycle)
            except ApplicationStateError, CoordinatorStoppedError:
                if not binding.stop.is_set() and binding.admitting():
                    raise

    def _submit(self, frame: Frame) -> None:
        binding = self._binding
        if binding is not None and not binding.stop.is_set():
            try:
                binding.submit(frame)
            except ApplicationStateError, CoordinatorStoppedError:
                if not binding.stop.is_set() and binding.admitting():
                    raise

    def _prepared(self, settings: tuple[CameraSettings, ...]) -> None:
        assert self._source is not None
        rows: list[ConnectedCamera] = []
        invalid: list[str] = []
        for camera, serial, setting in zip(
            self._source.cameras, self._source.serials, settings, strict=True
        ):
            width, height = (
                setting.features.get("Width"),
                setting.features.get("Height"),
            )
            if (
                setting.serial != serial
                or type(width) is not int
                or type(height) is not int
                or min(width, height) <= 0
            ):
                invalid.append(serial)
                continue
            rows.append(ConnectedCamera(camera, serial, width, height, setting.model))
        if invalid:
            raise CameraFailureEvidence.attach(
                ValueError(
                    f"Actual camera dimensions unavailable: {', '.join(invalid)}"
                ),
                dict.fromkeys(invalid, "initialization"),
            )
        with self._lock:
            self._cameras = tuple(rows)

    def _run(self, source: ContinuousBaslerSource) -> None:
        def armed(_event: ContinuousArmedAcquisition) -> None:
            with self._lock:
                if self._stop.is_set():
                    raise ApplicationStateError(
                        "Connection stopped before ARMED", startup_cancelled=True
                    )
                self._state = ConnectionState.CONNECTED
                self._failure = None
            if source.diagnostics:
                source.diagnostics.record(
                    "basler.connection", outcome="armed", cameras=len(_event.serials)
                )
            # A connected camera may remain idle across Runs. The subsequent
            # inspection binding supplies its own generation at attachment.
            source.diagnostics = self._diagnostics
            self._ready.set_result(None)

        error: BaseException | None = None
        try:
            source.run(
                self._stop,
                begin=self._begin,
                submit=self._submit,
                on_armed=armed,
                on_prepared=self._prepared,
                on_poll=self._poll,
                on_idle_frame=self._capture_frame,
            )
            if not self._stop.is_set():
                raise ApplicationStateError("Camera owner terminated unexpectedly")
        except BaseException as exc:
            error = exc
        finally:
            if not source.cleanup_safe:
                error = error or ApplicationStateError("Camera cleanup unresolved")
            if error and source.diagnostics:
                source.diagnostics.record(
                    "basler.connection",
                    outcome="failed",
                    stage="acquisition" if self._ready.done() else "connect",
                    error_type=type(error).__name__,
                    cleanup_safe=source.cleanup_safe,
                )
            with self._lock:
                binding, self._binding = self._binding, None
                self._state = (
                    ConnectionState.FAULT if error else ConnectionState.DISCONNECTING
                )
                self._error = str(error) if error else ""
                if (
                    isinstance(error, Exception)
                    and not self._ready.done()
                    and not startup_interrupted(error)
                ):
                    self._failure = ConnectionFailure.capture(source, error)
            self.cancel_capture()
            if binding is not None and error is not None:
                binding.failed(error)
            if not self._ready.done():
                self._ready.set_exception(
                    error
                    or ApplicationStateError(
                        "Connection cancelled", startup_cancelled=True
                    )
                )
            while True:
                try:
                    command = self._commands.get_nowait()
                except Empty:
                    break
                command.completed.set_exception(
                    error or ApplicationStateError("Source stopped")
                )
                self._commands.task_done()
            while not source.cleanup_safe:
                self._retry_cleanup.wait()
                self._retry_cleanup.clear()
                try:
                    source.retry_cleanup()
                    if not source.cleanup_safe:
                        raise ApplicationStateError(
                            "Camera cleanup still owns resources"
                        )
                except BaseException as exc:
                    with self._lock:
                        self._state, self._error = ConnectionState.FAULT, str(exc)
                self._cleanup_observed.set()
            self._cleanup_observed.set()
