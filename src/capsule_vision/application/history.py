"""Best-effort, bounded Production history; one SQLite owner, no Qt or pixels."""

import json
import sqlite3
import zlib
from collections import deque
from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import AbstractContextManager, closing
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Condition, Event, Thread
from time import time
from typing import Protocol, cast

from capsule_vision.communication.reporting import (
    CompletedReportingBatch,
    ReportingSettings,
)
from capsule_vision.diagnostics import RuntimeDiagnostics
from capsule_vision.inference import BoundingRect
from capsule_vision.inspection.production import (
    CameraInspectionResult,
    ProductionInspectionResult,
    ViMoFinding,
)
from capsule_vision.inspection.production.layout import valid_rect

from . import (
    alarm_records,
    archive_links,
    batch_records,
    batch_review,
    defect_records,
    filtered_evidence,
    ng_capsule_sort,
    ng_capsules,
    records_query,
    run_configuration,
)
from .alarm_records import AlarmEvent, AlarmQuery, AlarmRecord
from .alarm_report import AlarmReportRequest
from .alarm_report import capture as capture_alarm
from .archive_links import PublishedImage
from .audit import AuditRecord, AuditTrail, AuditUnavailable
from .batch_records import BatchSelection
from .batch_review import (
    BatchDetail,
    BatchInformation,
    BatchInformationConflict,
    BatchList,
    BatchSetup,
    StartAccount,
)
from .history_findings import HistoryFinding as HistoryFinding
from .history_findings import display_findings
from .identity_models import IdentityError
from .inspection_summary import InspectionSummary, ReviewSignature
from .models import ApplicationStateError, ConfigurationIdentity
from .records_query import BatchChoices, RecordsScope
from .report_scope import HistoryQuery as HistoryQuery
from .report_scope import (
    ReportRequest,
    business_mask,
    capture_report,
    register_result_filter,
    validate_batch_report_request,
)
from .report_scope import ResultFilter as ResultFilter

HISTORY_SCHEMA_VERSION = 4


@dataclass(frozen=True, slots=True)
class HistoryContext:
    completed_at: float  # Host wall-clock observation, never camera/monotonic time.
    batch_segment: str
    batch_label: str | None
    run_id: str
    active: ConfigurationIdentity
    recipe_name: str | None = None  # Current records may omit a display name.


@dataclass(frozen=True, slots=True)
class HistoryChannel:
    camera: str
    slot: int
    channel: int
    business: str
    technical: str
    judgment: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HistoryImageEvidence:
    size: tuple[int, int] | None  # Original image width, height.
    findings: tuple[HistoryFinding, ...]


@dataclass(frozen=True, slots=True)
class HistoryCamera:
    camera: str
    technical: str
    judgment: str
    reasons: tuple[str, ...]
    unassigned_labels: tuple[str, ...]
    image_path: Path | None = None
    image_evidence: HistoryImageEvidence | None = None


@dataclass(frozen=True, slots=True)
class HistoryRecord:
    record_id: int
    context: HistoryContext
    cycle_id: int
    status: str
    technical: str
    judgment: str
    channels: tuple[HistoryChannel, ...]
    cameras: tuple[HistoryCamera, ...]
    group_first_cycle: int | None = None
    group_slot: int | None = None
    group_size: int | None = None


@dataclass(frozen=True, slots=True)
class HistoryPageData:
    records: tuple[HistoryRecord, ...]
    # Recent segments in date scope, with earliest retained completion per segment.
    batches: tuple[tuple[str, str | None, float], ...]
    more: bool


class HistoryReader(Protocol):
    """The bounded Records queries shared by production and portable review."""

    def query(self, query: HistoryQuery | None = None) -> Future[HistoryPageData]: ...

    def ng_capsule_page(
        self,
        scope: RecordsScope,
        cursor: ng_capsules.CapsuleRow | None = None,
        newer: bool = False,
        mode: ng_capsules.CapsuleFilter = ng_capsules.CapsuleFilter.NG,
        area_label: str | None = None,
        *,
        include_area_labels: bool = False,
    ) -> Future[ng_capsules.CapsulePage]: ...

    def ng_capsule_detail(
        self, key: ng_capsules.CapsuleKey
    ) -> Future[ng_capsules.CapsuleDetail | None]: ...

    def batch_page(
        self,
        *,
        cursor: tuple[float, str] | None = None,
        newer: bool = False,
        since: int | None = None,
        until: int | None = None,
        batch: str | None = None,
        unbatched: bool = False,
    ) -> Future[BatchList]: ...

    def batch_detail(
        self, batch: str, offset: int = 0, run_anchor: int | None = None
    ) -> Future[BatchDetail]: ...

    def batch_choices(
        self,
        scope: RecordsScope,
        search: str = "",
        cursor: tuple[float, str] | None = None,
        *,
        alarm_revision: int | None = None,
    ) -> Future[BatchChoices]: ...


@dataclass(frozen=True, slots=True)
class HistorySnapshot:
    ready: bool
    accepting: bool
    thread_alive: bool
    pending: int
    accepted: int
    persisted: int
    dropped: int
    failed: int
    error: str
    images_linked: int = 0
    image_links_lost: int = 0
    image_link_error: str = ""


@dataclass(frozen=True, slots=True)
class HistorySubmission:
    context: HistoryContext
    result: ProductionInspectionResult


@dataclass(frozen=True, slots=True)
class _Read:
    query: HistoryQuery
    future: Future[HistoryPageData]
    scan: CyclePageScan | None

    def fail(self, error: BaseException) -> None:
        if self.scan is None or self.future.set_running_or_notify_cancel():
            self.future.set_exception(error)


@dataclass(frozen=True, slots=True)
class _Operation:
    execute: Callable[[sqlite3.Connection], None]
    failed: Callable[[BaseException], None]
    read_only: bool


@dataclass(frozen=True, slots=True)
class _Fact:
    run: str
    write: Callable[[sqlite3.Connection], object]


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("Invalid History detail array")
    return cast(list[object], value)


def _strings(value: object) -> tuple[str, ...]:
    values = _items(value)
    if not all(isinstance(item, str) for item in values):
        raise ValueError("Invalid History reason codes")
    return cast(tuple[str, ...], tuple(values))


def _camera_detail(camera: CameraInspectionResult) -> list[object]:
    row: list[object] = [
        str(camera.camera_id),
        camera.assessment.technical_status.name,
        camera.assessment.judgment.name,
        (camera.collection_issue.code,) if camera.collection_issue else (),
        tuple(dict.fromkeys(f.label for f in camera.unassigned_findings)),
    ]
    # Consume the channel's effective assignments, after filtering and occupancy.
    by_finding: dict[ViMoFinding, list[int]] = {}
    for assignment in camera.assigned_findings:
        by_finding.setdefault(assignment.finding, []).append(assignment.channel_id)
    if by_finding:
        shape = camera.image_shape
        row.append(
            (
                (shape[1], shape[0]) if shape is not None else None,
                [
                    (
                        finding.label,
                        (
                            finding.bounding_rect.x,
                            finding.bounding_rect.y,
                            finding.bounding_rect.width,
                            finding.bounding_rect.height,
                        ),
                        tuple(dict.fromkeys(channels)),
                        finding.area,
                    )
                    for finding, channels in by_finding.items()
                ],
            )
        )
    return row


