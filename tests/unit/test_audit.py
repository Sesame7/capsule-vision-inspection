"""Real disposable SQLite evidence, fake external writes, and explicit failure ordering."""

import sqlite3
import subprocess
import sys
from concurrent.futures import CancelledError
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest
from tests.support.application import FIXTURES, WAIT, FakeSession, close, prepared
from tests.support.diagnostics import observations
from tests.support.fins_tcp import Fault, Stage, TcpPeer
from tests.support.modbus import ModbusPeer, frame
from tests.support.startup import (
    TEST_PASSWORD,
    authenticated_startup,
    provision_account,
    saved_data,
)

from capsule_vision.application import (
    ApplicationError,
    ApplicationStateError,
    ProductionApplication,
)
from capsule_vision.application.account_maintenance import initialize_administrator
from capsule_vision.application.audit import (
    AUDIT_CHANGE_LIMIT,
    AuditAccount,
    AuditOperation,
    AuditQuery,
    AuditTrail,
    AuditUnavailable,
)
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import (
    AuthenticationError,
    AuthorizationError,
    Role,
    StaleSessionError,
)
from capsule_vision.application.manual_plc import execute_manual
from capsule_vision.application.passwords import PasswordVerifier, verify_password
from capsule_vision.communication.endpoints import FinsTcpEndpoint
from capsule_vision.communication.fins import (
    MAX_WRITE_WORDS,
    FinsError,
    FinsPlcError,
    FinsProtocolError,
    FinsTimeoutError,
)
from capsule_vision.communication.fins_tcp import FinsTcpEnvelopeError
from capsule_vision.communication.modbus_tcp import (
    MAX_WRITE_REGISTERS,
    HoldingRegisters,
    ModbusExceptionResponse,
    ModbusSettings,
    ModbusTransportError,
)
from capsule_vision.communication.operations import (
    CommunicationRequest,
    CommunicationResponse,
    RequestKind,
    execute_request,
)
from capsule_vision.communication.reporting import ReportingWriteProtectedError
from capsule_vision.configuration import load_recipe
from capsule_vision.diagnostics import RuntimeDiagnostics


def hold_insert(
    monkeypatch: pytest.MonkeyPatch, action: str, entered: Event, release: Event
) -> None:
    def connect(path: Path, *, timeout: float) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=timeout)

        def trace(statement: str) -> None:
            if (
                statement.startswith("INSERT INTO operations ")
                and f"'{action}'" in statement
            ):
                entered.set()
                release.wait(WAIT)

        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr("capsule_vision.application.audit.connect", connect)


def test_append_only_idempotence_and_crash_recovery(tmp_path: Path) -> None:
    path = tmp_path / "audit.sqlite3"
    script = """
import os,sys
from pathlib import Path
from capsule_vision.application.audit import AuditTrail,AuditOperation
audit=AuditTrail(Path(sys.argv[1]),lambda _:1)
audit.intent(AuditOperation('id','Lin','plc.write','W5',id='crash')).result(5)
os._exit(23)
"""
    assert (
        subprocess.run([sys.executable, "-c", script, str(path)], timeout=15).returncode
        == 23
    )
    audit = AuditTrail(path, lambda _: 1)
    try:
        (unresolved,) = audit.page(AuditQuery()).result(WAIT)
        op = unresolved.operation
        assert (
            op.id == "crash"
            and unresolved.outcome == "unresolved"
            and not unresolved.completed_utc
        )
        assert datetime.fromisoformat(op.utc).utcoffset() == UTC.utcoffset(None)
        audit.intent(op).result(WAIT)
        audit.complete(op, "success", "ACK").result(WAIT)
        audit.complete(op, "success", "ACK").result(WAIT)
        with pytest.raises(AuditUnavailable, match="Conflicting audit completion"):
            audit.complete(op, "failed").result(WAIT)
        with pytest.raises(AuditUnavailable, match="identity"):
            audit.intent(replace(op, target="different")).result(WAIT)
        with pytest.raises(AuditUnavailable, match="identity"):
            audit.complete(replace(op, target="different"), "success").result(WAIT)
        (row,) = audit.page(AuditQuery(actor="Lin", action="plc.write")).result(WAIT)
        assert row.outcome == "success" and row.detail == "ACK"
        assert not audit.page(AuditQuery(since="9999", actor="Lin")).result(WAIT)
    finally:
        audit.close()


