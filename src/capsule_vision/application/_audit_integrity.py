"""Schema 5. One SHA-256 chain for intents, their attached evidence, and completions."""

import re
import sqlite3
from collections.abc import Generator, Iterable
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from heapq import merge
from operator import itemgetter
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import NamedTuple
from uuid import uuid4

from .inspection_summary import MEANING, InspectionSummary, content_digest

REVISION_ARTIFACTS = {
    "recipe.save": "recipe",
    "vision.layout": "machine",
    "vision.sources": "sources",
    "communication.save": "communication",
}
OP_COLUMNS = "id,utc,actor_id,username,action,target,old_value,new_value"
REVIEW_COLUMNS = "sha256,content,full_name,meaning"
REV_COLUMNS = (
    "artifact,resource,sha256,content,before_state,before_sha256,before_content"
)
_DOMAIN = b"capsule-vision/audit-chain/v1\x00"
type Value = str | bytes | int | None


class StoredReview(NamedTuple):
    sha256: str
    content: bytes
    full_name: str
    meaning: str

    def verify(self, target: str) -> InspectionSummary:
        if (
            content_digest(self.content) != self.sha256
            or self.meaning != MEANING
            or not self.full_name.strip()
        ):
            raise ValueError("Invalid electronic review evidence")
        try:
            summary = InspectionSummary.decode(self.content)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Malformed signed Batch summary") from exc
        if summary.batch != target:
            raise ValueError("Electronic review Batch mismatch")
        return summary


class StoredRevision(NamedTuple):
    artifact: str
    resource: str
    sha256: str
    content: bytes
    before_state: str
    before_sha256: str | None
    before_content: bytes | None

    def check_association(self, action: str, target: str) -> None:
        expected = (
            "communication"
            if action == "communication.web_power"
            else REVISION_ARTIFACTS.get(action)
        )
        if self.artifact != expected or self.resource != target:
            raise ValueError("Audit configuration revision association mismatch")

    def verify_content(self) -> None:
        if (
            self.before_state not in ("valid", "unavailable", "missing")
            or (self.before_state == "valid" and self.before_content is None)
            or (self.before_state == "missing" and self.before_content is not None)
        ):
            raise ValueError("Invalid observed configuration evidence")
        if sha256(self.content).hexdigest() != self.sha256 or (
            (
                sha256(self.before_content).hexdigest()
                if self.before_content is not None
                else None
            )
            != self.before_sha256
        ):
            raise ValueError("Configuration revision hash mismatch")


def _digest(values: Iterable[Value]) -> str:
    """v1: a type tag and an 8-byte unsigned big-endian length before each payload."""
    digest = sha256(_DOMAIN)
    for value in values:
        if value is None:
            tag, data = b"n", b""
        elif isinstance(value, bytes):
            tag, data = b"b", value
        elif isinstance(value, str):
            tag, data = b"s", value.encode("utf-8")
        else:
            tag, data = b"i", str(value).encode("ascii")
        digest.update(tag)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class Checkpoint:
    store_id: str
    sequence: int
    digest: str

    @classmethod
    def genesis(cls, store_id: str) -> Checkpoint:
        return cls(store_id, 0, _digest(("genesis", store_id)))

    def advance(self, kind: str, fields: tuple[Value, ...]) -> Checkpoint:
        sequence = self.sequence + 1
        return Checkpoint(
            self.store_id, sequence, _digest((self.digest, sequence, kind, *fields))
        )

    def line(self) -> str:
        return f"CVI-AUDIT-1 {self.store_id} {self.sequence} {self.digest}"

    @classmethod
    def parse(cls, value: str) -> Checkpoint:
        match = re.fullmatch(
            r"CVI-AUDIT-1 ([0-9a-f]{32}) (0|[1-9][0-9]{0,18}) ([0-9a-f]{64})\n?", value
        )
        if not match:
            raise ValueError("Invalid Audit checkpoint")
        return cls(match[1], int(match[2]), match[3])


def connect(path: Path, *, timeout: float) -> sqlite3.Connection:
    # The owner creates a new file explicitly. SQLite must never create it here.
    return sqlite3.connect(
        path.absolute().as_uri() + "?mode=rw", uri=True, timeout=timeout
    )


def sqlite_files(path: Path) -> tuple[Path, ...]:
    return (
        path,
        *(
            path.with_name(path.name + suffix)
            for suffix in ("-wal", "-journal", "-shm")
        ),
    )


def _file_state(paths: tuple[Path, ...]) -> dict[Path, tuple[int, int, int]]:
    state: dict[Path, tuple[int, int, int]] = {}
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        state[path] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return state


