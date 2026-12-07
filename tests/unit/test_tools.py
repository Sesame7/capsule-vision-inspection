"""Maintained tool behavior without SDK, GPU or reference assets."""

import hashlib
from pathlib import Path

import numpy as np
import pytest
from tests.support.application import WAIT
from tests.support.source_inputs import input_files
from visualize_inference import decode, image_paths, render, save_png

from capsule_vision.application import ApplicationState
from capsule_vision.application.composition import compose as compose_application
from capsule_vision.application.production_application import (
    SourceProductionApplication,
)
from capsule_vision.configuration import load_machine_layout
from capsule_vision.configuration.drafts import MachineLayoutDraft
from capsule_vision.inference import BoundingRect, ImageResult, RotatedRect


def test_pool_order_decode_and_failure(tmp_path: Path) -> None:
    pixels = np.zeros((5, 7, 3), dtype=np.uint8)
    save_png(tmp_path / "b.png", pixels)
    save_png(tmp_path / "A.PNG", pixels)
    (tmp_path / "0-corrupt.png").write_bytes(b"not an image")
    (tmp_path / "ignored.txt").write_text("ignored")
    assert [p.name for p in image_paths(tmp_path)] == [
        "0-corrupt.png",
        "A.PNG",
        "b.png",
    ]
    assert np.array_equal(decode(tmp_path / "A.PNG"), pixels)
    with pytest.raises(ValueError, match="Cannot decode"):
        decode(tmp_path / "0-corrupt.png")


def test_overlay_uses_actual_mask_id_without_moving_image() -> None:
    image = np.full((8, 9, 3), 100, dtype=np.uint8)
    mask = np.zeros((8, 9), dtype=np.uint8)
    mask[3, 4] = 17  # Intentionally not the reference model's ID.
    result = ImageResult(
        image_shape=(8, 9, 3),
        label_map={"黑点": 17},
        regions=(),
        mask=mask,
        roi=BoundingRect(0, 0, 9, 8),
        rotated_roi=RotatedRect(4, 3, 9, 8, 0),
        module_id="test",
    )
    overlay = render(image, result)
    assert overlay.shape[0] > image.shape[0]  # Legend below, no resizing.
    assert np.array_equal(overlay[3, 4], [62, 60, 145])  # 60% BGR + 40% (5,0,212).
    assert np.array_equal(overlay[2, 4], image[2, 4])
    assert np.all(image == 100)
    assert mask[3, 4] == 17


@pytest.mark.parametrize("width,height", [(1056, 960), (641, 37), (7, 3), (6, 1)])
def test_initial_machine_partitions_cover_every_pixel(
    tmp_path: Path, width: int, height: int
) -> None:
    # Distinct dimensions ensure each camera uses its own reference, not CAM1's.
    images = tuple(
        np.zeros((height + i, width + i, 3), dtype=np.uint8) for i in range(6)
    )
    path = tmp_path / "machine.tsv"
    draft = MachineLayoutDraft(None, path)
    for camera_id, image in zip(draft.camera_ids, images, strict=True):
        draft.initialize(camera_id, image.shape[1], image.shape[0])
    draft.save()
    machine = load_machine_layout(path).layout
    assert machine.camera_ids == tuple(f"CAM{i}" for i in range(1, 7))
    for index, (camera, image) in enumerate(zip(machine.cameras, images, strict=True)):
        h, w = image.shape[:2]
        camera.validate_shape((h, w, 3))
        coverage = np.zeros((h, w), dtype=np.uint8)
        for slot, roi in enumerate(camera.slots):
            rect = roi.rect
            assert roi.slot == slot and roi.channel_id == index * 6 + slot + 1
            assert rect.y == 0 and rect.height == h and rect.width > 0
            assert rect.x >= 0 and rect.x + rect.width <= w
            coverage[:, rect.x : rect.x + rect.width] += 1
        assert np.all(coverage == 1)  # No missing or multiply covered pixels.
        assert (
            max(r.rect.width for r in camera.slots)
            - min(r.rect.width for r in camera.slots)
            <= 1
        )
    if width == 1056:
        assert [r.rect for r in machine.cameras[0].slots] == [
            BoundingRect(x, 0, 176, 960) for x in (0, 176, 352, 528, 704, 880)
        ]


def test_explicit_composition_failure_releases_created_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owners: list[SourceProductionApplication] = []

    def fail(self: SourceProductionApplication, _candidate: object) -> None:
        owners.append(self)
        raise RuntimeError("Injected configuration failure")

    monkeypatch.setattr(SourceProductionApplication, "configure", fail)
    with pytest.raises(RuntimeError, match="Injected configuration failure"):
        compose_application(*input_files(tmp_path))
    assert len(owners) == 1 and owners[0].join(0)
    assert owners[0].snapshot().state is ApplicationState.CLOSED


def test_explicit_images_are_frozen_in_camera_order_and_originals_unchanged(
    tmp_path: Path,
) -> None:
    model, machine, recipe, paths = input_files(tmp_path)
    hashes = {path: hashlib.sha256(path.read_bytes()).digest() for path in paths}
    composition = compose_application(model, machine, recipe, paths)
    try:
        assert composition.editor.cli_sources
        frames = composition.store.snapshot().frames
        assert tuple(f.frame_id.camera_id for f in frames) == tuple(
            f"CAM{i}" for i in range(1, 7)
        )
        for index, frame in enumerate(frames):
            assert frame.generation == 0 and not frame.image.flags.writeable
            assert np.all(frame.image == index + 1)
        assert {
            path: hashlib.sha256(path.read_bytes()).digest() for path in paths
        } == hashes
    finally:
        composition.application.close().result(WAIT)
        assert composition.application.join(WAIT)
