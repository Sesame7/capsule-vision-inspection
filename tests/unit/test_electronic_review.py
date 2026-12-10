"""Electronic review through the normal identity, History, Audit and PDF owners."""

import sqlite3
from collections.abc import Generator
from contextlib import closing, nullcontext
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from tests.support.application import WAIT, FakeSession, close
from tests.support.business import mixed_result
from tests.support.reports import pdf_text
from tests.support.startup import TEST_PASSWORD, provision_account
from tests.unit.test_durable_batches import RECIPE
from tests.unit.test_identity_last_login import write_account_fixture

from capsule_vision.application import ProductionApplication
from capsule_vision.application import identity as identity_module
from capsule_vision.application._account_store import AccountStore
from capsule_vision.application._audit_integrity import verify_file
from capsule_vision.application.account_maintenance import initialize_administrator
from capsule_vision.application.audit import AuditQuery, AuditUnavailable
from capsule_vision.application.audit_report import AuditReportRequest, capture
from capsule_vision.application.batch_review import (
    BatchInformation,
    BatchInformationConflict,
)
from capsule_vision.application.history import HistoryContext, ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import (
    AuthenticationError,
    AuthorizationError,
    IdentityValidationError,
    Role,
    StaleSessionError,
)
from capsule_vision.application.inspection_summary import MEANING, InspectionSummary
from capsule_vision.application.passwords import PasswordVerifier, verify_password
from capsule_vision.application.records_query import RecordsScope
from capsule_vision.application.report_scope import ReportRequest


@pytest.fixture
def owners(
    tmp_path: Path,
) -> Generator[tuple[ProductionApplication, LocalIdentity, ProductionHistory]]:
    path = tmp_path / "security.sqlite3"
    initialize_administrator(path, "TestAdmin", TEST_PASSWORD)
    identity = LocalIdentity(path)
    history = ProductionHistory(tmp_path / "history.sqlite3")
    app = ProductionApplication(
        lambda _p, _g: FakeSession(), identity=identity, history=history
    )
    try:
        identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        yield app, identity, history
    finally:
        close(app)


def settled(history: ProductionHistory) -> InspectionSummary:
    batch = history.select_batch("Lot 407").result(WAIT)
    assert batch
    history.start_run(batch.uuid, "run-one", RECIPE, None).result(WAIT)
    assert history.offer(
        HistoryContext(history.clock(), batch.uuid, batch.label, "run-one", RECIPE),
        mixed_result(1),
    )
    history.finish_run("run-one", "interrupted", True).result(WAIT)
    return history.batch_summary(batch.uuid).result(WAIT)


def name_admin(identity: LocalIdentity) -> int:
    actor = identity.snapshot().account
    assert actor
    identity.set_full_name(actor.account_id, "Lin Mei", password=TEST_PASSWORD).result(
        WAIT
    )
    return identity.snapshot().revision


type Owners = tuple[ProductionApplication, LocalIdentity, ProductionHistory]


