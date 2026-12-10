"""Complete local Audit comparisons from the two recorded configuration files."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from pathlib import Path
from typing import cast

from capsule_vision.communication.endpoints import FinsTcpEndpoint, FinsUdpEndpoint
from capsule_vision.communication.modbus_tcp import ModbusSettings
from capsule_vision.configuration import (
    CameraSources,
    MachineLayoutDefinition,
    load_camera_sources,
    load_machine_layout,
)
from capsule_vision.configuration.communication_preferences import (
    load_communication_preferences,
)
from capsule_vision.configuration.persistence import recorded_recipe
from capsule_vision.configuration.process_parameters import ProcessValues

# Schema field and its recorded camera/channel, label or parameter ID.
type FieldKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class FieldChange:
    field: str
    identity: str
    before: str | None
    after: str | None


@dataclass(frozen=True, slots=True)
class CompleteChanges:
    before_state: str
    rows: tuple[FieldChange, ...]
    recipe_name: str


def _leaves(
    value: object, path: str = "", identity: str = ""
) -> Iterator[tuple[FieldKey, str]]:
    if isinstance(value, MachineLayoutDefinition):
        for camera in value.layout.cameras:
            for slot in camera.slots:
                yield from _leaves(
                    slot.rect, identity=f"{camera.camera_id} · CH{slot.channel_id:02d}"
                )
    elif isinstance(value, CameraSources):
        for camera in value.cameras:
            yield from _leaves(camera, identity=camera.camera_id)
        for name in ("mode", "loop", "target_fps"):
            yield (name, ""), str(getattr(value, name))
    elif path == "process_parameters":
        for key, number in cast(ProcessValues, value):
            yield (path, key), str(number)
    elif path == "defaults.vimo.disabled_labels":
        for label in cast(tuple[str, ...], value):
            yield (path, label), label
    elif isinstance(value, Mapping):
        for label, number in cast(Mapping[str, int], value).items():
            yield (path, label), str(number)
    elif is_dataclass(value) and not isinstance(value, type):
        if isinstance(value, (FinsUdpEndpoint, FinsTcpEndpoint, ModbusSettings)):
            yield (
                (path + ".type", ""),
                {
                    "fins_udp": "FINS/UDP",
                    "fins_tcp": "FINS/TCP",
                    "modbus_tcp": "Modbus TCP",
                }[value.protocol],
            )
        for item in fields(value):
            key = f"{path}.{item.name}" if path else item.name
            # The reporting queue's capacity is not a file setting.
            if key != "reporting.settings.max_pending":
                yield from _leaves(getattr(value, item.name), key, identity)
    elif value is not None:
        yield (path, identity), str(value.value if isinstance(value, Enum) else value)


def complete_changes(
    artifact: str, resource: str, state: str, before: bytes | None, proposed: bytes
) -> CompleteChanges:
    def decode(content: bytes) -> object:
        if artifact == "recipe":
            return recorded_recipe(resource, content)
        path = Path(resource)
        if artifact == "machine":
            return load_machine_layout(path, content=content)
        if artifact == "sources":
            return load_camera_sources(path, content=content)
        return load_communication_preferences(path, content=content)

    old = (
        dict(_leaves(decode(before))) if state == "valid" and before is not None else {}
    )
    new = dict(_leaves(decode(proposed)))
    changes: list[FieldChange] = []
    for key in dict.fromkeys((*old, *new)):
        before_value, after_value = old.get(key), new.get(key)
        if before_value != after_value:
            changes.append(FieldChange(*key, before_value, after_value))
    return CompleteChanges(state, tuple(changes), new.get(("display_name", ""), ""))