def test_historical_account_discovery_and_exact_selection(tmp_path: Path) -> None:
    audit = AuditTrail(tmp_path / "audit.sqlite3", lambda _: 1)
    try:
        accounts = [AuditAccount(f"id-{i}", f"Archived {i:03}") for i in range(65)]
        accounts.extend(
            (
                AuditAccount("same-id", "Historical name"),
                AuditAccount("other", "same-id"),
                AuditAccount("percent", "Past % operator"),
            )
        )
        for account in accounts:
            for action in ("recipe.save", "session.login"):
                audit.record(
                    AuditOperation(account.actor_id, account.username, action, "saved"),
                    "success",
                )
            audit.page(AuditQuery()).result(
                WAIT
            )  # Keep fixture writes within the real queue bound.
        first = audit.accounts().result(WAIT)
        assert len(first) == 51
        rest = audit.accounts(cursor=first[49].cursor).result(WAIT)
        assert set(first[:50] + rest) == set(accounts)
        assert audit.accounts("Archived 064").result(WAIT) == (accounts[64],)
        assert audit.accounts("%").result(WAIT) == (accounts[-1],)
        selected = AuditAccount("same-id", "Historical name")
        records = audit.page(AuditQuery(account=selected)).result(WAIT)
        assert len(records) == 2 and {r.operation.action for r in records} == {
            "recipe.save",
            "session.login",
        }
        assert all(
            r.operation.actor_id == "same-id"
            and r.operation.username == "Historical name"
            for r in records
        )
    finally:
        audit.close()


def test_bounded_owner_drains_and_keeps_unresolved_on_overload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    hold_insert(monkeypatch, "recipe.save", entered, release)
    audit = AuditTrail(tmp_path / "audit.sqlite3", lambda _: 1, capacity=1)
    op = AuditOperation("id", "Lin", "recipe.save", "recipe")
    first = audit.intent(op)
    try:
        assert entered.wait(WAIT)
        second = audit.intent(op)
        with pytest.raises(AuditUnavailable):
            audit.complete(op, "success").result(WAIT)
        assert audit.observation()[0] == 1
    finally:
        release.set()
        audit.close()
    assert first.result(WAIT) is None and second.result(WAIT) is None
    with closing(sqlite3.connect(audit.path)) as db:
        assert db.execute("SELECT count(*) FROM completions").fetchone() == (0,)


@pytest.mark.parametrize(
    "tampered", [False, True], ids=["unavailable-store", "integrity-failure"]
)
def test_unavailable_intent_blocks_mutations_but_allows_login_run_stop(
    tmp_path: Path,
    tampered: bool,
) -> None:
    path = tmp_path / "security.sqlite3"
    audit_path = tmp_path / "audit.sqlite3"
    if not tampered:
        audit_path.mkdir()
    initialize_administrator(path, "Admin", TEST_PASSWORD)
    if tampered:
        with closing(sqlite3.connect(audit_path)) as db, db:
            db.execute("UPDATE operations SET target='altered'")
    identity = LocalIdentity(path)
    app = ProductionApplication(
        lambda _p, _g: FakeSession(),
        identity=identity,
        initial_candidate=prepared(tmp_path),
    )
    try:
        identity.login("Admin", TEST_PASSWORD).result(WAIT)
        with pytest.raises(AuditUnavailable):
            identity.create_account("Blocked", Role.OPERATOR, TEST_PASSWORD).result(
                WAIT
            )
        assert [
            a.username for a in identity.account_management().result(WAIT).accounts
        ] == ["Admin"]
        request = CommunicationRequest(RequestKind.WRITE, FinsTcpEndpoint(), 5, 1, (7,))
        with pytest.raises(AuditUnavailable):
            execute_manual(
                request,
                lambda _: pytest.fail("unaudited PLC request"),
                None,
                identity,
                identity.snapshot().revision,
            )
        app.start().result(WAIT)
        app.stop().result(WAIT)
        assert identity.audit.observation()[0] >= 2
    finally:
        close(app)


