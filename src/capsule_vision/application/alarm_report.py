"""Customer Alarm event snapshots and text, without inferring occurrences."""

import json
import re
import sqlite3
from collections.abc import Iterator
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from capsule_vision.configuration.alarm_definitions import (
    CATEGORIES,
    alarm_label,
    parse_translations,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language
from capsule_vision.localization.record_text import (
    COMMUNICATION_GAP_NOTES,
    readable_value,
    record_reason,
)

from .alarm_records import AlarmQuery
from .records_query import RecordsScope
from .report_scope import report_snapshot

if TYPE_CHECKING:
    from .report_content import Row, Table, Value


class NoAlarmRecords(ValueError):
    """The retained, authorized event scope is empty."""


@dataclass(frozen=True, slots=True)
class AlarmReportRequest:
    filters: RecordsScope = field(default_factory=RecordsScope)
    category: str = ""

    def __post_init__(self) -> None:
        if self.category and self.category not in CATEGORIES:
            raise ValueError("Unknown alarm category")

    def query(self) -> AlarmQuery:
        return AlarmQuery(
            since=self.filters.since,
            until=self.filters.until,
            category=self.category,
            batch_id=self.filters.batch,
            unbatched=self.filters.unbatched,
        )


def capture(
    db: sqlite3.Connection,
    request: AlarmReportRequest,
    path: Path,
    now: float,
    cancel: Event,
    *,
    available: bool,
) -> None:
    """Runs only on History's existing owner, under the Alarm read fence."""
    if cancel.is_set():
        raise CancelledError()
    if not available:
        raise NoAlarmRecords()
    clauses, args = request.query().conditions(now - 30 * 86400)
    with report_snapshot(db, path, cancel):
        # Old History stores contain only zh/en. Freeze names as recorded, never
        # resolve historical events against the current equipment definitions.
        columns = {row[1] for row in db.execute("PRAGMA main.table_info(alarm_events)")}
        labels = "translations" if "translations" in columns else "NULL"
        db.execute(
            "CREATE TABLE report.alarm_records AS SELECT "
            "id,observed,state,zh,en,source,batch_id,batch_label,detail,signal,"
            f"{labels} AS translations "
            "FROM main.alarm_events WHERE " + " AND ".join(clauses),
            args,
        )
        if not db.execute("SELECT 1 FROM report.alarm_records LIMIT 1").fetchone():
            raise NoAlarmRecords()
        scope = request.filters
        selected = db.execute(
            "SELECT label FROM main.batches WHERE uuid=?", (scope.batch,)
        ).fetchone()
        # A historical event retains its own label even if Batch review is unavailable.
        label = selected[0] if selected else None
        if scope.batch is not None and label is None:
            row = db.execute(
                "SELECT batch_label FROM report.alarm_records "
                "WHERE batch_label IS NOT NULL ORDER BY observed DESC,id DESC LIMIT 1"
            ).fetchone()
            label = row[0] if row else None
        db.execute(
            """CREATE TABLE report.meta AS SELECT 'alarm' AS scope,
            ? AS observed,? AS since,? AS until,? AS filter_label,? AS unbatched,
            ? AS scoped_segment,? AS category""",
            (
                now,
                scope.since,
                scope.until,
                label,
                scope.unbatched,
                scope.batch is not None,
                request.category,
            ),
        )


def filters(m: sqlite3.Row, language: Language) -> list[tuple[str, Value]]:
    return [
        (
            text("batch_input", language),
            m["filter_label"]
            or (
                "—"
                if m["scoped_segment"]
                else text(
                    "records_no_batch" if m["unbatched"] else "records_all_batches",
                    language,
                )
            ),
        ),
        (
            text("alarm_type", language),
            text(
                "alarm_" + m["category"] if m["category"] else "alarm_all_types",
                language,
            ),
        ),
    ]


def _business_text(value: str) -> str:
    # These fields are not customer report content, even when embedded in free text.
    value = re.sub(r"[a-z][a-z0-9+.-]*://\S+", "", value, flags=re.I)
    value = re.sub(
        r"\b(?:W|D|DM|CIO|HR)\d+(?:\.\d+)?\b|\bbit\s*[:=]?\s*\d+\b",
        "",
        value,
        flags=re.I,
    )
    return readable_value(value).strip(" ·,;:—\n")


def details(value: str, name: str, language: Language) -> str:
    if value.strip() in COMMUNICATION_GAP_NOTES:
        return text("records_after_gap", language)
    reason = record_reason(value, language)
    if reason == value:
        # Unknown exception class names add no customer meaning; retain the recorded stage.
        stage, separator, exception = value.partition(" · ")
        if (
            separator
            and stage in ("startup", "runtime", "shutdown")
            and re.fullmatch(r"\w+(?:Error|Exception)", exception)
        ):
            reason = text(stage + "_error", language)
    reason = _business_text(reason)
    return reason if reason != name else ""


def _event_name(row: sqlite3.Row, language: Language) -> str:
    zh, en = row["zh"], row["en"]
    if (
        row["source"] == "application"
        and row["signal"] == "production_fault"
        and en == text("report_application_fault", "en")
        and zh == text("report_application_fault", "zh")
    ):
        return text("report_application_fault", language)
    labels = ()
    if language not in ("zh", "en") and row["translations"]:
        labels = parse_translations(json.loads(row["translations"]), zh, en)
    name = _business_text(alarm_label(language, zh, en, labels))
    return name or _business_text(en) or text("alarm_name", language)


def table(db: sqlite3.Connection, language: Language, meta: sqlite3.Row) -> Table:
    from .report_content import Table

    batch = (
        not (meta["scoped_segment"] or meta["unbatched"])
        and db.execute(
            "SELECT 1 FROM alarm_records WHERE batch_id IS NOT NULL LIMIT 1"
        ).fetchone()
        is not None
    )

    def rows() -> Iterator[Row]:
        for row in db.execute(
            "SELECT * FROM alarm_records ORDER BY observed DESC,id DESC"
        ):
            name = _event_name(row, language)
            detail = details(row["detail"], name, language)
            state = row["state"]
            key = {
                "activated": "alarm_activated",
                "recovered": "alarm_recovered",
                "observed_active": "records_seen_active",
                "observed_recovered": "records_seen_clear",
            }.get(state, "unknown")
            source = row["source"]
            values: Row = (
                datetime.fromtimestamp(row["observed"]),
                name + ("\n" + detail if detail else ""),
                text(key, language),
                text("records_software", language)
                if source == "application"
                else "PLC"
                if source == "PLC" or source.startswith("fins_tcp://")
                else "—",
            )
            yield (
                (
                    *values,
                    row["batch_label"] or "—" if row["batch_id"] is not None else "—",
                )
                if batch
                else values
            )

    keys = ("audit_time", "alarm_name", "alarm_state", "comm_source")
    return Table(
        text("alarm_history", language),
        tuple(
            text(k, language)
            for k in (*keys, "batch_input")
            if batch or k != "batch_input"
        ),
        (24, 43, 25, 14, 26) if batch else (24, 47, 28, 15),
        rows(),
    )
