"""Append-only local audit evidence. One owner commits intents and terminal facts."""

import sqlite3
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from queue import Queue
from sqlite3 import connect
from threading import Event, Lock, Thread
from typing import cast
from uuid import uuid4

from capsule_vision.communication.fins import MAX_WRITE_WORDS
from capsule_vision.communication.modbus_tcp import MAX_WRITE_REGISTERS
from capsule_vision.configuration import load_camera_sources, load_machine_layout
from capsule_vision.configuration._io import ObservedConfiguration, decode_json
from capsule_vision.configuration.models import text as configuration_text
from capsule_vision.diagnostics import RuntimeDiagnostics

from .configuration_changes import CompleteChanges, complete_changes
from .identity_models import (
    AuthorizationError,
    IdentityError,
    SessionSnapshot,
    StaleSessionError,
)

AUDIT_CHANGE_LIMIT = 2048
CONFIGURATION_SUMMARY_FIELDS = 16
CONFIGURATION_SUMMARY_VALUE_LENGTH = 96
_SELECTED_RECIPE_NAME_PREFIX = "display_name = "
# Bracketed unsigned words: the two brackets replace the last ", " separator.
_PLC_WRITE_EVIDENCE_LIMIT = max(MAX_WRITE_WORDS, MAX_WRITE_REGISTERS) * len("65535, ")


class AuditUnavailable(RuntimeError):
    """The critical operation has no confirmed durable intent."""


class RevisionConfirmationError(AuditUnavailable):
    """Publication completed, but its durable confirmation is unresolved."""

    def __init__(self, operation: AuditOperation) -> None:
        self.operation = operation
        super().__init__(
            "Configuration published; audit revision confirmation incomplete. Reload to review; do not repeat the write automatically."
        )


def _utc() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def differences(old: object, new: object) -> tuple[str, str]:
    """Compact leaf differences for the public Recipe, Vision and PLC definitions only."""
    before: list[str] = []
    after: list[str] = []

    def visit(path: str, a: object, b: object) -> None:
        if len(before) > CONFIGURATION_SUMMARY_FIELDS or a == b:
            return
        sample = b if b is not None else a
        if is_dataclass(sample) and not isinstance(sample, type):
            names = dict.fromkeys(
                f.name for value in (a, b) if is_dataclass(value) for f in fields(value)
            )
            if a is not None and b is not None and type(a) is not type(b):
                visit(path + ".type", type(a).__name__, type(b).__name__)
            for name in names:
                visit(
                    f"{path}.{name}" if path else name,
                    getattr(a, name, None),
                    getattr(b, name, None),
                )
        elif isinstance(sample, tuple):
            first = cast(tuple[object, ...], a) if isinstance(a, tuple) else ()
            second = cast(tuple[object, ...], b) if isinstance(b, tuple) else ()
            for i, (left, right) in enumerate(zip_longest(first, second)):
                visit(f"{path}[{i}]", left, right)
        else:

            def literal(v: object) -> str:
                return (
                    "—"
                    if v is None
                    else str(v.value if isinstance(v, Enum) else v)[
                        :CONFIGURATION_SUMMARY_VALUE_LENGTH
                    ]
                )

            before.append(f"{path} = {literal(a)}")
            after.append(f"{path} = {literal(b)}")

    visit("", old, new)
    return tuple_summary(before), tuple_summary(after)


def tuple_summary(lines: list[str]) -> str:
    limit = CONFIGURATION_SUMMARY_FIELDS
    return "\n".join(lines[:limit] + (["…"] if len(lines) > limit else []))