def _image_evidence(value: object, ng_channels: set[int]) -> HistoryImageEvidence:
    dimensions, findings = _items(value)
    size = None
    if dimensions is not None:
        width, height = _items(dimensions)
        if type(width) is not int or type(height) is not int or min(width, height) <= 0:
            raise ValueError("Invalid History image dimensions")
        size = (width, height)
    decoded: list[HistoryFinding] = []
    for entry in _items(findings):
        fields = _items(entry)
        if len(fields) == 4:
            label, coordinates, associations, area = fields
            if type(area) is not int or area < 0:
                raise ValueError("Invalid History Mask Area")
        else:
            label, coordinates, associations = fields
            area = None
        rect = BoundingRect(
            *cast(tuple[int, int, int, int], tuple(_items(coordinates)))
        )
        valid_rect(rect)
        channels = _items(associations)
        if (
            not isinstance(label, str)
            or not label.strip()
            or not channels
            or any(
                type(channel) is not int or channel not in ng_channels
                for channel in channels
            )
            or (
                size is not None
                and (rect.x + rect.width > size[0] or rect.y + rect.height > size[1])
            )
        ):
            raise ValueError("Invalid History finding evidence")
        decoded.append(
            HistoryFinding(label, rect, cast(tuple[int, ...], tuple(channels)), area)
        )
    return HistoryImageEvidence(size, tuple(decoded))


def _display_evidence(
    value: object, rois: dict[int, BoundingRect | None]
) -> HistoryImageEvidence:
    evidence = _image_evidence(value, set(rois))
    if len(evidence.findings) < 2:
        return evidence
    size = evidence.size
    geometry = {
        ch: roi
        for ch, roi in rois.items()
        if roi is not None
        and (
            size is None
            or (roi.x + roi.width <= size[0] and roi.y + roi.height <= size[1])
        )
    }
    return HistoryImageEvidence(size, display_findings(evidence.findings, geometry))


def _history_batches(
    connection: sqlite3.Connection, query: HistoryQuery, high_id: int | None
) -> tuple[tuple[str, str | None, float], ...]:
    clauses: list[str] = []
    args: list[object] = []
    for field, op, value in (
        ("completed_at", ">=", query.since),
        ("completed_at", "<", query.until),
    ):
        if value is not None:
            clauses.append(f"{field} {op} ?")
            args.append(value)
    first_bound = ""
    if high_id is not None:
        first_bound = " AND first.id <= ?"
        clauses.append("id <= ?")
        args = [high_id, *args, high_id]
    date_where = " WHERE " + " AND ".join(clauses) if clauses else ""
    batches = cast(
        list[tuple[str, str | None, float]],
        connection.execute(
            "SELECT batch_segment,batch_label,(SELECT MIN(first.completed_at) "
            f"FROM cycles AS first WHERE first.batch_segment=cycles.batch_segment{first_bound}) FROM cycles"
            + date_where
            + " GROUP BY batch_segment ORDER BY MAX(completed_at) DESC LIMIT 100",
            args,
        ).fetchall(),
    )
    return tuple(batches)


def _page_rows(
    connection: sqlite3.Connection,
    clauses: list[str],
    args: list[object],
    query: HistoryQuery,
) -> list[tuple[object, ...]]:
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    order = "ASC" if query.newer else "DESC"
    return cast(
        list[tuple[object, ...]],
        connection.execute(
            "SELECT id,completed_at,batch_segment,batch_label,run_id,cycle_id,recipe_id,model_id,model_sha,"
            "status,technical,judgment,detail,m.first_cycle,m.slot,"
            "CASE WHEN m.run IS NULL THEN NULL WHEN r.reporting_mode='single_cycle' THEN 1 ELSE 4 END FROM cycles "
            "LEFT JOIN group_members m ON m.run=cycles.run_id AND m.cycle=cycles.cycle_id "
            "LEFT JOIN runs r ON r.uuid=m.run"
            + where
            + f" ORDER BY completed_at {order},id {order} LIMIT ?",
            [*args, query.limit + 1],
        ).fetchall(),
    )


def _history_page(
    connection: sqlite3.Connection,
    query: HistoryQuery,
    rows: list[tuple[object, ...]],
    high_id: int | None,
    has_images: bool,
    on_image_failure: Callable[[sqlite3.Error], None] | None,
) -> HistoryPageData:
    visible = rows[: query.limit]
    images: dict[tuple[int, str], Path] = {}
    if has_images and visible:
        try:
            images = archive_links.for_page(
                connection, tuple(cast(int, row[0]) for row in visible)
            )
        except sqlite3.Error as exc:
            if on_image_failure is None:
                raise
            on_image_failure(exc)
    geometry = {
        run: ng_capsules.frozen_rois(connection, run)
        for run in {str(r[4]) for r in visible}
    }
    records = tuple(
        _decode_history_record(row, images, geometry[str(row[4])]) for row in visible
    )
    return HistoryPageData(
        tuple(reversed(records)) if query.newer else records,
        _history_batches(connection, query, high_id),
        len(rows) > query.limit,
    )


_CYCLES_PER_READ = 128


class CyclePageScan:
    """Keyset walk over immutable Cycle identities. Keep only page IDs and one lookahead."""

    def __init__(self, query: HistoryQuery) -> None:
        self.query = query
        self._cursor = query.cursor
        self._high_id: int | None = None
        self._end: tuple[float, int] | None = None
        self._matches: list[int] = []

    def _candidates(
        self, db: sqlite3.Connection, end: tuple[float, int], high_id: int
    ) -> Generator[tuple[float, int, bool]]:
        query = self.query
        after, through, order = (
            (">", "<=", "ASC") if query.newer else ("<", ">=", "DESC")
        )
        near = query.since if query.newer else query.until
        near_op = ">=" if query.newer else "<"
        spans: list[tuple[str, list[object]]] = []
        if self._cursor is not None:
            beyond = self._cursor >= end if query.newer else self._cursor <= end
            if beyond:
                return
            stamp, record_id = self._cursor
            if near is None or (stamp >= near if query.newer else stamp < near):
                # SQLite can seek on both index columns with timestamp equality.
                # A tuple inequality alone revisits long runs of tied timestamps.
                spans.append((f"completed_at = ? AND id {after} ?", [stamp, record_id]))
                near, near_op = stamp, after
        dates, values = f"completed_at {through} ?", [end[0]]
        if near is not None:
            dates += f" AND completed_at {near_op} ?"
            values.append(near)
        spans.append((dates, list(values)))
        batch = "batch_segment = ? AND " if query.batch_segment is not None else ""
        prefix: list[object] = [high_id]
        if query.batch_segment is not None:
            prefix.append(query.batch_segment)
        eligible = "id <= ?" + (" AND batch_label IS NULL" if query.unbatched else "")
        scalar = " OR ".join(query.scalar_terms())
        detail = "CAST(detail AS BLOB)"
        evidence = f"CASE WHEN {scalar} THEN 1 ELSE {detail} END" if scalar else detail
        mask = query.business_bits
        remaining = _CYCLES_PER_READ
        for span, args in spans:
            # LIMIT applies to raw keys, including nonmatches. Excluding new
            # IDs and evaluating OR membership never prolongs this index walk.
            with closing(
                db.execute(
                    f"SELECT completed_at,id,CASE WHEN {eligible} THEN {evidence} END "
                    f"FROM cycles WHERE {batch}{span} ORDER BY completed_at {order},id {order} LIMIT ?",
                    [*prefix, *args, remaining],
                )
            ) as candidates:
                for stamp, record_id, fact in candidates:
                    position = (stamp, record_id)
                    beyond = position > end if query.newer else position < end
                    if beyond:
                        return
                    remaining -= 1
                    # sqlite3 steps ahead before returning each row. Decode only
                    # the current candidate so rows after the lookahead stay unread.
                    matches = (
                        bool(business_mask(fact) & mask)
                        if isinstance(fact, bytes)
                        else fact == 1
                    )
                    yield stamp, record_id, matches
            if not remaining:
                return

    def advance(
        self,
        db: sqlite3.Connection,
        *,
        has_images: bool,
        on_image_failure: Callable[[sqlite3.Error], None] | None = None,
    ) -> HistoryPageData | None:
        query = self.query
        if self._high_id is None:
            # An insert can be backdated anywhere in the time order. The ID
            # watermark excludes it, and the far key stops a scan chasing appends.
            self._high_id = cast(
                int, db.execute("SELECT coalesce(max(id),0) FROM cycles").fetchone()[0]
            )
            clauses, args = query.scope_conditions()
            scope = " WHERE " + " AND ".join(clauses) if clauses else ""
            opposite = "DESC" if query.newer else "ASC"
            self._end = db.execute(
                f"SELECT completed_at,id FROM cycles{scope} ORDER BY completed_at {opposite},id {opposite} LIMIT 1",
                args,
            ).fetchone()
        count = 0
        full = False
        if self._end is not None:
            with closing(self._candidates(db, self._end, self._high_id)) as candidates:
                for stamp, record_id, matches in candidates:
                    count += 1
                    self._cursor = stamp, record_id
                    if matches:
                        self._matches.append(record_id)
                        if len(self._matches) > query.limit:
                            full = True
                            break
        exhausted = self._cursor == self._end or (not full and count < _CYCLES_PER_READ)
        if not full and not exhausted:
            return None
        rows: list[tuple[object, ...]] = []
        if self._matches:
            slots = ",".join("?" for _ in self._matches)
            rows = _page_rows(db, [f"id IN ({slots})"], list(self._matches), query)
        if not exhausted and len(rows) <= query.limit:
            # Retention may have removed some early matches. Resume beyond the
            # last examined key until we have a surviving lookahead or run out.
            self._matches = [cast(int, row[0]) for row in rows]
            return None
        return _history_page(
            db, query, rows, self._high_id, has_images, on_image_failure
        )


