"""Exact configuration publication evidence on the existing isolated Audit owner."""

import json
import os
import sqlite3
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from tests.support.application import WAIT
from tests.support.startup import (
    TEST_PASSWORD,
    authenticated_startup,
    close,
    provision_account,
    saved_data,
)

from capsule_vision.application.audit import (
    AuditOperation,
    AuditQuery,
    AuditTrail,
    AuditUnavailable,
    RevisionConfirmationError,
    RevisionDetail,
    RevisionEvidence,
)
from capsule_vision.application.audit_presentation import configuration_details
from capsule_vision.application.configuration_changes import FieldChange
from capsule_vision.application.identity_models import (
    AuthorizationError,
    Role,
    StaleSessionError,
)
from capsule_vision.application.production_application import (
    SourceProductionApplication,
)
from capsule_vision.application.startup import ApplicationData, Startup
from capsule_vision.configuration import (
    ConfigurationError,
    ConfigurationIOError,
    ConfigurationPublication,
    load_recipe,
    save_recipe,
)
from capsule_vision.configuration._io import (
    ConfigurationSourceChanged,
    ObservedConfiguration,
)
from capsule_vision.configuration.communication_preferences import (
    CommunicationPreferences,
    communication_publication,
)
from capsule_vision.inference import BoundingRect


@pytest.fixture
def startup(tmp_path: Path) -> Generator[Startup]:
    value = authenticated_startup(saved_data(tmp_path))
    try:
        yield value
    finally:
        close(value)


def trigger(path: Path, sql: str) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)


def test_recipe_initial_changed_unchanged_delete_and_restart(startup: Startup) -> None:
    editor, owner = startup.editor, startup.application.identity
    assert editor and owner and editor.entry
    assert editor.save() is None
    assert not owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(
        WAIT
    )
    editor.new()
    editor.draft.recipe_id = editor.catalog.new_identity()
    editor.draft.display_name = "胶囊 A"
    first = editor.save()
    assert first is not None
    original = first.path.read_bytes()
    editor.draft.display_name = "Renamed capsule"
    second = editor.save()
    assert second and first.recipe.recipe_id == second.recipe.recipe_id
    updated = second.path.read_bytes()
    assert editor.save() is None
    rows = owner.audit.revisions("recipe", first.recipe.recipe_id).result(WAIT)
    assert len(rows) == 2 and all(row.confirmed for row in rows)
    with closing(sqlite3.connect(startup.data.audit)) as db:
        assert db.execute(
            "SELECT before_state,before_sha256,before_content FROM configuration_revisions ORDER BY rowid"
        ).fetchall() == [
            ("missing", None, None),
            ("valid", sha256(original).hexdigest(), original),
        ]
    actor = owner.snapshot().account
    assert actor is not None
    for row, content in zip(rows, (updated, original), strict=True):
        assert row.record.operation.actor_id == actor.account_id
        assert row.record.operation.username == "TestAdmin"
        assert row.record.operation.action == "recipe.save"
        assert row.resource == first.recipe.recipe_id
        assert row.sha256 == sha256(content).hexdigest()
        assert (
            owner.audit.revision_content(row.record.operation.id).result(WAIT)
            == content
        )
        assert row.record.operation.utc <= row.record.completed_utc
    editor.delete(protected_ids=frozenset())
    assert not first.path.exists()
    assert owner.audit.revisions("recipe", first.recipe.recipe_id).result(WAIT) == rows
    close(startup)
    audit = AuditTrail(startup.data.audit, lambda _: 1)
    try:
        assert audit.revisions("recipe", first.recipe.recipe_id).result(WAIT) == rows
        assert (
            audit.revision_content(rows[1].record.operation.id).result(WAIT) == original
        )
    finally:
        audit.close()


