"""Customer Audit exports use immutable evidence, exact scope and fenced publication."""

import sqlite3
from collections.abc import Iterator
from concurrent.futures import CancelledError
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest
from reportlab.pdfgen.canvas import Canvas
from tests.support.application import WAIT, FakeSession, close
from tests.support.reports import pdf_text
from tests.support.startup import TEST_PASSWORD, provision_account
from tests.unit.test_durable_batches import RECIPE

from capsule_vision.application import (
    ProductionApplication,
    report_pdf,
)
from capsule_vision.application.account_maintenance import initialize_administrator
from capsule_vision.application.audit import (
    AUDIT_CHANGE_LIMIT,
    CONFIGURATION_SUMMARY_VALUE_LENGTH,
    NO_REVISION_DETAIL,
    AuditAccount,
    AuditOperation,
    AuditQuery,
    AuditRecord,
    RevisionDetail,
)
from capsule_vision.application.audit_presentation import (
    ACTION_CAPTIONS,
    ChangeComparison,
    RecordedFields,
    action_caption,
    configuration_details,
    failure_caption,
    local_change_comparison,
    outcome_caption,
    target_caption,
)
from capsule_vision.application.audit_report import (
    AuditReportRequest,
    NoAuditRecords,
    capture,
    details,
)
from capsule_vision.application.history import ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import (
    AuthorizationError,
    Role,
    StaleSessionError,
)
from capsule_vision.application.records_query import RecordsScope
from capsule_vision.application.report_content import AuditReportRow, ReportData
from capsule_vision.localization.catalog import AUDIT_ACTIONS, text
from capsule_vision.localization.languages import LANGUAGES, Language

STAMP = 1_800_000_000


@pytest.fixture
def owners(
    tmp_path: Path,
) -> Iterator[tuple[ProductionApplication, LocalIdentity, ProductionHistory]]:
    initialize_administrator(tmp_path / "security.sqlite3", "Admin", TEST_PASSWORD)
    identity = LocalIdentity(tmp_path / "security.sqlite3")
    identity.login("Admin", TEST_PASSWORD).result(WAIT)
    history = ProductionHistory(tmp_path / "history.sqlite3", clock=lambda: STAMP)
    app = ProductionApplication(
        lambda _p, _g: FakeSession(), identity=identity, history=history
    )
    try:
        yield app, identity, history
    finally:
        close(app)


def operation(
    action: str, target: str, n: int, before: str = "", after: str = ""
) -> AuditOperation:
    return AuditOperation(
        "retired",
        "Former Operator",
        action,
        target,
        before,
        after,
        id=f"observed-{n}",
        utc=datetime.fromtimestamp(STAMP + n, UTC).isoformat(timespec="microseconds"),
    )


@pytest.mark.parametrize("language", ("zh", "en"))
def test_audit_action_captions_cover_all_recorded_codes(language: Language) -> None:
    captions = {
        "session.login": ("登录", "Sign in"),
        "session.auto_login": ("启动时自动登录", "Startup auto-login"),
        "session.logout": ("退出登录", "Logout"),
        "account.create": ("创建账户", "Create account"),
        "account.enabled": ("更改账户状态", "Change account status"),
        "account.role": ("更改角色", "Change Role"),
        "account.change_password": ("修改密码", "Change Password"),
        "account.reset_password": ("重置为临时密码", "Reset to temporary password"),
        "account.set_auto_login": (
            "授权启动时自动登录",
            "Authorize startup auto-login",
        ),
        "account.disable_auto_login": (
            "撤销启动自动登录授权",
            "Revoke startup auto-login",
        ),
        "production.start": ("启动检测", "Start inspection"),
        "production.stop": ("停止检测", "Stop inspection"),
        "production.recipe": ("选择生产配方", "Select Production Recipe"),
        "batch.select": ("选择批次", "Select Batch"),
        "batch.end": ("结束批次选择", "End Batch selection"),
        "batch.information": ("编辑批次信息", "Edit Batch information"),
        "production.clear_statistics": ("清零统计", "Clear Statistics"),
        "recipe.save": ("保存配方定义", "Save Recipe definition"),
        "recipe.delete": ("删除配方", "Delete Recipe"),
        "model.stage": ("暂存并检查模型", "Stage Model import"),
        "model.publish": ("发布模型", "Publish Model"),
        "model.import": ("模型导入", "Model import"),
        "model.rename": ("重命名模型", "Rename Model"),
        "model.delete": ("删除模型", "Delete Model"),
        "model.cache": ("准备模型缓存", "Prepare Model cache"),
        "vision.sources": ("保存相机源设置", "Save camera source settings"),
        "vision.layout": ("保存设备布局", "Save machine layout"),
        "alarm_definitions.create": ("创建本地报警文件", "Create local alarm file"),
        "communication.save": ("保存通讯设置", "Save communication settings"),
        "communication.web_power": ("保存 Web 启用选项", "Save Web on/off setting"),
        "plc.write": ("手动 PLC 写入", "Manual PLC write"),
        "recipe.process_apply": ("应用配方 PLC 参数", "Apply Recipe PLC values"),
        "recipe.process_value": (
            "写入并回读工艺参数",
            "Write and read back process value",
        ),
        "security.admission": ("操作授权检查", "Command authorization check"),
        "security.storage": ("账户存储异常", "Account storage issue"),
        "history.storage": ("生产历史存储异常", "Production History storage issue"),
        "preferences.save": ("保存应用首选项", "Save application preferences"),
    }
    assert len(captions) == 37 and set(captions) == set(AUDIT_ACTIONS) | set(
        ACTION_CAPTIONS
    )
    column = int(language == "en")
    for action, caption in captions.items():
        op = operation(action, "", 0)
        assert action_caption(op, language) == caption[column]
        assert action_caption(op, language, customer=True) == caption[column]
        full = (
            ("从模板创建本地报警文件", "Create local alarm file from template")[column]
            if action == "alarm_definitions.create"
            else caption[column]
        )
        assert action_caption(op, language, tooltip=True) == full
    for value, caption in (
        ("True", ("启用账户", "Enable account")),
        ("False", ("停用账户", "Disable account")),
    ):
        op = operation("account.enabled", "", 0, after=value)
        assert (
            action_caption(op, language)
            == action_caption(op, language, tooltip=True)
            == caption[column]
        )
    for outcome, caption in {
        "success": ("成功", "Success"),
        "failed": ("失败", "Failed"),
        "denied": ("已拒绝", "Denied"),
        "stale": ("请求已失效", "Superseded"),
        "cancelled": ("已取消", "Cancelled"),
        "uncertain": ("执行结果不确定", "Execution uncertain"),
        "unresolved": ("无完成记录", "No completion recorded"),
    }.items():
        assert outcome_caption(outcome, language) == caption[column]
        assert outcome_caption(outcome, language, tooltip=True) == caption[column]


