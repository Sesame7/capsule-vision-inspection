"""Tamper detection, append atomicity and independent checkpoints on disposable stores."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from shutil import copyfile

import pytest
from tests.support.application import WAIT

from capsule_vision.application._audit_integrity import Checkpoint, verify_file
from capsule_vision.application.audit import (
    AuditOperation,
    AuditQuery,
    AuditTrail,
    AuditUnavailable,
    RevisionEvidence,
)
from capsule_vision.audit_verify import main
from capsule_vision.configuration._io import ObservedConfiguration


def operation(identity: str, *, action: str = "recipe.save") -> AuditOperation:
    return AuditOperation(
        "actor", "王", action, "r", "17", "18", id=identity, utc="2026-01-01"
    )


def evidence() -> RevisionEvidence:
    return RevisionEvidence(
        "recipe",
        "r",
        b'{"display_name":"New"}\n',
        ObservedConfiguration("valid", b'{"display_name":"Old"}'),
    )


def populated(path: Path) -> Checkpoint:
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        first = operation("a")
        audit.intent(first, evidence()).result(WAIT)
        audit.intent(first, evidence()).result(WAIT)
        second = replace(operation("b", action="plc.write"), utc="2025-01-01")
        audit.intent(second).result(WAIT)
        audit.complete(second, "uncertain", "FinsTimeoutError").result(WAIT)
        audit.complete(second, "uncertain", "FinsTimeoutError").result(WAIT)
        audit.record_recipe_selection(
            operation("c", action="production.recipe"),
            recipe_id="r",
            display_name="已选",
        )
    return verify_file(path)


def test_versioned_encoding_vectors() -> None:
    genesis = Checkpoint.genesis("0123456789abcdef0123456789abcdef")
    assert (
        genesis.digest
        == "6b5afae4fe9e64e0d8f571b63c85d97191babd9bda6fadf3c5b454032c3e9ea7"
    )
    assert (
        genesis.advance("intent", ("界", b"\x00\xff", None)).digest
        == "c22ae187d6ddc9bbded973d8974eb491dd7675639a87741fa6403c3b30fba508"
    )
    assert genesis.advance("intent", ("ab", "c")) != genesis.advance(
        "intent", ("a", "bc")
    )
    assert genesis.advance("intent", ("",)) != genesis.advance("intent", (None,))


def test_reopen_preserves_order_retries_revision_and_outcomes(tmp_path: Path) -> None:
    path = tmp_path / "Audit #1.sqlite3"
    head = populated(path)
    assert head.sequence == 5
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        selected, uncertain, unresolved = audit.page(AuditQuery()).result(WAIT)
        assert (
            selected.selected_recipe_name,
            uncertain.outcome,
            unresolved.outcome,
        ) == ("已选", "uncertain", "unresolved")
        assert audit.revision_content("a", 1).result(WAIT) == evidence().content
        saved = audit.revision_detail(unresolved.operation, 1).result(WAIT)
        assert saved and saved.recipe_name == "New"
        audit.complete(unresolved.operation, "success").result(WAIT)
    later = verify_file(path, head)
    assert later.store_id == head.store_id and later.sequence == 6


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE operations SET old_value='changed' WHERE id='a'",
        "UPDATE operations SET actor_id='other' WHERE id='b'",
        "UPDATE operations SET utc='earlier' WHERE id='b'",
        "UPDATE completions SET outcome='failed',detail='' WHERE id='b'",
        "UPDATE completions SET id='a' WHERE id='b'",
        "UPDATE configuration_revisions SET content=x'20'",
        "UPDATE configuration_revisions SET before_sha256=printf('%064d',0)",
        "UPDATE configuration_revisions SET before_state='unavailable'",
        "UPDATE configuration_revisions SET resource='other'",
        "UPDATE configuration_revisions SET id='unknown'",
        "DELETE FROM configuration_revisions",
        "INSERT INTO configuration_revisions SELECT 'b',artifact,resource,sha256,content,before_state,before_sha256,before_content FROM configuration_revisions",
        "DELETE FROM operations WHERE id='c'",
        "DELETE FROM completions WHERE sequence=5",
        "UPDATE operations SET sequence=40 WHERE sequence=1",
        "UPDATE operations SET sequence=3 WHERE sequence=2",
        "INSERT INTO operations SELECT 6,digest,'unchained',utc,actor_id,username,action,target,old_value,new_value FROM operations WHERE id='a'",
        "INSERT INTO completions SELECT 6,digest,'a',utc,outcome,detail FROM completions WHERE id='b'",
        "UPDATE operations SET digest=printf('%064d',0) WHERE sequence=4",
        "UPDATE audit_state SET sequence=2",
        "UPDATE audit_state SET store_id=printf('%032d',0)",
        "DELETE FROM audit_state",
        "ALTER TABLE operations ADD COLUMN unverified TEXT",
    ],
)
def test_altered_store_refuses_read_and_critical_writes(
    tmp_path: Path, sql: str
) -> None:
    path = tmp_path / "audit.sqlite3"
    populated(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER revision_immutable_update")
        db.execute("DROP TRIGGER revision_immutable_delete")
        db.execute(sql)
    damaged = path.read_bytes()
    with pytest.raises(ValueError):
        verify_file(path)
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        with pytest.raises(AuditUnavailable):
            audit.page(AuditQuery()).result(WAIT)
        with pytest.raises(AuditUnavailable):
            audit.intent(operation("refused")).result(WAIT)
        assert audit.observation()[0] == 1
    assert path.read_bytes() == damaged


def test_reordered_facts_and_matching_content_digests_still_fail(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audit.sqlite3"
    populated(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE operations SET sequence=-1 WHERE sequence=1")
        db.execute("UPDATE operations SET sequence=1 WHERE sequence=2")
        db.execute("UPDATE operations SET sequence=2 WHERE sequence=-1")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_file(path)
    second = tmp_path / "other.sqlite3"
    populated(second)
    with closing(sqlite3.connect(second)) as db, db:
        db.execute("DROP TRIGGER revision_immutable_update")
        db.execute(
            "UPDATE configuration_revisions SET before_content=content,before_sha256=sha256"
        )
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_file(second)


def test_checkpoint_protects_earlier_history_and_verifies_suffix(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audit.sqlite3"
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        audit.page(AuditQuery()).result(WAIT)
    empty = verify_file(path)
    copy = tmp_path / "snapshot.sqlite3"
    copyfile(path, copy)
    for source, name in ((path, "original"), (copy, "alternative")):
        with closing(AuditTrail(source, lambda _: 1)) as audit:
            audit.record(operation(name), "success")
    original = verify_file(path, empty)
    alternate = verify_file(copy, empty)
    assert (
        original.sequence == alternate.sequence and original.digest != alternate.digest
    )
    with pytest.raises(ValueError, match="checkpoint"):
        verify_file(copy, original)
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        audit.intent(operation("after-anchor")).result(WAIT)
    later = verify_file(path, original)
    with pytest.raises(ValueError, match="checkpoint"):
        verify_file(copy, later)
    other = tmp_path / "new-store.sqlite3"
    populated(other)
    with pytest.raises(ValueError, match="checkpoint"):
        verify_file(other, empty)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE operations SET target='modified' WHERE id='after-anchor'")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_file(path, original)


@pytest.mark.parametrize(
    "stage", ["operations", "configuration_revisions", "completions", "audit_state"]
)
def test_rejected_write_rolls_back_head_and_facts(tmp_path: Path, stage: str) -> None:
    path = tmp_path / "audit.sqlite3"
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        op = operation("a")
        if stage == "completions":
            audit.intent(op, evidence()).result(WAIT)
        audit.page(AuditQuery()).result(WAIT)
        previous = verify_file(path)
        verb = "UPDATE" if stage == "audit_state" else "INSERT"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                f"CREATE TRIGGER refuse BEFORE {verb} ON {stage} BEGIN SELECT RAISE(IGNORE); END"
            )
        with pytest.raises(AuditUnavailable):
            if stage == "completions":
                audit.complete(op, "success").result(WAIT)
            else:
                audit.intent(op, evidence()).result(WAIT)
        assert verify_file(path) == previous
        audit.record(operation("best-effort"), "success")
        rows = audit.page(AuditQuery()).result(WAIT)
        if stage == "configuration_revisions":
            assert len(rows) == 1 and rows[0].operation.id == "best-effort"
        else:
            assert len(rows) == int(stage == "completions")
            assert verify_file(path) == previous
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TRIGGER refuse")
        audit.intent(op, evidence()).result(WAIT)
        audit.complete(op, "success").result(WAIT)
    assert verify_file(path, previous).sequence == (
        4 if stage == "configuration_revisions" else 2
    )


@pytest.mark.parametrize("version", [0, 1, 2, 3, 4, 6])
def test_other_schemas_are_refused_byte_for_byte(tmp_path: Path, version: int) -> None:
    path = tmp_path / "obsolete.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE original(value TEXT)")
        db.execute("INSERT INTO original VALUES('retained')")
        db.execute(f"PRAGMA user_version={version}")
    original = path.read_bytes()
    with pytest.raises(ValueError, match="Unsupported"):
        verify_file(path)
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        with pytest.raises(AuditUnavailable, match="Unsupported"):
            audit.intent(operation("blocked")).result(WAIT)
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


def test_cli_read_only_checkpoints_never_overwrite_or_rebaseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "audit db #1.sqlite3"
    head = populated(path)
    data = path.read_bytes()
    first = tmp_path / "first.checkpoint"
    second = tmp_path / "second.checkpoint"
    assert main([str(path), "--checkpoint-out", str(first)]) == 0
    assert Checkpoint.parse(first.read_text(encoding="ascii")) == head
    assert main([str(path), "--against", str(first)]) == 0
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "capsule_vision.audit_verify",
            str(path),
            "--against",
            str(first),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0 and head.line() in result.stdout
    assert main([str(path), "--checkpoint-out", str(path)]) == 1
    reserved = path.with_name(path.name + "-wal")
    assert (
        main([str(path), "--checkpoint-out", str(reserved)]) == 1
        and not reserved.exists()
    )
    assert main([str(path), "--checkpoint-out", str(first)]) == 1
    assert path.read_bytes() == data
    invalid = tmp_path / "invalid"
    invalid.write_text("wrong format", encoding="ascii")
    assert (
        main([str(path), "--against", str(invalid), "--checkpoint-out", str(second)])
        == 1
    )
    assert not second.exists()
    absent = tmp_path / "absent.sqlite3"
    assert main([str(absent), "--checkpoint-out", str(second)]) == 1
    assert not absent.exists() and not second.exists()
    absent.touch()
    with closing(AuditTrail(absent, lambda _: 1)) as audit:
        with pytest.raises(AuditUnavailable):
            audit.page(AuditQuery()).result(WAIT)
    assert absent.read_bytes() == b""
    assert "failed" in capsys.readouterr().err
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        audit.intent(operation("later")).result(WAIT)
    assert (
        main([str(path), "--against", str(first), "--checkpoint-out", str(second)]) == 0
    )
    assert Checkpoint.parse(second.read_text(encoding="ascii")) == verify_file(
        path, head
    )


@pytest.mark.parametrize(("main_version", "committed"), [(4, None), (5, 4), (4, 5)])
def test_wal_version_and_original_files_are_preserved(
    tmp_path: Path, main_version: int, committed: int | None
) -> None:
    path = tmp_path / "audit.sqlite3"
    anchor = populated(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA user_version={main_version}")
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        if committed is not None:
            db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            db.execute(f"PRAGMA user_version={committed}")
    original = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    if committed == 5:
        assert verify_file(path, anchor) == anchor
    else:
        with pytest.raises(ValueError, match="Unsupported"):
            verify_file(path)
        with closing(AuditTrail(path, lambda _: 1)) as audit:
            with pytest.raises(AuditUnavailable, match="Unsupported"):
                audit.page(AuditQuery()).result(WAIT)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == original


def test_wal_suffix_is_verified_and_missing_database_is_never_recreated(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audit.sqlite3"
    head = populated(path)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        db.execute("UPDATE completions SET detail='altered in WAL' WHERE id='b'")
    logs = {p: p.read_bytes() for p in tmp_path.iterdir() if p != path}
    assert path.with_name(path.name + "-wal") in logs
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_file(path, head)
    original = path.read_bytes()
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        with pytest.raises(AuditUnavailable, match="hash mismatch"):
            audit.page(AuditQuery()).result(WAIT)
    assert path.read_bytes() == original
    assert all(p.read_bytes() == original for p, original in logs.items())
    path.unlink()
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        with pytest.raises(AuditUnavailable, match="sidecars"):
            audit.page(AuditQuery()).result(WAIT)
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == logs


def test_commit_failure_rolls_back_to_the_anchored_head(tmp_path: Path) -> None:
    path = tmp_path / "audit.sqlite3"
    previous = populated(path)
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        audit.page(AuditQuery()).result(WAIT)
        with closing(sqlite3.connect(path)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM audit_state").fetchone()
            with pytest.raises(AuditUnavailable, match="locked"):
                audit.intent(operation("commit-failed"), evidence()).result(WAIT)
        assert verify_file(path, previous) == previous
        audit.intent(operation("retry"), evidence()).result(WAIT)
    assert verify_file(path, previous).sequence == previous.sequence + 1


def test_crash_in_uncommitted_transaction_recovers_last_verified_head(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audit.sqlite3"
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        for index in range(30):
            audit.intent(replace(operation(str(index)), after="x" * 2000)).result(WAIT)
    previous = verify_file(path)
    script = """
import os, sqlite3, sys
db=sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE operations SET new_value=?", ("uncommitted"*1500,))
os._exit(23)
"""
    assert (
        subprocess.run([sys.executable, "-c", script, str(path)], timeout=15).returncode
        == 23
    )
    assert path.with_name(path.name + "-journal").is_file()
    with closing(AuditTrail(path, lambda _: 1)) as audit:
        assert len(audit.page(AuditQuery()).result(WAIT)) == 30
    assert verify_file(path, previous) == previous