@pytest.mark.parametrize(
    "stage,fault,error,may_execute,outcome",
    [
        ("handshake", "reject", FinsTcpEnvelopeError, False, "failed"),
        ("sequence", "plc", FinsPlcError, None, "failed"),
        ("sequence", "drop_after", FinsTimeoutError, True, "uncertain"),
        ("sequence", "sid", FinsProtocolError, True, "uncertain"),
        ("sequence", None, None, None, "success"),
    ],
    ids=["unsent", "plc-rejected", "lost-ack", "malformed-ack", "matching-ack"],
)
def test_manual_fins_audit_uses_transport_evidence(
    tmp_path: Path,
    stage: Stage,
    fault: Fault | None,
    error: type[FinsError] | None,
    may_execute: bool | None,
    outcome: str,
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    try:
        with TcpPeer() as peer:
            request = CommunicationRequest(
                RequestKind.WRITE, FinsTcpEndpoint(port=peer.port), 100, 2, (65535, 17)
            )
            if fault is not None:
                peer.fail_next(stage, fault)
            if error is None:
                response = execute_manual(
                    request, execute_request, None, identity, None
                )
                assert response.request == request and response.values is None
            else:
                with pytest.raises(error) as caught:
                    execute_manual(request, execute_request, None, identity, None)
                assert caught.value.write_may_have_executed is may_execute
            assert peer.connections == 1
            assert len(peer.packets) == (0 if stage == "handshake" else 1)
            if fault == "drop_after" or error is None:
                assert peer.words(100, 2, area=0x82) == request.values
        (record,) = identity.audit_page(AuditQuery(action="plc.write")).result(WAIT)
        assert record.outcome == outcome
        assert record.detail == (error.__name__ if error is not None else "")
        assert record.operation.after == "[65535, 17]"
    finally:
        close(startup.application)


@pytest.mark.parametrize("stage", ["connect", "deadline", "send"])
def test_manual_modbus_audit_distinguishes_unsent_and_possible_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    sent: list[bytes] = []

    class FailedSocket:
        def __init__(self, *_args: object) -> None:
            self.timeouts = 0

        def connect(self, address: tuple[str, int]) -> None:
            if stage == "connect":
                raise OSError("Test connection failure")

        def settimeout(self, timeout: float) -> None:
            self.timeouts += 1
            if stage == "deadline" and self.timeouts == 2:
                raise OSError("Test write deadline setup failure")

        def fileno(self) -> int:
            return 1

        def sendall(self, data: bytes) -> None:
            sent.append(data)
            raise OSError("Test send failure")

        def close(self) -> None:
            pass

    request = CommunicationRequest(
        RequestKind.WRITE,
        ModbusSettings(),
        100,
        1,
        (17,),
        HoldingRegisters.HOLDING,
    )
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                "capsule_vision.communication.modbus_tcp.socket.socket",
                FailedSocket,
            )
            with pytest.raises(ModbusTransportError) as caught:
                execute_manual(request, execute_request, None, identity, None)
        assert caught.value.write_may_have_executed is (stage == "send")
        assert len(sent) == (1 if stage == "send" else 0)
        (record,) = identity.audit_page(AuditQuery(action="plc.write")).result(WAIT)
        assert record.outcome == ("uncertain" if stage == "send" else "failed")
    finally:
        close(startup.application)