def test_review_binds_exact_content_and_frozen_signer_and_exports(
    owners: Owners, tmp_path: Path
) -> None:
    app, identity, history = owners
    seen = settled(history)
    engineer = provision_account(identity, "QA", Role.ENGINEER, TEST_PASSWORD)
    identity.set_full_name(engineer.account_id, "Kai Chen").result(WAIT)
    session = identity.login("QA", TEST_PASSWORD).result(WAIT)
    audit = identity.audit
    signature = identity.sign_batch(
        history, seen, "qa", TEST_PASSWORD, revision=session.revision
    ).result(WAIT)
    assert identity.snapshot() == session
    assert audit.matching_review(seen).result(WAIT) == signature
    assert (
        history.batch_detail(seen.batch, review_store=audit).result(WAIT).review
        == signature
    )
    (row,) = audit.page(AuditQuery(action="batch.review")).result(WAIT)
    signed = audit.signed_summary(row.operation.id, session.revision).result(WAIT)
    assert signed.summary == seen and signed.signature == signature
    assert signed.digest == sha256(seen.encode()).hexdigest()
    assert (row.operation.actor_id, row.operation.username, row.operation.utc) == (
        engineer.account_id,
        "QA",
        signature.utc,
    )
    assert signature.full_name == "Kai Chen" and row.outcome == "success"
    assert seen.runs[0].uncertain and seen.runs[0].counts is None
    for language in ("en", "zh"):
        body = pdf_text(
            app.export_report(
                ReportRequest("batch", batch=seen.batch),
                tmp_path / f"match-{language}.pdf",
                language,
            ).result(WAIT)
        )
        assert (
            "Kai Chen" in body
            and signed.digest not in body
            and engineer.account_id not in body
        )
    history.start_run(seen.batch, "run-two", RECIPE, None).result(WAIT)
    assert not history.batch_summary(seen.batch).result(WAIT).reviewable
    with pytest.raises(BatchInformationConflict):
        identity.sign_batch(
            history, seen, "QA", TEST_PASSWORD, revision=session.revision
        ).result(WAIT)
    history.finish_run("run-two", "stopped", False).result(WAIT)
    assert (
        history.batch_detail(seen.batch, review_store=audit).result(WAIT).review is None
    )
    body = pdf_text(
        app.export_report(
            ReportRequest("batch", batch=seen.batch), tmp_path / "nonmatch.pdf", "en"
        ).result(WAIT)
    )
    assert "Kai Chen" not in body and MEANING not in body
    second = history.batch_summary(seen.batch).result(WAIT)
    history.update_batch_information(
        seen.batch,
        BatchInformation(),
        BatchInformation(product="Gold"),
        lambda _, __: nullcontext(),
    ).result(WAIT)
    with pytest.raises(BatchInformationConflict):
        identity.sign_batch(
            history, second, "QA", TEST_PASSWORD, revision=session.revision
        ).result(WAIT)
    identity.set_full_name(
        engineer.account_id, "Kai Lin", password=TEST_PASSWORD
    ).result(WAIT)
    current = identity.snapshot().revision
    edits = audit.page(AuditQuery(action="account.full_name"), current).result(WAIT)
    assert [
        (entry.operation.before, entry.operation.after, entry.outcome)
        for entry in edits
    ] == [
        ("Kai Chen", "Kai Lin", "success"),
        ("", "Kai Chen", "success"),
    ]
    assert edits[0].operation.actor_id == engineer.account_id
    third = history.batch_summary(seen.batch).result(WAIT)
    identity.sign_batch(history, third, "QA", TEST_PASSWORD, revision=current).result(
        WAIT
    )
    newest, previous = audit.page(AuditQuery(action="batch.review")).result(WAIT)
    assert audit.signed_summary(previous.operation.id, current).result(WAIT) == signed
    assert (
        audit.signed_summary(newest.operation.id, current)
        .result(WAIT)
        .signature.full_name
        == "Kai Lin"
    )
    other = history.select_batch("Lot 408").result(WAIT)
    assert other
    history.start_run(other.uuid, "other-run", RECIPE, None).result(WAIT)
    history.finish_run("other-run", "stopped", False).result(WAIT)
    identity.sign_batch(
        history,
        history.batch_summary(other.uuid).result(WAIT),
        "QA",
        TEST_PASSWORD,
        revision=current,
    ).result(WAIT)
    request = AuditReportRequest(RecordsScope(batch=seen.batch))
    snapshot = tmp_path / "scoped-audit.sqlite3"
    capture(identity, history, request, snapshot, Event(), current)
    with closing(sqlite3.connect(snapshot)) as db:
        assert set(
            db.execute(
                "SELECT signed_summary FROM audit_records WHERE action='batch.review'"
            )
        ) == {(seen.encode(),), (third.encode(),)}
    exported = pdf_text(
        app.export_report(request, tmp_path / "audit.pdf", "en").result(WAIT)
    )
    for wanted in (MEANING, "Kai Chen", "Kai Lin", "Lot 407", "Gold", "Run 2"):
        assert wanted in exported
    assert "Lot 408" not in exported
    assert signed.digest not in exported and engineer.account_id not in exported