def test_audit_captions_leave_shared_keys_and_other_ui_languages_intact() -> None:
    assert text("replay_start", "en") == "Start"
    assert text("identity_login", "en") == "Login"
    assert text("product_code", "en") == "Product code (optional)"
    assert text("audit_denied", "zh") == "权限不足"
    assert text("records_uncertain", "en") == "Uncertain"
    start = AuditRecord(
        1, operation("production.start", "run-id", 0), "success", "", ""
    )
    for language in LANGUAGES:
        if language in ("zh", "en"):
            continue
        for action in set(AUDIT_ACTIONS) | set(ACTION_CAPTIONS):
            op = operation(action, "", 0)
            assert action_caption(op, language) == text(
                ACTION_CAPTIONS.get(action, action), language
            )
        assert outcome_caption("unresolved", language) == text(
            "records_unresolved", language
        )
        assert outcome_caption("denied", language) == text("audit_denied", language)
        assert target_caption(start, language) == text("page_recipe", language)


def test_recorded_reasons_remain_action_specific_and_supported() -> None:
    cases = (
        ("production.start", "failed", "ApplicationStateError", "Start unavailable"),
        ("recipe.save", "failed", "AuditUnavailable", "Audit confirmation unavailable"),
        ("model.delete", "uncertain", "OSError", "File or system operation failed"),
        ("model.delete", "failed", "PermissionError", "Access denied"),
        ("vision.sources", "failed", "ValueError", "Validation failed"),
        (
            "account.change_password",
            "failed",
            "AuthenticationError",
            "Identity check failed",
        ),
        ("account.role", "failed", "AccountConflictError", "Account conflict"),
        ("account.role", "stale", "StaleSessionError", ""),
        ("session.auto_login", "cancelled", "CancelledError", ""),
        ("plc.write", "failed", "FinsTcpEnvelopeError", ""),
        ("plc.write", "failed", "FinsPlcError", "PLC rejected the write"),
        ("plc.write", "failed", "ModbusExceptionResponse", "PLC rejected the write"),
        ("plc.write", "uncertain", "FinsPlcError", ""),
        (
            "plc.write",
            "failed",
            "ReportingWriteProtectedError",
            "Write blocked for a protected address",
        ),
        (
            "plc.write",
            "denied",
            "Manual write overlaps active reporting HR 50..52",
            "Write blocked for a protected address",
        ),
        (
            "plc.write",
            "denied",
            "Manual write overlaps active PLC status W16, W17",
            "Write blocked for a protected address",
        ),
        (
            "plc.write",
            "denied",
            "Manual write overlaps active PLC status W16, W17 at 192.0.2.2",
            "",
        ),
    )
    for action, outcome, raw_reason, reason in cases:
        entry = AuditRecord(1, operation(action, "target", 0), outcome, "", raw_reason)
        assert failure_caption(entry, "en", customer=True) == reason
        _, detail = details(entry, "en")
        if reason:
            assert f"Reason: {reason}" in detail
        assert raw_reason not in detail
        assert "not sent" not in detail


