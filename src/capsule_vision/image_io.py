"""OpenCV file input for inspection and engineering coordinates."""

from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from cv2.typing import MatLike

# Byte order, offset width, and directory count width for TIFF and BigTIFF.
_TIFF_LAYOUTS: dict[bytes, tuple[Literal["little", "big"], int, int]] = {
    b"II*\x00": ("little", 4, 2),
    b"MM\x00*": ("big", 4, 2),
    b"II+\x00": ("little", 8, 8),
    b"MM\x00+": ("big", 8, 8),
}


def _ignore_tiff_orientation(data: memoryview) -> None:
    # OpenCV's TIFF codec applies Orientation internally even with IGNORE_ORIENTATION.
    layout = _TIFF_LAYOUTS.get(bytes(data[:4]))
    if layout is None:
        return
    order, offset_size, count_size = layout
    if offset_size == 8 and (
        int.from_bytes(data[4:6], order) != 8 or int.from_bytes(data[6:8], order) != 0
    ):
        return

    header_size = 2 * offset_size
    directory = int.from_bytes(data[offset_size:header_size], order)
    first = directory + count_size
    if directory < header_size or first > len(data):
        return
    count = int.from_bytes(data[directory:first], order)
    entry_size = 4 + 2 * offset_size
    end = first + count * entry_size
    if end > len(data):
        return

    # imdecode reads the first image. Set only its Orientation entry to one
    # inline SHORT with value 1 (top-left) before libtiff sees the private buffer.
    for entry in range(first, end, entry_size):
        if int.from_bytes(data[entry : entry + 2], order) == 274:
            data[entry + 2 : entry + entry_size] = (
                (3).to_bytes(2, order)
                + (1).to_bytes(offset_size, order)
                + (1).to_bytes(2, order)
                + bytes(offset_size - 2)
            )
            return


def read_stored_bgr(path: Path) -> MatLike | None:
    """Decode the file's stored pixel rows and columns using OpenCV BGR conversion."""
    encoded = np.fromfile(path, dtype=np.uint8)
    _ignore_tiff_orientation(memoryview(encoded))
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