@contextmanager
def _snapshot(path: Path) -> Generator[tuple[sqlite3.Connection, bool]]:
    # WAL and rollback journals can contain the committed version or facts.
    # Let SQLite interpret them privately. Even a read-only WAL open can
    # create sidecars beside the source. The shared-memory index is disposable.
    main, wal, journal, _ = sqlite_files(path)
    sources = (main, wal, journal)
    before = _file_state(sources)
    if main not in before:
        raise FileNotFoundError(f"Audit database missing: {main}")
    with ExitStack() as stack:
        logs = [log for log in (wal, journal) if log in before and before[log][1]]
        if logs:
            copy = Path(stack.enter_context(TemporaryDirectory())) / main.name
            for source in (main, *logs):
                copyfile(source, copy.with_name(source.name))
            db = stack.enter_context(closing(connect(copy, timeout=1)))
        else:
            uri = main.absolute().as_uri() + "?mode=ro&immutable=1"
            db = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db, bool(logs)
        if _file_state(sources) != before:
            raise ValueError(
                "Audit database changed during verification; close it and retry"
            )


def require_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone() != (5,):
        raise ValueError("Unsupported audit database; schema 5 required")


def check_before_open(path: Path) -> None:
    with _snapshot(path) as (db, journaled):
        if journaled:
            # Opening the original read/write can replay or checkpoint its journal.
            # Preserve the original evidence if the recovered facts fail verification.
            verify(db)
        else:
            require_schema(db)


def create_schema(db: sqlite3.Connection) -> None:
    """Called only for a newly and exclusively created file, inside a transaction."""
    for sql in (
        """CREATE TABLE operations(sequence INTEGER PRIMARY KEY, digest TEXT NOT NULL,
            id TEXT NOT NULL UNIQUE, utc TEXT NOT NULL, actor_id TEXT NOT NULL, username TEXT NOT NULL,
            action TEXT NOT NULL, target TEXT NOT NULL, old_value TEXT NOT NULL, new_value TEXT NOT NULL) STRICT""",
        "CREATE INDEX audit_time ON operations(utc)",
        "CREATE INDEX audit_actor ON operations(username)",
        "CREATE INDEX audit_actor_id ON operations(actor_id)",
        "CREATE INDEX audit_action ON operations(action)",
        """CREATE TABLE completions(sequence INTEGER PRIMARY KEY, digest TEXT NOT NULL,
            id TEXT NOT NULL UNIQUE REFERENCES operations(id), utc TEXT NOT NULL, outcome TEXT NOT NULL,
            detail TEXT NOT NULL) STRICT""",
        """CREATE TABLE configuration_revisions(id TEXT PRIMARY KEY REFERENCES operations(id),
            artifact TEXT NOT NULL, resource TEXT NOT NULL, sha256 TEXT NOT NULL, content BLOB NOT NULL,
            before_state TEXT NOT NULL CHECK(before_state IN ('missing','unavailable','valid')),
            before_sha256 TEXT, before_content BLOB,
            CHECK((before_content IS NULL AND before_sha256 IS NULL AND before_state!='valid') OR
                  (before_content IS NOT NULL AND before_sha256 IS NOT NULL AND length(before_sha256)=64
                   AND before_state!='missing'))) STRICT""",
        "CREATE INDEX revision_resource ON configuration_revisions(artifact,resource)",
        """CREATE TRIGGER revision_immutable_update BEFORE UPDATE ON configuration_revisions
            BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END""",
        """CREATE TRIGGER revision_immutable_delete BEFORE DELETE ON configuration_revisions
            BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END""",
        """CREATE TABLE audit_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            store_id TEXT NOT NULL, sequence INTEGER NOT NULL, digest TEXT NOT NULL) STRICT""",
        """CREATE TABLE batch_reviews(id TEXT PRIMARY KEY REFERENCES operations(id),
            sha256 TEXT NOT NULL, content BLOB NOT NULL, full_name TEXT NOT NULL, meaning TEXT NOT NULL) STRICT""",
        "CREATE INDEX review_digest ON batch_reviews(sha256)",
        """CREATE TRIGGER review_immutable_update BEFORE UPDATE ON batch_reviews
            BEGIN SELECT RAISE(ABORT,'Immutable Batch review'); END""",
        """CREATE TRIGGER review_immutable_delete BEFORE DELETE ON batch_reviews
            BEGIN SELECT RAISE(ABORT,'Immutable Batch review'); END""",
        "PRAGMA user_version=5",
    ):
        db.execute(sql)
    start = Checkpoint.genesis(uuid4().hex)
    db.execute(
        "INSERT INTO audit_state VALUES(1,?,?,?)",
        (start.store_id, start.sequence, start.digest),
    )


def _head(db: sqlite3.Connection) -> Checkpoint:
    rows = db.execute(
        "SELECT singleton,store_id,sequence,digest FROM audit_state"
    ).fetchall()
    if (
        len(rows) != 1
        or rows[0][0] != 1
        or not re.fullmatch(r"[0-9a-f]{32}", rows[0][1])
    ):
        raise ValueError("Invalid Audit store identity or missing chain head")
    return Checkpoint(*rows[0][1:])


def intent_fields(
    operation: tuple[str, ...],
    revision: StoredRevision | None,
    review: StoredReview | None = None,
) -> tuple[Value, ...]:
    if review is not None:
        return (*operation, "batch-review-v1", *review)
    return (
        (*operation, "revision", *revision)
        if revision is not None
        else (*operation, None)
    )