def test_manual_modbus_audit_keeps_valid_exception_response_as_rejection(
    tmp_path: Path,
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    try:
        with ModbusPeer(lambda _: (frame(b"\x86\x02"),)) as peer:
            request = CommunicationRequest(
                RequestKind.WRITE,
                ModbusSettings(port=peer.port),
                100,
                1,
                (17,),
                HoldingRegisters.HOLDING,
            )
            with pytest.raises(ModbusExceptionResponse) as caught:
                execute_manual(request, execute_request, None, identity, None)
            assert caught.value.code == 2
            assert len(peer.requests) == peer.accepted == 1
        (record,) = identity.audit_page(AuditQuery(action="plc.write")).result(WAIT)
        assert (record.outcome, record.detail) == ("failed", "ModbusExceptionResponse")
    finally:
        close(startup.application)


def test_manual_audit_commits_complete_ordered_values_before_transport(
    tmp_path: Path,
) -> None:
    data = saved_data(tmp_path)
    startup = authenticated_startup(data)
    identity = startup.application.identity
    assert identity

    def check_intent(request: CommunicationRequest) -> CommunicationResponse:
        with closing(sqlite3.connect(data.audit)) as db:
            row = db.execute(
                "SELECT new_value, completions.outcome FROM operations "
                "LEFT JOIN completions USING (id) WHERE action = 'plc.write' "
                "ORDER BY operations.rowid DESC LIMIT 1"
            ).fetchone()
        assert row == (f"[{', '.join(map(str, request.values))}]", None)
        return execute_request(request)

    try:
        with TcpPeer() as fins, ModbusPeer() as modbus:
            fins_request = CommunicationRequest(
                RequestKind.WRITE,
                FinsTcpEndpoint(port=fins.port),
                100,
                MAX_WRITE_WORDS,
                tuple(range(65535, 65535 - MAX_WRITE_WORDS, -1)),
            )
            modbus_request = CommunicationRequest(
                RequestKind.WRITE,
                ModbusSettings(port=modbus.port),
                123,
                1,
                (0,),
                HoldingRegisters.HOLDING,
            )
            modbus_multiple = replace(
                modbus_request,
                count=MAX_WRITE_REGISTERS,
                values=tuple(range(MAX_WRITE_REGISTERS - 1, -1, -1)),
            )
            requests = (fins_request, modbus_request, modbus_multiple)
            for request in requests:
                execute_manual(request, check_intent, None, identity, None)
            assert fins.words(100, MAX_WRITE_WORDS, area=0x82) == fins_request.values
            assert len(fins.packets) == 1
            assert [packet[7] for packet in modbus.requests] == [6, 16]
            assert (
                tuple(
                    modbus.words[address]
                    for address in range(
                        modbus_multiple.start,
                        modbus_multiple.start + MAX_WRITE_REGISTERS,
                    )
                )
                == modbus_multiple.values
            )
        records = identity.audit_page(AuditQuery(action="plc.write")).result(WAIT)
        assert len(records) == len(requests)
        for record, request in zip(reversed(records), requests, strict=True):
            assert record.outcome == "success"
            assert record.operation.after == f"[{', '.join(map(str, request.values))}]"
        evidence = records[-1].operation.after
        assert len(evidence) == 6979
        assert (
            len(
                AuditOperation.by(
                    identity.snapshot(), "fixture", "", after=evidence
                ).after
            )
            == AUDIT_CHANGE_LIMIT
        )
        with pytest.raises(ValueError, match="evidence exceeds"):
            AuditOperation.by(
                identity.snapshot(), "plc.write", "", after=evidence + "0"
            )
        with pytest.raises(ValueError, match="count must be"):
            execute_manual(
                replace(
                    fins_request,
                    count=MAX_WRITE_WORDS + 1,
                    values=(*fins_request.values, 0),
                ),
                lambda _: pytest.fail("Over-limit PLC request"),
                None,
                identity,
                None,
            )
        assert (
            identity.audit_page(AuditQuery(action="plc.write")).result(WAIT) == records
        )
    finally:
        close(startup.application)


def test_manual_write_audit_distinguishes_guard_admission_and_unmatched_response(
    tmp_path: Path,
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    request = CommunicationRequest(RequestKind.WRITE, FinsTcpEndpoint(), 100, 1, (123,))
    revision = identity.snapshot().revision

    def protected(_: CommunicationRequest) -> None:
        raise ReportingWriteProtectedError("Test reporting reservation")

    def forbidden(_: CommunicationRequest) -> CommunicationResponse:
        pytest.fail("Blocked PLC request reached transport")

    def unmatched(req: CommunicationRequest) -> CommunicationResponse:
        return CommunicationResponse(
            replace(req, start=101), None, 1, datetime.now(UTC)
        )

    try:
        with pytest.raises(ReportingWriteProtectedError):
            execute_manual(request, forbidden, protected, identity, revision)
        with pytest.raises(RuntimeError, match="matching write acknowledgement"):
            execute_manual(request, unmatched, None, identity, revision)
        identity.logout()
        with pytest.raises(AuthorizationError):
            execute_manual(request, forbidden, None, identity, None)
        with pytest.raises(StaleSessionError):
            execute_manual(request, forbidden, None, identity, revision)
        identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        records = identity.audit_page(AuditQuery(action="plc.write")).result(WAIT)
        assert [(r.outcome, r.operation.after) for r in records] == [
            ("stale", ""),
            ("denied", ""),
            ("uncertain", "[123]"),
            ("failed", "[123]"),
        ]
        assert records[-1].detail == "ReportingWriteProtectedError"
    finally:
        close(startup.application)


def test_manual_command_records_original_actor_after_logout_and_fences_queued_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    hold_insert(monkeypatch, "hold", entered, release)
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    actor = identity.snapshot()
    assert actor.account
    request = CommunicationRequest(RequestKind.WRITE, FinsTcpEndpoint(), 7, 1, (99,))

    def acknowledged(req: CommunicationRequest) -> CommunicationResponse:
        identity.logout()
        return CommunicationResponse(req, None, 1, datetime.now(UTC))

    try:
        execute_manual(request, acknowledged, None, identity, actor.revision)
        identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        (write,) = identity.audit_page(
            AuditQuery(action="plc.write", actor=actor.account.account_id)
        ).result(WAIT)
        assert write.outcome == "success" and write.operation.after == "[99]"
        holding = identity.audit.intent(AuditOperation.by(actor, "hold", "fixture"))
        assert entered.wait(WAIT)
        queued = identity.audit_page(AuditQuery())
        queued_accounts = identity.audit.accounts()
        queued_revisions = identity.audit.revisions("recipe", "fixture")
        queued_content = identity.audit.revision_content("not-readable-after-logout")
        identity.logout()
        release.set()
        holding.result(WAIT)
        with pytest.raises(StaleSessionError):
            queued.result(WAIT)
        with pytest.raises(StaleSessionError):
            queued_accounts.result(WAIT)
        with pytest.raises(StaleSessionError):
            queued_revisions.result(WAIT)
        with pytest.raises(StaleSessionError):
            queued_content.result(WAIT)
    finally:
        release.set()
        close(startup.application)


def test_actual_commits_differences_actor_and_independent_finalization_failure(
    tmp_path: Path,
) -> None:
    data = saved_data(tmp_path)
    startup = authenticated_startup(data)
    app, editor = startup.application, startup.editor
    identity = app.identity
    assert editor and identity and editor.entry
    request = CommunicationRequest(RequestKind.WRITE, FinsTcpEndpoint(), 5, 1, (7,))
    calls: list[CommunicationRequest] = []

    def ack(req: CommunicationRequest) -> CommunicationResponse:
        calls.append(req)
        return CommunicationResponse(req, None, 2.0, datetime.now(UTC))

    try:
        initial = identity.snapshot().account
        assert initial
        target = identity.create_account("Worker", Role.OPERATOR, TEST_PASSWORD).result(
            WAIT
        )
        identity.set_role(target.account_id, Role.ENGINEER).result(WAIT)
        identity.set_enabled(target.account_id, False).result(WAIT)
        identity.reset_password(target.account_id, "different isolated secret").result(
            WAIT
        )
        before = editor.entry.recipe.display_name
        editor.draft.display_name = "New product"
        editor.save()
        assert execute_manual(request, ack, None, identity, None).request == request

        def uncertain(req: CommunicationRequest) -> CommunicationResponse:
            calls.append(req)
            raise FinsTimeoutError("No ACK")

        with pytest.raises(FinsTimeoutError):
            execute_manual(request, uncertain, None, identity, None)
        with pytest.raises(AuthenticationError):
            identity.login("Worker", "definitely incorrect").result(WAIT)
        events = identity.audit_page(AuditQuery()).result(WAIT)
        changed = next(r for r in events if r.operation.action == "recipe.save")
        assert (
            changed.operation.actor_id == initial.account_id
            and changed.operation.target == editor.entry.recipe.recipe_id
        )
        assert (
            before in changed.operation.before
            and "New product" in changed.operation.after
            and "model" not in changed.operation.after
        )
        role = next(r for r in events if r.operation.action == "account.role")
        assert (role.operation.before, role.operation.after, role.outcome) == (
            "OPERATOR",
            "ENGINEER",
            "success",
        )
        assert len(calls) == 2 and {
            r.outcome for r in events if r.operation.action == "plc.write"
        } == {"success", "uncertain"}
        # Fail only the audit terminal transaction after the separate effect commits.
        with closing(sqlite3.connect(data.audit)) as db, db:
            db.execute(
                "CREATE TRIGGER no_finalize BEFORE INSERT ON completions BEGIN SELECT RAISE(ABORT,'controlled terminal failure'); END"
            )
        assert execute_manual(request, ack, None, identity, None).request == request
        identity.set_enabled(target.account_id, True).result(WAIT)
        assert next(
            a
            for a in identity.account_management().result(WAIT).accounts
            if a.account_id == target.account_id
        ).enabled
        events = identity.audit_page(AuditQuery()).result(WAIT)
        assert [r.outcome for r in events[:2]] == ["unresolved", "unresolved"] and len(
            calls
        ) == 3
        assert identity.audit.observation()[0] >= 2
    finally:
        close(app)
    raw = data.audit.read_bytes()
    for secret in (TEST_PASSWORD, "definitely incorrect", "different isolated secret"):
        assert secret.encode() not in raw


def test_account_mutation_stale_at_admission_and_after_same_role_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "Original", TEST_PASSWORD)
    identity = LocalIdentity(path)
    verifying, release = Event(), Event()

    def held_verification(secret: str, verifier: PasswordVerifier) -> bool:
        verifying.set()
        assert release.wait(WAIT)
        return verify_password(secret, verifier)

    try:
        identity.login("Original", TEST_PASSWORD).result(WAIT)
        successor = provision_account(
            identity, "Successor", Role.ADMINISTRATOR, TEST_PASSWORD
        )
        worker = identity.create_account("Worker", Role.OPERATOR, TEST_PASSWORD).result(
            WAIT
        )
        original = identity.snapshot()
        assert original.account and original.account.role is Role.ADMINISTRATOR
        monkeypatch.setattr(
            "capsule_vision.application.identity.verify_password", held_verification
        )
        switch = identity.login(successor.username, TEST_PASSWORD)
        assert verifying.wait(WAIT)
        admitted = identity.set_role(
            worker.account_id, Role.ENGINEER, revision=original.revision
        )
        release.set()
        current = switch.result(WAIT)
        assert current.account and current.account.role is Role.ADMINISTRATOR
        assert current.account.account_id == successor.account_id
        assert current.revision != original.revision
        with pytest.raises(StaleSessionError):
            admitted.result(WAIT)
        with pytest.raises(StaleSessionError):
            identity.set_role(
                worker.account_id, Role.ENGINEER, revision=original.revision
            )
        initial_rejection, queued_rejection = identity.audit_page(
            AuditQuery(action="account.role")
        ).result(WAIT)
        for row in (initial_rejection, queued_rejection):
            assert row.outcome == "stale" and row.operation.target == worker.account_id
        assert (
            initial_rejection.operation.actor_id,
            initial_rejection.operation.username,
        ) == ("system", "System")
        assert (
            queued_rejection.operation.actor_id,
            queued_rejection.operation.username,
        ) == (original.account.account_id, original.account.username)
        assert (
            next(
                a.role
                for a in identity.account_management().result(WAIT).accounts
                if a.account_id == worker.account_id
            )
            is Role.OPERATOR
        )
    finally:
        release.set()
        identity.request_stop()
        assert identity.join(WAIT)


def test_stale_after_durable_intent_cannot_execute_as_next_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    data = saved_data(tmp_path)
    initialize_administrator(data.security, "TestAdmin", TEST_PASSWORD)
    hold_insert(monkeypatch, "account.create", entered, release)
    startup = authenticated_startup(data)
    identity = startup.application.identity
    assert identity
    admitted = identity.snapshot()
    assert admitted.account
    try:
        pending = identity.create_account("Rejected", Role.OPERATOR, TEST_PASSWORD)
        assert entered.wait(WAIT)
        identity.logout()
        with pytest.raises(AuthorizationError):
            identity.audit.page(AuditQuery())
        release.set()
        with pytest.raises(StaleSessionError):
            pending.result(WAIT)
        identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        (row,) = identity.audit_page(
            AuditQuery(action="account.create", actor=admitted.account.account_id)
        ).result(WAIT)
        assert (
            row.outcome == "stale"
            and row.operation.actor_id == admitted.account.account_id
        )
        assert all(
            a.username != "Rejected"
            for a in identity.account_management().result(WAIT).accounts
        )
    finally:
        release.set()
        close(startup.application)


def test_cancelled_login_and_supersession_record_the_original_actor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    startup = authenticated_startup(saved_data(tmp_path))
    identity = startup.application.identity
    assert identity
    entered, release = Event(), Event()

    def held(secret: str, verifier: PasswordVerifier) -> bool:
        entered.set()
        assert release.wait(WAIT)
        return verify_password(secret, verifier)

    monkeypatch.setattr("capsule_vision.application.identity.verify_password", held)
    try:
        actor = identity.snapshot()
        assert actor.account
        cancelled = identity.login(TEST_PASSWORD, "synthetic cancellation password")
        assert entered.wait(WAIT) and identity.cancel_login(cancelled)
        old = identity.login(TEST_PASSWORD, "synthetic supersession password")
        current = identity.login("TestAdmin", TEST_PASSWORD)
        release.set()
        for attempt in (cancelled, old):
            with pytest.raises(StaleSessionError):
                attempt.result(WAIT)
        assert current.result(WAIT).revision == actor.revision + 1
        entries = identity.audit_page(AuditQuery(action="session.login")).result(WAIT)
        assert [(e.operation.target, e.outcome) for e in entries[:3]] == [
            (actor.account.account_id, "success"),
            ("", "stale"),
            ("", "cancelled"),
        ]
        assert [e.detail for e in entries[1:3]] == ["StaleSessionError"] * 2
        assert all(
            e.operation.actor_id == actor.account.account_id for e in entries[:3]
        )
    finally:
        release.set()
        close(startup.application)


def test_critical_file_intent_precedes_publication_and_vision_files_settle_independently(
    tmp_path: Path,
) -> None:
    data = saved_data(tmp_path)
    startup = authenticated_startup(data)
    editor, identity = startup.editor, startup.application.identity
    assert editor and editor.entry and editor.camera_sources and identity
    try:
        before = editor.entry.path.read_bytes()
        editor.draft.display_name = "Refused publication"
        with closing(sqlite3.connect(data.audit)) as db, db:
            db.execute(
                "CREATE TRIGGER refuse BEFORE INSERT ON operations WHEN NEW.action IN ('recipe.save','vision.layout') BEGIN SELECT RAISE(ABORT,'controlled intent failure'); END"
            )
        with pytest.raises(AuditUnavailable):
            editor.save()
        assert editor.entry.path.read_bytes() == before and editor.dirty
        editor.camera_sources.set_loop(not editor.camera_sources.saved.loop)
        outcome = editor.save_vision(None, None)
        assert outcome.sources_saved and not outcome.machine_saved and outcome.errors
        (source,) = identity.audit_page(AuditQuery(action="vision.sources")).result(
            WAIT
        )
        assert source.outcome == "success" and "loop" in source.operation.after
        assert not identity.audit_page(AuditQuery(action="vision.layout")).result(WAIT)
    finally:
        close(startup.application)


@pytest.mark.parametrize("retained", [True, False], ids=["retained", "no-selection"])
def test_rejected_start_targets_explicit_selection(
    tmp_path: Path, retained: bool
) -> None:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "Admin", TEST_PASSWORD)
    identity = LocalIdentity(path)
    logs = tmp_path / "logs"
    writer = RuntimeDiagnostics(logs, "standard")
    candidate = prepared(tmp_path) if retained else None
    app = ProductionApplication(
        lambda _p, _g: FakeSession(),
        identity=identity,
        initial_candidate=candidate,
        diagnostics=writer,
    )
    selected = load_recipe(FIXTURES / "product-b.json") if retained else None
    recipe_id = selected.recipe_id if selected is not None else None
    try:
        actor = identity.login("Admin", TEST_PASSWORD).result(WAIT)
        assert actor.account
        activated_run = None
        if candidate is not None and selected is not None:
            app.start().result(WAIT)
            activated_run = app.snapshot().run_id
            assert activated_run
            app.stop().result(WAIT)
            request = app.begin_recipe_selection(selected.recipe_id)
            app.accept_recipe_selection(request, selected)
            app.recipe_selection_failed(request, ValueError("Preparation failed"))
        before = app.snapshot()
        assert before.candidate_prepared is candidate
        assert before.active_prepared is candidate
        assert (
            before.selected_recipe.recipe_id if before.selected_recipe else None
        ) == (recipe_id)
        assert before.run_id is None
        with pytest.raises(ApplicationStateError):
            app.start()
        identity.logout()
        with pytest.raises(AuthorizationError):
            app.start()
        identity.login("Admin", TEST_PASSWORD).result(WAIT)
        denied, rejected, *activated = identity.audit_page(
            AuditQuery(action="production.start")
        ).result(WAIT)
        assert (denied.outcome, denied.operation.actor_id, denied.operation.target) == (
            "denied",
            "guest",
            recipe_id or "",
        )
        assert (
            rejected.outcome,
            rejected.operation.actor_id,
            rejected.operation.target,
            rejected.operation.after,
        ) == ("failed", actor.account.account_id, recipe_id or "", "")
        if candidate is not None:
            (record,) = activated
            assert (
                record.outcome,
                record.operation.actor_id,
                record.operation.target,
                record.operation.after,
            ) == (
                "success",
                actor.account.account_id,
                activated_run,
                candidate.configuration.recipe_id,
            )
        else:
            assert not activated
        assert app.snapshot().generation == before.generation
        assert app.snapshot().run_id is None
    finally:
        close(app)
        writer.close()
    (diagnostic,) = [
        row
        for row in observations(logs, "production.start")
        if row["outcome"] == "rejected"
    ]
    assert diagnostic["recipe_id"] == recipe_id and diagnostic.get("run_id") is None


