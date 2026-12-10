"""Single-owner configuration working copies; persistence is separate from activation."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from capsule_vision.inference import BoundingRect
from capsule_vision.inspection import CameraId
from capsule_vision.inspection.production import (
    CameraLayout,
    ChannelId,
    ChannelROI,
    InspectionLayout,
)
from capsule_vision.inspection.production.capsule import CapsuleSettings

from ._io import ConfigurationPublication, ObservedConfiguration
from .errors import ConfigurationError, ConfigurationIOError
from .models import (
    CheckConfiguration,
    ImageArchiveSettings,
    MachineLayoutDefinition,
    RecipeDefinition,
)
from .persistence import (
    load_camera_sources,
    load_machine_layout,
    machine_publication,
    sources_publication,
)
from .process_parameters import BUILTIN_PROCESS_CATALOG, ProcessCatalog
from .roi_geometry import fits, pixel
from .sources import CameraSources


@dataclass
class ImageArchiveDraft:
    root_directory: str = ""
    save_ok: bool = False
    save_ng: bool = False
    save_error: bool = False
    save_empty: bool = False

    @classmethod
    def from_settings(cls, value: ImageArchiveSettings) -> ImageArchiveDraft:
        return cls(
            value.root_directory,
            value.save_ok,
            value.save_ng,
            value.save_error,
            value.save_empty,
        )

    def to_settings(self) -> ImageArchiveSettings:
        return ImageArchiveSettings(
            self.root_directory,
            self.save_ok,
            self.save_ng,
            self.save_error,
            self.save_empty,
        )


@dataclass
class RecipeDraft:
    recipe_id: str
    display_name: str
    product_code: str | None = None
    model_id: str | None = None
    defaults: CheckConfiguration = field(default_factory=CheckConfiguration)

    capsule: CapsuleSettings = field(default_factory=CapsuleSettings)
    image_archive: ImageArchiveDraft = field(default_factory=ImageArchiveDraft)
    process_parameters: dict[str, str] = field(default_factory=dict[str, str])

    @classmethod
    def from_recipe(cls, recipe: RecipeDefinition) -> RecipeDraft:
        return cls(
            recipe.recipe_id,
            recipe.display_name,
            recipe.product_code,
            recipe.model_id,
            recipe.defaults,
            recipe.capsule,
            ImageArchiveDraft.from_settings(recipe.image_archive),
            {key: str(value) for key, value in recipe.process_parameters},
        )

    def to_recipe(
        self, process_catalog: ProcessCatalog = BUILTIN_PROCESS_CATALOG
    ) -> RecipeDefinition:
        return RecipeDefinition(
            self.recipe_id,
            self.display_name,
            self.defaults,
            self.product_code,
            self.model_id,
            capsule=self.capsule,
            image_archive=self.image_archive.to_settings(),
            process_parameters=process_catalog.parse_draft(self.process_parameters),
        )


class MachineLayoutDraft:
    def __init__(
        self,
        machine: MachineLayoutDefinition | None,
        path: Path | None,
        *,
        sources: CameraSources | None = None,
    ) -> None:
        self.path = path
        self.bounds: dict[CameraId, tuple[int, int]] = {}
        self._file_present = path is not None and path.exists()
        self._saved = machine
        self._saved_camera_ids = tuple(CameraId(f"CAM{i}") for i in range(1, 7))
        self.accept_saved_sources(sources)
        self.reset(machine)

    def accept_saved_sources(self, sources: CameraSources | None) -> None:
        """Remember an explicit saved selection without clearing any ROI edits."""
        if self.persisted:
            return
        default = tuple(CameraId(f"CAM{i}") for i in range(1, 7))
        selected = tuple(c.camera_id for c in sources.cameras) if sources else ()
        self._saved_camera_ids = (
            selected if selected in (default[:5], default) else default
        )

    def reset(self, machine: MachineLayoutDefinition | None) -> None:
        self._saved = machine
        self._camera_ids = (
            machine.layout.camera_ids if machine else self._saved_camera_ids
        )
        self._geometry = (
            {c.camera_id: c for c in machine.layout.cameras} if machine else {}
        )

    @property
    def persisted(self) -> bool:
        return self._saved is not None

    @property
    def saved_definition(self) -> MachineLayoutDefinition | None:
        return self._saved

    @property
    def saved(self) -> MachineLayoutDefinition:
        if self._saved is None:
            raise ConfigurationError("Save a complete MachineLayout before preparation")
        return self._saved

    @saved.setter
    def saved(self, machine: MachineLayoutDefinition) -> None:
        self._saved = machine

    @property
    def camera_ids(self) -> tuple[CameraId, ...]:
        return self._camera_ids

    @property
    def complete(self) -> bool:
        return all(c in self._geometry for c in self.camera_ids)

    @property
    def definition(self) -> MachineLayoutDefinition:
        if not self.complete:
            raise ConfigurationError(
                "ROI geometry is not initialized for every selected camera"
            )
        return MachineLayoutDefinition(
            InspectionLayout(tuple(self.camera(c) for c in self.camera_ids))
        )

    @definition.setter
    def definition(self, value: MachineLayoutDefinition) -> None:
        self._camera_ids = value.layout.camera_ids
        self._geometry = {c.camera_id: c for c in value.layout.cameras}

    @property
    def dirty(self) -> bool:
        if self._saved is None:
            return bool(self._geometry) or self.camera_ids != self._saved_camera_ids
        return not self.complete or self.definition != self._saved

    @property
    def needs_save(self) -> bool:
        """Include edits and a complete layout without a saved file."""
        return self.dirty or (
            self.path is not None and not self._file_present and self.complete
        )

    def rois(self, identity: CameraId) -> tuple[ChannelROI, ...]:
        camera = self._geometry.get(identity)
        return camera.slots if camera else ()

    def camera(self, identity: CameraId) -> CameraLayout:
        if identity not in self._geometry:
            raise ConfigurationError(f"{identity}: ROI geometry is not initialized")
        return self._geometry[identity]

    def initialize(self, camera: CameraId, width: int, height: int) -> bool:
        """Use real dimensions once; references never repair existing geometry."""
        if camera not in self.camera_ids or camera in self._geometry:
            return False
        if type(width) is not int or type(height) is not int or width < 6 or height < 1:
            raise ConfigurationError(
                "ROI initialization requires width >= 6 and height > 0"
            )
        index = self.camera_ids.index(camera)
        self._geometry[camera] = CameraLayout(
            camera,
            tuple(
                ChannelROI(
                    i,
                    ChannelId(index * 6 + i + 1),
                    BoundingRect(
                        i * width // 6, 0, (i + 1) * width // 6 - i * width // 6, height
                    ),
                )
                for i in range(6)
            ),
        )
        self.bounds[camera] = width, height
        return True

    def replace_rects(self, camera: CameraId, rects: tuple[BoundingRect, ...]) -> None:
        current = self.camera(camera)
        size = self.bounds.get(camera)
        if len(rects) != len(current.slots):
            raise ValueError("Every configured slot is required")
        if size is not None and any(not fits(r, size) for r in rects):
            raise ValueError("ROI exceeds reference bounds; operation rejected")
        self._geometry[camera] = replace(
            current,
            slots=tuple(
                replace(slot, rect=rect)
                for slot, rect in zip(current.slots, rects, strict=True)
            ),
        )

    def remove_camera_six(self) -> None:
        if len(self.camera_ids) != 6:
            raise ValueError("CAM6 is not configured")
        self._camera_ids = self.camera_ids[:5]
        self._geometry.pop(CameraId("CAM6"), None)

    def restore_camera_six(self) -> None:
        if len(self.camera_ids) != 5:
            raise ValueError("CAM6 is already configured")
        self._camera_ids = (*self.camera_ids, CameraId("CAM6"))
        # Existing saved machines retain their explicit CAM5 template operation.
        # First-run placeholders wait for CAM6's own actual dimensions.
        if self.persisted:
            self._geometry[CameraId("CAM6")] = CameraLayout(
                CameraId("CAM6"),
                tuple(
                    ChannelROI(slot.slot, ChannelId(31 + slot.slot), replace(slot.rect))
                    for slot in self.camera(CameraId("CAM5")).slots
                ),
            )

    def common_size(self, camera: CameraId, width: int, height: int) -> None:
        self.replace_rects(
            camera,
            tuple(
                BoundingRect(
                    pixel(s.rect.x + (s.rect.width - width) / 2),
                    pixel(s.rect.y + (s.rect.height - height) / 2),
                    width,
                    height,
                )
                for s in self.camera(camera).slots
            ),
        )

    def distribute(self, camera: CameraId) -> None:
        rects = [s.rect for s in self.camera(camera).slots]
        first, last = rects[0], rects[-1]
        ax, ay = first.x + first.width / 2, first.y + first.height / 2
        bx, by = last.x + last.width / 2, last.y + last.height / 2
        for index in range(1, len(rects) - 1):
            r = rects[index]
            t = index / (len(rects) - 1)
            rects[index] = BoundingRect(
                pixel(ax + (bx - ax) * t - r.width / 2),
                pixel(ay + (by - ay) * t - r.height / 2),
                r.width,
                r.height,
            )
        self.replace_rects(camera, tuple(rects))

    def save(
        self, *, publish: Callable[[ConfigurationPublication], None] | None = None
    ) -> None:
        if self.path is None:
            raise ValueError("No machine layout persistence path configured")
        observed = ObservedConfiguration.read(self.path)
        if self._file_present:
            if (
                not self.persisted
                or observed.content is None
                or load_machine_layout(self.path, content=observed.content)
                != self.saved
            ):
                raise ConfigurationError(
                    "MachineLayout changed/invalid on disk; reload before Save"
                )
        elif observed.state != "missing":
            raise ConfigurationError(
                "MachineLayout appeared on disk; reload before Save"
            )
        definition = self.definition
        for camera in definition.layout.cameras:
            size = self.bounds.get(camera.camera_id)
            if size is not None:
                try:
                    camera.validate_shape((size[1], size[0], 3))
                except ValueError as exc:
                    raise ConfigurationError(f"{camera.camera_id}: {exc}") from exc
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigurationIOError(f"Machine directory: {exc}") from exc
        publication = replace(
            machine_publication(self.path, definition), observed=observed
        )
        if publish is None:
            publication.publish()
        else:
            publish(publication)
        self.saved = definition
        self._file_present = True

    def discard(self) -> None:
        self.reset(self._saved)

    def load_saved(
        self,
        machine: MachineLayoutDefinition | None,
        *,
        sources: CameraSources | None = None,
    ) -> None:
        self._saved = machine
        self.accept_saved_sources(sources)
        self.reset(machine)
        self._file_present = self.path is not None and self.path.exists()


class CameraSourceDraft:
    def __init__(self, sources: CameraSources | None, path: Path) -> None:
        self.saved = self.definition = (
            sources if sources is not None else CameraSources()
        )
        self.persisted = sources is not None
        self.path = path
        self._file_present = path.exists()

    @property
    def dirty(self) -> bool:
        return self.definition != self.saved

    @property
    def needs_save(self) -> bool:
        """Include first publication of an unchanged source definition."""
        return not (self.persisted and self._file_present) or self.dirty

    def set_folder(self, camera: CameraId, folder: str) -> None:
        row = replace(self.definition.camera(camera), folder=folder)
        self.definition = replace(
            self.definition,
            cameras=tuple(c for c in self.definition.cameras if c.camera_id != camera)
            + (row,),
        )

    def set_loop(self, enabled: bool) -> None:
        self.definition = replace(self.definition, loop=enabled)

    def set_fps(self, value: float) -> None:
        self.definition = replace(self.definition, target_fps=value)

    def set_mode(self, mode: Literal["folder", "basler"]) -> None:
        self.definition = replace(self.definition, mode=mode)

    def set_serial(self, camera: CameraId, serial: str) -> None:
        row = replace(self.definition.camera(camera), basler_serial=serial)
        self.definition = replace(
            self.definition,
            cameras=tuple(c for c in self.definition.cameras if c.camera_id != camera)
            + (row,),
        )

    def save(
        self, *, publish: Callable[[ConfigurationPublication], None] | None = None
    ) -> None:
        observed = ObservedConfiguration.read(self.path)
        if self._file_present:
            if (
                not self.persisted
                or observed.content is None
                or load_camera_sources(self.path, content=observed.content)
                != self.saved
            ):
                raise ConfigurationError(
                    "Sources changed/invalid on disk; reload before Save"
                )
        elif observed.state != "missing":
            raise ConfigurationError("Sources appeared on disk; reload before Save")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigurationIOError(f"Sources directory: {exc}") from exc
        publication = replace(
            sources_publication(self.path, self.definition), observed=observed
        )
        if publish is None:
            publication.publish()
        else:
            publish(publication)
        self.saved = self.definition
        self.persisted = self._file_present = True

    def discard(self) -> None:
        self.definition = self.saved

    def load_saved(self, sources: CameraSources | None) -> None:
        self.saved = self.definition = (
            sources if sources is not None else CameraSources()
        )
        self.persisted = sources is not None
        self._file_present = self.path.exists()