def test_personal_credentials_authorization_and_administrator_protection(
    owners: Owners,
) -> None:
    _, identity, history = owners
    seen = settled(history)
    admin = identity.snapshot().account
    assert admin
    operator = provision_account(identity, "Line", Role.OPERATOR, TEST_PASSWORD)
    other = provision_account(identity, "Second", Role.ADMINISTRATOR, TEST_PASSWORD)
    revision = identity.snapshot().revision
    with pytest.raises(IdentityValidationError):
        identity.sign_batch(
            history, seen, admin.username, TEST_PASSWORD, revision=revision
        ).result(WAIT)
    with pytest.raises(AuthorizationError):
        identity.set_full_name(other.account_id, "Another administrator").result(WAIT)
    with pytest.raises(AuthenticationError):
        identity.set_full_name(admin.account_id, "Mismatch", password="wrong").result(
            WAIT
        )
    revision = name_admin(identity)
    original = identity.snapshot()
    for username, password in (("Second", TEST_PASSWORD), (admin.username, "wrong")):
        with pytest.raises(AuthenticationError):
            identity.sign_batch(
                history, seen, username, password, revision=revision
            ).result(WAIT)
        assert original == identity.snapshot()
    # Neither Guest/Operator nor a superseded personal session can sign.
    identity.login(operator.username, TEST_PASSWORD).result(WAIT)
    with pytest.raises(AuthorizationError):
        identity.sign_batch(
            history,
            seen,
            operator.username,
            TEST_PASSWORD,
            revision=identity.snapshot().revision,
        )
    with pytest.raises(StaleSessionError):
        identity.sign_batch(
            history, seen, admin.username, TEST_PASSWORD, revision=revision
        )
    identity.logout()
    with pytest.raises(AuthorizationError):
        identity.sign_batch(
            history,
            seen,
            admin.username,
            TEST_PASSWORD,
            revision=identity.snapshot().revision,
        )
    assert identity.audit.matching_review(seen).result(WAIT) is None


def test_logout_during_verification_and_interrupted_write(
    owners: Owners, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, identity, history = owners
    seen = settled(history)
    revision = name_admin(identity)
    entered, release = Event(), Event()

    def delayed(password: str, verifier: PasswordVerifier) -> bool:
        entered.set()
        assert release.wait(WAIT)
        return verify_password(password, verifier)

    with monkeypatch.context() as patch:
        patch.setattr(identity_module, "verify_password", delayed)
        request = identity.sign_batch(
            history, seen, "TestAdmin", TEST_PASSWORD, revision=revision
        )
        try:
            assert entered.wait(WAIT)
            identity.logout()
        finally:
            release.set()
        with pytest.raises(StaleSessionError):
            request.result(WAIT)
    session = identity.login("TestAdmin", TEST_PASSWORD).result(WAIT)
    identity.audit.page(AuditQuery()).result(WAIT)
    with closing(sqlite3.connect(identity.audit.path)) as db, db:
        db.execute("""CREATE TRIGGER fail_review BEFORE INSERT ON completions
            WHEN EXISTS(SELECT 1 FROM batch_reviews WHERE id=NEW.id)
            BEGIN SELECT RAISE(ABORT,'injected interruption'); END""")
    head = verify_file(identity.audit.path)
    with pytest.raises(AuditUnavailable):
        identity.sign_batch(
            history, seen, "TestAdmin", TEST_PASSWORD, revision=session.revision
        ).result(WAIT)
    assert verify_file(identity.audit.path, head) == head
    assert identity.audit.matching_review(seen).result(WAIT) is None
    assert not identity.audit.page(AuditQuery(action="batch.review")).result(WAIT)


def test_tampered_review_cannot_establish_status_or_block_ordinary_pdf(
    owners: Owners, tmp_path: Path
) -> None:
    app, identity, history = owners
    revision = name_admin(identity)
    seen = settled(history)
    identity.sign_batch(
        history, seen, "TestAdmin", TEST_PASSWORD, revision=revision
    ).result(WAIT)
    (row,) = identity.audit.page(AuditQuery(action="batch.review")).result(WAIT)
    path = identity.audit.path
    with closing(sqlite3.connect(path)) as db, db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE batch_reviews SET full_name='Other'")
        db.execute("DROP TRIGGER review_immutable_update")
        db.execute("UPDATE batch_reviews SET full_name='Other'")
    with pytest.raises(ValueError):
        verify_file(path)
    with pytest.raises(AuditUnavailable):
        identity.audit.matching_review(seen).result(WAIT)
    with pytest.raises(AuditUnavailable):
        identity.audit.signed_summary(row.operation.id, revision).result(WAIT)
    with pytest.raises(AuditUnavailable):
        identity.sign_batch(
            history, seen, "TestAdmin", TEST_PASSWORD, revision=revision
        ).result(WAIT)
    assert (
        history.batch_detail(seen.batch, review_store=identity.audit)
        .result(WAIT)
        .review
        is None
    )
    body = pdf_text(
        app.export_report(
            ReportRequest("batch", batch=seen.batch), tmp_path / "ordinary.pdf", "en"
        ).result(WAIT)
    )
    assert "Lot 407" in body and MEANING not in body


def test_schema_four_account_upgrade_preserves_all_existing_values(
    tmp_path: Path,
) -> None:
    path = write_account_fixture(tmp_path / "security.sqlite3", 4)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO auto_login SELECT 1,account_id FROM accounts WHERE username='Worker'"
        )
        before = db.execute("SELECT * FROM accounts ORDER BY account_id").fetchall()
        auto = db.execute("SELECT * FROM auto_login").fetchall()
    with closing(AccountStore(path)) as store:
        assert all(a.full_name == "" for a in store.accounts())
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute("SELECT * FROM accounts ORDER BY account_id").fetchall() == [
            (*row, "") for row in before
        ]
        assert db.execute("SELECT * FROM auto_login").fetchall() == auto