@dataclass(frozen=True, slots=True)
class AuditOperation:
    actor_id: str
    username: str
    action: str
    target: str
    before: str = ""
    after: str = ""
    id: str = field(default_factory=lambda: uuid4().hex)
    utc: str = field(default_factory=_utc)

    def values(self) -> tuple[str, ...]:
        return (
            self.id,
            self.utc,
            self.actor_id,
            self.username,
            self.action,
            self.target,
            self.before,
            self.after,
        )

    @classmethod
    def by(
        cls,
        actor: SessionSnapshot,
        action: str,
        target: str,
        before: str = "",
        after: str = "",
    ) -> AuditOperation:
        account = actor.account
        if action == "plc.write":
            if len(after) > _PLC_WRITE_EVIDENCE_LIMIT:
                raise ValueError("Manual PLC write evidence exceeds the request limit")
        else:
            after = after[:AUDIT_CHANGE_LIMIT]
        return cls(
            account.account_id if account else "guest",
            account.username if account else "Guest",
            action,
            target[:512],
            before[:AUDIT_CHANGE_LIMIT],
            after,
        )


@dataclass(frozen=True, slots=True)
class AuditRecord:
    cursor: int
    operation: AuditOperation
    outcome: str
    completed_utc: str
    detail: str

    @property
    def selected_recipe_name(self) -> str:
        if (
            self.operation.action == "production.recipe"
            and self.operation.target
            and self.outcome == "success"
            and self.detail.startswith(_SELECTED_RECIPE_NAME_PREFIX)
        ):
            name = self.detail.removeprefix(_SELECTED_RECIPE_NAME_PREFIX)
            if name.strip():
                return name
        return ""


@dataclass(frozen=True, slots=True)
class RevisionEvidence:
    artifact: str
    resource: str
    content: bytes
    before: ObservedConfiguration | None = None

    def __post_init__(self) -> None:
        if (
            self.artifact not in {"recipe", "machine", "sources", "communication"}
            or not self.resource
            or not self.content
            or type(self.content) is not bytes
        ):
            raise ValueError("Invalid configuration revision identity/content")
        fixed = {
            "machine": "machine.tsv",
            "sources": "camera_sources.json",
            "communication": "communication.json",
        }
        if self.artifact in fixed and self.resource != fixed[self.artifact]:
            raise ValueError("Invalid configuration artifact identity")

    @property
    def sha256(self) -> str:
        return sha256(self.content).hexdigest()


@dataclass(frozen=True, slots=True)
class ConfigurationRevision:
    record: AuditRecord
    artifact: str
    resource: str
    sha256: str

    @property
    def confirmed(self) -> bool:
        return self.record.outcome == "success"


@dataclass(frozen=True, slots=True)
class RevisionDetail:
    recipe_name: str = ""
    cameras: tuple[str, ...] = ()
    channels: tuple[tuple[int, ...], ...] = ()
    comparison: CompleteChanges | None = None

    @classmethod
    def from_content(
        cls, artifact: str, resource: str, content: bytes
    ) -> RevisionDetail:
        if artifact == "recipe":
            # A saved name does not depend on today's process parameter catalog.
            obj = decode_json(content.decode("utf-8"))
            if isinstance(obj, dict):
                name = cast(dict[str, object], obj).get("display_name")
                return cls(recipe_name=configuration_text(name, "display_name"))
            return cls()
        if artifact == "sources":
            sources = load_camera_sources(Path(resource), content=content)
            return cls(cameras=tuple(c.camera_id for c in sources.cameras))
        if artifact != "machine":
            return cls()
        machine = load_machine_layout(Path(resource), content=content)
        return cls(
            cameras=machine.layout.camera_ids,
            channels=tuple(
                tuple(s.channel_id for s in c.slots) for c in machine.layout.cameras
            ),
        )


NO_REVISION_DETAIL = RevisionDetail()
REVISION_ARTIFACTS = {
    "recipe.save": "recipe",
    "vision.layout": "machine",
    "vision.sources": "sources",
    "communication.save": "communication",
}


def _verified_content(content: bytes, digest: str) -> bytes:
    if sha256(content).hexdigest() != digest:
        raise ValueError("Configuration revision hash mismatch")
    return content


@dataclass(frozen=True, slots=True)
class AuditAccount:
    actor_id: str
    username: str

    @property
    def cursor(self) -> tuple[str, str]:
        return self.username, self.actor_id


