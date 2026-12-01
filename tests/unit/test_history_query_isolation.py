"""Selective Cycle pages yield the existing owner without changing stored evidence."""

import sqlite3
import zlib
from collections.abc import Callable
from concurrent.futures import CancelledError, wait
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from tests.support.application import WAIT, production
from tests.support.business import mixed_result

from capsule_vision.application import ConfigurationIdentity, batch_records
from capsule_vision.application.history import (
    CyclePageScan,
    HistoryContext,
    HistoryPageData,
    HistoryQuery,
    ProductionHistory,
)
from capsule_vision.application.history_review import open_history_review

CONTEXT = HistoryContext(
    1000, "segment", "lot", "fixture", ConfigurationIdentity("r", "m", "a" * 64)
)
NG = HistoryQuery(result=frozenset({"NG"}))


def fixture_db(directory: Path, count: int, matches: set[int]) -> Path:
    path = directory / "history.sqlite3"
    owner = ProductionHistory(path, clock=lambda: 1000)
    try:
        assert owner.offer(CONTEXT, production(1))
        assert owner.offer(CONTEXT, mixed_result(2))
        assert len(owner.query().result(WAIT).records) == 2
    finally:
        owner.request_stop()
        assert owner.join(WAIT)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TEMP TABLE seeds AS SELECT * FROM cycles")
        db.execute("DELETE FROM cycles")
        db.executemany(
            """INSERT INTO cycles SELECT ?,completed_at,batch_segment,batch_label,run_id,
            ?,recipe_id,model_id,model_sha,status,technical,judgment,empty_count,
            unknown_count,detail FROM seeds WHERE id=?""",
            ((i, str(i), 2 if i in matches else 1) for i in range(1, count + 1)),
        )
    return path


def ids(page: HistoryPageData) -> list[int]:
    return [r.record_id for r in page.records]


def test_sparse_pages_match_in_normal_and_portable_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    path = fixture_db(tmp_path, 24, {2, 8, 12, 13, 17, 19, 23})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE cycles SET completed_at=999 WHERE id<5")
        db.execute("UPDATE cycles SET completed_at=1001 WHERE id>20")
        db.execute(
            "UPDATE cycles SET batch_segment='unbatched',batch_label=NULL WHERE id=13"
        )
        db.execute("UPDATE cycles SET technical='ERROR' WHERE id=9")
    first = replace(NG, since=1000, until=1001, limit=2)
    cases: list[tuple[HistoryQuery, list[int], bool]] = [
        (first, [19, 17], True),
        (replace(first, cursor=(1000, 17)), [13, 12], True),
        (replace(first, cursor=(1000, 12)), [8], False),
        (replace(first, cursor=(1000, 13), newer=True), [19, 17], False),
        (replace(first, cursor=(998, 0), newer=True), [12, 8], True),
        (replace(first, cursor=(1001, 23)), [19, 17], True),
        (replace(first, unbatched=True), [13], False),
        (replace(first, batch_segment="segment", cursor=(1000, 17)), [12, 8], False),
        (
            replace(first, result=frozenset({"OK"}), limit=10),
            [19, 17, 13, 12, 8],
            False,
        ),
        (
            replace(first, result=frozenset({"NG", "ERROR"}), limit=10),
            [19, 17, 13, 12, 9, 8],
            False,
        ),
        (replace(first, since=1002, until=None), [], False),
    ]
    owner = ProductionHistory(path, clock=lambda: 1000)
    try:
        normal = [owner.query(q).result(WAIT) for q, _, _ in cases]
    finally:
        owner.request_stop()
        assert owner.join(WAIT)
    with open_history_review(tmp_path) as review:
        for (query, expected, more), page in zip(cases, normal, strict=True):
            assert ids(page) == expected and page.more is more
            assert review.query(query).result(WAIT) == page


@pytest.mark.parametrize("newer", [False, True])
def test_retention_refills_page_and_excludes_backdated_inserts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newer: bool
) -> None:
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    path = fixture_db(tmp_path, 12, {1, 2, 3, 5, 7, 9, 10, 11, 12})
    with closing(sqlite3.connect(path)) as db:
        scan = CyclePageScan(replace(NG, newer=newer, limit=3))
        assert scan.advance(db, has_images=False) is None
        assert not db.in_transaction
        # Use a separate writer to prove that the slice released its SQLite cursor.
        with closing(sqlite3.connect(path, timeout=0)) as writer, writer:
            writer.executemany(
                "DELETE FROM cycles WHERE id=?",
                ((i,) for i in ((1, 3) if newer else (10, 12))),
            )
            writer.executemany(
                """INSERT INTO cycles SELECT NULL,?,?,batch_label,run_id,?,recipe_id,model_id,
                model_sha,status,technical,judgment,empty_count,unknown_count,detail FROM cycles WHERE id=5""",
                (
                    (999, "segment", "early"),
                    (1000, "new", "tied"),
                    (1001, "late", "later"),
                ),
            )
        page = scan.advance(db, has_images=False)
        while page is None:
            page = scan.advance(db, has_images=False)
        assert ids(page) == ([7, 5, 2] if newer else [11, 9, 7])
        assert page.more and page.batches == (("segment", "lot", 1000),)