def test_saved_review_survives_ordinary_history_expiry_and_reopen(
    tmp_path: Path,
) -> None:
    from tests.unit.test_history import finish

    now = 1_800_000_000.0
    path, security = tmp_path / "history.sqlite3", tmp_path / "security.sqlite3"
    initialize_administrator(security, "TestAdmin", TEST_PASSWORD)
    owner = LocalIdentity(security)
    history = ProductionHistory(path, clock=lambda: now)
    try:
        owner.login("TestAdmin", TEST_PASSWORD).result(WAIT)
        revision = name_admin(owner)
        summary = settled(history)
        signed = owner.sign_batch(
            history, summary, "TestAdmin", TEST_PASSWORD, revision=revision
        ).result(WAIT)
        assert history.query().result(WAIT).records
    finally:
        finish(history)
        owner.request_stop()
        assert owner.join(WAIT)
    now += 31 * 86400
    history = ProductionHistory(path, clock=lambda: now)
    owner = LocalIdentity(security)
    try:
        revision = owner.login("TestAdmin", TEST_PASSWORD).result(WAIT).revision
        detail = history.batch_detail(summary.batch, review_store=owner.audit).result(
            WAIT
        )
        assert detail.expired and not history.query().result(WAIT).records
        assert detail.review == signed
        (row,) = owner.audit.page(AuditQuery(action="batch.review"), revision).result(
            WAIT
        )
        result = owner.audit.signed_summary(row.operation.id, revision).result(WAIT)
        assert result.summary == summary and result.signature == signed
    finally:
        finish(history)
        owner.request_stop()
        assert owner.join(WAIT)


def test_review_chain_covers_content_digest_meaning_and_associations(
    owners: Owners, tmp_path: Path
) -> None:
    from shutil import copyfile

    _, identity, history = owners
    seen = settled(history)
    identity.sign_batch(
        history, seen, "TestAdmin", TEST_PASSWORD, revision=name_admin(identity)
    ).result(WAIT)
    anchor = verify_file(identity.audit.path)
    for index, statement in enumerate(
        (
            "UPDATE batch_reviews SET content=x'00'",
            "UPDATE batch_reviews SET sha256='changed'",
            "UPDATE batch_reviews SET meaning='changed'",
            "DELETE FROM batch_reviews",
            "UPDATE operations SET actor_id='changed' WHERE action='batch.review'",
            "UPDATE operations SET target='other' WHERE action='batch.review'",
            "UPDATE operations SET utc='changed' WHERE action='batch.review'",
            "DELETE FROM completions WHERE id IN (SELECT id FROM batch_reviews)",
        )
    ):
        copy = tmp_path / f"review-{index}.sqlite3"
        copyfile(identity.audit.path, copy)
        with closing(sqlite3.connect(copy)) as db, db:
            db.execute("DROP TRIGGER review_immutable_update")
            db.execute("DROP TRIGGER review_immutable_delete")
            db.execute(statement)
        with pytest.raises(ValueError):
            verify_file(copy, anchor)