@dataclass(frozen=True, slots=True)
class AuditQuery:
    since: str = ""
    until: str = ""
    actor: str = ""
    action: str = ""
    before: int | None = None
    newer: bool = False
    associated_only: bool = False
    account: AuditAccount | None = None

    def conditions(self) -> tuple[list[str], list[str | int]]:
        clauses: list[str] = []
        args: list[str | int] = []
        if self.associated_only:
            clauses.append(
                "o.action IN ('production.start','production.stop','batch.select','batch.end','batch.information','production.clear_statistics')"
            )
        for column, value in (
            ("o.utc >= ?", self.since),
            ("o.utc < ?", self.until),
            ("o.action = ?", self.action),
        ):
            if value:
                clauses.append(column)
                args.append(value)
        if self.actor:
            clauses.append("(o.username = ? OR o.actor_id = ?)")
            args.extend((self.actor, self.actor))
        if self.account is not None:
            clauses.append("o.actor_id = ? AND o.username = ?")
            args.extend((self.account.actor_id, self.account.username))
        if self.before is not None:
            clauses.append("o.rowid > ?" if self.newer else "o.rowid < ?")
            args.append(self.before)
        return clauses, args


def error_outcome(error: BaseException) -> str:
    if isinstance(error, StaleSessionError):
        return "stale"
    if isinstance(error, AuthorizationError):
        return "denied"
    if isinstance(error, CancelledError):
        return "cancelled"
    return "failed"


def _open_schema(db: sqlite3.Connection) -> None:
    with db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != 3:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
        if (
            version == 0
            and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        ):
            for sql in (
                """CREATE TABLE operations(id TEXT PRIMARY KEY, utc TEXT NOT NULL,
                    actor_id TEXT NOT NULL, username TEXT NOT NULL, action TEXT NOT NULL,
                    target TEXT NOT NULL, old_value TEXT NOT NULL, new_value TEXT NOT NULL)""",
                "CREATE INDEX audit_time ON operations(utc)",
                "CREATE INDEX audit_actor ON operations(username)",
                "CREATE INDEX audit_actor_id ON operations(actor_id)",
                "CREATE INDEX audit_action ON operations(action)",
                """CREATE TABLE completions(id TEXT PRIMARY KEY REFERENCES operations(id),
                    utc TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL)""",
                """CREATE TABLE configuration_revisions(id TEXT PRIMARY KEY REFERENCES operations(id),
                    artifact TEXT NOT NULL, resource TEXT NOT NULL, sha256 TEXT NOT NULL, content BLOB NOT NULL)""",
                "CREATE INDEX revision_resource ON configuration_revisions(artifact,resource)",
                """CREATE TRIGGER revision_immutable_update BEFORE UPDATE ON configuration_revisions
                    BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END""",
                """CREATE TRIGGER revision_immutable_delete BEFORE DELETE ON configuration_revisions
                    BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END""",
            ):
                db.execute(sql)
            version = 2
        if version not in (2, 3):
            raise AuditUnavailable("Unsupported audit database")
        db.execute(
            "SELECT o.id,o.utc,actor_id,username,action,target,old_value,new_value,c.utc,outcome,detail FROM operations o LEFT JOIN completions c USING(id) LIMIT 0"
        )
        db.execute(
            "SELECT id,artifact,resource,sha256,content FROM configuration_revisions LIMIT 0"
        )
        if version == 2:
            for column in (
                "before_state TEXT NOT NULL DEFAULT 'legacy' CHECK(before_state IN ('legacy','missing','unavailable','valid'))",
                "before_sha256 TEXT",
                """before_content BLOB CHECK(
                    (before_content IS NULL AND before_sha256 IS NULL AND before_state != 'valid') OR
                    (typeof(before_content)='blob' AND typeof(before_sha256)='text'
                     AND length(before_sha256)=64 AND before_state IN ('valid','unavailable')))""",
            ):
                db.execute("ALTER TABLE configuration_revisions ADD COLUMN " + column)
            db.execute("PRAGMA user_version=3")
        db.execute(
            "SELECT before_state,before_sha256,before_content FROM configuration_revisions LIMIT 0"
        )