@pytest.mark.parametrize("newer", [False, True])
@pytest.mark.parametrize("unbatched", [False, True])
def test_absent_matches_bound_candidates_and_seek_deep_timestamp_ties(
    tmp_path: Path, newer: bool, unbatched: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fixture_db(tmp_path, 4096, set())
    calls = ticks = 0

    def absent(_detail: bytes) -> int:
        nonlocal calls
        calls += 1
        return 0

    def progress() -> int:
        nonlocal ticks
        ticks += 1
        return 0

    monkeypatch.setattr("capsule_vision.application.history.business_mask", absent)
    with closing(sqlite3.connect(path)) as db:
        scan = CyclePageScan(
            replace(NG, cursor=(1000, 2048), newer=newer, unbatched=unbatched)
        )
        turn_counts: list[int] = []
        while True:
            calls = ticks = 0
            db.set_progress_handler(progress, 100)
            page = scan.advance(db, has_images=False)
            db.set_progress_handler(None, 0)
            turn_counts.append(calls)
            assert calls <= 128 and not db.in_transaction
            if (
                page is not None
            ):  # This turn also discovers the date-scoped Batch choices.
                assert not page.records and not page.more
                break
            assert ticks < 100  # A seek, even thousands of rows into the tie.
        expected = 2048 if newer else 2047
        assert sum(turn_counts) == (0 if unbatched else expected)
        assert turn_counts[:-1] == [0 if unbatched else 128] * 15


@pytest.mark.parametrize("cancel", [False, True])
def test_full_owner_queue_writes_facts_and_drains_an_admitted_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    path = fixture_db(tmp_path, 24, set())
    entered, release = Event(), Event()
    persisted: list[int] = []

    class PausedHistory(ProductionHistory):
        def _read_slice(
            self, connection: sqlite3.Connection, scan: CyclePageScan
        ) -> HistoryPageData | None:
            page = super()._read_slice(connection, scan)
            persisted.append(self.snapshot().persisted)
            if len(persisted) == 1:
                assert page is None
                entered.set()
                assert release.wait(WAIT)
            return page

    owner = PausedHistory(path, clock=lambda: 1000, max_pending=2)
    try:
        batch = owner.select_batch("production").result(WAIT)
        assert batch is not None
        run = replace(
            CONTEXT, run_id="active", batch_segment=batch.uuid, batch_label=batch.label
        )
        owner.start_run(batch.uuid, run.run_id, run.active, None).result(WAIT)
        page = owner.query(NG)
        assert entered.wait(WAIT)
        owner.admitted(run.run_id, 26)
        assert owner.offer(run, mixed_result(25))
        finished = owner.finish_run(run.run_id, "stopped", False)  # reserved slot
        assert owner.snapshot().pending == 3
        assert not owner.run_uncertain(run.run_id)
        if cancel:
            assert page.cancel()
        owner.request_stop()
        assert not owner.join(0)
        release.set()
        assert owner.join(WAIT)
        finished.result(WAIT)
        if cancel:
            with pytest.raises(CancelledError):
                page.result(WAIT)
            assert wait([page], timeout=0).done == {page} and persisted == [0]
        else:
            assert not page.result(WAIT).records
            assert len(persisted) > 1 and set(persisted[1:]) == {1}
        state = owner.snapshot()
        assert state.accepted == state.persisted == 1
        assert state.failed == state.dropped == 0
        with closing(sqlite3.connect(path)) as db:
            # A finish processed after Stop retains the existing uncertain-close rule.
            assert db.execute(
                "SELECT outcome,uncertain FROM runs WHERE uuid='active'"
            ).fetchone() == ("stopped", 1)
            assert db.execute(
                "SELECT json_extract(occurrences,'$.cycles_started'),"
                "json_extract(occurrences,'$.cycles_completed') FROM batches WHERE uuid=?",
                (batch.uuid,),
            ).fetchone() == (2, 1)
            assert db.execute(
                "SELECT count(*) FROM cycles WHERE run_id='active'"
            ).fetchone() == (1,)
    finally:
        release.set()
        owner.request_stop()
        assert owner.join(WAIT)


@pytest.mark.parametrize(
    ("owner_exit", "cancel_parked"), [(False, False), (True, False), (True, True)]
)
def test_two_continuations_leave_the_lifecycle_reserve_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner_exit: bool,
    cancel_parked: bool,
) -> None:
    path = fixture_db(tmp_path, 24, set())
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    reading, resume_read, selecting, resume_select = Event(), Event(), Event(), Event()

    class PausedHistory(ProductionHistory):
        def _read_slice(
            self, connection: sqlite3.Connection, scan: CyclePageScan
        ) -> HistoryPageData | None:
            page = super()._read_slice(connection, scan)
            if not reading.is_set():
                reading.set()
                assert resume_read.wait(WAIT)
            return page

    select = batch_records.select

    def pause_select(
        db: sqlite3.Connection, label: str | None, now: float
    ) -> batch_records.BatchSelection | None:
        if label == "first":
            selecting.set()
            assert resume_select.wait(WAIT)
            if owner_exit:
                raise SystemExit("controlled owner exit with a parked scan")
        return select(db, label, now)

    monkeypatch.setattr(batch_records, "select", pause_select)
    owner = PausedHistory(path, clock=lambda: 1000, max_pending=1)
    try:
        first = owner.query(NG)
        assert reading.wait(WAIT)
        second = owner.query(NG)
        change = owner.select_batch("first")
        resume_read.set()
        assert selecting.wait(WAIT)
        assert not first.done() and not second.done()
        next_change = owner.select_batch("second")
        assert not next_change.done()
        if cancel_parked:
            assert second.cancel()
        resume_select.set()
        if owner_exit:
            for future in (change, next_change, first):
                with pytest.raises(RuntimeError, match="controlled owner exit"):
                    future.result(WAIT)
            if cancel_parked:
                assert (
                    wait([second], timeout=WAIT).done == {second} and second.cancelled()
                )
            else:
                with pytest.raises(RuntimeError, match="controlled owner exit"):
                    second.result(WAIT)
        else:
            assert (
                change.result(WAIT) is not None and next_change.result(WAIT) is not None
            )
            assert not first.result(WAIT).records and not second.result(WAIT).records
    finally:
        resume_read.set()
        resume_select.set()
        owner.request_stop()
        assert owner.join(WAIT)