@pytest.mark.parametrize("stage", ["intent", "revision", "publication", "confirmation"])
def test_publication_failure_boundaries(
    startup: Startup, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    editor, owner = startup.editor, startup.application.identity
    assert editor and owner and editor.entry
    old = editor.entry.path.read_bytes()
    editor.draft.display_name = "Exact submitted target"
    if stage in ("intent", "revision", "confirmation"):
        table = {
            "intent": "operations",
            "revision": "configuration_revisions",
            "confirmation": "completions",
        }[stage]
        trigger(
            startup.data.audit,
            f"CREATE TRIGGER refuse BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'isolated rejection'); END",
        )
    else:

        def fail(source: Path, target: Path) -> None:
            raise PermissionError("isolated publication refusal")

        monkeypatch.setattr("capsule_vision.configuration._io.os.replace", fail)
    expected = (
        RevisionConfirmationError
        if stage == "confirmation"
        else ConfigurationIOError
        if stage == "publication"
        else AuditUnavailable
    )
    with pytest.raises(expected):
        editor.save()
    rows = owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(WAIT)
    events = owner.audit.page(AuditQuery(action="recipe.save")).result(WAIT)
    if stage in ("intent", "revision"):
        assert not rows and not events  # Intent and bytes roll back together.
    else:
        (row,) = rows
        assert not row.confirmed and row.record == events[0]
        assert row.record.outcome == (
            "unresolved" if stage == "confirmation" else "failed"
        )
        content = owner.audit.revision_content(row.record.operation.id).result(WAIT)
        assert b"Exact submitted target" in content
        detail = owner.audit.revision_detail(
            row.record.operation, owner.snapshot().revision
        ).result(WAIT)
        assert detail.comparison and detail.comparison.before_state == "valid"
        assert (
            configuration_details(row.record, "en", labels=detail).tables[0].headers[-1]
            == "Requested value"
        )
        if stage == "confirmation":
            assert editor.entry.path.read_bytes() == content
            assert (
                load_recipe(editor.entry.path).display_name == "Exact submitted target"
            )
            with pytest.raises(ConfigurationError, match="externally"):
                editor.save()  # No silent retry/overwrite of the unconfirmed publication.
        else:
            assert editor.entry.path.read_bytes() == old
    assert editor.dirty
    assert startup.application.snapshot().active is None


def test_external_edits_are_not_attributed_to_current_actor(startup: Startup) -> None:
    editor, owner = startup.editor, startup.application.identity
    assert editor and editor.entry and owner
    save_recipe(
        editor.entry.path, replace(editor.entry.recipe, display_name="External edit")
    )
    editor.draft.display_name = "Local input"
    with pytest.raises(ConfigurationError, match="externally"):
        editor.save()
    assert not owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(
        WAIT
    )
    (event,) = owner.audit.page(AuditQuery(action="recipe.save")).result(WAIT)
    assert event.outcome == "failed" and not event.operation.before
    editor.discard()
    assert editor.save() is None  # Reloading external data does not invent a revision.
    assert not owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(
        WAIT
    )


def test_external_recipe_before_is_exact_and_values_are_unbounded(
    startup: Startup,
) -> None:
    owner, editor = startup.application.identity, startup.editor
    assert owner and editor and editor.entry
    path = editor.entry.path

    def set_target(length: int) -> None:
        capsule = editor.draft.capsule
        editor.draft.capsule = replace(
            capsule, size=replace(capsule.size, target_length=length)
        )

    set_target(16)
    assert editor.save()
    prior = editor.entry.recipe
    external = replace(
        prior,
        capsule=replace(
            prior.capsule, size=replace(prior.capsule.size, target_length=17)
        ),
    )
    save_recipe(path, external)
    path.write_bytes(
        path.read_bytes() + b" \n"
    )  # Preserve the exact externally formatted file.
    observed = path.read_bytes()
    editor.discard()
    set_target(18)
    long_code = "LOT-" + "0123456789" * 240 + "<end>"
    editor.draft.product_code = long_code
    assert editor.save()
    current, earlier = owner.audit.revisions("recipe", prior.recipe_id).result(WAIT)
    assert b'"target_length": 16' in owner.audit.revision_content(
        earlier.record.operation.id
    ).result(WAIT)
    path.write_bytes(b"Later external edit")
    with closing(sqlite3.connect(startup.data.audit)) as db:
        assert db.execute(
            "SELECT before_content,before_sha256 FROM configuration_revisions WHERE id=?",
            (current.record.operation.id,),
        ).fetchone() == (observed, sha256(observed).hexdigest())
    detail = owner.audit.revision_detail(
        current.record.operation, owner.snapshot().revision
    ).result(WAIT)
    assert detail.comparison
    assert (
        FieldChange("capsule.size.target_length", "", "17", "18")
        in detail.comparison.rows
    )
    table = configuration_details(current.record, "en", labels=detail).tables[0]
    assert any(row[-1] == long_code for row in table.rows)
    assert long_code not in current.record.operation.after


def test_intervening_source_change_after_durable_intent_is_never_published(
    startup: Startup, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, editor = startup.application.identity, startup.editor
    assert owner and editor and editor.entry
    path = editor.entry.path
    observed = path.read_bytes()
    editor.draft.display_name = "Requested Recipe"
    fsync = os.fsync
    intervening = b'{"display_name":"Changed during Save"}'

    def intervene(fd: int) -> None:
        fsync(fd)
        with closing(sqlite3.connect(startup.data.audit)) as db:
            assert db.execute(
                "SELECT before_content FROM configuration_revisions"
            ).fetchone() == (observed,)
        path.write_bytes(intervening)

    monkeypatch.setattr("capsule_vision.configuration._io.os.fsync", intervene)
    with pytest.raises(ConfigurationSourceChanged):
        editor.save()
    assert path.read_bytes() == intervening and editor.dirty
    (row,) = owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(WAIT)
    assert (row.record.outcome, row.record.detail) == (
        "failed",
        "ConfigurationSourceChanged",
    )
    detail = owner.audit.revision_detail(
        row.record.operation, owner.snapshot().revision
    ).result(WAIT)
    assert (
        configuration_details(row.record, "en", labels=detail).tables[0].headers[-1]
        == "Requested value"
    )


def test_vision_changes_use_camera_and_channel_identities_across_all_rows(
    startup: Startup,
) -> None:
    owner, editor = startup.application.identity, startup.editor
    assert owner and editor and editor.camera_sources
    machine, sources = editor.machine_editor, editor.camera_sources
    original_machine, original_sources = (
        startup.data.machine.read_bytes(),
        startup.data.sources.read_bytes(),
    )
    for camera in machine.camera_ids:
        machine.replace_rects(
            camera,
            tuple(
                replace(slot.rect, x=slot.rect.x + 1, y=slot.rect.y + 2)
                for slot in machine.camera(camera).slots
            ),
        )
    last_folder = "../" + "长目录" * 80
    sources.set_folder(machine.camera_ids[-1], last_folder)
    sources.definition = replace(
        sources.definition, cameras=sources.definition.cameras[1:]
    )
    result = editor.save_vision(None, None)
    assert not result.errors
    revision = owner.snapshot().revision
    for artifact, resource, original in (
        ("machine", "machine.tsv", original_machine),
        ("sources", "camera_sources.json", original_sources),
    ):
        (row,) = owner.audit.revisions(artifact, resource).result(WAIT)
        with closing(sqlite3.connect(startup.data.audit)) as db:
            assert db.execute(
                "SELECT before_content,before_sha256 FROM configuration_revisions WHERE id=?",
                (row.record.operation.id,),
            ).fetchone() == (original, sha256(original).hexdigest())
        detail = owner.audit.revision_detail(row.record.operation, revision).result(
            WAIT
        )
        assert detail.comparison
        rendered = configuration_details(row.record, "en", labels=detail)
        assert not rendered.limits
        if artifact == "machine":
            assert len(rendered.tables[0].rows) == 72
            assert row.record.operation.after.endswith("…")
            assert ("CAM6 · CH36 · Y coordinate (pixels)", "0", "2") in rendered.tables[
                0
            ].rows
        else:
            assert ("CAM6 · Image folder", "../frames", last_folder) in rendered.tables[
                0
            ].rows
            assert ("CAM1 · Image folder", "../frames", "—") in rendered.tables[0].rows
            assert all("CAM2" not in caption for caption, *_ in rendered.tables[0].rows)


@pytest.mark.parametrize("damaged", ["before_content", "content"])
def test_both_hashes_gate_complete_changes_and_dynamic_keys_keep_their_identity(
    tmp_path: Path, damaged: str
) -> None:
    path = tmp_path / "audit.sqlite3"
    audit = AuditTrail(path, lambda _: 1)
    op = AuditOperation("actor", "Engineer", "recipe.save", "local")

    def encoded(
        parameters: dict[str, int], areas: dict[str, int], labels: list[str]
    ) -> bytes:
        return json.dumps(
            {
                "display_name": "Old catalog Recipe",
                "process_parameters": parameters,
                "defaults": {
                    "vimo": {"minimum_areas": areas, "disabled_labels": labels}
                },
            }
        ).encode()

    before = encoded(
        {"retired_id": 17, "remove_me": 8}, {"A.B": 9, "[A]": 5}, ["old", "kept"]
    )
    after = encoded(
        {"retired_id": 18, "add_id": 3}, {"A.B": 11, "new": 7}, ["kept", "new"]
    )
    try:
        evidence = RevisionEvidence(
            "recipe", "local", after, ObservedConfiguration("valid", before)
        )
        audit.intent(op, evidence).result(WAIT)
        with pytest.raises(AuditUnavailable, match="Conflicting"):
            audit.intent(
                op, replace(evidence, before=ObservedConfiguration("missing"))
            ).result(WAIT)
        changes = audit.revision_detail(op, 1).result(WAIT).comparison
        assert changes and set(changes.rows) == {
            FieldChange("process_parameters", "retired_id", "17", "18"),
            FieldChange("process_parameters", "remove_me", "8", None),
            FieldChange("process_parameters", "add_id", None, "3"),
            FieldChange("defaults.vimo.minimum_areas", "A.B", "9", "11"),
            FieldChange("defaults.vimo.minimum_areas", "[A]", "5", None),
            FieldChange("defaults.vimo.minimum_areas", "new", None, "7"),
            FieldChange("defaults.vimo.disabled_labels", "old", "old", None),
            FieldChange("defaults.vimo.disabled_labels", "new", None, "new"),
        }
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TRIGGER revision_immutable_update")
            db.execute(
                f"UPDATE configuration_revisions SET {damaged}=?", (after + b" ",)
            )
        with pytest.raises(AuditUnavailable, match="hash mismatch"):
            audit.revision_detail(op, 1).result(WAIT)
    finally:
        audit.close()


def test_bulk_communication_protocol_change_includes_added_and_removed_fields(
    tmp_path: Path,
) -> None:
    path = tmp_path / "communication.json"
    prior = b'{"reporting":{"enabled":false,"mode":"four_cycle","protocol":"fins_tcp"},"diagnostic":{"protocol":"fins_udp","source":{"network":1,"node":7,"unit":2}}}'
    proposed = json.dumps(
        {
            "reporting": {
                "enabled": True,
                "mode": "per_cycle",
                "protocol": "fins_udp",
                "host": "192.0.2.8",
                "port": 9605,
                "timeout": 0.8,
                "base_address": 80,
                "destination": {"network": 3, "node": 9, "unit": 1},
            },
            "diagnostic": {
                "protocol": "modbus_tcp",
                "host": "192.0.2.9",
                "port": 1502,
                "unit_id": 7,
                "timeout": 1.5,
            },
            "status": {
                "protocol": "fins_tcp",
                "host": "192.0.2.10",
                "fault_address": 115,
                "running_address": 216,
            },
            "web": {"port": 8766},
        }
    ).encode()
    op = AuditOperation("actor", "Engineer", "communication.save", path.name)
    audit = AuditTrail(tmp_path / "audit.sqlite3", lambda _: 1)
    try:
        audit.intent(
            op,
            RevisionEvidence(
                "communication",
                path.name,
                proposed,
                ObservedConfiguration("valid", prior),
            ),
        ).result(WAIT)
        (record,) = audit.page(AuditQuery()).result(WAIT)
        detail = audit.revision_detail(op, 1).result(WAIT)
        assert detail.comparison and len(detail.comparison.rows) > 16
        assert (
            FieldChange("diagnostic.source.node", "", "7", None)
            in detail.comparison.rows
        )
        assert (
            FieldChange("diagnostic.unit_id", "", None, "7") in detail.comparison.rows
        )
        assert (
            FieldChange("reporting.settings.endpoint.type", "", "FINS/TCP", "FINS/UDP")
            in detail.comparison.rows
        )
        table = configuration_details(record, "en", labels=detail).tables[0]
        assert (
            table.headers[-1] == "Requested value"
            and ("Run bit", "W16.1", "W216.1") in table.rows
        )
    finally:
        audit.close()


def test_first_vision_publications_capture_both_complete_files(tmp_path: Path) -> None:
    data = saved_data(tmp_path)
    data.machine.unlink()  # Isolated new-installation fixture.
    data.sources.unlink()
    startup = authenticated_startup(data)
    try:
        editor, owner = startup.editor, startup.application.identity
        assert editor and editor.camera_sources and owner
        machine, sources = editor.machine_editor, editor.camera_sources
        assert machine.saved_definition is None and not sources.persisted
        sources.set_mode("folder")
        for camera in machine.camera_ids:
            machine.initialize(camera, 120, 90)
            sources.set_folder(camera, "../frames")
        result = editor.save_vision(None, None)
        assert result.machine_saved and result.sources_saved and not result.errors
        for artifact, path in (("machine", data.machine), ("sources", data.sources)):
            (row,) = owner.audit.revisions(artifact, path.name).result(WAIT)
            assert row.confirmed
            assert (
                owner.audit.revision_content(row.record.operation.id).result(WAIT)
                == path.read_bytes()
            )
    finally:
        close(startup)


@pytest.mark.parametrize("failed", ["none", "publication", "confirmation"])
def test_provisional_selection_needs_confirmed_source_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    data = ApplicationData.at_entry(tmp_path)
    startup = authenticated_startup(data)
    try:
        editor, owner = startup.editor, startup.application.identity
        assert editor and editor.camera_sources and owner
        machine, sources = editor.machine_editor, editor.camera_sources
        machine.remove_camera_six()
        if failed == "publication":

            def refuse(_publication: ConfigurationPublication) -> None:
                raise ConfigurationIOError("isolated publication refusal")

            monkeypatch.setattr(ConfigurationPublication, "publish", refuse)
        elif failed == "confirmation":
            trigger(
                data.audit,
                "CREATE TRIGGER refuse BEFORE INSERT ON completions BEGIN SELECT RAISE(ABORT,'isolated confirmation refusal'); END",
            )
        result = editor.save_vision(None, None)
        assert result.sources_saved == (failed == "none")
        assert bool(result.errors) == (failed != "none")
        assert not result.machine_saved and not data.machine.exists()
        assert machine.dirty == sources.dirty == (failed != "none")
        (row,) = owner.audit.revisions("sources", data.sources.name).result(WAIT)
        assert row.confirmed == (failed == "none")
        assert (
            row.record.outcome
            == {
                "none": "success",
                "publication": "failed",
                "confirmation": "unresolved",
            }[failed]
        )
        content = owner.audit.revision_content(row.record.operation.id).result(WAIT)
        assert content.count(b"CAM") == 5
        if failed != "publication":
            assert content == data.sources.read_bytes()
        else:
            assert not data.sources.exists()
        if failed == "none":
            assert editor.save_vision(None, None).sources_saved
            assert (
                len(owner.audit.revisions("sources", data.sources.name).result(WAIT))
                == 1
            )
        elif failed == "confirmation":
            assert result.unconfirmed == frozenset({"CameraSources"})
        machine.discard()
        assert len(machine.camera_ids) == (5 if failed == "none" else 6)
    finally:
        close(startup)


@pytest.mark.parametrize(
    "failed", ["none", "sources", "machine", "source_confirmation"]
)
def test_independent_vision_revisions(
    startup: Startup, monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    editor, owner = startup.editor, startup.application.identity
    assert editor and owner and editor.camera_sources
    sources, machine = editor.camera_sources, editor.machine_editor
    sources.set_loop(not sources.saved.loop)
    camera = machine.camera_ids[0]
    rectangle = machine.camera(camera).slots[0].rect
    machine.replace_rects(
        camera,
        (BoundingRect(rectangle.x, rectangle.y, rectangle.width - 1, rectangle.height),)
        + tuple(slot.rect for slot in machine.camera(camera).slots[1:]),
    )
    publish = ConfigurationPublication.publish

    def write(value: ConfigurationPublication) -> None:
        if value.path == (
            startup.data.sources
            if failed == "sources"
            else startup.data.machine
            if failed == "machine"
            else None
        ):
            raise ConfigurationIOError("isolated file failure")
        publish(value)

    monkeypatch.setattr(ConfigurationPublication, "publish", write)
    if failed == "source_confirmation":
        trigger(
            startup.data.audit,
            "CREATE TRIGGER refuse BEFORE INSERT ON completions WHEN NEW.id IN (SELECT id FROM operations WHERE action='vision.sources') BEGIN SELECT RAISE(ABORT,'source confirmation'); END",
        )
    result = editor.save_vision(None, None)
    assert result.sources_saved == (failed not in ("sources", "source_confirmation"))
    assert result.machine_saved == (failed != "machine")
    for kind, path, confirmed in (
        ("sources", startup.data.sources, result.sources_saved),
        ("machine", startup.data.machine, result.machine_saved),
    ):
        (row,) = owner.audit.revisions(kind, path.name).result(WAIT)
        assert row.confirmed == confirmed
        if confirmed or failed == "source_confirmation" and kind == "sources":
            assert (
                owner.audit.revision_content(row.record.operation.id).result(WAIT)
                == path.read_bytes()
            )
    if failed == "none":
        editor.save_vision(None, None)
        assert len(owner.audit.revisions("machine", "machine.tsv").result(WAIT)) == 1
        assert (
            len(owner.audit.revisions("sources", "camera_sources.json").result(WAIT))
            == 1
        )


@pytest.mark.parametrize("role", list(Role))
def test_revision_review_and_publication_authorization(
    startup: Startup, role: Role
) -> None:
    editor, owner = startup.editor, startup.application.identity
    assert editor and editor.entry and owner
    editor.draft.display_name = "Retained"
    editor.save()
    (row,) = owner.audit.revisions("recipe", editor.entry.recipe.recipe_id).result(WAIT)
    if role is Role.GUEST:
        owner.logout()
    elif role is not Role.ADMINISTRATOR:
        account = provision_account(owner, role.name, role, TEST_PASSWORD)
        owner.login(account.username, TEST_PASSWORD).result(WAIT)
    editor.draft.display_name = "Permission check"
    if role < Role.ENGINEER:
        with pytest.raises(AuthorizationError):
            owner.audit.revisions("recipe", row.resource)
        with pytest.raises(AuthorizationError):
            owner.audit.revision_content(row.record.operation.id)
        with pytest.raises(AuthorizationError):
            owner.audit.revision_detail(row.record.operation, owner.snapshot().revision)
        with pytest.raises(AuthorizationError):
            editor.save()
    else:
        assert owner.audit.revision_content(row.record.operation.id).result(WAIT)
        assert (
            owner.audit.revision_detail(row.record.operation, owner.snapshot().revision)
            .result(WAIT)
            .recipe_name
            == "Retained"
        )
        assert editor.save()


@pytest.mark.parametrize(
    "statement", ["INSERT INTO operations", "INSERT INTO completions"]
)
def test_database_waits_do_not_hold_application_or_identity_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    entered, release, armed = Event(), Event(), Event()

    def connect(path: Path, *, timeout: float) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=timeout)

        def trace(sql: str) -> None:
            if armed.is_set() and sql.startswith(statement):
                armed.clear()
                entered.set()
                assert release.wait(WAIT)

        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr("capsule_vision.application.audit.connect", connect)
    startup = authenticated_startup(saved_data(tmp_path))
    app, owner = startup.application, startup.application.identity
    assert owner and isinstance(app, SourceProductionApplication)
    value = CommunicationPreferences()
    publication = communication_publication(startup.data.communication, value)
    evidence = RevisionEvidence(
        "communication", "communication.json", publication.content
    )
    revision = owner.snapshot().revision
    owner.audit.page(AuditQuery()).result(WAIT)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            armed.set()
            task = pool.submit(
                app.persist_reporting_selection,
                value.reporting,
                publication.publish,
                revision=revision,
                evidence=evidence,
            )
            try:
                assert entered.wait(WAIT)

                def observe_and_logout() -> None:
                    app.snapshot()
                    owner.logout()

                pool.submit(observe_and_logout).result(1)
            finally:
                release.set()
            if statement.endswith("operations"):
                with pytest.raises(StaleSessionError):
                    task.result(WAIT)
                assert not startup.data.communication.exists()
            else:
                task.result(WAIT)
                assert startup.data.communication.read_bytes() == publication.content
    finally:
        release.set()
        close(startup)


def test_revision_hash_immutability_and_old_schema_no_migration(tmp_path: Path) -> None:
    path = tmp_path / "audit.sqlite3"
    audit = AuditTrail(path, lambda _: 1)
    op = AuditOperation("actor", "Recorded name", "recipe.save", "r")
    evidence = RevisionEvidence("recipe", "r", b'{"display_name":"Exact"}\n')
    try:
        audit.intent(op, evidence).result(WAIT)
        audit.complete(op, "success").result(WAIT)
        audit.intent(op, evidence).result(WAIT)
        with pytest.raises(AuditUnavailable, match="Conflicting"):
            audit.intent(op, replace(evidence, content=b"other")).result(WAIT)
        with closing(sqlite3.connect(path)) as db, db:
            for sql in (
                "UPDATE configuration_revisions SET content=x'00'",
                "DELETE FROM configuration_revisions",
            ):
                with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
                    db.execute(sql)
        assert audit.revision_content(op.id).result(WAIT) == evidence.content
        assert audit.revision_detail(op, 1).result(WAIT).recipe_name == "Exact"
        assert (
            audit.revision_detail(replace(op, target="other"), 1).result(WAIT)
            == RevisionDetail()
        )
    finally:
        audit.close()
    # OS-level direct database tampering is detected, not repaired.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER revision_immutable_update")
        db.execute("UPDATE configuration_revisions SET content=x'00'")
    audit = AuditTrail(path, lambda _: 1)
    try:
        with pytest.raises(AuditUnavailable, match="hash mismatch"):
            audit.revision_content(op.id).result(WAIT)
        with pytest.raises(AuditUnavailable, match="hash mismatch"):
            audit.revision_detail(op, 1).result(WAIT)
    finally:
        audit.close()
    legacy = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("CREATE TABLE retained(value TEXT)")
        db.execute("INSERT INTO retained VALUES('customer evidence')")
        db.execute("PRAGMA user_version=1")
    before = legacy.read_bytes()
    audit = AuditTrail(legacy, lambda _: 1)
    try:
        with pytest.raises(AuditUnavailable, match="Unsupported"):
            audit.intent(op, evidence).result(WAIT)
    finally:
        audit.close()
    assert legacy.read_bytes() == before


def test_revision_paging_pending_restart_and_report_isolation(tmp_path: Path) -> None:
    path = tmp_path / "audit.sqlite3"
    audit = AuditTrail(path, lambda _: 1)
    pending = AuditOperation("actor", "Recorded name", "recipe.save", "r")
    pending_content = b'{"private_configuration":"pending snapshot"}\n'
    try:
        operations = [
            AuditOperation("actor", "Recorded name", "recipe.save", "r")
            for _ in range(53)
        ]
        for index, operation in enumerate(operations):
            evidence = RevisionEvidence("recipe", "r", f"revision {index}".encode())
            audit.intent(operation, evidence).result(WAIT)
            audit.complete(operation, "success").result(WAIT)
        audit.intent(pending, RevisionEvidence("recipe", "r", pending_content)).result(
            WAIT
        )
    finally:
        audit.close()
    audit = AuditTrail(path, lambda _: 1)
    try:
        first = audit.revisions("recipe", "r").result(WAIT)
        second = audit.revisions("recipe", "r", before=first[-1].record.cursor).result(
            WAIT
        )
        assert len(first) == 51 and len(second) == 3
        assert [row.record.operation.id for row in (*first, *second)] == [
            operation.id for operation in reversed([*operations, pending])
        ]
        assert not first[0].confirmed and first[0].record.outcome == "unresolved"
        assert audit.revision_content(pending.id).result(WAIT) == pending_content
        report = tmp_path / "report.sqlite3"
        audit.capture_report(AuditQuery(), report, Event(), 1).result(WAIT)
        with closing(sqlite3.connect(report)) as db:
            assert db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall() == [("audit_records",)]
            assert db.execute("SELECT count(*) FROM audit_records").fetchone() == (54,)
            columns = [row[1] for row in db.execute("PRAGMA table_info(audit_records)")]
            assert "content" not in columns and "sha256" not in columns
        assert pending_content not in report.read_bytes()
    finally:
        audit.close()