@pytest.mark.parametrize(
    "ending,problem,outcome,detail",
    [
        ("stop", "", "cancelled", ""),
        ("close", "", "cancelled", ""),
        ("stop", "startup", "failed", "ApplicationStateError"),
        ("stop", "cleanup", "failed", "ApplicationError"),
        ("stop", "terminal", "failed", "RuntimeError"),
        (None, "exited", "failed", "ApplicationStateError"),
        (None, "unrelated cancellation", "failed", "CancelledError"),
    ],
    ids=[
        "clean-stop",
        "clean-close",
        "startup-failure-with-stop",
        "unsafe-cleanup",
        "terminal-failure-with-stop",
        "unexpected-exit",
        "unattributed-cancellation",
    ],
)
def test_start_audit_waits_for_cleanup_and_checks_actual_outcome(
    tmp_path: Path, ending: str | None, problem: str, outcome: str, detail: str
) -> None:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "Admin", TEST_PASSWORD)
    identity = LocalIdentity(path)
    candidate = prepared(tmp_path)
    session = FakeSession(automatic_start=False)
    release = session.join_gate = Event()
    app = ProductionApplication(
        lambda _p, _g: session, identity=identity, initial_candidate=candidate
    )
    try:
        actor = identity.login("Admin", TEST_PASSWORD).result(WAIT)
        assert actor.account
        start = app.start()
        assert session.start_entered.wait(WAIT)
        settled = None
        if ending is not None:
            settled = app.stop() if ending == "stop" else app.close()
        if problem == "startup":
            session.ready.set_exception(ApplicationStateError("Startup test failure"))
        elif problem == "unrelated cancellation":
            session.ready.set_exception(CancelledError("Unrelated Future cancelled"))
        else:
            if problem == "exited":
                session.finished.set_result(None)
            session.ready.set_result(None)
        assert session.join_entered.wait(WAIT)
        if problem == "cleanup":
            session.cleanup_safe = False
        if problem == "terminal":
            session.failure = RuntimeError("Genuine failure during shutdown")
        assert not start.done()
        query = AuditQuery(action="production.start")
        if ending == "close":
            with pytest.raises(StaleSessionError):
                identity.audit_page(query)
            with closing(sqlite3.connect(identity.audit.path)) as db:
                assert not db.execute(
                    "SELECT 1 FROM operations WHERE action='production.start'"
                ).fetchone()
        else:
            assert not identity.audit_page(query).result(WAIT)
        release.set()
        with pytest.raises(
            ApplicationError, match="Startup did not activate candidate"
        ):
            start.result(WAIT)
        if settled is not None:
            if problem == "cleanup":
                with pytest.raises(ApplicationError, match="Stop failed"):
                    settled.result(WAIT)
            else:
                settled.result(WAIT)
        assert app.snapshot().active is None and app.snapshot().run_id is None
    finally:
        release.set()
        if not session.ready.done():
            session.ready.set_result(None)
        session.cleanup_safe = True
        close(app)
    with closing(sqlite3.connect(identity.audit.path)) as db:
        rows = db.execute(
            "SELECT actor_id, username, target, new_value, outcome, detail "
            "FROM operations JOIN completions USING(id) WHERE action = 'production.start'"
        ).fetchall()
    assert rows == [
        (
            actor.account.account_id,
            actor.account.username,
            candidate.configuration.recipe_id,
            "",
            outcome,
            detail,
        )
    ]


