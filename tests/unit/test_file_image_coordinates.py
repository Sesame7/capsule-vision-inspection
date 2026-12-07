"""Coordinate-sensitive file inputs must agree with the stored, untagged raster."""

from pathlib import Path

import cv2
import numpy as np
import pytest
from numpy.typing import NDArray
from PIL import Image, TiffImagePlugin, TiffTags
from tests.support.application import WAIT
from tests.support.source_inputs import input_files
from visualize_inference import decode

from capsule_vision.application.composition import compose
from capsule_vision.application.folder_cache import AvailableMemory, FolderReplayCache
from capsule_vision.application.folder_replay import (
    FolderReplay,
    FolderSourceError,
    decode_image,
)
from capsule_vision.configuration import (
    CameraFolder,
    CameraSources,
    load_machine_layout,
    save_machine_layout,
)
from capsule_vision.configuration.drafts import MachineLayoutDraft
from capsule_vision.inference._validation import uint8_array


def six_bands(camera: int = 0) -> Image.Image:
    rgb = np.empty((20, 60, 3), dtype=np.uint8)
    for slot, level in enumerate((20, 60, 100, 140, 180, 220)):
        rgb[:, slot * 10 : (slot + 1) * 10] = level + camera
    # Distinct top/bottom colors expose vertical flips and BGR channel swaps.
    rgb[:5, :8] = (215, 64, 11)
    rgb[-4:, -8:] = (12, 108, 227)
    return Image.fromarray(rgb)


def orientation_tag(value: int) -> Image.Exif:
    exif = Image.Exif()
    exif[274] = value
    return exif


def untagged_bgr(path: Path) -> NDArray[np.uint8]:
    pixels = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert pixels is not None and pixels.shape[2] == 3 and pixels.dtype == np.uint8
    return uint8_array(pixels)


@pytest.mark.parametrize("suffix", [".jpg", ".png", ".tif"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_all_orientations_preserve_the_stored_raster(
    tmp_path: Path, suffix: str, orientation: int
) -> None:
    control, tagged = tmp_path / f"control{suffix}", tmp_path / f"原图{suffix}"
    image = six_bands()
    image.save(control)
    image.save(tagged, exif=orientation_tag(orientation))
    original = tagged.read_bytes()
    expected = untagged_bgr(control)
    np.testing.assert_array_equal(decode_image(tagged), expected)
    assert tagged.read_bytes() == original


@pytest.mark.parametrize("big_tiff", [False, True])
@pytest.mark.parametrize("dtype,marker", [("<u2", b"II"), (">u2", b"MM")])
def test_tiff_directory_and_sample_byte_order(
    tmp_path: Path, big_tiff: bool, dtype: str, marker: bytes
) -> None:
    gray = (np.arange(600).reshape(20, 30) % 251).astype(np.uint8)
    image = Image.fromarray((gray.astype(np.uint16) * 256).astype(dtype))
    control, tagged = tmp_path / "control.tiff", tmp_path / "tagged.tiff"
    info = TiffImagePlugin.ImageFileDirectory_v2()
    if big_tiff:
        # Use a full-width strip offset in both endian variants of the fixture.
        info[TiffImagePlugin.STRIPOFFSETS] = (0,)
        info.tagtype[TiffImagePlugin.STRIPOFFSETS] = TiffTags.LONG8
    image.save(control, big_tiff=big_tiff, tiffinfo=info)
    info[274] = 6
    image.save(tagged, big_tiff=big_tiff, tiffinfo=info)
    assert tagged.read_bytes()[:2] == marker
    expected = np.repeat(gray[:, :, None], 3, axis=2)
    np.testing.assert_array_equal(untagged_bgr(control), expected)
    np.testing.assert_array_equal(decode_image(tagged), expected)


def test_tag_does_not_make_an_out_of_bounds_camera_fit(tmp_path: Path) -> None:
    _, machine, _, _ = input_files(tmp_path)
    layout = load_machine_layout(machine).layout
    sources: list[CameraFolder] = []
    for camera in layout.cameras:
        folder = tmp_path / camera.camera_id
        folder.mkdir()
        image = six_bands()
        orientation = 1
        if camera.camera_id == "CAM3":
            # The tagged display would be wide enough. The stored raster is 20 px wide.
            image = image.transpose(Image.Transpose.ROTATE_90)
            orientation = 6
        image.save(folder / "view.jpg", exif=orientation_tag(orientation))
        sources.append(CameraFolder(camera.camera_id, folder.name))
    settings = CameraSources(tuple(sources))
    direct = FolderReplay(layout, settings, tmp_path)
    with pytest.raises(FolderSourceError, match="CAM3.*ROI"):
        direct.next_group()
    assert direct.indices == [0] * len(layout.cameras)
    cache = FolderReplayCache(
        memory=lambda: AvailableMemory(16 * 1024**3, 32 * 1024**3)
    )
    with pytest.raises(FolderSourceError, match="CAM3.*ROI"):
        cache.replay(layout, settings, tmp_path)


def test_replay_cache_explicit_inputs_and_tools_agree_at_roi_edges(
    tmp_path: Path,
) -> None:
    model, machine, recipe, _ = input_files(tmp_path)
    draft = MachineLayoutDraft(None, machine)
    for camera_id in draft.camera_ids:
        draft.initialize(camera_id, 60, 20)
    save_machine_layout(machine, draft.definition)
    layout = load_machine_layout(machine).layout
    expected: list[NDArray[np.uint8]] = []
    paths: list[Path] = []
    sources: list[CameraFolder] = []
    for index, camera in enumerate(layout.cameras):
        folder = tmp_path / camera.camera_id
        folder.mkdir()
        tagged = folder / "reference.jpg"
        control = tmp_path / f"control-{index}.jpg"
        image = six_bands(index)
        image.save(control)
        image.save(tagged, exif=orientation_tag(index + 2))
        expected.append(untagged_bgr(control))
        sources.append(CameraFolder(camera.camera_id, folder.name))
        paths.append(tagged)

    settings = CameraSources(tuple(reversed(sources)))
    direct = FolderReplay(layout, settings, tmp_path).next_group()
    cache = FolderReplayCache(
        memory=lambda: AvailableMemory(16 * 1024**3, 32 * 1024**3)
    )
    cached = cache.replay(layout, settings, tmp_path)
    loaded = cached.next_group()
    assert direct is not None and cached.cached and loaded is not None
    explicit = compose(model, machine, recipe, paths)
    try:
        frames = explicit.store.snapshot().frames
        assert tuple(frame.frame_id.camera_id for frame in frames) == layout.camera_ids
        for i, camera in enumerate(layout.cameras):
            for pixels in (
                direct[i],
                loaded[i],
                frames[i].image,
                decode(paths[i]),
            ):
                np.testing.assert_array_equal(pixels, expected[i])
            for slot in camera.slots:
                r = slot.rect
                roi = direct[i][r.y : r.y + r.height, r.x : r.x + r.width]
                assert roi.shape == (20, 10, 3)
                x = slot.slot * 10
                np.testing.assert_array_equal(
                    roi[[0, -1], [0, -1]], expected[i][[0, 19], [x, x + 9]]
                )
    finally:
        explicit.application.close().result(WAIT)
        assert explicit.application.join(WAIT)
