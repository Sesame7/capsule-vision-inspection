"""The deployed schema 2 revision rows remain immutable and recoverable."""

import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest
from tests.support.application import WAIT

from capsule_vision.application.audit import (
    AuditOperation,
    AuditQuery,
    AuditTrail,
    AuditUnavailable,
    RevisionEvidence,
)
from capsule_vision.configuration._io import ObservedConfiguration


def test_schema_2_upgrade_rolls_back_then_preserves_original_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.sqlite3"
    original = b'{"display_name":"Historical"}'
    old = AuditOperation(
        "original-actor",
        "Original name",
        "recipe.save",
        "recipe1",
        after="display_name = Historical",
    )
    pending = AuditOperation("other-actor", "Other name", "recipe.save", "recipe1")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE operations(id TEXT PRIMARY KEY, utc TEXT NOT NULL, actor_id TEXT NOT NULL, username TEXT NOT NULL,
                action TEXT NOT NULL,target TEXT NOT NULL,old_value TEXT NOT NULL,new_value TEXT NOT NULL);
            CREATE INDEX audit_time ON operations(utc);
            CREATE INDEX audit_actor ON operations(username);
            CREATE INDEX audit_actor_id ON operations(actor_id);
            CREATE INDEX audit_action ON operations(action);
            CREATE TABLE completions(id TEXT PRIMARY KEY REFERENCES operations(id), utc TEXT NOT NULL,outcome TEXT NOT NULL,detail TEXT NOT NULL);
            CREATE TABLE configuration_revisions(id TEXT PRIMARY KEY REFERENCES operations(id),artifact TEXT NOT NULL,
                resource TEXT NOT NULL,sha256 TEXT NOT NULL,content BLOB NOT NULL);
            CREATE INDEX revision_resource ON configuration_revisions(artifact,resource);
            CREATE TRIGGER revision_immutable_update BEFORE UPDATE ON configuration_revisions BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END;
            CREATE TRIGGER revision_immutable_delete BEFORE DELETE ON configuration_revisions BEGIN SELECT RAISE(ABORT,'Immutable configuration revision'); END;
            PRAGMA user_version=2;
        """)
        for rowid, op in ((11, old), (27, pending)):
            db.execute(
                "INSERT INTO operations(rowid,id,utc,actor_id,username,action,target,old_value,new_value) VALUES(?,?,?,?,?,?,?,?,?)",
                (rowid, *op.values()),
            )
        db.execute(
            "INSERT INTO configuration_revisions VALUES(?,?,?,?,?)",
            (old.id, "recipe", "recipe1", sha256(original).hexdigest(), original),
        )
        db.execute(
            "INSERT INTO completions VALUES(?,?,?,?)",
            (old.id, old.utc, "success", "retained detail"),
        )
    initial = path.read_bytes()

    def fail_version_write(path: Path, *, timeout: float) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=timeout)

        def deny(
            action: int,
            name: str | None,
            value: str | None,
            _db: str | None,
            _source: str | None,
        ) -> int:
            return (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_PRAGMA
                and name == "user_version"
                and value == "3"
                else sqlite3.SQLITE_OK
            )

        db.set_authorizer(deny)
        return db

    with monkeypatch.context() as context:
        context.setattr("capsule_vision.application.audit.connect", fail_version_write)
        audit = AuditTrail(path, lambda _: 1)
        try:
            with pytest.raises(AuditUnavailable, match="authorized"):
                audit.page(AuditQuery()).result(WAIT)
        finally:
            audit.close()
    assert path.read_bytes() == initial
    audit = AuditTrail(path, lambda _: 1)
    try:
        pending_record, record = audit.page(AuditQuery()).result(WAIT)
        assert (
            pending_record.operation,
            pending_record.cursor,
            pending_record.outcome,
        ) == (pending, 27, "unresolved")
        assert (record.operation, record.cursor, record.outcome, record.detail) == (
            old,
            11,
            "success",
            "retained detail",
        )
        assert audit.revision_content(old.id, 1).result(WAIT) == original
        reviewed = audit.revision_detail(old, 1).result(WAIT)
        assert reviewed.comparison is None and reviewed.recipe_name == "Historical"
        new = AuditOperation("new-actor", "Engineer", "recipe.save", "recipe1")
        evidence = RevisionEvidence(
            "recipe",
            "recipe1",
            b'{"display_name":"Next"}',
            ObservedConfiguration("valid", original),
        )
        audit.intent(new, evidence).result(WAIT)
        audit.intent(new, evidence).result(WAIT)
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute("PRAGMA user_version").fetchone() == (3,)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute(
                "SELECT before_state,before_content FROM configuration_revisions ORDER BY rowid"
            ).fetchall() == [("legacy", None), ("valid", original)]
            with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
                db.execute(
                    "UPDATE configuration_revisions SET before_content=? WHERE id=?",
                    (b"changed", new.id),
                )
    finally:
        audit.close()
