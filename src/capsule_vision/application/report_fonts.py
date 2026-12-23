"""Embedded report text with per-script fallback, shaping and logical PDF text."""

import os
import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache, partial
from itertools import groupby
from pathlib import Path
from typing import cast

import regex  # pyright: ignore[reportMissingTypeStubs] -- Unicode grapheme segmentation.
from bidi.algorithm import get_display  # pyright: ignore[reportMissingTypeStubs] -- bidi has inline hints.
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import (
    ShapeData,
    TTFError,
    TTFont,
    shapeStr,  # pyright: ignore[reportUnknownVariableType] -- missing return type in types-reportlab.
)
from reportlab.pdfgen.canvas import Canvas

from .report_scope import ReportFontError

# Only load fonts used by this workstation's reports. Never look up paths
# supplied by a record or embed a replacement character for a missing name.
_WINDOWS_FONTS = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
_CHINESE = ("Deng.ttf", "msyh.ttc", "simhei.ttf", "simsun.ttc")
_LATIN = ("segoeui.ttf", "arial.ttf", "tahoma.ttf")
_SCRIPTS = {
    "HANGUL": ("malgun.ttf", "gulim.ttc", "NotoSansKR-VF.ttf"),
    "HIRAGANA": ("meiryo.ttc", "YuGothM.ttc"),
    "KATAKANA": ("meiryo.ttc", "YuGothM.ttc"),
    "HALFWIDTH": ("meiryo.ttc", "YuGothM.ttc"),
    "CJK": (
        "msyh.ttc",
        "simsun.ttc",
        "msjh.ttc",
        "meiryo.ttc",
        "YuGothM.ttc",
        "malgun.ttf",
    ),
    "THAI": ("LeelawUI.ttf", "tahoma.ttf"),
    "LAO": ("LeelawUI.ttf", "LaoUI.ttf"),
    "KHMER": ("LeelawUI.ttf",),
    "MYANMAR": ("mmrtext.ttf",),
    "ETHIOPIC": ("ebrima.ttf", "nyala.ttf"),
    "GEORGIAN": ("segoeui.ttf", "sylfaen.ttf"),
    "ARMENIAN": ("segoeui.ttf", "sylfaen.ttf"),
}
_INDIC = {
    "DEVANAGARI",
    "BENGALI",
    "TAMIL",
    "TELUGU",
    "SINHALA",
    "KANNADA",
    "GUJARATI",
    "MALAYALAM",
    "GURMUKHI",
    "ORIYA",
}
_SHAPED = _INDIC | {"ARABIC", "HEBREW", "THAI", "LAO", "KHMER", "MYANMAR"}


@dataclass(frozen=True)
class _Font:
    name: str
    coverage: frozenset[int]


@cache
def _load(filename: str) -> _Font | None:
    path = _WINDOWS_FONTS / filename
    if not path.is_file():
        return None
    name = "CapsuleReport-" + path.stem
    try:
        font = TTFont(name, str(path))
    except OSError, TTFError:
        # Unreadable or non-embeddable faces need not block another usable face.
        return None
    pdfmetrics.registerFont(font)  # pyright: ignore[reportUnknownMemberType] -- registerFont accepts TTFont.
    cmap = cast(Mapping[int, int], font.face.charToGlyph)
    # HarfBuzz can allocate private-use codes later. They are not input glyphs.
    return _Font(name, frozenset(cp for cp, gid in cmap.items() if gid))


def _base() -> _Font:
    # English-only exports must also work without the optional Chinese fonts.
    for filename in (*_CHINESE, *_LATIN):
        if font := _load(filename):
            return font
    raise ReportFontError()


def base_font() -> str:
    return _base().name


def _choose(script: str, value: str) -> _Font | None:
    chars = set(map(ord, value))
    if chars <= _base().coverage:
        return _base()
    files = ("Nirmala.ttf",) if script in _INDIC else _SCRIPTS.get(script, ())
    for filename in (*files, *_LATIN, "seguisym.ttf"):
        if (font := _load(filename)) and chars <= font.coverage:
            return font
    return None


def _required(script: str, cluster: str) -> _Font:
    font = _choose(script, cluster)
    if font is None:
        raise ReportFontError(cluster)
    return font


def _graphemes(value: str) -> list[str]:
    # This expression has no capture groups, so the result contains strings.
    return cast(list[str], regex.findall(r"\X", value))  # pyright: ignore[reportUnknownMemberType]


def _script(cluster: str) -> str:
    return unicodedata.name(cluster[0], "UNKNOWN").split(" ", 1)[0]


# Keep ISO timestamps (including UTC offsets), register lists and account
# suffixes in their recorded order even after an Arabic field label.
_LTR_FIELD = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9:+-]+)?|[0-9]+(?:, [0-9]+)+|\([A-Za-z0-9_. -]+\)"
)