def test_production_commit_actor_and_stop_during_close(tmp_path: Path) -> None:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "Admin", TEST_PASSWORD)
    identity = LocalIdentity(path)
    session = FakeSession(automatic_start=False)
    candidate = prepared(tmp_path)
    app = ProductionApplication(
        lambda _p, _g: session, identity=identity, initial_candidate=candidate
    )
    gate = session.join_gate = Event()
    try:
        actor = identity.login("Admin", TEST_PASSWORD).result(WAIT)
        assert actor.account
        request = app.begin_recipe_selection(candidate.configuration.recipe_id)
        assert request.operation is not None and request.revision == actor.revision
        listing = replace(
            load_recipe(FIXTURES / "product-a.json"),
            display_name="Earlier catalog name",
        )
        app.accept_recipe_selection(request, listing)
        app.install_recipe_selection(request, candidate).result(WAIT)
        (selection,) = identity.audit_page(
            AuditQuery(action="production.recipe")
        ).result(WAIT)
        assert selection.operation == request.operation
        assert selection.outcome == "success"
        assert selection.selected_recipe_name == candidate.configuration.display_name
        app.start_batch("Lot 42").result(WAIT)
        app.end_batch().result(WAIT)
        started = app.start()
        assert session.start_entered.wait(WAIT)
        identity.logout()
        session.ready.set_result(None)
        started.result(WAIT)
        run = app.snapshot().run_id
        stopped = app.stop()
        assert session.join_entered.wait(WAIT)
        closed = app.close()
        gate.set()
        stopped.result(WAIT)
        closed.result(WAIT)
        assert app.join(WAIT)
        with closing(sqlite3.connect(identity.audit.path)) as db:
            rows = {
                action: (target, username, outcome)
                for action, target, username, outcome in db.execute(
                    "SELECT action,target,username,outcome FROM operations JOIN completions USING(id)"
                )
            }
        assert rows["production.start"] == (run, "Admin", "success")
        assert rows["production.stop"] == (run, "Guest", "success")
        assert rows["production.recipe"] == (
            candidate.configuration.recipe_id,
            "Admin",
            "success",
        )
        assert rows["batch.select"][1:] == rows["batch.end"][1:] == ("Admin", "success")
    finally:
        gate.set()
        if not session.ready.done():
            session.ready.set_result(None)
        close(app)