def fill(identity: LocalIdentity, history: ProductionHistory) -> tuple[str, list[str]]:
    batch = history.select_batch("LOT-A · Yellow").result(WAIT)
    assert batch
    history.start_run(batch.uuid, "actual-run", RECIPE, None).result(WAIT)
    history.finish_run("actual-run", "stopped", False).result(WAIT)
    expected: list[str] = []
    for n in range(145):
        op = operation(
            "batch.information",
            batch.label,
            n,
            "product = Previous",
            f"product = Product {n:03}",
        )
        identity.audit.record(
            op,
            "failed" if n % 7 == 0 else "success",
            "ConfigurationIOError" if n % 7 == 0 else "",
        )
        expected.append(op.id)
        if n % 20 == 0:
            identity.audit_page(AuditQuery()).result(WAIT)
    extra = (
        ("production.start", "actual-run", "success"),
        ("production.stop", "actual-run", "uncertain"),
        ("session.login", "actual-run", "success"),
        ("production.start", "actual-run", "failed"),
        ("production.stop", "missing-run", "success"),
        ("batch.select", batch.uuid, "denied"),
        ("batch.information", "another Batch", "success"),
    )
    for n, (action, target, outcome) in enumerate(extra, 145):
        op = operation(action, target, n)
        identity.audit.record(op, outcome)
        if n < 147:
            expected.append(op.id)
    identity.audit.record(
        AuditOperation(
            "different",
            "Former Operator",
            "batch.select",
            batch.uuid,
            after=batch.label,
        ),
        "success",
    )
    identity.audit_page(AuditQuery()).result(WAIT)
    return batch.uuid, expected


def evidence(path: Path) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as db:
        return (
            db.execute("SELECT * FROM operations ORDER BY id").fetchall(),
            db.execute("SELECT * FROM completions ORDER BY id").fetchall(),
        )


def test_complete_filtered_snapshot_and_no_temporal_batch_attribution(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
) -> None:
    _, identity, history = owners
    batch, expected = fill(identity, history)
    original = evidence(identity.audit.path)
    request = AuditReportRequest(
        RecordsScope(STAMP, STAMP + 200, batch),
        AuditAccount("retired", "Former Operator"),
    )
    snapshot = tmp_path / "snapshot.sqlite3"
    capture(identity, history, request, snapshot, Event(), identity.snapshot().revision)
    with closing(sqlite3.connect(snapshot)) as db:
        assert [
            row[0]
            for row in db.execute("SELECT id FROM audit_records ORDER BY cursor DESC")
        ] == expected[::-1]
        data = ReportData(db, "en", Event())
        rows = list(next(data.tables()).rows)
        assert len(rows) == 147
        last = rows[-1]
        assert isinstance(last, AuditReportRow)
        assert last.values[0] == datetime.fromtimestamp(STAMP)
        assert last.detail_tables == (
            ChangeComparison(
                ("Field", "Before", "Requested value"),
                (("Product name", "Previous", "Product 000"),),
            ),
        )
        assert last.detail == "Reason: Could not read or write the configuration file"
        assert batch not in str(rows) and "actual-run" not in str(rows)
    assert evidence(identity.audit.path) == original
    narrow = tmp_path / "narrow.db"
    capture(
        identity,
        history,
        AuditReportRequest(
            RecordsScope(STAMP + 10, STAMP + 12, batch), request.account
        ),
        narrow,
        Event(),
        identity.snapshot().revision,
    )
    with closing(sqlite3.connect(narrow)) as db:
        assert db.execute(
            "SELECT id FROM audit_records ORDER BY cursor"
        ).fetchall() == [("observed-10",), ("observed-11",)]


@pytest.mark.parametrize("role", list(Role))
def test_export_permission_at_application_boundary(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    role: Role,
) -> None:
    app, identity, _ = owners
    if role == Role.GUEST:
        identity.logout()
    elif role != Role.ADMINISTRATOR:
        provision_account(identity, role.name, role, TEST_PASSWORD)
        identity.login(role.name, TEST_PASSWORD).result(WAIT)
    destination = tmp_path / "report.pdf"
    if role < Role.ENGINEER:
        with pytest.raises(AuthorizationError):
            app.export_report(AuditReportRequest(), destination, "en")
        assert not destination.exists() and not list(tmp_path.glob("*.tmp"))
    else:
        assert (
            app.export_report(AuditReportRequest(), destination, "en").result(WAIT)
            == destination
        )


