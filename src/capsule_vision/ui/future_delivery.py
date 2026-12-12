"""Future notifications cross to Qt through an explicitly queued connection."""

from collections.abc import Callable
from concurrent.futures import Future
from threading import Lock

from PySide6.QtCore import QObject, Qt, Signal


class _Emitter(QObject):
    completed = Signal(str, object, object)


class FutureDelivery:
    """Workers retain only the gate. Detach fences emission before Qt teardown."""

    def __init__(self) -> None:
        self.emitter = _Emitter()
        self._lock = Lock()
        self._active = True

    def connect(
        self, receiver: QObject, slot: Callable[[str, object, object], None]
    ) -> None:
        self.emitter.completed.connect(slot, Qt.ConnectionType.QueuedConnection)
        receiver.destroyed.connect(self.detach, Qt.ConnectionType.DirectConnection)

    def detach(self) -> None:
        with self._lock:
            if self._active:
                self._active = False
                self.emitter.deleteLater()

    def watch[T](self, kind: str, future: Future[T]) -> None:
        def done(completed: Future[T]) -> None:
            value: object = None
            error: BaseException | None = None
            try:
                value = completed.result(timeout=0)  # Already complete; never wait.
            except BaseException as exc:
                error = exc
            with self._lock:
                if self._active:
                    self.emitter.completed.emit(kind, value, error)

        future.add_done_callback(done)
