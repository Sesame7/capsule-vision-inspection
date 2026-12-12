"""Display representatives within one historical camera exposure."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from capsule_vision.inference import BoundingRect


@dataclass(frozen=True, slots=True)
class HistoryFinding:
    label: str
    bounding_rect: BoundingRect
    channels: tuple[int, ...]
    area: int | None = None
    filtered: bool = False


type FindingKey = tuple[int, str, bool | None]


def lower_view(box: BoundingRect, roi: BoundingRect | None) -> bool | None:
    return (
        None if roi is None else 2 * box.y + box.height >= 2 * (roi.y + roi.height // 2)
    )


def display_winners(
    findings: Sequence[HistoryFinding], rois: Mapping[int, BoundingRect | None]
) -> dict[FindingKey, int]:
    """Prefer a measurement, then largest area. Equal ranks retain stored order."""
    winners: dict[FindingKey, int] = {}
    ranks: dict[FindingKey, tuple[bool, int]] = {}
    for index, finding in enumerate(findings):
        rect = finding.bounding_rect
        rank = (
            finding.area is not None,
            finding.area if finding.area is not None else rect.width * rect.height,
        )
        for channel in finding.channels:
            key = channel, finding.label, lower_view(rect, rois.get(channel))
            if key not in ranks or rank > ranks[key]:
                winners[key], ranks[key] = index, rank
    return winners


def display_findings(
    findings: Sequence[HistoryFinding], rois: Mapping[int, BoundingRect | None]
) -> tuple[HistoryFinding, ...]:
    winners = display_winners(findings, rois)
    selected: dict[int, set[int]] = {}
    # Both area-writing formats store only measured winners. An older package can
    # lack the Run manifest while still carrying that authoritative pair.
    for (ch, label, view), index in winners.items():
        selected.setdefault(index, set()).add(ch)
        if view is not None:
            continue
        pair = [
            (i, f)
            for i, f in enumerate(findings)
            if ch in f.channels and f.label == label
        ]
        if len(pair) == 2 and all(f.area is not None for _, f in pair):
            centers = {2 * f.bounding_rect.y + f.bounding_rect.height for _, f in pair}
            if len(centers) == 2:
                for i, _ in pair:
                    selected.setdefault(i, set()).add(ch)
    return tuple(
        replace(
            f,
            channels=tuple(ch for ch in dict.fromkeys(f.channels) if ch in selected[i]),
        )
        for i, f in enumerate(findings)
        if i in selected
    )