def append_link(
    db: sqlite3.Connection, kind: str, fields: tuple[Value, ...]
) -> tuple[int, str]:
    """Advance the head in the same write transaction as the caller's fact."""
    head = _head(db)
    tail = db.execute(
        "SELECT sequence,digest FROM operations UNION ALL SELECT sequence,digest FROM completions "
        "ORDER BY sequence DESC LIMIT 1"
    ).fetchone()
    if (tail is None and head != Checkpoint.genesis(head.store_id)) or (
        tail is not None and tail != (head.sequence, head.digest)
    ):
        raise ValueError("Audit chain head mismatch")
    link = head.advance(kind, fields)
    if (
        db.execute(
            "UPDATE audit_state SET sequence=?,digest=? WHERE singleton=1",
            (link.sequence, link.digest),
        ).rowcount
        != 1
    ):
        raise ValueError("Audit chain head update failed")
    return link.sequence, link.digest


def verify(db: sqlite3.Connection, expected: Checkpoint | None = None) -> Checkpoint:
    """Walk every fact in a single SQLite snapshot, retaining only the current entries."""
    require_schema(db)
    # Verify the complete inventory before reading the versioned facts.
    tables = db.execute(
        "SELECT name,type,ncol,strict FROM pragma_table_list "
        "WHERE schema='main' AND name NOT GLOB 'sqlite_*'"
    )
    if set(tables) != {
        ("operations", "table", 10, 1),
        ("completions", "table", 6, 1),
        ("configuration_revisions", "table", 8, 1),
        ("audit_state", "table", 4, 1),
        ("batch_reviews", "table", 5, 1),
    }:
        raise ValueError("Unexpected Audit schema 5 tables or fields")
    head = _head(db)
    current = Checkpoint.genesis(head.store_id)
    if expected is not None and (
        expected.store_id != head.store_id
        or not 0 <= expected.sequence <= head.sequence
        or (expected.sequence == 0 and expected != current)
    ):
        raise ValueError(
            "Audit checkpoint does not match this store or preserved sequence"
        )
    if db.execute(
        "SELECT 1 FROM configuration_revisions r LEFT JOIN operations o USING(id) WHERE o.id IS NULL LIMIT 1"
    ).fetchone():
        raise ValueError("Orphaned Audit configuration revision")
    if db.execute("""SELECT 1 FROM batch_reviews b LEFT JOIN operations o USING(id)
            LEFT JOIN completions c USING(id) WHERE o.action IS NOT 'batch.review' OR c.outcome IS NOT 'success'
            UNION ALL SELECT 1 FROM operations o JOIN completions c USING(id)
            LEFT JOIN batch_reviews b USING(id) WHERE o.action='batch.review' AND c.outcome='success' AND b.id IS NULL LIMIT 1""").fetchone():
        raise ValueError("Missing or unassociated electronic review")
    with ExitStack() as cursors:
        intents = cursors.enter_context(
            closing(
                db.execute(
                    "SELECT o.sequence,'intent',o.digest,o."
                    + ",o.".join(OP_COLUMNS.split(","))
                    + ",r."
                    + ",r.".join(REV_COLUMNS.split(","))
                    + ",b."
                    + ",b.".join(REVIEW_COLUMNS.split(","))
                    + " FROM operations o LEFT JOIN configuration_revisions r USING(id) LEFT JOIN batch_reviews b USING(id) ORDER BY o.sequence"
                )
            )
        )
        completions = cursors.enter_context(
            closing(
                db.execute(
                    "SELECT c.sequence,'completion',c.digest,c.id,c.utc,c.outcome,c.detail,o.sequence FROM completions c "
                    "LEFT JOIN operations o USING(id) ORDER BY c.sequence"
                )
            )
        )
        for sequence, kind, stored, *values in merge(
            intents, completions, key=itemgetter(0)
        ):
            if sequence != current.sequence + 1:
                raise ValueError("Audit chain sequence gap or duplicate")
            if kind == "intent":
                revision = (
                    StoredRevision(*values[8:15]) if values[8] is not None else None
                )
                if revision is not None:
                    revision.check_association(values[4], values[5])
                    revision.verify_content()
                review = StoredReview(*values[15:]) if values[15] is not None else None
                if review is not None:
                    review.verify(values[5])
                fields = intent_fields(tuple(values[:8]), revision, review)
            else:
                if values[-1] is None or values[-1] >= sequence:
                    raise ValueError("Audit completion has no preceding intent")
                fields = tuple(values[:-1])
            current = current.advance(kind, fields)
            if current.digest != stored:
                raise ValueError(f"Audit hash mismatch at sequence {sequence}")
            if (
                expected is not None
                and sequence == expected.sequence
                and expected != current
            ):
                raise ValueError("Audit checkpoint digest mismatch")
    if head != current:
        raise ValueError("Audit chain head mismatch")
    return current


def verify_file(path: Path, expected: Checkpoint | None = None) -> Checkpoint:
    with _snapshot(path) as (db, _):
        return verify(db, expected)
