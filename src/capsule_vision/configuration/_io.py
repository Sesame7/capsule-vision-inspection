"""Private strict JSON decoding and single-file publication mechanics."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import ConfigurationIOError


class ConfigurationSourceChanged(ConfigurationIOError):
    """The target no longer matches the observation made for this publication."""


@dataclass(frozen=True, slots=True)
class ObservedConfiguration:
    state: Literal["valid", "missing", "unavailable"]
    content: bytes | None = None
    # An explicitly authorized repair may have no readable bytes to compare.
    file_identity: tuple[int, ...] = ()

    @classmethod
    def read(
        cls, path: Path, *, allow_unreadable: bool = False
    ) -> ObservedConfiguration:
        try:
            return cls("valid", path.read_bytes())
        except FileNotFoundError:
            return cls("missing")
        except OSError as exc:
            if not allow_unreadable:
                raise ConfigurationIOError(f"Read {path}: {exc}") from exc
            try:
                info = path.stat()
            except OSError:
                identity = ()
            else:
                identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            return cls("unavailable", file_identity=identity + (exc.errno or 0,))

    def revalidate(self, path: Path) -> None:
        actual = self.read(path, allow_unreadable=True)
        if self.content is not None:
            if actual.content == self.content:
                return
        elif self == actual:
            return
        raise ConfigurationSourceChanged(
            f"Configuration changed before publication: {path}; reload before Save"
        )


@dataclass(frozen=True, slots=True)
class ConfigurationPublication:
    """The codec's exact bytes, ready for the existing single-file publication."""

    path: Path
    content: bytes
    exclusive: bool = False
    create_parent: bool = False
    error_context: str = "Save"
    observed: ObservedConfiguration | None = None

    def publish(self) -> None:
        try:
            if self.create_parent:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(
                self.path,
                self.content,
                exclusive=self.exclusive,
                observed=self.observed,
            )
        except ConfigurationSourceChanged:
            raise
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigurationIOError(
                f"{self.error_context} {self.path}: {exc}"
            ) from exc


def read_json(
    path: Path, *, duplicate_message: str = "Duplicate JSON key: {key!r}"
) -> object:
    return decode_json(path.read_text(encoding="utf-8"), duplicate_message)


def decode_json(
    content: str, duplicate_message: str = "Duplicate JSON key: {key!r}"
) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(duplicate_message.format(key=key))
            result[key] = value
        return result

    return json.loads(content, object_pairs_hook=unique)


def atomic_write(
    path: Path,
    content: str | bytes,
    *,
    exclusive: bool = False,
    newline: str | None = None,
    observed: ObservedConfiguration | None = None,
) -> None:
    """Publish closed, flushed data; the caller owns parent and error policies."""
    temporary: Path | None = None
    try:
        if isinstance(content, str):
            content = content.replace(
                "\n", os.linesep if newline is None else newline or "\n"
            ).encode("utf-8")
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # A first Recipe's exclusive link checks absence atomically itself.
        if observed is not None and not (exclusive and observed.state == "missing"):
            observed.revalidate(path)
        if exclusive:
            os.link(temporary, path)
            temporary.unlink()
        else:
            os.replace(temporary, path)
    except (OSError, ValueError, TypeError) as exc:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(
                    f"Could not remove temporary file {temporary}: {cleanup_error}"
                )
        raise