def read_history_page(
    connection: sqlite3.Connection,
    query: HistoryQuery,
    *,
    has_images: bool,
    on_image_failure: Callable[[sqlite3.Error], None] | None = None,
) -> HistoryPageData:
    """Read one complete page on the caller's connection."""
    if query.uses_business_detail:
        scan = CyclePageScan(query)
        while (
            page := scan.advance(
                connection, has_images=has_images, on_image_failure=on_image_failure
            )
        ) is None:
            pass
        return page
    clauses, args = query.conditions()
    if query.cursor is not None:
        clauses.append("(completed_at,id) " + (">" if query.newer else "<") + " (?,?)")
        args.extend(query.cursor)
    return _history_page(
        connection,
        query,
        _page_rows(connection, clauses, args, query),
        None,
        has_images,
        on_image_failure,
    )


def _cycle_payload(blob: bytes) -> list[object]:
    detail: object = json.loads(zlib.decompress(blob))
    payload = _items(detail)
    if len(payload) != 3:
        raise ValueError("Invalid History detail payload")
    return payload


def _cycle_evidence(
    blob: bytes,
    record_id: int,
    images: dict[tuple[int, str], Path],
    geometry: dict[int, ng_capsules.FrozenROI],
) -> tuple[tuple[HistoryChannel, ...], tuple[HistoryCamera, ...], str | None]:
    # Typed boundary for our versioned SQLite payload; corrupt data fails the
    # query instead of becoming fabricated judgments or affecting Production.
    payload = _cycle_payload(blob)
    recipe_name = payload[2]
    if recipe_name is not None and not isinstance(recipe_name, str):
        raise ValueError("Invalid History Recipe name")
    channels = tuple(
        HistoryChannel(
            str(r[0]),
            int(cast(int, r[1])),
            int(cast(int, r[2])),
            str(r[3]),
            str(r[4]),
            str(r[5]),
            _strings(r[6]),
        )
        for r in (_items(v) for v in _items(payload[0]))
    )
    cameras = tuple(
        HistoryCamera(
            str(r[0]),
            str(r[1]),
            str(r[2]),
            _strings(r[3]),
            _strings(r[4]),
            images.get((record_id, str(r[0]))),
            _display_evidence(
                r[5],
                {
                    c.channel: roi.rect
                    if (roi := geometry.get(c.channel)) is not None
                    and (roi.camera, roi.slot) == (c.camera, c.slot)
                    else None
                    for c in channels
                    if c.camera == r[0] and c.business == "NG"
                },
            )
            if len(r) > 5
            else None,
        )
        for r in (_items(v) for v in _items(payload[1]))
    )
    return channels, cameras, recipe_name


def _decode_history_record(
    row: tuple[object, ...],
    images: dict[tuple[int, str], Path],
    geometry: dict[int, ng_capsules.FrozenROI],
) -> HistoryRecord:
    record_id = int(cast(int, row[0]))
    channels, cameras, recipe_name = _cycle_evidence(
        cast(bytes, row[12]), record_id, images, geometry
    )
    context = HistoryContext(
        float(cast(float, row[1])),
        str(row[2]),
        cast(str | None, row[3]),
        str(row[4]),
        ConfigurationIdentity(str(row[6]), str(row[7]), str(row[8])),
        recipe_name,
    )
    return HistoryRecord(
        record_id,
        context,
        int(cast(str, row[5])),
        str(row[9]),
        str(row[10]),
        str(row[11]),
        channels,
        cameras,
        int(str(row[13])) if row[13] is not None else None,
        cast(int | None, row[14]),
        cast(int | None, row[15]),
    )


def _member_labels(
    db: sqlite3.Connection, run: str, first: str
) -> ng_capsules.GalleryLabels:
    names: set[str] = set()
    cameras: dict[int, set[str]] = {}
    for (blob,) in db.execute(
        """SELECT c.detail FROM group_members m JOIN cycles c
           ON (c.run_id,c.cycle_id)=(m.run,m.cycle) WHERE m.run=? AND m.first_cycle=?""",
        (run, first),
    ):
        try:
            payload = _cycle_payload(blob)
        except TypeError, ValueError, zlib.error:
            continue  # An unreadable optional label cannot remove a stored NG capsule.
        name = payload[2]
        if isinstance(name, str) and name.strip():
            names.add(name)
        if not isinstance(payload[0], list):
            continue
        for entry in cast(list[object], payload[0]):
            if not isinstance(entry, list):
                continue
            fields = cast(list[object], entry)
            if len(fields) >= 3:
                camera, channel = fields[0], fields[2]
                if isinstance(camera, str) and camera.strip() and type(channel) is int:
                    cameras.setdefault(channel, set()).add(camera)
    return next(iter(names)) if len(names) == 1 else None, ng_capsules.unique_cameras(
        cameras
    )


def read_ng_capsule_page(
    db: sqlite3.Connection,
    scope: RecordsScope,
    cursor: ng_capsules.CapsuleRow | None,
    newer: bool,
    mode: ng_capsules.CapsuleFilter = ng_capsules.CapsuleFilter.NG,
) -> ng_capsules.CapsulePage:
    """Attach recorded labels without exposing the Run configuration or Cycle payloads."""
    return _capsule_labels(db, ng_capsules.page(db, scope, cursor, newer, mode))


def _capsule_labels(
    db: sqlite3.Connection, page: ng_capsules.CapsulePage
) -> ng_capsules.CapsulePage:
    # Read each visible Run once. Older copies may retain labels only on member Cycles.
    runs = {
        run: ng_capsules.run_labels(db, run) for run in {r.key.run for r in page.rows}
    }
    members: dict[tuple[str, str], ng_capsules.GalleryLabels] = {}
    rows: list[ng_capsules.CapsuleRow] = []
    for row in page.rows:
        key = row.key
        name, cameras = runs[key.run]
        camera = cameras.get(key.channel)
        if name is None or camera is None:
            group = (key.run, key.first_cycle)
            if group not in members:
                members[group] = _member_labels(db, *group)
            member_name, member_cameras = members[group]
            name = name or member_name
            camera = camera or member_cameras.get(key.channel)
        rows.append(replace(row, recipe_name=name, camera=camera))
    return replace(page, rows=tuple(rows))