@pytest.mark.parametrize("cancel", [False, True])
def test_portable_scan_keeps_one_admission_through_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    fixture_db(tmp_path, 24, set())
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    entered, release = Event(), Event()
    advance = CyclePageScan.advance
    turns = 0

    def paused(
        self: CyclePageScan,
        db: sqlite3.Connection,
        *,
        has_images: bool,
        on_image_failure: Callable[[sqlite3.Error], None] | None = None,
    ) -> HistoryPageData | None:
        nonlocal turns
        turns += 1
        if turns == 1:
            entered.set()
            assert release.wait(WAIT)
        return advance(
            self, db, has_images=has_images, on_image_failure=on_image_failure
        )

    monkeypatch.setattr(CyclePageScan, "advance", paused)
    with open_history_review(tmp_path) as review:
        try:
            page = review.query(NG)
            assert entered.wait(WAIT)
            # Fill all 16 slots. Cancellation must not release a still-active task.
            others = [review.query(HistoryQuery(limit=1)) for _ in range(15)]
            if cancel:
                assert page.cancel()
            with pytest.raises(RuntimeError, match="capacity"):
                review.query(NG).result(WAIT)
        finally:
            release.set()
    assert all(len(other.result().records) == 1 for other in others)
    if cancel:
        assert page.cancelled() and wait([page], timeout=0).done == {page}
        assert turns == 1
    else:
        assert not page.result().records and turns == 8


def test_late_filter_failure_is_explicit_and_does_not_lose_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("capsule_vision.application.history._CYCLES_PER_READ", 3)
    path = fixture_db(tmp_path, 12, {3, 4})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE cycles SET detail=x'00' WHERE id=2")
    with open_history_review(tmp_path) as review:
        # The stored error follows the lookahead of this complete short page.
        short = review.query(replace(NG, cursor=(1000, 5), limit=1)).result(WAIT)
        assert ids(short) == [4] and short.more
        with pytest.raises(zlib.error):
            review.query(NG).result(WAIT)
    owner = ProductionHistory(path, clock=lambda: 1000)
    try:
        with pytest.raises(zlib.error):
            owner.query(NG).result(WAIT)
        assert owner.offer(CONTEXT, mixed_result(13))
        assert ids(owner.query(HistoryQuery(limit=1)).result(WAIT)) == [13]
        state = owner.snapshot()
        assert state.error and state.accepted == state.persisted == 1
        assert state.failed == state.dropped == 0 and not owner.run_uncertain(
            CONTEXT.run_id
        )
    finally:
        owner.request_stop()
        assert owner.join(WAIT)