@pytest.mark.parametrize("language", ["zh", "en"])
def test_actual_reports_include_all_rows_and_paginate(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    language: Language,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, identity, history = owners
    batch, expected = fill(identity, history)
    request = AuditReportRequest(
        RecordsScope(STAMP, STAMP + 200, batch),
        AuditAccount("retired", "Former Operator"),
    )
    pages: list[int] = []
    drawn: list[str] = []
    draw, page = Canvas.drawString, Canvas.showPage

    def capture_text(canvas: Canvas, x: float, y: float, msg: str) -> None:
        assert 0 <= x <= 842 and 0 <= y <= 596
        drawn.append(msg)
        draw(canvas, x, y, msg)

    def capture_page(canvas: Canvas) -> None:
        pages.append(canvas.getPageNumber())
        page(canvas)

    monkeypatch.setattr(Canvas, "drawString", capture_text)
    monkeypatch.setattr(Canvas, "showPage", capture_page)
    app.export_report(request, tmp_path / "audit.pdf", language).result(WAIT)
    # The selected account also appears once in the business-information header.
    assert len(pages) > 1 and drawn.count("Former Operator") == len(expected) + 1
    if language == "en":
        assert "From" in drawn and "Before" in drawn
    assert text("audit_field", language) in drawn
    assert (
        text("audit_after", language) in drawn
        and text("audit_requested", language) in drawn
    )
    assert not any(
        "batch.information" in s or "observed-" in s or "actual-run" in s for s in drawn
    )


@pytest.mark.parametrize(
    "ending", ["logout", "role", "disable", "reset", "cancel", "close", "write_error"]
)
def test_pending_export_rechecks_publication_and_cleans_up(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:
    app, identity, _ = owners
    provision_account(identity, "Reviewer", Role.ENGINEER, TEST_PASSWORD)
    identity.login("Reviewer", TEST_PASSWORD).result(WAIT)
    actor = identity.snapshot().account
    assert actor
    entered, release, cancel = Event(), Event(), Event()
    write = report_pdf.write_pdf

    def held(db: sqlite3.Connection, path: Path, lang: Language, stop: Event) -> None:
        entered.set()
        assert release.wait(WAIT)
        if ending == "write_error":
            path.write_bytes(b"incomplete")
            raise OSError("Controlled export failure")
        write(db, path, lang, stop)

    monkeypatch.setattr(report_pdf, "write_pdf", held)
    destination = tmp_path / "audit.pdf"
    destination.write_bytes(b"previous")
    future = app.export_report(AuditReportRequest(), destination, "en", cancel=cancel)
    try:
        assert entered.wait(WAIT)
        if ending == "logout":
            identity.logout()
        elif ending == "role":
            identity.login("Admin", TEST_PASSWORD).result(WAIT)
            identity.set_role(actor.account_id, Role.OPERATOR).result(WAIT)
        elif ending == "disable":
            identity.login("Admin", TEST_PASSWORD).result(WAIT)
            identity.set_enabled(actor.account_id, False).result(WAIT)
        elif ending == "reset":
            identity.login("Admin", TEST_PASSWORD).result(WAIT)
            identity.reset_password(actor.account_id, TEST_PASSWORD + " reset").result(
                WAIT
            )
        elif ending == "cancel":
            cancel.set()
        elif ending == "close":
            assert not app.close().done()
        release.set()
        with pytest.raises(
            (CancelledError, StaleSessionError)
            if ending in ("cancel", "close")
            else OSError
            if ending == "write_error"
            else StaleSessionError
        ):
            future.result(WAIT)
        assert destination.read_bytes() == b"previous"
        assert not list(tmp_path.glob("*.tmp"))
    finally:
        release.set()


def test_empty_scope_and_disabled_historical_actor(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
) -> None:
    app, identity, _ = owners
    account = provision_account(
        identity, "Former account", Role.OPERATOR, TEST_PASSWORD
    )
    identity.audit.record(
        AuditOperation(
            account.account_id,
            account.username,
            "batch.select",
            "opaque",
            after="Former Batch",
        ),
        "success",
    )
    identity.set_enabled(account.account_id, False).result(WAIT)
    output = tmp_path / "former.pdf"
    app.export_report(
        AuditReportRequest(account=AuditAccount(account.account_id, account.username)),
        output,
        "en",
    ).result(WAIT)
    assert account.username in pdf_text(output) and "Former Batch" in pdf_text(output)
    output.write_bytes(b"preserved")
    with pytest.raises(NoAuditRecords):
        app.export_report(
            AuditReportRequest(RecordsScope(until=1)), output, "en"
        ).result(WAIT)
    assert output.read_bytes() == b"preserved"


def test_private_snapshot_does_not_adopt_later_events_or_completions(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, identity, _ = owners
    op = operation(
        "batch.information", "Existing Batch", 0, "product = Old", "product = New"
    )
    identity.audit.intent(op).result(WAIT)
    entered, release = Event(), Event()
    write = report_pdf.write_pdf

    def held(db: sqlite3.Connection, path: Path, lang: Language, stop: Event) -> None:
        entered.set()
        assert release.wait(WAIT)
        write(db, path, lang, stop)

    monkeypatch.setattr(report_pdf, "write_pdf", held)
    output = tmp_path / "snapshot.pdf"
    future = app.export_report(
        AuditReportRequest(account=AuditAccount("retired", "Former Operator")),
        output,
        "en",
    )
    try:
        assert entered.wait(WAIT)
        identity.audit.complete(op, "success").result(WAIT)
        identity.audit.record(
            operation("batch.select", "new", 1, after="Later Batch"), "success"
        )
        release.set()
        future.result(WAIT)
        body = " ".join(pdf_text(output).split())
        assert "Later Batch" not in body and "No completion recorded" in body
    finally:
        release.set()


def test_customer_changes_keep_failures_but_never_credentials_or_opaque_ids() -> None:
    entry = AuditRecord(
        1,
        operation("batch.information", "LOT", 0, "notes = old", "notes = new"),
        "failed",
        "",
        "TimeoutError",
    )
    (comparison,), detail = details(entry, "en")
    assert comparison.headers[-1] == "Requested value" and "Timeout" in detail
    secret = AuditRecord(
        2,
        operation(
            "account.reset_password",
            "a" * 32,
            1,
            "password = secret",
            "verifier = hidden",
        ),
        "failed",
        "",
        "AuthorizationError",
    )
    tables, detail = details(secret, "en")
    assert not tables
    assert detail == "Reason: Operation denied"


def test_report_localizes_configuration_changes_and_retains_recorded_names() -> None:
    entry = AuditRecord(
        1,
        operation(
            "recipe.save",
            "recipe-id",
            0,
            "display_name = Salt coating\ncapsule.size.target_length = 120\ndefaults.vimo.disabled_labels[0] = 压痕\nmodel_id = internal-token",
            "display_name = =Unchanged formula-like name\ncapsule.size.target_length = 130\ndefaults.vimo.disabled_labels[0] = 破损\nmodel_id = other-token",
        ),
        "failed",
        "",
        "ConfigurationIOError",
    )
    for language in ("zh", "en"):
        (comparison,), detail = details(entry, language)
        assert [change[1:] for change in comparison.rows] == [
            ("Salt coating", "=Unchanged formula-like name"),
            ("120", "130"),
            ("压痕", "破损"),
        ]
        value = str(comparison) + detail
        assert not any(
            raw in value
            for raw in (
                "internal-token",
                "other-token",
                "capsule.",
                "disabled_labels",
                "ConfigurationIOError",
            )
        )
    unknown = AuditRecord(
        2, operation("model.cache", "a" * 64, 1), "failed", "", "VendorNativeException"
    )
    assert details(unknown, "en") == ((), "")
    assert failure_caption(unknown, "en") == "VendorNativeException"


@pytest.mark.parametrize(
    ("action", "recorded", "retained"),
    [
        (
            "vision.sources",
            "cameras[0].camera_id = CAM1\ncameras[0].basler_serial = SerialSentinel\n"
            "cameras[0].folder = C:/PathSentinel\nmode = basler",
            ("CAM1", "Industrial cameras"),
        ),
        (
            "recipe.delete",
            "display_name = Customer capsule / blue\n"
            "recipe_id = IdentifierSentinel\nimage_archive.root_directory = C:/PathSentinel",
            ("Customer capsule / blue",),
        ),
        (
            "communication.save",
            "diagnostic.timeout = 2.5\ndiagnostic.timeout = CredentialSentinel\n"
            "reporting.settings.mode = four_cycle\nweb.host = AddressSentinel\n"
            "web.display_name = FieldSentinel\ndiagnostic.destination.node = RouteSentinel\n"
            "web.interval_ms = 1000",
            ("2.5", "Four-cycle", "Web · Refresh interval", "1000"),
        ),
        (
            "batch.information",
            "product = Customer capsule\nnotes = password: CredentialSentinel\n"
            "specification = Uses C:/PathSentinel\nfuture = FieldSentinel",
            ("Customer capsule",),
        ),
        ("future.action", "display_name = UnknownActionSentinel", ()),
        ("model.publish", "Customer capsule · ModuleSentinel · " + "a" * 64, ()),
        (
            "recipe.process_value",
            "IdentifierSentinel: D101–D102 = -42",
            ("D101–D102 = -42",),
        ),
    ],
)
def test_customer_details_require_approved_actions_fields_and_values(
    action: str, recorded: str, retained: tuple[str, ...]
) -> None:
    entry = AuditRecord(
        1,
        operation(action, "different-target", 0, after=recorded),
        "failed",
        "",
        "Transport error at HostSentinel:9600",
    )
    tables, detail = details(entry, "en")
    assert all(isinstance(table, RecordedFields) for table in tables)
    shown = str(tables) + detail
    assert "Reason:" not in shown and "Sentinel" not in shown
    assert all(value in shown for value in retained)


@pytest.mark.parametrize("outcome", ["success", "failed", "stale", "unresolved"])
def test_role_compares_recorded_values_under_the_correct_heading(outcome: str) -> None:
    entry = AuditRecord(
        1,
        operation("account.role", "different-target", 0, "OPERATOR", "ENGINEER"),
        outcome,
        "",
        "StaleSessionError" if outcome == "stale" else "",
    )
    for language in ("zh", "en"):
        (comparison,), reason = details(entry, language)
        assert comparison == local_change_comparison(entry, language)
        assert comparison.headers == (
            text("audit_field", language),
            text("audit_before", language),
            text(
                "audit_after" if outcome == "success" else "audit_requested", language
            ),
        )
        assert comparison.rows == (
            (
                text("identity_role", language),
                text("identity_operator", language),
                text("identity_engineer", language),
            ),
        )
        assert not reason


def test_disclosed_pairs_use_recorded_indices_and_preserve_empty_values() -> None:
    entry = AuditRecord(
        1,
        operation(
            "recipe.save",
            "recipe-id",
            0,
            "product_code = OLD\ndefaults.vimo.disabled_labels[0] = Scar\n"
            "defaults.vimo.disabled_labels[1] = —\ndisplay_name = Secret name",
            "defaults.vimo.disabled_labels[1] = Bubble\nproduct_code = \n"
            "display_name = C:/PathSentinel\ndefaults.vimo.disabled_labels[0] = —",
        ),
        "unresolved",
        "",
        "",
    )
    (comparison, single), detail = details(entry, "en")
    assert comparison.headers[-1] == "Requested value"
    assert comparison.rows == (
        ("Product code", "OLD", "(empty value)"),
        (f"ViMo · {text('customer_audit_excluded', 'en')} [0]", "Scar", "—"),
        (f"ViMo · {text('customer_audit_excluded', 'en')} [1]", "—", "Bubble"),
    )
    assert single == RecordedFields(
        ("Field", "Recorded value · Before"), (("Recipe name", "Secret name"),)
    )
    assert "Some values are omitted from this report." in detail
    assert "PathSentinel" not in str(comparison) + detail
    (local,) = configuration_details(entry, "en").tables
    assert local.rows[-1] == (
        "Recipe name",
        "Secret name",
        "C:/PathSentinel",
    )


@pytest.mark.parametrize(
    "before,after,paired,unaligned,incomplete",
    [
        ("diagnostic.timeout = 1.0", "web.enabled = True", False, False, False),
        (
            "diagnostic.timeout = 1.0\ndiagnostic.timeout = 1.1",
            "diagnostic.timeout = 2.0",
            False,
            True,
            False,
        ),
        (
            "diagnostic.timeout = 1.0\nmissing delimiter",
            "diagnostic.timeout = 2.0",
            False,
            True,
            False,
        ),
        ("", "diagnostic.timeout = 2.0", False, False, False),
        (
            "diagnostic.timeout = 1.0\n…",
            "diagnostic.timeout = 2.0\n…",
            True,
            False,
            True,
        ),
        (
            ("diagnostic.timeout = 1.0\nweb.enabled = " + "x" * AUDIT_CHANGE_LIMIT)[
                :AUDIT_CHANGE_LIMIT
            ],
            "diagnostic.timeout = 2.0",
            True,
            False,
            True,
        ),
    ],
    ids=[
        "unrelated",
        "duplicate",
        "malformed",
        "missing-side",
        "ellipsis",
        "size-limit",
    ],
)
def test_configuration_uses_recorded_sides_when_comparison_is_incomplete(
    before: str, after: str, paired: bool, unaligned: bool, incomplete: bool
) -> None:
    entry = AuditRecord(
        1,
        operation("communication.save", "communication.json", 0, before, after),
        "failed",
        "",
        "OSError",
    )
    tables, detail = details(entry, "en")
    local = configuration_details(entry, "en")
    for shown in (tables, local.tables):
        assert bool(shown) and isinstance(shown[0], ChangeComparison) == paired
        assert shown[-1].headers[-1] == (
            "Requested value" if paired else "Recorded value · Requested"
        )
    assert ("Before: Diagnostics" in detail) == unaligned
    assert ("Some fields could not be aligned reliably." in detail) == unaligned
    assert (
        "16 fields, 96 characters per value and 2048 characters per side" in detail
    ) == incomplete
    assert "missing delimiter" not in detail and "x" * 100 not in detail
    if unaligned:
        assert local.text[0][1] == before


@pytest.mark.parametrize("line_ending", ("\n", "\r\n"))
def test_configuration_partial_overlap_keeps_field_identity_and_recorded_order(
    line_ending: str,
) -> None:
    entry = AuditRecord(
        1,
        operation(
            "vision.layout",
            "machine.tsv",
            0,
            line_ending.join(
                (
                    "layout.cameras[1].slots[0].rect.x = 111",
                    "layout.cameras[1].slots[1].rect.x = —",
                    "layout.cameras[0].slots[0].slot = 0",
                )
            )
            + line_ending,
            "layout.cameras[0].slots[0].slot = 1\n"
            "layout.cameras[1].slots[2].rect.x = 222\n"
            "layout.cameras[1].slots[0].rect.x = 112",
        ),
        "success",
        "",
        "",
    )
    for language in ("zh", "en"):
        tables, detail = details(entry, language)
        assert len(tables) == 3 and not detail
        compare, before, after = tables
        assert isinstance(compare, ChangeComparison)
        assert isinstance(before, RecordedFields) and isinstance(after, RecordedFields)
        assert compare.headers[-1] == text("audit_after", language)
        assert tuple(row[1:] for row in compare.rows) == (("111", "112"), ("0", "1"))
        assert text("audit_slot_number", language) in compare.rows[-1][0]
        assert before.rows[0][1] == "—" and " [1]" in before.rows[0][0]
        assert after.rows[0][1] == "222" and " [2]" in after.rows[0][0]
        assert "rect." not in str(tables)


def test_first_communication_save_can_record_prior_status_without_field_values() -> (
    None
):
    entry = AuditRecord(
        1,
        operation(
            "communication.save",
            "communication.json",
            0,
            "Unreadable configuration",
            "Saved defaults",
        ),
        "failed",
        "",
        "",
    )
    assert details(entry, "en") == (
        (),
        "Before: Configuration file unreadable\nRequested value: No individual field values recorded",
    )


def test_local_configuration_identifies_only_supported_camera_and_channel_rows() -> (
    None
):
    def caption(
        action: str,
        field: str,
        before: str = "",
        after: str = "",
        labels: RevisionDetail = NO_REVISION_DETAIL,
    ) -> str:
        entry = AuditRecord(
            1,
            operation(
                action, "resource", 0, before + field + " = 10", after + field + " = 12"
            ),
            "success",
            "",
            "",
        )
        table = configuration_details(entry, "en", labels=labels).tables[0]
        return table.rows[-1][0]

    folder = "cameras[0].folder"
    sparse = RevisionDetail(cameras=("CAM4",))
    assert caption("vision.sources", folder, labels=sparse) == "CAM4 · Image folder"
    assert caption("vision.sources", folder) == "Cameras [0] · Image folder"
    id_field = "cameras[0].camera_id = "
    assert (
        caption(
            "vision.sources", folder, id_field + "CAM1\n", id_field + "CAM4\n", sparse
        )
        == "Cameras [0] · Image folder"
    )
    assert (
        caption("vision.sources", folder, id_field + "CAM4\n", id_field + "CAM4\n")
        == "CAM4 · Image folder"
    )
    field = "layout.cameras[1].slots[2].rect.height"
    layout = RevisionDetail(
        cameras=("CAM1", "CAM2"), channels=((1, 2, 3, 4, 5, 6), (7, 8, 9, 10, 11, 12))
    )
    assert (
        caption("vision.layout", field, labels=layout)
        == "CAM2 · CH09 · Height (pixels)"
    )
    conflict = "layout.cameras[1].slots[2].channel_id = 32\n"
    assert "CH09" not in caption("vision.layout", field, conflict, conflict, layout)
    conflict = "layout.cameras[1].slots[2].slot = 3\n"
    assert "CH09" not in caption("vision.layout", field, conflict, conflict, layout)


def test_verified_recipe_name_respects_requested_values_and_existing_name_row() -> None:
    op = operation("recipe.save", "local", 0, "product_code = A", "product_code = B")
    record = AuditRecord(1, op, "unresolved", "", "")
    labels = RevisionDetail(recipe_name="Line 2")
    local = configuration_details(record, "en", labels=labels)
    assert local.notices == ("Recipe name · Requested value · Line 2",)
    renamed = replace(
        record,
        operation=replace(
            op, before="display_name = Line 1", after="display_name = Line 2"
        ),
    )
    local = configuration_details(renamed, "en", labels=labels)
    assert not local.notices and local.tables[0].rows == (
        ("Recipe name", "Line 1", "Line 2"),
    )


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("0", "W0.1"),
        ("511", "W511.1"),
        ("512", "512"),
        ("16.0", "16.0"),
        ("—", "—"),
        ("１６", "１６"),
    ],
)
def test_local_run_bit_keeps_recorded_before_and_requested_value(
    word: str, expected: str
) -> None:
    op = operation(
        "communication.save",
        "communication.json",
        0,
        "status.running_address = " + word,
        "status.running_address = 216",
    )
    record = AuditRecord(1, op, "unresolved", "", "")
    (table,) = configuration_details(record, "en").tables
    assert table.headers[-1] == "Requested value"
    assert table.rows == (("Run bit", expected, "W216.1"),)
    pdf_tables, pdf_text = details(record, "en")
    assert not pdf_tables and "W216.1" not in pdf_text


@pytest.mark.parametrize("aggregate_limit", (False, True))
def test_clipped_name_is_never_used_as_a_customer_value_or_target(
    aggregate_limit: bool,
) -> None:
    prefix = "Name prefix kept in Audit "
    clipped = ("Genuine looking " * 12)[
        : CONFIGURATION_SUMMARY_VALUE_LENGTH - len(prefix)
    ] + prefix
    before = "display_name = Prior name\nproduct_code = Lot A"
    after = "product_code = Lot B\n"
    if aggregate_limit:
        clipped = prefix
        filler_length = (
            AUDIT_CHANGE_LIMIT
            - len(after)
            - len("private.path = \ndisplay_name = ")
            - len(clipped)
        )
        after += "private.path = " + "x" * filler_length + "\n"
    after += "display_name = " + clipped
    if aggregate_limit:
        assert len(after) == AUDIT_CHANGE_LIMIT
    entry = AuditRecord(
        1, operation("recipe.save", "recipe", 0, before, after), "success", "", ""
    )
    tables, detail = details(entry, "en")
    assert len(tables) == 2
    comparison, prior = tables
    assert comparison == ChangeComparison(
        ("Field", "Before", "After"), (("Product code", "Lot A", "Lot B"),)
    )
    assert prior == RecordedFields(
        ("Field", "Recorded value · Before"), (("Recipe name", "Prior name"),)
    )
    assert "Configuration summary may be incomplete." in detail
    assert "Some values are omitted" in detail
    assert target_caption(entry, "en", customer=True) == "Recipe"
    assert clipped not in str(tables) + detail
    assert clipped in str(configuration_details(entry, "en"))


def test_unbatched_scope_and_missing_batch_never_broaden_to_all_records(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
) -> None:
    app, identity, history = owners
    history.start_run(None, "unbatched-run", RECIPE, None).result(WAIT)
    history.finish_run("unbatched-run", "stopped", False).result(WAIT)
    for n, (action, target, outcome) in enumerate(
        (
            ("production.start", "unbatched-run", "success"),
            ("production.stop", "unbatched-run", "uncertain"),
            ("production.clear_statistics", "unbatched", "success"),
            ("production.start", "unbatched-run", "failed"),
            ("session.login", "unbatched-run", "success"),
        )
    ):
        identity.audit.record(operation(action, target, n), outcome)
    output = tmp_path / "unbatched.pdf"
    app.export_report(
        AuditReportRequest(RecordsScope(unbatched=True)), output, "en"
    ).result(WAIT)
    body = pdf_text(output)
    assert "Production Run" in body
    with pytest.raises(ValueError, match="Batch is unavailable"):
        app.export_report(
            AuditReportRequest(RecordsScope(batch="missing")),
            tmp_path / "missing.pdf",
            "en",
        ).result(WAIT)


def test_export_keeps_literal_names_and_manual_write_evidence(
    tmp_path: Path,
    owners: tuple[ProductionApplication, LocalIdentity, ProductionHistory],
) -> None:
    app, identity, _ = owners
    for n, op in enumerate(
        (
            operation(
                "plc.write", "FINS/TCP 127.0.0.1:9600 177 100 × 2", 700, after="5, 6"
            ),
            operation("account.role", "opaque-account", 701, "OPERATOR", "ENGINEER"),
            operation("communication.web_power", "web", 702, "False", "True"),
        )
    ):
        identity.audit.intent(op).result(WAIT)
        identity.audit.complete(
            op, "success", "=Original username" if n == 1 else ""
        ).result(WAIT)
    oversized_name = "Long capsule " * 2600
    selection = operation("production.recipe", "", 703)
    identity.audit.record_recipe_selection(
        selection, recipe_id="selected-recipe-id", display_name=oversized_name
    )
    (record,) = identity.audit_page(AuditQuery(action=selection.action)).result(WAIT)
    assert target_caption(record, "en") == oversized_name
    path = tmp_path / "details.pdf"
    app.export_report(
        AuditReportRequest(RecordsScope(STAMP + 700, STAMP + 704)), path, "en"
    ).result(WAIT)
    body = pdf_text(path)
    for value in (
        "PLC · W100 × 2",
        "5, 6",
        "Enabled setting",
        "PLC acknowledged the write",
        "Recipe",
        "=Original username",
    ):
        assert value in body
    for private in ("127.0.0.1", "opaque-account", oversized_name):
        assert private not in body
