"""Versioned business content of one Production summary, shared by Review and PDF."""

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING

from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language

from .report_scope import BATCH_SELECT, RUNS_SELECT

if TYPE_CHECKING:
    from .models import PilotCounters

MEANING = "Batch inspection summary reviewed"
HEADERS = (
    "batch_run",
    "report_started",
    "customer_end",
    "batch_start_account",
    "report_inspected",
    "ok",
    "ng",
    "report_pass_rate",
)
type Value = str | int | float | datetime | None
type Counts = tuple[int, int, int] | None


def _counts(totals: PilotCounters | None) -> Counts:
    return (
        (totals.inspected, totals.channel_ok, totals.channel_ng)
        if totals is not None
        else None
    )


def _quantities(counts: Counts) -> tuple[Value, ...]:
    if counts is None:
        return (None,) * 4
    inspected, ok, _ = counts
    return (*counts, ok / inspected if inspected else None)


def display_value(value: Value) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return f"{value:.2%}" if isinstance(value, float) else str(value)


@dataclass(frozen=True, slots=True)
class SummaryRun:
    uuid: str
    number: int
    started: float
    terminated: float | None
    outcome: str
    uncertain: bool
    username: str | None
    counts: Counts


@dataclass(frozen=True, slots=True)
class InspectionSummary:
    batch: str
    label: str
    product: str
    specification: str
    notes: str
    first: float | None
    last: float | None
    counts: Counts
    technical_errors: int
    runs: tuple[SummaryRun, ...]

    @property
    def reviewable(self) -> bool:
        return bool(self.label.strip() and self.runs) and all(
            r.outcome in ("stopped", "interrupted", "fault")
            and r.terminated is not None
            for r in self.runs
        )

    def encode(self) -> bytes:
        return json.dumps(
            {"version": 1, **asdict(self)},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

    @classmethod
    def decode(cls, content: bytes) -> InspectionSummary:
        fields = json.loads(content)
        if fields.pop("version") != 1:
            raise ValueError("Unsupported signed summary encoding")
        runs = tuple(
            SummaryRun(
                **(
                    r
                    | {
                        "counts": tuple(r["counts"])
                        if r["counts"] is not None
                        else None
                    }
                )
            )
            for r in fields.pop("runs")
        )
        if fields["counts"] is not None:
            fields["counts"] = tuple(fields["counts"])
        result = cls(**fields, runs=runs)
        if not result.reviewable or result.encode() != content:
            raise ValueError("Invalid signed Batch summary")
        return result

    @classmethod
    def read(
        cls, db: sqlite3.Connection, batch: str | None = None, loss: str | None = None
    ) -> InspectionSummary:
        """Read the same ordered projection from History or its private report snapshot."""
        from .batch_records import run_totals
        from .models import PilotCounters, ProductionCounters

        if batch is None:
            row = db.execute(
                "SELECT uuid,label,occurrences,positions,product,specification,notes,first,last FROM batch"
            ).fetchone()
            runs = db.execute(
                "SELECT uuid,number,started,terminated,outcome,reporting_mode,uncertain,detail_expired,username,positions FROM runs ORDER BY number"
            )
        else:
            row = db.execute(BATCH_SELECT, (batch,)).fetchone()
            runs = db.execute(RUNS_SELECT + " ORDER BY number", (loss, batch))
        if row is None:
            raise ValueError("Production Batch unavailable")
        (
            uid,
            label,
            occurrences,
            positions,
            product,
            specification,
            notes,
            first,
            last,
        ) = row
        totals = PilotCounters(**json.loads(positions))
        return cls(
            uid,
            label,
            product or "",
            specification or "",
            notes or "",
            first,
            last,
            _counts(totals) if totals.batches_completed else None,
            ProductionCounters(**json.loads(occurrences)).technical_error_cycles,
            tuple(
                SummaryRun(
                    run,
                    number,
                    start,
                    end,
                    outcome,
                    bool(uncertain),
                    account,
                    _counts(run_totals(saved, mode)),
                )
                for run, number, start, end, outcome, mode, uncertain, _, account, saved in runs
            ),
        )

    def field_groups(
        self, language: Language
    ) -> tuple[list[tuple[str, Value]], list[tuple[str, Value]]]:
        left: list[tuple[str, Value]] = [(text("batch_input", language), self.label)]
        for key, value in (
            ("batch_product", self.product),
            ("batch_specification", self.specification),
            ("batch_notes", self.notes),
        ):
            if value:
                left.append((text(key, language), value))
        right: list[tuple[str, Value]] = []
        for key, stamp in (
            ("customer_first", self.first),
            ("customer_last", self.last),
        ):
            if stamp is not None:
                right.append((text(key, language), datetime.fromtimestamp(stamp)))
        accounts = dict.fromkeys(
            r.username for r in self.runs if r.username is not None
        )
        if accounts:
            right.append((text("batch_start_account", language), " / ".join(accounts)))
        return left, right

    def notices(self, language: Language) -> Iterator[str]:
        if self.counts is None:
            yield text("customer_statistics_unavailable", language)
        if any(r.outcome == "open" for r in self.runs):
            yield text("report_in_progress", language)
        if any(r.uncertain for r in self.runs):
            yield text("run_uncertain_totals", language)
        for outcome, key in (
            ("interrupted", "report_interrupted"),
            ("fault", "state_FAULT"),
        ):
            count = sum(r.outcome == outcome for r in self.runs)
            if count:
                yield f"{text(key, language)}: {count} {text('report_runs', language)}"
        if any(r.username is None for r in self.runs):
            yield text("customer_accounts_missing", language)
        if any(r.counts is None for r in self.runs):
            yield text("run_statistics_unavailable", language)
        if self.technical_errors:
            yield text("customer_errors", language).format(count=self.technical_errors)

    def rows(self, language: Language) -> Iterator[tuple[Value, ...]]:
        for index in range(len(self.runs) + 1):
            yield self.row(index, language)

    def row(self, index: int, language: Language) -> tuple[Value, ...]:
        if index == 0:
            return (
                text("customer_batch_total", language),
                "",
                "",
                "",
                *_quantities(self.counts),
            )
        r = self.runs[index - 1]
        label = f"{text('export_run', language)} {r.number}"
        outcome = {
            "open": "report_in_progress",
            "stopped": None,
            "interrupted": "report_interrupted",
            "fault": "state_FAULT",
        }[r.outcome]
        if outcome:
            label += " · " + text(outcome, language)
        if r.uncertain:
            label += "\n" + text("run_uncertain_totals", language)
        return (
            label,
            datetime.fromtimestamp(r.started),
            datetime.fromtimestamp(r.terminated) if r.terminated is not None else None,
            r.username,
            *_quantities(r.counts),
        )

    def detail_rows(
        self, language: Language, *, disclose: Callable[[str], str] = str
    ) -> Iterable[tuple[str, str]]:
        left, right = self.field_groups(language)
        for caption, value in (*left, *right):
            yield (
                caption,
                (disclose(value) or "—")
                if isinstance(value, str)
                else display_value(value),
            )
        for row in self.rows(language):
            yield (
                str(row[0]),
                "\n".join(
                    f"{text(key, language)}: {(disclose(value) or '—') if isinstance(value, str) else display_value(value)}"
                    for key, value in zip(HEADERS[1:], row[1:], strict=True)
                    if value != ""
                ),
            )
        for note in self.notices(language):
            yield "", note


@dataclass(frozen=True, slots=True)
class ReviewSignature:
    username: str
    full_name: str
    utc: str

    def caption(
        self, language: Language, *, disclose: Callable[[str], str] = str
    ) -> str:
        signed = (
            datetime.fromisoformat(self.utc)
            .astimezone()
            .isoformat(sep=" ", timespec="seconds")
        )
        return f"{text('batch_review_meaning', language)} · {disclose(self.full_name) or '—'} ({disclose(self.username) or '—'}) · {signed}"


@dataclass(frozen=True, slots=True)
class SignedSummary:
    summary: InspectionSummary
    signature: ReviewSignature
    digest: str


def content_digest(content: bytes) -> str:
    return sha256(content).hexdigest()