def test_direct_configuration_records_full_installed_recipe_identity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "Admin", TEST_PASSWORD)
    identity = LocalIdentity(path)
    base = prepared(tmp_path)
    recipe = replace(
        load_recipe(FIXTURES / "product-a.json"),
        recipe_id="direct-" + "r" * 512,
        display_name="  " + "Long Recipe " * 128 + "胶囊",
    )
    candidate = replace(
        base,
        configuration=replace(
            base.configuration,
            recipe_id=recipe.recipe_id,
            display_name=recipe.display_name,
        ),
    )
    app = ProductionApplication(lambda _p, _g: FakeSession(), identity=identity)
    try:
        actor = identity.login("Admin", TEST_PASSWORD).result(WAIT).account
        assert actor is not None
        app.configure(candidate).result(WAIT)
        snapshot = app.snapshot()
        assert snapshot.candidate_prepared is candidate and snapshot.active is None
        (record,) = identity.audit_page(AuditQuery(action="production.recipe")).result(
            WAIT
        )
        assert record.selected_recipe_name == recipe.display_name
        assert record.operation.action == "production.recipe"
        with closing(sqlite3.connect(identity.audit.path)) as db:
            assert db.execute(
                "SELECT target,actor_id,username,old_value,new_value,outcome,detail "
                "FROM operations JOIN completions USING(id) WHERE id=?",
                (record.operation.id,),
            ).fetchone() == (
                recipe.recipe_id,
                actor.account_id,
                actor.username,
                "",
                "",
                "success",
                f"display_name = {recipe.display_name}",
            )
    finally:
        close(app)