def request_ng_capsule_page(
    submit: records_query.SubmitRead,
    scope: RecordsScope,
    cursor: ng_capsules.CapsuleRow | None,
    newer: bool,
    mode: ng_capsules.CapsuleFilter,
    area_label: str | None,
    include_area_labels: bool,
) -> Future[ng_capsules.CapsulePage]:
    if area_label is None and not include_area_labels:
        return submit(lambda db: read_ng_capsule_page(db, scope, cursor, newer, mode))
    scan = ng_capsule_sort.AreaScan(scope, mode, area_label, cursor, newer)

    def step(db: sqlite3.Connection) -> ng_capsules.CapsulePage | None:
        if not scan.advance(db, _group_areas):
            return None
        if area_label is None:
            time_page = read_ng_capsule_page(db, scope, cursor, newer, mode)
            return replace(time_page, area_labels=tuple(sorted(scan.labels)))
        return _capsule_labels(db, scan.page())

    return records_query.scheduled_page(submit, step)


type _CycleEvidence = tuple[
    tuple[HistoryChannel, ...], tuple[HistoryCamera, ...], str | None
]


def _capsule_exposure(
    cycle: str,
    channel_id: int,
    filtered: bool,
    roi: ng_capsules.FrozenROI | None,
    data: _CycleEvidence,
    path: Path | None,
    companion: tuple[str, str] | None,
) -> ng_capsules.CapsuleExposure:
    channels, cameras, _ = data
    matches = [ch for ch in channels if ch.channel == channel_id]
    channel = matches[0] if len(matches) == 1 else None
    camera_id = roi.camera if roi else channel.camera if channel else None
    observed = [camera for camera in cameras if camera.camera == camera_id]
    evidence = None
    if matches and (
        channel is None
        or roi is not None
        and (channel.camera, channel.slot) != (roi.camera, roi.slot)
    ):
        path = None
    elif len(observed) > 1:
        path = None
    elif observed:
        evidence = observed[0].image_evidence
        if companion is not None:
            filtered_camera, encoded = companion
            candidate = _image_evidence(json.loads(encoded), {channel_id})
            if (
                filtered_camera != camera_id
                or any(f.area is None for f in candidate.findings)
                or (evidence is not None and evidence.size != candidate.size)
            ):
                path = None
                evidence = None
            else:
                evidence = candidate
    findings = (
        tuple(
            replace(f, channels=(channel_id,), filtered=filtered)
            for f in evidence.findings
            if channel_id in f.channels
        )
        if evidence is not None and (not filtered or companion is not None)
        else ()
    )
    return ng_capsules.CapsuleExposure(
        cycle, channel, path, evidence.size if evidence else None, findings
    )


def _group_areas(
    db: sqlite3.Connection,
    rows: tuple[ng_capsules.CapsuleRow, ...],
    geometry: dict[int, ng_capsules.FrozenROI],
) -> dict[int, dict[str, int]]:
    key = rows[0].key
    group = (key.run, key.first_cycle)
    companions: dict[tuple[str, int], tuple[str, str]] = {}
    if any(r.filtered for r in rows):
        companions = {
            (cy, ch): (cam, encoded)
            for cy, ch, cam, encoded in db.execute(
                """SELECT m.cycle,f.channel,f.camera,f.evidence FROM group_members m
            JOIN cycle_area_filtered f USING(run,cycle) WHERE m.run=? AND m.first_cycle=?""",
                group,
            )
        }
    maxima: dict[int, dict[str, int]] = {}
    for cycle, blob in db.execute(
        """SELECT m.cycle,c.detail FROM group_members m JOIN cycles c ON (c.run_id,c.cycle_id)=(m.run,m.cycle)
        WHERE m.run=? AND m.first_cycle=? ORDER BY m.slot""",
        group,
    ):
        data = _cycle_evidence(blob, 0, {}, geometry)
        for row in rows:
            ch = row.key.channel
            exposure = _capsule_exposure(
                cycle,
                ch,
                row.filtered,
                geometry.get(ch),
                data,
                None,
                companions.get((cycle, ch)) if row.filtered else None,
            )
            for finding in exposure.findings:
                if finding.area is not None:
                    areas = maxima.setdefault(ch, {})
                    areas[finding.label] = max(
                        finding.area, areas.get(finding.label, 0)
                    )
    return maxima


def read_ng_capsule(
    db: sqlite3.Connection, key: ng_capsules.CapsuleKey, *, has_images: bool
) -> ng_capsules.CapsuleDetail | None:
    """Expose a qualified channel and its four attributed exposures."""
    kind = ng_capsules.selected_kind(db, key)
    if kind is None:
        return None
    geometry = ng_capsules.frozen_rois(db, key.run)
    roi = geometry.get(key.channel)
    image_join = (
        "LEFT JOIN archive_images i ON (i.run_id,i.cycle_id,i.camera_id)=(m.run,m.cycle,:camera)"
        if has_images
        else ""
    )
    filtered = kind == ng_capsules.CapsuleFilter.FILTERED
    filtered_join = (
        "LEFT JOIN cycle_area_filtered f ON (f.run,f.cycle,f.channel)=(m.run,m.cycle,:channel)"
        if filtered
        else ""
    )
    rows = db.execute(
        f"""SELECT m.cycle,c.id,c.detail,{"i.path" if has_images else "NULL"},
        {"f.camera,f.evidence" if filtered else "NULL,NULL"}
        FROM group_members m LEFT JOIN cycles c ON (c.run_id,c.cycle_id)=(m.run,m.cycle)
        {image_join} {filtered_join} WHERE m.run=:run AND m.first_cycle=:first ORDER BY m.slot""",
        {
            "run": key.run,
            "first": key.first_cycle,
            "camera": roi.camera if roi else None,
            "channel": key.channel,
        },
    )
    exposures: list[ng_capsules.CapsuleExposure] = []
    for cycle, record_id, blob, link, filtered_camera, encoded in rows:
        data = (
            _cycle_evidence(blob, record_id, {}, geometry)
            if blob is not None
            else ((), (), None)
        )
        exposures.append(
            _capsule_exposure(
                cycle,
                key.channel,
                filtered,
                roi,
                data,
                Path(link) if link else None,
                (filtered_camera, encoded) if encoded is not None else None,
            )
        )
    return ng_capsules.CapsuleDetail(key, roi, tuple(exposures))