def _pieces(value: str) -> Iterator[str]:
    if not any(unicodedata.bidirectional(c) in {"AL", "R"} for c in value):
        yield value
        return
    # Resolve each line by its first strong character, including mirrored
    # punctuation. Direction marks are for layout only, never glyphs. Feed
    # RTL words back to HarfBuzz in logical order for contextual shaping.
    marked = _LTR_FIELD.sub("\u200e\\g<0>\u200e", value)
    visual = get_display(marked)
    assert isinstance(visual, str)
    visual = visual.replace("\u200e", "")
    rtl = r"((?:[\p{bc=NSM}\u200c\u200d]*[\p{bc=R}\p{bc=AL}])+)"
    parts = cast(list[str], regex.split(rtl, visual))  # pyright: ignore[reportUnknownMemberType]
    for i, part in enumerate(parts):
        if part:
            yield part[::-1] if i % 2 else part


@dataclass(frozen=True)
class _Span:
    font: str
    text: str
    width: float


def _span(font: _Font, value: str, size: float, shape: bool) -> _Span:
    if shape:
        # ReportLab exposes the positioned advances only on ShapedStr.
        shaped = cast(str, shapeStr(value, font.name, size, force=True))
        positions = cast(Sequence[ShapeData], getattr(shaped, "__shapeData__", None))
        if not positions:
            raise ReportFontError()
        return _Span(
            font.name, shaped, sum(p.x_advance for p in positions) * size / 1000
        )
    return _Span(font.name, value, pdfmetrics.stringWidth(value, font.name, size))


def _spans(value: str, size: float) -> Iterator[_Span]:
    base = _base()
    if set(map(ord, value)) <= base.coverage and (
        value.isascii()
        or all(
            _script(c) not in _SHAPED and not unicodedata.combining(c) for c in value
        )
    ):
        yield _span(base, value, size, False)
        return
    for part in _pieces(value):
        for script, segments in groupby(_graphemes(part), _script):
            chunk = "".join(segments)
            shape = script in _SHAPED or any(unicodedata.combining(c) for c in chunk)
            if face := _choose(script, chunk):
                yield _span(face, chunk, size, shape)
            else:
                # A single script can span several installed CJK fonts.
                for font, group in groupby(
                    _graphemes(chunk), partial(_required, script)
                ):
                    yield _span(font, "".join(group), size, shape)


def text_width(value: str, size: float) -> float:
    return sum(s.width for s in _spans(value, size))


def draw_line(
    canvas: Canvas, x: float, y: float, value: str, size: float, *, right: bool = False
) -> None:
    spans = list(_spans(value, size))
    if right and len(spans) == 1 and type(spans[0].text) is str:
        canvas.setFont(spans[0].font, size)
        canvas.drawRightString(x, y, spans[0].text)
        return
    if right:
        x -= sum(s.width for s in spans)
    logical = "".join(s.text for s in spans) != value
    if logical:
        # A shaped glyph may represent several characters. Keep the exact
        # source for copying and accessible readers, encoded as a PDF hex string.
        canvas.addLiteral(
            f"/Span << /ActualText <FEFF{value.encode('utf-16-be').hex()}> >> BDC"
        )
    for span in spans:
        canvas.setFont(span.font, size)
        canvas.drawString(x, y, span.text)
        x += span.width
    if logical:
        canvas.addLiteral("EMC")


def wrap_text(value: str, width: float, size: float) -> list[str]:
    """Wrap only between graphemes using exactly the advances used for painting."""
    lines: list[str] = []
    for paragraph in value.splitlines() or [""]:
        if not paragraph:
            lines.append("")
            continue
        units = _graphemes(paragraph)
        start = 0
        while start < len(units):
            # Limit probes to the current line even for very long recorded labels.
            lo, hi = start, min(len(units), start + max(1, int(2 * width / size)))
            while text_width("".join(units[start:hi]), size) <= width:
                lo = hi
                if hi == len(units):
                    break
                hi = min(len(units), start + 2 * (hi - start))
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if text_width("".join(units[start:mid]), size) <= width:
                    lo = mid
                else:
                    hi = mid
            end = max(start + 1, lo)
            line = "".join(units[start:end])
            if end < len(units) and units[end] == " ":
                # The last word fits exactly. Consume its separator without
                # moving that word to the next line.
                end += 1
            elif end < len(units):
                split = line.rfind(" ")
                # A short first word is still preferable to splitting the next
                # word mid-letter. Unspaced text falls back to grapheme breaks.
                if split > 0:
                    end = start + len(_graphemes(line[:split])) + 1
                    line = line[:split]
            lines.append(line)
            start = end
    return lines
