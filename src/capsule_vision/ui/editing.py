"""Window-owned stopped editing dispatch; one setup/preparation job, no queue."""

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Thread

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from capsule_vision.application import ApplicationState, PreparedConfiguration
from capsule_vision.application.application import RecipeSelection
from capsule_vision.application.audit import RevisionConfirmationError
from capsule_vision.application.editing import RecipeEditorSession, RecipeSetupRequired
from capsule_vision.application.identity_models import IdentityError
from capsule_vision.configuration import ConfigurationError
from capsule_vision.inspection import CameraId
from capsule_vision.inspection.production import ChannelROI

from .future_delivery import FutureDelivery
from .production_bridge import QtProductionBridge


@dataclass(frozen=True, slots=True)
class PendingRoiInput:
    """Unapplied text for one displayed ROI, retained across read-only navigation."""

    camera: CameraId
    roi: ChannelROI
    values: tuple[str, ...]


class EditingCoordinator(QObject):
    changed = Signal()
    work_changed = Signal()
    applied = Signal(object)
    recipe_published = Signal(str)

    def __init__(
        self,
        bridge: QtProductionBridge,
        session: RecipeEditorSession | None,
        *,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.bridge, self.session = bridge, session
        self.pending_roi_input: PendingRoiInput | None = None
        if session is not None and bridge.application.identity is not None:
            if (
                session.identity is not None
                and session.identity is not bridge.application.identity
            ):
                raise ValueError("Recipe editor belongs to another identity owner")
            session.identity = bridge.application.identity
        self.closing = False
        self._thread: Thread | None = None
        self._completion: tuple[object, object] | None = None
        self._completed: Callable[[object, BaseException | None], None] | None = None
        self._cleanup = False
        self._request = 0
        self._after_idle: Callable[[], None] | None = None
        self._process_completion: Callable[[BaseException | None], None] | None = None
        self._delivery = FutureDelivery()
        self._delivery.emitter.completed.connect(
            self._delivered, Qt.ConnectionType.QueuedConnection
        )
        self.destroyed.connect(
            self._delivery.detach, Qt.ConnectionType.DirectConnection
        )
        self._monitor = QTimer(self)
        self._monitor.setInterval(20)
        self._monitor.timeout.connect(self._finish)

    @property
    def busy(self) -> bool:
        return self._thread is not None or self._process_completion is not None

    @property
    def vision_dirty(self) -> bool:
        session = self.session
        return self.pending_roi_input is not None or (
            session is not None
            and (
                session.machine_editor.dirty
                or (session.camera_sources is not None and session.camera_sources.dirty)
            )
        )

    def editable(self) -> bool:
        return (
            self.session is not None
            and not self.busy
            and not self.closing
            and self.bridge.application.snapshot().state
            in (ApplicationState.UNCONFIGURED, ApplicationState.READY)
        )

    def _notify_work_changed(self) -> None:
        # A change in editability can settle a Cameras draft before its consumers read it.
        self.work_changed.emit()
        self.changed.emit()

    def run_io(
        self,
        work: Callable[[], object],
        completed: Callable[[object, BaseException | None], None],
        *,
        closing_cleanup: bool = False,
        name: str = "CameraSetupIO",
    ) -> bool:
        if self.busy or (self.closing and not closing_cleanup):
            return False
        self._request += 1
        token = str(self._request)
        self._completed, self._cleanup = completed, closing_cleanup
        future: Future[object] = Future()

        def run() -> None:
            try:
                future.set_result(work())
            except BaseException as exc:
                future.set_exception(exc)

        self._delivery.watch(token, future)
        self._thread = Thread(target=run, name=name, daemon=False)
        self._thread.start()
        self._monitor.start()
        self._notify_work_changed()
        return True

    def run_model_io(
        self,
        work: Callable[[], object],
        completed: Callable[[object, BaseException | None], None],
        *,
        model_id: str | None = None,
        deleting: bool = False,
        revision: int | None = None,
    ) -> bool:
        """Keep the stopped file-management slot through native work or publication."""
        if not self.editable():
            return False

        def owned() -> object:
            with self.bridge.application.model_management(
                model_id, deleting=deleting, revision=revision
            ):
                return work()

        return self.run_io(owned, completed)

    def save_recipe(
        self,
        completed: Callable[[object, BaseException | None], None],
        *,
        revision: int | None,
    ) -> bool:
        session = self.session
        if session is None:
            return False

        app = self.bridge.application

        def save() -> str:
            saved_revision = app.authorize_engineering(revision)
            try:
                saved = session.save(saved_revision)
            except RevisionConfirmationError as exc:
                # The file is published even though Save cannot claim confirmation.
                app.observe_saved_recipe(exc.operation.target)
                raise
            if saved is not None:
                recipe_id = saved.recipe.recipe_id
                app.observe_saved_recipe(recipe_id)
                return recipe_id
            return ""

        def saved(value: object, error: BaseException | None) -> None:
            self.bridge.refresh()
            recipe_id = (
                error.operation.target
                if isinstance(error, RevisionConfirmationError)
                else value
            )
            if isinstance(recipe_id, str) and recipe_id:
                self.recipe_published.emit(recipe_id)
            # Close drains this job without changing a completed publication's outcome.
            completed(None, None if isinstance(value, str) else error)

        return self.run_model_io(save, saved, revision=revision)

    def select_saved(
        self, recipe_id: str, completed: Callable[[BaseException | None, str], None]
    ) -> None:
        """Production selection is independent of Recipe selection and dirty drafts."""
        if not self.editable() or self.session is None:
            completed(
                ConfigurationError("Production selection is unavailable"),
                "recipe_prepare_error",
            )
            return
        try:
            request = self.bridge.application.begin_recipe_selection(recipe_id)
        except RuntimeError as exc:
            completed(exc, "recipe_prepare_error")
            return
        self._prepare_saved(request, recipe_id, completed)
        self.bridge.refresh()

    def _prepare_saved(
        self,
        request: RecipeSelection,
        recipe_id: str,
        completed: Callable[[BaseException | None, str], None],
    ) -> None:
        if not self.editable() or self.session is None:
            error = ConfigurationError("Production preparation is unavailable")
            self.bridge.application.recipe_selection_failed(request, error)
            completed(error, "recipe_prepare_error")
            return
        preparation = self.session.production_preparation()

        def prepared(value: object, error: BaseException | None) -> None:
            if error is not None or self.closing:
                self.bridge.application.recipe_selection_failed(
                    request, error or RuntimeError("Closing")
                )
            try:
                if isinstance(error, (IdentityError, RecipeSetupRequired)):
                    raise error
                if error is not None:
                    raise ConfigurationError(str(error)) from error
                if self.closing:
                    raise ConfigurationError("Production selection is closing")
                if not isinstance(value, PreparedConfiguration):
                    raise ConfigurationError("Missing prepared configuration")
                process = self.bridge.application.install_recipe_selection(
                    request, value
                )
                self.applied.emit(value)
                self.bridge.refresh()
            except Exception as exc:
                completed(exc, "recipe_prepare_error")
            else:

                def process_completed(failure: BaseException | None) -> None:
                    completed(failure, "process_apply_failed")

                if process.done():
                    process_completed(process.exception())
                else:
                    self._process_completion = process_completed
                    self._delivery.watch("process", process)

        def prepare() -> PreparedConfiguration:
            with self.bridge.application.recipe_preparation(request):
                entry = preparation.read_saved(recipe_id)
                self.bridge.application.accept_recipe_selection(request, entry.recipe)
                return preparation.prepare_saved(entry)

        if not self.run_io(prepare, prepared):
            completed(
                ConfigurationError("Production selection is unavailable"),
                "recipe_prepare_error",
            )

    @Slot(str, object, object)
    def _delivered(self, token: str, value: object, error: object) -> None:
        if token == "process" and self._process_completion is not None:
            completed, self._process_completion = self._process_completion, None
            completed(error if isinstance(error, BaseException) else None)
            self.bridge.refresh()
            self._notify_work_changed()
            if self._after_idle is not None:
                after, self._after_idle = self._after_idle, None
                after()
            return
        if self.busy and token == str(self._request):
            self._completion = value, error
            self._finish()

    def _finish(self) -> None:
        thread = self._thread
        if thread is None or thread.is_alive() or self._completion is None:
            return
        thread.join(0)
        self._thread = None
        self._monitor.stop()
        value, error = self._completion
        self._completion = None
        completed, self._completed = self._completed, None
        failure = error if isinstance(error, BaseException) else None
        if self.closing and not self._cleanup:
            failure = failure or RuntimeError("Closing")
        if completed is not None:
            completed(value, failure)
        self._notify_work_changed()
        if not self.busy and self._after_idle is not None:
            after, self._after_idle = self._after_idle, None
            after()

    def when_idle(self, after: Callable[[], None]) -> None:
        if self.busy:
            self._after_idle = after
        else:
            after()

    def drain(self, after: Callable[[], None]) -> None:
        """Reject late activation; wait for the actual setup thread and cleanup chain."""
        self.closing = True
        self.bridge.application.cancel_process_application()
        if self.busy:
            self._after_idle = after
        else:
            after()
        self._notify_work_changed()

    def resume(self, *, notify: bool = True) -> None:
        self.closing = False
        if notify:
            self._notify_work_changed()

    def dispose(self) -> None:
        if self.busy:
            raise RuntimeError("Setup job must actually join before disposal")
        self.closing = True
        self._monitor.stop()
        self._delivery.detach()