class ProductionHistory:
    """SQLite lives exclusively on this owner, including queries and retention.

    Handoff borrows an immutable Production result (which has no pixels/masks).
    Projection, JSON and compression happen here, never in accounting callbacks.
    The queue bounds retained results and query requests together; no retry/history
    of completed requests is kept. Only committed inserts count as persisted.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_pending: int = 128,
        clock: Callable[[], float] = time,
        retention_batch: int = 256,
        on_failure: Callable[[str], None] | None = None,
        alarm_access: Callable[[int | None], int] | None = None,
        configuration_access: Callable[[int | None], int] | None = None,
        diagnostics: RuntimeDiagnostics | None = None,
    ) -> None:
        if max_pending < 1 or retention_batch < 1:
            raise ValueError("History bounds must be positive")
        self.path = path
        self._diagnostics = diagnostics
        self._on_failure = on_failure
        self._alarm_access = alarm_access
        self._configuration_access = configuration_access
        self.clock = clock
        self.retention_batch = retention_batch
        self._capacity = max_pending
        # One reserved slot lets the lifecycle owner close a Run behind all admitted facts.
        self._queue: Queue[HistorySubmission | _Read | _Operation | _Fact] = Queue(
            max_pending + 1
        )
        self._lock = Condition()
        # Metadata only. These slots cannot consume any Run/Cycle/Group capacity.
        self._images: deque[PublishedImage] = deque()
        self._images_linked = self._image_links_lost = 0
        self._image_link_error = ""
        self._has_images = False  # SQLite owner only; optional on existing databases.
        self._next_image_retention = float("-inf")
        self._accepting, self._ready = True, False
        self._accepted = self._persisted = self._dropped = self._failed = 0
        self._error = ""
        self._reported_loss = False
        # None: absent; False: original zh/en table; True: optional translations.
        self._alarm_translations: bool | None = None  # SQLite owner only.
        self._next_alarm_retention = float("-inf")
        self._alarm_loss = 0
        self._alarm_issue = ""
        self.initial_selection: Future[BatchSelection | None] = Future()
        self.initial_selection.set_running_or_notify_cancel()
        self._expired_batch: str | None = None
        self._loss_run: str | None = None
        self._loss_persisted = False
        self._thread = Thread(target=self._run, name="ProductionHistory", daemon=False)
        self._thread.start()

    def offer(
        self, context: HistoryContext, result: ProductionInspectionResult
    ) -> bool:
        """Non-waiting admission only; never means a committed record."""
        with self._lock:
            if self._accepting:
                try:
                    if self._queue.qsize() >= self._capacity:
                        raise Full
                    self._queue.put_nowait(HistorySubmission(context, result))
                    self._lock.notify()
                except Full:
                    self._record_loss("History capacity reached; record not admitted")
                else:
                    self._accepted += 1
                    return True
            self._dropped += 1
            self._loss_run, self._loss_persisted = context.run_id, False
            if self._diagnostics:
                self._diagnostics.record(
                    "history.storage_issue",
                    stage="cycle_handoff",
                    run_id=context.run_id,
                    cycle_id=result.cycle_id,
                )
            return False

    def offer_image(self, image: PublishedImage) -> None:
        """Nonblocking handoff from the PNG writer after final publication."""
        with self._lock:
            if self._accepting and len(self._images) < self._capacity:
                self._images.append(image)
                self._lock.notify()
            else:
                self._image_links_lost += 1
                self._image_link_error = "History image link queue is full or closed"
                if self._diagnostics:
                    self._diagnostics.record(
                        "history.storage_issue",
                        stage="link_handoff",
                        run_id=image.run_id,
                        cycle_id=image.cycle_id,
                        camera_id=image.camera_id,
                    )

    def _command[T](
        self,
        action: Callable[[sqlite3.Connection], T],
        *,
        read_only: bool = False,
        reserved: bool = True,
    ) -> Future[T]:
        future: Future[T] = Future()
        future.set_running_or_notify_cancel()

        def execute(db: sqlite3.Connection) -> None:
            with db:
                value = action(db)
            future.set_result(value)

        with self._lock:
            try:
                if not self._accepting:
                    raise RuntimeError(self._error or "History is closed")
                if (
                    read_only or not reserved
                ) and self._queue.qsize() >= self._capacity:
                    raise Full
                self._queue.put_nowait(
                    _Operation(execute, future.set_exception, read_only)
                )
                self._lock.notify()
            except Full:
                future.set_exception(RuntimeError("Batch storage capacity reached"))
            except RuntimeError as exc:
                future.set_exception(RuntimeError(f"Batch storage unavailable: {exc}"))
        return future

    def offer_alarms(self, events: tuple[AlarmEvent, ...]) -> None:
        """One nonblocking handoff for an observed word (up to 16 transitions)."""
        if not 1 <= len(events) <= 16:
            raise ValueError("Expected one alarm observation with 1..16 transitions")

        def write(db: sqlite3.Connection) -> None:
            if self._alarm_translations is not True:
                alarm_records.create(db, legacy=self._alarm_translations is False)
                self._alarm_translations = True
            alarm_records.append(db, events)

        def finished(result: Future[None]) -> None:
            if error := result.exception():
                with self._lock:
                    self._alarm_loss += len(events)
                    self._alarm_issue = str(error)
                if self._diagnostics:
                    self._diagnostics.record(
                        "history.storage_issue",
                        stage="alarm_storage",
                        lost=len(events),
                        error_type=type(error).__name__,
                    )

        self._command(write, reserved=False).add_done_callback(finished)

    def alarm_storage(self) -> tuple[int, str]:
        with self._lock:
            return self._alarm_loss, self._alarm_issue

    def alarm_page(
        self, query: AlarmQuery, revision: int | None = None
    ) -> Future[tuple[AlarmRecord, ...]]:
        authorize = self._alarm_access
        if authorize is None:
            raise RuntimeError("Alarm review requires an authenticated History owner")
        ticket = authorize(revision)

        def read(db: sqlite3.Connection) -> tuple[AlarmRecord, ...]:
            authorize(ticket)
            records = (
                alarm_records.page(
                    db,
                    query,
                    self.clock() - 30 * 86400,
                    translated=self._alarm_translations,
                )
                if self._alarm_translations is not None
                else ()
            )
            authorize(ticket)
            return records

        return self._command(read, read_only=True)

    def _submit_read[T](self, read: Callable[[sqlite3.Connection], T]) -> Future[T]:
        return self._command(read, read_only=True)

    def ng_capsule_page(
        self,
        scope: RecordsScope,
        cursor: ng_capsules.CapsuleRow | None = None,
        newer: bool = False,
        mode: ng_capsules.CapsuleFilter = ng_capsules.CapsuleFilter.NG,
        area_label: str | None = None,
        *,
        include_area_labels: bool = False,
    ) -> Future[ng_capsules.CapsulePage]:
        return request_ng_capsule_page(
            self._submit_read,
            scope,
            cursor,
            newer,
            mode,
            area_label,
            include_area_labels,
        )

    def ng_capsule_detail(
        self, key: ng_capsules.CapsuleKey
    ) -> Future[ng_capsules.CapsuleDetail | None]:
        return self._command(
            lambda db: read_ng_capsule(db, key, has_images=self._has_images),
            read_only=True,
        )

    def batch_page(
        self,
        *,
        cursor: tuple[float, str] | None = None,
        newer: bool = False,
        since: int | None = None,
        until: int | None = None,
        batch: str | None = None,
        unbatched: bool = False,
    ) -> Future[BatchList]:
        return self._command(
            lambda db: batch_review.page(
                db, cursor, newer, since, until, self.clock(), batch, unbatched
            ),
            read_only=True,
        )

    def batch_choices(
        self,
        scope: RecordsScope,
        search: str = "",
        cursor: tuple[float, str] | None = None,
        *,
        alarm_revision: int | None = None,
    ) -> Future[BatchChoices]:
        authorize = self._alarm_access
        if alarm_revision is not None:
            if authorize is None:
                raise IdentityError("Alarm History authorization unavailable")
            authorize(alarm_revision)

        def read(db: sqlite3.Connection) -> BatchChoices:
            if alarm_revision is not None and authorize is not None:
                authorize(alarm_revision)
            result = records_query.batch_choices(
                db,
                scope,
                search,
                cursor,
                self.clock(),
                alarms="recent"
                if alarm_revision is not None and self._alarm_translations is not None
                else None,
            )
            if alarm_revision is not None and authorize is not None:
                authorize(alarm_revision)
            return result

        return self._command(read, read_only=True)

    def associated_audit(
        self, scope: RecordsScope, records: tuple[AuditRecord, ...]
    ) -> Future[tuple[AuditRecord, ...]]:
        return self._command(
            lambda db: records_query.associated_audit(db, scope, records),
            read_only=True,
        )

    def batch_detail(
        self,
        batch: str,
        offset: int = 0,
        run_anchor: int | None = None,
        *,
        review_store: AuditTrail | None = None,
    ) -> Future[BatchDetail]:
        def read(db: sqlite3.Connection) -> BatchDetail:
            with self._lock:
                loss = self._loss_run
            db.execute("BEGIN")
            return batch_review.detail(db, batch, offset, loss, run_anchor)

        if review_store is None or offset:
            return self._command(read, read_only=True)

        done: Future[BatchDetail] = Future()
        done.set_running_or_notify_cancel()

        def capture(db: sqlite3.Connection, candidate: bool) -> None:
            detail = read(db)
            if (
                not candidate
                or not detail.run_count
                or detail.batch.recent_outcome == "open"
            ):
                done.set_result(detail)
                return
            summary = self._summary(db, batch)

            def matched(result: Future[ReviewSignature | None]) -> None:
                try:
                    signature = result.result()
                except AuditUnavailable:
                    signature = None
                except Exception as exc:
                    done.set_exception(exc)
                    return
                done.set_result(replace(detail, review=signature))

            # Ordinary Records browsing never waits for Audit on the History owner.
            review_store.matching_review(summary).add_done_callback(matched)

        def failed(request: Future[None]) -> None:
            if (error := request.exception()) is not None:
                done.set_exception(error)

        def found(probe: Future[bool]) -> None:
            try:
                candidate = probe.result()
            except AuditUnavailable:
                candidate = False
            except Exception as exc:
                done.set_exception(exc)
                return
            self._command(
                lambda db: capture(db, candidate), read_only=True
            ).add_done_callback(failed)

        review_store.has_batch_review(batch).add_done_callback(found)
        return done

    def update_batch_information(
        self,
        batch: str,
        expected: BatchInformation,
        requested: BatchInformation,
        authorize: Callable[[str, BatchInformation], AbstractContextManager[None]],
    ) -> Future[None]:
        def write(db: sqlite3.Connection) -> None:
            label, actual = batch_review.information(db, batch)
            with authorize(label, actual):
                if db.execute("SELECT 1 FROM runs WHERE outcome='open'").fetchone():
                    raise ApplicationStateError(
                        "Batch editing requires idle Production"
                    )
                if actual != expected:
                    raise BatchInformationConflict(
                        "Batch information changed; refresh before editing"
                    )
                # Complete the business transaction before the audit owner records success.
                with db:
                    batch_review.save_information(db, batch, requested)

        return self._command(write, reserved=False)

    def _summary(self, db: sqlite3.Connection, batch: str) -> InspectionSummary:
        with self._lock:
            loss = self._loss_run
        return InspectionSummary.read(db, batch, loss)

    def batch_summary(self, batch: str) -> Future[InspectionSummary]:
        def read(db: sqlite3.Connection) -> InspectionSummary:
            db.execute("BEGIN")
            return self._summary(db, batch)

        return self._command(read, read_only=True)

    def admit_batch_review(
        self, seen: InspectionSummary, publish: Callable[[], ReviewSignature]
    ) -> Future[ReviewSignature]:
        def check(db: sqlite3.Connection) -> ReviewSignature:
            # Reserve the existing History writer through Audit admission. A Run
            # or metadata edit can order before or after, never between these steps.
            db.execute("BEGIN IMMEDIATE")
            if (
                not seen.reviewable
                or self._summary(db, seen.batch).encode() != seen.encode()
            ):
                raise BatchInformationConflict("Batch summary changed; reopen Review")
            return publish()

        return self._command(check, read_only=True)

    def capture_report(
        self, batch: ReportRequest, snapshot: Path, cancel: Event
    ) -> Future[None]:
        validate_batch_report_request(batch)

        def capture(db: sqlite3.Connection) -> None:
            with self._lock:
                loss_run = self._loss_run
            capture_report(
                db,
                batch,
                snapshot,
                self.clock(),
                loss_run,
                cancel,
            )

        return self._command(capture, read_only=True)

    def capture_alarm_report(
        self,
        request: AlarmReportRequest,
        snapshot: Path,
        cancel: Event,
        revision: int | None = None,
    ) -> Future[None]:
        authorize = self._alarm_access
        if authorize is None:
            raise RuntimeError("Alarm review requires an authenticated History owner")
        ticket = authorize(revision)

        def capture(db: sqlite3.Connection) -> None:
            authorize(ticket)
            capture_alarm(
                db,
                request,
                snapshot,
                self.clock(),
                cancel,
                available=self._alarm_translations is not None,
            )
            authorize(ticket)

        return self._command(capture, read_only=True)

    def capture_audit_links(self, snapshot: Path, cancel: Event) -> Future[None]:
        """Freeze only the existing association evidence; never wait on Audit here."""
        from .audit_report import capture_links

        return self._command(
            lambda db: capture_links(db, snapshot, cancel), read_only=True
        )

    def select_batch(self, label: str | None) -> Future[BatchSelection | None]:
        return self._command(lambda db: batch_records.select(db, label, self.clock()))

    def batch_setup(self, label: str) -> Future[BatchSetup]:
        return self._command(
            lambda db: batch_review.setup(db, label.strip()), read_only=True
        )

    def setup_batch(
        self,
        label: str,
        expected: BatchSetup,
        requested: BatchInformation,
        authorize: Callable[[str, BatchInformation], AbstractContextManager[None]],
    ) -> Future[BatchSelection | None]:
        def write(db: sqlite3.Connection) -> BatchSelection | None:
            actual = batch_review.setup(db, label)
            with authorize(label, actual.information):
                if actual != expected:
                    raise BatchInformationConflict(
                        "Batch information changed; refresh before editing"
                    )
                if db.execute("SELECT 1 FROM runs WHERE outcome='open'").fetchone():
                    raise ApplicationStateError(
                        "Batch editing requires idle Production"
                    )
                # Selection and information are one transaction, committed before
                # the authorization/audit context reports success.
                with db:
                    selection = batch_records.select(db, label, self.clock())
                    assert selection is not None
                    if actual.information != requested:
                        batch_review.save_information(db, selection.uuid, requested)
                return selection

        return self._command(write, reserved=False)

    def start_run(
        self,
        batch: str | None,
        run: str,
        recipe: ConfigurationIdentity,
        reporting: ReportingSettings | None,
        account: StartAccount | None = None,
        *,
        configuration: run_configuration.RunConfiguration | None = None,
    ) -> Future[None]:
        observed = self.clock()

        def write(db: sqlite3.Connection) -> None:
            batch_records.start_run(db, batch, run, observed, recipe, reporting)
            run_configuration.store(db, run, configuration)
            db.execute("INSERT INTO run_coverage VALUES (?,0,0,0)", (run,))
            if account is not None:
                db.execute(
                    "INSERT INTO run_start_accounts VALUES (?,?,?)",
                    (run, account.account_id, account.username),
                )

        return self._command(write)

    def run_configuration(
        self, run: str, revision: int | None = None
    ) -> Future[run_configuration.RunConfiguration | None]:
        """One Run, on the existing owner; normal composition requires Engineer."""
        authorize = self._configuration_access
        ticket = authorize(revision) if authorize is not None else None

        def read(db: sqlite3.Connection) -> run_configuration.RunConfiguration | None:
            if authorize is not None:
                authorize(ticket)
            value = run_configuration.read(db, run)
            if authorize is not None:
                authorize(ticket)
            return value

        return self._command(read, read_only=True)

    def finish_run(self, run: str, outcome: str, uncertain: bool) -> Future[None]:
        observed = self.clock()
        return self._command(
            lambda db: batch_records.finish_run(
                db, run, observed, outcome, uncertain or self.run_uncertain(run)
            )
        )

    def run_uncertain(self, run: str) -> bool:
        with self._lock:
            return self._loss_run == run or not self._accepting

    def expired_for(self, batch: str) -> bool:
        with self._lock:
            return self._expired_batch == batch

    def missing_terminal(self, run: str) -> None:
        with self._lock:
            self._loss_run, self._loss_persisted = run, False
            self._record_loss("Admitted Cycle has no confirmed terminal result")
            if self._diagnostics:
                self._diagnostics.record(
                    "history.storage_issue", stage="missing_terminal", run_id=run
                )

    def _record_loss(self, detail: str) -> None:
        # Called under the handoff lock. Notify once, without waiting on a write.
        self._error = detail
        if not self._reported_loss and self._on_failure is not None:
            self._reported_loss = True
            self._on_failure(detail)

    def _offer_fact(self, item: _Fact) -> None:
        with self._lock:
            if self._accepting and self._queue.qsize() < self._capacity:
                self._queue.put_nowait(item)
                self._lock.notify()
            else:
                self._loss_run, self._loss_persisted = item.run, False
                self._dropped += 1
                self._record_loss(
                    "Batch storage unavailable or full; accounting fact not confirmed"
                )
                if self._diagnostics:
                    self._diagnostics.record(
                        "history.storage_issue",
                        stage="accounting_handoff",
                        run_id=item.run,
                    )

    def admitted(self, run: str, cycle: int) -> None:
        self._offer_fact(
            _Fact(run, lambda db: batch_records.occurrence(db, run, cycle))
        )

    def offer_group(self, run: str, group: CompletedReportingBatch) -> None:
        observed = self.clock()

        def write(db: sqlite3.Connection) -> None:
            batch_records.group(db, run, group, observed)
            if self._has_classification:
                defect_records.reconcile(db, run, group.identity.cycle_id)

        self._offer_fact(_Fact(run, write))

    def query(self, query: HistoryQuery | None = None) -> Future[HistoryPageData]:
        query = query or HistoryQuery()
        future: Future[HistoryPageData] = Future()
        scan = CyclePageScan(query) if query.uses_business_detail else None
        if scan is None:
            future.set_running_or_notify_cancel()
        with self._lock:
            try:
                if not self._accepting:
                    raise RuntimeError(self._error or "History is closed")
                if self._queue.qsize() >= self._capacity:
                    raise Full
                self._queue.put_nowait(_Read(query, future, scan))
                self._lock.notify()
            except Full:
                future.set_exception(
                    RuntimeError(
                        "History request capacity reached; refresh after pending work"
                    )
                )
            except RuntimeError as exc:
                future.set_exception(RuntimeError(f"History unavailable: {exc}"))
        return future

    def request_stop(self) -> None:
        with self._lock:
            if not self._accepting:
                return
            self._accepting = False
            self._lock.notify()

    def join(self, timeout: float | None = None) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def snapshot(self) -> HistorySnapshot:
        with self._lock:
            return HistorySnapshot(
                self._ready,
                self._accepting,
                self._thread.is_alive(),
                self._queue.qsize(),
                self._accepted,
                self._persisted,
                self._dropped,
                self._failed,
                self._error,
                self._images_linked,
                self._image_links_lost,
                self._image_link_error,
            )

    def _failure(
        self,
        error: BaseException,
        *,
        stage: str = "sqlite",
        run_id: str | None = None,
        cycle_id: int | None = None,
    ) -> None:
        detail = f"{type(error).__name__}: {error}"[:2000]
        with self._lock:
            changed = self._error != detail
            self._error = detail
        if changed and self._on_failure is not None:
            self._on_failure(type(error).__name__)
        if self._diagnostics and (changed or run_id is not None):
            self._diagnostics.record(
                "history.storage_issue",
                stage=stage,
                error_type=type(error).__name__,
                run_id=run_id,
                cycle_id=cycle_id,
            )

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=0.2)
        register_result_filter(connection)
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, HISTORY_SCHEMA_VERSION) or (
                version == 0
                and connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone()
            ):
                raise ValueError("Unsupported History database version")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA locking_mode=EXCLUSIVE")
            connection.execute("PRAGMA journal_mode=WAL")
            if version == 0:
                connection.executescript(
                    """
                BEGIN;
                CREATE TABLE IF NOT EXISTS cycles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    completed_at REAL NOT NULL,
                    batch_segment TEXT NOT NULL, batch_label TEXT,
                    run_id TEXT NOT NULL, cycle_id TEXT NOT NULL,
                    recipe_id TEXT NOT NULL, model_id TEXT NOT NULL, model_sha TEXT NOT NULL,
                    status TEXT NOT NULL, technical TEXT NOT NULL, judgment TEXT NOT NULL,
                    empty_count INTEGER NOT NULL, unknown_count INTEGER NOT NULL,
                    detail BLOB NOT NULL, UNIQUE(run_id, cycle_id)
                );
                CREATE INDEX IF NOT EXISTS history_time ON cycles(completed_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS history_batch ON cycles(batch_segment, completed_at DESC, id DESC);
            """
                    + batch_records.SCHEMA
                    + run_configuration.SCHEMA
                    + f"PRAGMA user_version={HISTORY_SCHEMA_VERSION}; COMMIT;"
                )
            connection.execute(
                "SELECT run,effective,complete,revision_lookup FROM run_configurations LIMIT 0"
            )
            connection.execute(
                "SELECT run,artifact,resource,sha256,content,origin,revision_id FROM run_configuration_resources LIMIT 0"
            )
            with connection:
                batch_records.recover(connection, self.clock())
                batch_records.initialize_run_positions(connection)
                batch_review.initialize(connection)
                defect_records.initialize(connection)
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(alarm_events)")
            }
            if columns:
                self._alarm_translations = "translations" in columns
            self._has_classification = (
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='cycle_classification'"
                ).fetchone()
                is not None
            )
            self._has_images = (
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_images'"
                ).fetchone()
                is not None
            )
            return connection
        except BaseException:
            connection.close()
            raise

    def _write(self, connection: sqlite3.Connection, item: HistorySubmission) -> bool:
        result, context = item.result, item.context
        channels: list[tuple[str, int, int, str, str, str, tuple[str, ...]]] = []
        for (
            camera
        ) in result.cameras:  # Configured camera/slot order, never arrival order.
            for channel in camera.channels:
                assessment = channel.assessment
                codes = tuple(dict.fromkeys(r.code for r in channel.reasons))
                if channel.occupancy is not None and channel.occupancy.error_code:
                    codes += (channel.occupancy.error_code,)
                channels.append(
                    (
                        str(channel.camera_id),
                        channel.slot,
                        int(channel.channel_id),
                        channel.business_status.name,
                        assessment.technical_status.name,
                        assessment.judgment.name,
                        codes,
                    )
                )
        cameras = [_camera_detail(camera) for camera in result.cameras]
        detail = zlib.compress(
            json.dumps(
                [channels, cameras, context.recipe_name],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        assessment = result.assessment
        with connection:
            run = connection.execute(
                "SELECT reporting_mode FROM runs WHERE uuid=?", (context.run_id,)
            ).fetchone()
            if run:
                if not batch_records.occurrence(
                    connection, context.run_id, result.cycle_id, result
                ):
                    return False
            connection.execute(
                "INSERT INTO cycles (completed_at,batch_segment,batch_label,run_id,cycle_id,"
                "recipe_id,model_id,model_sha,status,technical,judgment,empty_count,unknown_count,detail) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    context.completed_at,
                    context.batch_segment,
                    context.batch_label,
                    context.run_id,
                    str(result.cycle_id),
                    context.active.recipe_id,
                    context.active.model_id,
                    context.active.model_sha256,
                    result.cycle_status.name,
                    assessment.technical_status.name,
                    assessment.judgment.name,
                    sum(c[3] == "EMPTY" for c in channels),
                    sum(c[3] == "UNKNOWN" for c in channels),
                    detail,
                ),
            )

            if not self._has_classification:
                defect_records.create(connection)
            if run and run[0] == "four_cycle":
                filtered_evidence.record(connection, context.run_id, result)
            defect_records.record_cycle(connection, context.run_id, result)
            defect_records.reconcile(connection, context.run_id, result.cycle_id)
            if context.batch_label is not None:
                batch_review.observed(
                    connection, context.batch_segment, context.completed_at
                )

        self._has_classification = True
        return True

    def _image_failure(
        self, error: BaseException, *, image: PublishedImage | None = None
    ) -> None:
        lost = int(image is not None)
        if self._diagnostics:
            self._diagnostics.record(
                "history.storage_issue",
                stage="image_links",
                error_type=type(error).__name__,
                lost=lost,
                run_id=image.run_id if image else None,
                cycle_id=image.cycle_id if image else None,
                camera_id=image.camera_id if image else None,
            )
        with self._lock:
            self._image_links_lost += lost
            self._image_link_error = f"{type(error).__name__}: {error}"[:500]

    def _write_image(
        self, connection: sqlite3.Connection, image: PublishedImage
    ) -> None:
        try:
            with connection:
                if not self._has_images:
                    archive_links.create(connection)
                archive_links.insert(connection, image)
        except Exception as exc:
            self._image_failure(exc, image=image)
        else:
            self._has_images = True
            with self._lock:
                self._images_linked += 1

    def _retain(self, connection: sqlite3.Connection) -> None:
        expired = False
        expired_cycles: list[tuple[str, str]] = []
        now = self.clock()
        cutoff = now - 30 * 86400
        if self._alarm_translations is not None and now >= self._next_alarm_retention:
            self._next_alarm_retention = now + 60
            try:
                with connection:
                    removed_alarms = connection.execute(
                        "DELETE FROM alarm_events WHERE id IN (SELECT id FROM alarm_events "
                        "WHERE observed < ? ORDER BY observed LIMIT ?)",
                        (cutoff, self.retention_batch),
                    )
                if removed_alarms.rowcount == self.retention_batch:
                    self._next_alarm_retention = now
            except sqlite3.Error as exc:
                # Alarm maintenance must not prevent Batch restoration or Run admission.
                with self._lock:
                    self._alarm_issue = str(exc)
        with connection:
            for table, column, returning in (
                ("cycles", "completed_at", "run_id,cycle_id"),
                ("plc_groups", "observed", "run"),
            ):
                removed = connection.execute(
                    f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE {column} < ? "
                    f"ORDER BY {column},rowid LIMIT ?) RETURNING {returning}",
                    (cutoff, self.retention_batch),
                ).fetchall()
                connection.executemany(
                    "UPDATE runs SET detail_expired=1 WHERE uuid=?",
                    {(row[0],) for row in removed},
                )
                if table == "cycles":
                    expired_cycles = removed
                expired |= bool(removed)
        if self._has_images and (expired_cycles or now >= self._next_image_retention):
            self._next_image_retention = now + 60
            try:
                with connection:
                    orphans = archive_links.expire(
                        connection, expired_cycles, cutoff, self.retention_batch
                    )
                if orphans == self.retention_batch:
                    self._next_image_retention = now
            except sqlite3.Error as exc:
                self._image_failure(exc)
        if expired:
            row = connection.execute(
                "SELECT uuid FROM batches WHERE selected=1 AND EXISTS "
                "(SELECT 1 FROM runs WHERE batch=batches.uuid AND detail_expired)"
            ).fetchone()
            with self._lock:
                self._expired_batch = row[0] if row else None

    def _read(
        self, connection: sqlite3.Connection, query: HistoryQuery
    ) -> HistoryPageData:
        return read_history_page(
            connection,
            query,
            has_images=self._has_images,
            on_image_failure=self._image_failure,
        )

    def _read_slice(
        self, connection: sqlite3.Connection, scan: CyclePageScan
    ) -> HistoryPageData | None:
        return scan.advance(
            connection,
            has_images=self._has_images,
            on_image_failure=self._image_failure,
        )

    def _run(self) -> None:
        connection: sqlite3.Connection | None = None
        continuation: _Read | None = None
        item: HistorySubmission | _Read | _Operation | _Fact | PublishedImage | None = (
            None
        )
        try:
            connection = self._open()
            self._retain(connection)
            selection = batch_records.selected(connection)
            with self._lock:
                self._ready = True
            self.initial_selection.set_result(selection)
            while True:
                with self._lock:
                    if continuation is None:
                        self._lock.wait_for(
                            lambda: (
                                not self._queue.empty()
                                or bool(self._images)
                                or not self._accepting
                            ),
                            timeout=60,
                        )
                    if not self._queue.empty():
                        item = self._queue.get_nowait()
                    else:
                        item = self._images.popleft() if self._images else None
                    if continuation is not None:
                        if continuation.future.cancelled():
                            continuation.future.set_running_or_notify_cancel()
                            continuation = None
                        elif item is None:
                            item, continuation = continuation, None
                        elif self._queue.qsize() < self._capacity or (
                            isinstance(item, _Read) and item.scan is not None
                        ):
                            # Rotate into an ordinary slot, or swap two scans.
                            # Otherwise park this scan while the reserved command
                            # slot becomes available again, including during Close.
                            self._queue.put_nowait(continuation)
                            continuation = None
                if isinstance(item, PublishedImage):
                    self._write_image(connection, item)
                    continue
                try:
                    self._retain(connection)
                    with self._lock:
                        loss = None if self._loss_persisted else self._loss_run
                    if loss is not None:
                        with connection:
                            connection.execute(
                                "UPDATE runs SET uncertain=1 WHERE uuid=?", (loss,)
                            )
                        with self._lock:
                            self._loss_persisted = self._loss_run == loss
                except Exception as exc:
                    self._failure(exc)
                if isinstance(item, HistorySubmission):
                    try:
                        inserted = self._write(connection, item)
                    except Exception as exc:
                        self._failure(
                            exc,
                            stage="cycle_write",
                            run_id=item.context.run_id,
                            cycle_id=item.result.cycle_id,
                        )
                        with self._lock:
                            self._failed += 1
                            self._loss_run, self._loss_persisted = (
                                item.context.run_id,
                                False,
                            )
                    else:
                        with self._lock:
                            self._persisted += int(inserted)
                elif isinstance(item, _Fact):
                    try:
                        with connection:
                            item.write(connection)
                    except Exception as exc:
                        self._failure(exc, stage="accounting_write", run_id=item.run)
                        with self._lock:
                            self._failed += 1
                            self._loss_run, self._loss_persisted = item.run, False
                elif isinstance(item, _Operation):
                    try:
                        item.execute(connection)
                    except Exception as exc:
                        if not item.read_only and not isinstance(
                            exc,
                            (
                                BatchInformationConflict,
                                IdentityError,
                                ApplicationStateError,
                                AuditUnavailable,
                            ),
                        ):
                            self._failure(exc)
                        item.failed(exc)
                elif isinstance(item, _Read):
                    try:
                        if item.scan is None:
                            item.future.set_result(self._read(connection, item.query))
                        elif item.future.cancelled():
                            item.future.set_running_or_notify_cancel()
                        else:
                            page = self._read_slice(connection, item.scan)
                            if page is None:
                                continuation = item
                            elif item.future.set_running_or_notify_cancel():
                                item.future.set_result(page)
                    except Exception as exc:
                        self._failure(exc)
                        item.fail(exc)
                with self._lock:
                    if (
                        not self._accepting
                        and self._queue.empty()
                        and not self._images
                        and continuation is None
                    ):
                        break
        except BaseException as exc:
            self._failure(exc)
            if not self.initial_selection.done():
                self.initial_selection.set_exception(RuntimeError(self._error))
            if isinstance(item, (HistorySubmission, _Fact)):
                with self._lock:
                    self._failed += 1
                    self._loss_run = (
                        item.context.run_id
                        if isinstance(item, HistorySubmission)
                        else item.run
                    )
                    self._loss_persisted = False
            elif isinstance(item, _Read) and not item.future.done():
                item.fail(RuntimeError(self._error))
            elif isinstance(item, _Operation):
                item.failed(RuntimeError(self._error))
        finally:
            if continuation is not None and continuation is not item:
                continuation.fail(RuntimeError(self._error or "History stopped"))
            with self._lock:
                self._accepting = False
                if self._images:
                    self._image_links_lost += len(self._images)
                    self._image_link_error = self._error or "History stopped"
                    self._images.clear()
            while True:
                try:
                    pending = self._queue.get_nowait()
                except Empty:
                    break
                if isinstance(pending, (HistorySubmission, _Fact)):
                    with self._lock:
                        self._failed += 1
                elif isinstance(pending, _Read):
                    pending.fail(RuntimeError(self._error or "History stopped"))
                else:
                    pending.failed(RuntimeError(self._error or "History stopped"))
            if connection is not None:
                try:
                    connection.close()
                except Exception as exc:
                    self._failure(exc)