class AuditTrail:
    def __init__(
        self,
        path: Path,
        authorize_review: Callable[[int | None], int],
        *,
        capacity: int = 128,
        diagnostics: RuntimeDiagnostics | None = None,
    ) -> None:
        if capacity < 1:
            raise ValueError("Audit capacity must be positive")
        self.path = path
        self._diagnostics = diagnostics
        self._authorize_review = authorize_review
        self._queue: Queue[Callable[[sqlite3.Connection | None], None] | None] = Queue(
            capacity + 1
        )
        self._capacity = capacity
        self._lock = Lock()
        self._accepting = True
        self._lost = 0
        self._issue = ""
        self._thread = Thread(target=self._run, name="AuditTrail", daemon=False)
        self._thread.start()

    def observation(self) -> tuple[int, str]:
        with self._lock:
            return self._lost, self._issue

    def _submit[T](
        self, fn: Callable[[sqlite3.Connection], T], *, write: bool = True
    ) -> Future[T]:
        done: Future[T] = Future()
        done.set_running_or_notify_cancel()

        def execute(db: sqlite3.Connection | None) -> None:
            if db is None:
                with self._lock:
                    self._lost += int(write)
                    issue = self._issue
                done.set_exception(
                    AuditUnavailable(issue or "Audit database unavailable")
                )
                return
            try:
                with db:
                    result = fn(db)
            except (IdentityError, CancelledError) as exc:
                done.set_exception(exc)
            except Exception as exc:
                with self._lock:
                    self._lost += int(write)
                    self._issue = f"Audit {type(exc).__name__}: {exc}"
                if self._diagnostics:
                    self._diagnostics.record(
                        "audit.storage_issue",
                        stage="execute",
                        write=write,
                        error_type=type(exc).__name__,
                    )
                done.set_exception(AuditUnavailable(self._issue))
            else:
                done.set_result(result)

        with self._lock:
            if self._accepting and self._queue.qsize() < self._capacity:
                self._queue.put_nowait(execute)
            else:
                self._lost += int(write)
                self._issue = "Audit request capacity reached or owner closed"
                if self._diagnostics:
                    self._diagnostics.record(
                        "audit.storage_issue",
                        stage="handoff",
                        write=write,
                        lost=self._lost,
                    )
                done.set_exception(AuditUnavailable(self._issue))
        return done

    def _run(self) -> None:
        db: sqlite3.Connection | None = None
        try:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                db = connect(self.path, timeout=1)
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                _open_schema(db)
            except Exception as exc:
                if db is not None:
                    db.close()
                    db = None
                with self._lock:
                    self._issue = str(exc)
                if self._diagnostics:
                    self._diagnostics.record(
                        "audit.storage_issue",
                        stage="open",
                        error_type=type(exc).__name__,
                    )
            while (work := self._queue.get()) is not None:
                work(db)
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _intent(db: sqlite3.Connection, op: AuditOperation) -> None:
        values = op.values()
        if not db.execute(
            "INSERT INTO operations VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
            values,
        ).rowcount:
            if (
                db.execute("SELECT * FROM operations WHERE id=?", (op.id,)).fetchone()
                != values
            ):
                raise ValueError("Conflicting audit operation identity")

    @staticmethod
    def _terminal(
        db: sqlite3.Connection,
        op: AuditOperation,
        outcome: str,
        detail: str,
        stamp: str,
    ) -> None:
        if outcome not in {
            "success",
            "failed",
            "stale",
            "denied",
            "uncertain",
            "cancelled",
        }:
            raise ValueError("Invalid audit outcome")
        if not db.execute(
            "INSERT INTO completions VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (op.id, stamp, outcome, detail),
        ).rowcount:
            if db.execute(
                "SELECT outcome,detail FROM completions WHERE id=?", (op.id,)
            ).fetchone() != (outcome, detail):
                raise ValueError("Conflicting audit completion")

    def intent(
        self, op: AuditOperation, evidence: RevisionEvidence | None = None
    ) -> Future[None]:
        def begin(db: sqlite3.Connection) -> None:
            existing = db.execute(
                "SELECT 1 FROM operations WHERE id=?", (op.id,)
            ).fetchone()
            if (
                evidence is not None
                and existing
                and not db.execute(
                    "SELECT 1 FROM configuration_revisions WHERE id=?", (op.id,)
                ).fetchone()
            ):
                raise ValueError("Revision evidence must accompany the original intent")
            self._intent(db, op)
            if evidence is not None:
                prior = evidence.before
                content = prior.content if prior is not None else None
                values = (
                    op.id,
                    evidence.artifact,
                    evidence.resource,
                    evidence.sha256,
                    evidence.content,
                    prior.state if prior is not None else "legacy",
                    sha256(content).hexdigest() if content is not None else None,
                    content,
                )
                if not db.execute(
                    "INSERT INTO configuration_revisions(id,artifact,resource,sha256,content,before_state,before_sha256,before_content) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                    values,
                ).rowcount:
                    if (
                        db.execute(
                            "SELECT * FROM configuration_revisions WHERE id=?", (op.id,)
                        ).fetchone()
                        != values
                    ):
                        raise ValueError("Conflicting configuration revision identity")

        return self._submit(begin)

    def complete(
        self, op: AuditOperation, outcome: str, detail: str = ""
    ) -> Future[None]:
        stamp = _utc()

        def finish(db: sqlite3.Connection) -> None:
            if (
                db.execute("SELECT * FROM operations WHERE id=?", (op.id,)).fetchone()
                != op.values()
            ):
                raise ValueError("Unknown or conflicting audit operation identity")
            self._terminal(db, op, outcome, detail[:1024], stamp)

        return self._submit(finish)

    def record(self, op: AuditOperation, outcome: str, detail: str = "") -> None:
        """Best effort. Admission, recording loss and completion never wait on a caller."""

        self._record(op, outcome, detail[:1024])

    def record_recipe_selection(
        self, op: AuditOperation, *, recipe_id: str, display_name: str
    ) -> None:
        """Record the exact installed identity as a best-effort success observation."""
        if op.action != "production.recipe":
            raise ValueError("Recipe selection requires a production.recipe operation")
        self._record(
            replace(op, target=recipe_id),
            "success",
            _SELECTED_RECIPE_NAME_PREFIX + display_name,
        )

    def _record(self, op: AuditOperation, outcome: str, detail: str) -> None:
        stamp = _utc()

        def append(db: sqlite3.Connection) -> None:
            self._intent(db, op)
            self._terminal(db, op, outcome, detail, stamp)

        self._submit(append)

    def observe[T](self, op: AuditOperation, future: Future[T]) -> Future[T]:
        def finished(done: Future[T]) -> None:
            error = CancelledError() if done.cancelled() else done.exception()
            self.record(
                op,
                error_outcome(error) if error else "success",
                type(error).__name__ if error else "",
            )

        future.add_done_callback(finished)
        return future

    def accounts(
        self,
        search: str = "",
        cursor: tuple[str, str] | None = None,
        revision: int | None = None,
    ) -> Future[tuple[AuditAccount, ...]]:
        """Discover recorded actors, independently of current accounts or record filters."""
        revision = self._authorize_review(revision)

        def read(db: sqlite3.Connection) -> tuple[AuditAccount, ...]:
            self._authorize_review(revision)
            clauses = ["instr(lower(username),lower(?))>0"]
            args = [search]
            if cursor is not None:
                clauses.append("(username,actor_id)>(?,?)")
                args.extend(cursor)
            rows = db.execute(
                "SELECT DISTINCT actor_id,username FROM operations WHERE "
                + " AND ".join(clauses)
                + " ORDER BY username,actor_id LIMIT 51",
                args,
            )
            accounts = tuple(AuditAccount(*row) for row in rows)
            self._authorize_review(revision)
            return accounts

        return self._submit(read, write=False)

    def page(
        self, query: AuditQuery, revision: int | None = None
    ) -> Future[tuple[AuditRecord, ...]]:
        revision = self._authorize_review(revision)

        def read(db: sqlite3.Connection) -> tuple[AuditRecord, ...]:
            self._authorize_review(revision)
            clauses, args = query.conditions()
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            order = "ASC" if query.newer else "DESC"
            rows = db.execute(
                "SELECT o.rowid,o.actor_id,o.username,o.action,o.target,o.old_value,o.new_value,o.id,o.utc,"
                "coalesce(c.outcome,'unresolved'),coalesce(c.utc,''),coalesce(c.detail,'') "
                "FROM operations o LEFT JOIN completions c USING(id)"
                + where
                + f" ORDER BY o.rowid {order} LIMIT 51",
                args,
            )
            records = tuple(
                AuditRecord(row[0], AuditOperation(*row[1:9]), *row[9:]) for row in rows
            )
            self._authorize_review(revision)
            return records

        return self._submit(read, write=False)

    def match_run_revisions(
        self, evidence: tuple[RevisionEvidence, ...]
    ) -> Future[tuple[str | None, ...]]:
        """Trusted lifecycle lookup, not an interactive Audit review or a Save.

        Only identities of exact, confirmed publications leave this owner. One
        bounded request covers the four resources; no account/actor data is read.
        """
        if len(evidence) > 4 or len({e.artifact for e in evidence}) != len(evidence):
            raise ValueError("Expected at most one of each Run configuration resource")

        def read(db: sqlite3.Connection) -> tuple[str | None, ...]:
            matches: list[str | None] = []
            for item in evidence:
                row = db.execute(
                    "SELECT r.id FROM configuration_revisions r JOIN completions c USING(id) "
                    "JOIN operations o USING(id) WHERE r.artifact=? AND r.resource=? "
                    "AND r.sha256=? AND r.content=? AND c.outcome='success' "
                    "ORDER BY o.rowid DESC LIMIT 1",
                    (item.artifact, item.resource, item.sha256, item.content),
                ).fetchone()
                matches.append(row[0] if row else None)
            return tuple(matches)

        return self._submit(read, write=False)

    def revisions(
        self,
        artifact: str,
        resource: str,
        *,
        before: int | None = None,
        revision: int | None = None,
    ) -> Future[tuple[ConfigurationRevision, ...]]:
        """Bounded engineering review, including explicitly unconfirmed attempts."""
        revision = self._authorize_review(revision)

        def read(db: sqlite3.Connection) -> tuple[ConfigurationRevision, ...]:
            self._authorize_review(revision)
            rows = db.execute(
                "SELECT o.rowid,o.actor_id,o.username,o.action,o.target,o.old_value,o.new_value,o.id,o.utc,"
                "coalesce(c.outcome,'unresolved'),coalesce(c.utc,''),coalesce(c.detail,''),r.artifact,r.resource,r.sha256 "
                "FROM configuration_revisions r JOIN operations o USING(id) LEFT JOIN completions c USING(id) "
                "WHERE r.artifact=? AND r.resource=? AND (? IS NULL OR o.rowid<?) ORDER BY o.rowid DESC LIMIT 51",
                (artifact, resource, before, before),
            )
            result = tuple(
                ConfigurationRevision(
                    AuditRecord(row[0], AuditOperation(*row[1:9]), *row[9:12]),
                    *row[12:],
                )
                for row in rows
            )
            self._authorize_review(revision)
            return result

        return self._submit(read, write=False)

    def revision_content(
        self, operation_id: str, revision: int | None = None
    ) -> Future[bytes]:
        """Retrieve exact bytes, verifying their hash before authorized delivery."""
        revision = self._authorize_review(revision)

        def read(db: sqlite3.Connection) -> bytes:
            self._authorize_review(revision)
            row = db.execute(
                "SELECT content,sha256 FROM configuration_revisions WHERE id=?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Configuration revision not found")
            content = _verified_content(bytes(row[0]), row[1])
            self._authorize_review(revision)
            return content

        return self._submit(read, write=False)

    def revision_detail(
        self, operation: AuditOperation, revision: int
    ) -> Future[RevisionDetail]:
        """Verify and compare this intent's files on the Audit owner before delivery."""
        revision = self._authorize_review(revision)

        def read(db: sqlite3.Connection) -> RevisionDetail:
            self._authorize_review(revision)
            artifact = REVISION_ARTIFACTS[operation.action]
            row = db.execute(
                "SELECT content,sha256,before_state,before_sha256,before_content FROM configuration_revisions "
                "WHERE id=? AND artifact=? AND resource=?",
                (operation.id, artifact, operation.target),
            ).fetchone()
            labels = NO_REVISION_DETAIL
            if row is not None:
                content = _verified_content(bytes(row[0]), row[1])
                state, digest, raw = row[2:]
                if state == "legacy":
                    try:
                        labels = RevisionDetail.from_content(
                            artifact, operation.target, content
                        )
                    except ValueError, RecursionError:
                        # Historical summaries are independent of their optional display labels.
                        pass
                else:
                    if state not in ("valid", "missing", "unavailable") or (
                        (raw is None) != (digest is None)
                        or (state == "valid" and raw is None)
                        or (state == "missing" and raw is not None)
                    ):
                        raise ValueError("Invalid observed configuration evidence")
                    prior = (
                        _verified_content(bytes(raw), digest)
                        if raw is not None
                        else None
                    )
                    comparison = complete_changes(
                        artifact, operation.target, state, prior, content
                    )
                    labels = RevisionDetail(
                        recipe_name=comparison.recipe_name, comparison=comparison
                    )
            self._authorize_review(revision)
            return labels

        return self._submit(read, write=False)

    def capture_report(
        self, query: AuditQuery, snapshot: Path, cancel: Event, revision: int
    ) -> Future[None]:
        """Freeze matching operation/completion facts on the existing Audit owner."""
        self._authorize_review(revision)

        def capture(db: sqlite3.Connection) -> None:
            self._authorize_review(revision)
            if cancel.is_set():
                raise CancelledError()
            clauses, args = query.conditions()
            db.execute("ATTACH DATABASE ? AS report", (str(snapshot),))
            try:
                with db:
                    db.execute("BEGIN")
                    db.set_progress_handler(lambda: int(cancel.is_set()), 4096)
                    db.execute(
                        """CREATE TABLE report.audit_records AS SELECT
                        o.rowid AS cursor,o.actor_id,o.username,o.action,o.target,
                        o.old_value,o.new_value,o.id,o.utc,coalesce(c.outcome,'unresolved') AS outcome,
                        coalesce(c.utc,'') AS completed,coalesce(c.detail,'') AS detail
                        FROM operations o LEFT JOIN completions c USING(id) WHERE """
                        + (" AND ".join(clauses) or "1"),
                        args,
                    )
                    db.execute(
                        "CREATE UNIQUE INDEX report.audit_cursor ON audit_records(cursor)"
                    )
                    self._authorize_review(revision)
                    if cancel.is_set():
                        raise CancelledError()
            except sqlite3.OperationalError:
                if cancel.is_set():
                    raise CancelledError() from None
                raise
            finally:
                db.set_progress_handler(None, 0)
                db.execute("DETACH DATABASE report")

        return self._submit(capture, write=False)

    def close(self) -> None:
        """Drain accepted records; only called off dispatch by the owning worker."""
        with self._lock:
            if self._accepting:
                self._accepting = False
                self._queue.put_nowait(None)  # Reserved shutdown slot.
        self._thread.join()
