"""Standalone, offline report-certificate enrollment for Windows."""

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import report_enrollment as enrollment
from PySide6.QtCore import QLocale, QSettings, Qt, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.localization.catalog import text
from capsule_vision.ui.future_delivery import FutureDelivery
from capsule_vision.ui.style import Style, apply_theme, theme_colors

type Locale = Literal["en", "zh", "de"]


class Manager(QDialog):
    def __init__(
        self, worker: ThreadPoolExecutor, settings: QSettings, language: Locale
    ) -> None:
        super().__init__()
        self.worker, self.settings = worker, settings
        self.language: Locale = language
        self.delivery = FutureDelivery()
        self.delivery.emitter.completed.connect(
            self.completed, Qt.ConnectionType.QueuedConnection
        )
        self.destroyed.connect(self.delivery.detach, Qt.ConnectionType.DirectConnection)
        self.busy = False
        self.request: enrollment.DeviceRequest | None = None
        self.package: enrollment.Package | None = None
        tr = self.caption
        self.setWindowTitle(
            tr(
                "Report Certificate Manager",
                "报告证书管理器",
                "Zertifikate für Prüfberichte",
            )
        )
        apply_theme(
            self,
            "dark"
            if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
            else "light",
        )
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        colors = theme_colors(self)
        self.tabs.setStyleSheet(
            f"QTabWidget::pane {{ background: {colors.background}; border: 0; }}"
            f"QGroupBox {{ background: {colors.surface}; color: {colors.primary};"
            f" border: 1px solid {colors.border}; border-radius: 8px;"
            " margin-top: 10px; padding: 8px 4px 4px; }"
            f"QGroupBox::title {{ background: {colors.surface}; subcontrol-origin: margin;"
            " left: 12px; padding: 0 5px; }"
        )
        layout.addWidget(self.tabs)
        station, issuer = QWidget(), QWidget()
        self.tabs.addTab(station, tr("Workstation", "工作站", "Arbeitsplatz"))
        self.tabs.addTab(issuer, tr("Issuer", "签发方", "Aussteller"))
        station_layout, issuer_layout = QVBoxLayout(station), QVBoxLayout(issuer)
        station_layout.setSpacing(14)
        issuer_layout.setSpacing(14)
        for pane in (station_layout, issuer_layout):
            pane.setContentsMargins(18, 18, 18, 18)

        request_form = self.group(
            station_layout, tr("Device request", "设备申请", "Geräteantrag")
        )
        self.name = self.field(
            request_form,
            tr("Device name", "设备名称", "Gerätename"),
            self.saved("name", os.environ.get("COMPUTERNAME", "")),
        )
        self.uri = self.field(
            request_form, tr("Device URI", "设备 URI", "Geräte-URI"), self.saved("uri")
        )
        self.uri.setPlaceholderText("urn:example:inspection:station-07")
        self.account = self.field(
            request_form,
            tr("Runtime account", "运行账户", "Windows-Laufzeitkonto"),
            self.saved("account", enrollment.runtime_account()),
        )
        self.generate = self.button(
            request_form,
            tr(
                "Generate and copy request",
                "生成并复制申请",
                "Antrag erstellen und kopieren",
            ),
            self.generate_request,
        )
        install_form = self.group(
            station_layout,
            tr("Certificate installation", "证书安装", "Zertifikat installieren"),
        )
        self.pin = self.field(
            install_form,
            tr(
                "Approved root SHA-256",
                "已批准的根 SHA-256",
                "Bestätigter Stamm-Fingerabdruck",
            ),
            self.saved("root_pin"),
        )
        self.pin.setPlaceholderText(
            tr(
                "Fingerprint supplied independently by IT",
                "由 IT 独立提供的指纹",
                "Unabhängig von der IT bestätigter SHA-256",
            )
        )
        self.button(
            install_form,
            tr("Paste certificate package", "粘贴证书包", "Zertifikatspaket einfügen"),
            self.paste_package,
        )
        self.package_info = self.details(install_form)
        self.install_button = self.button(
            install_form,
            tr(
                "Install and enable PDF signing",
                "安装并启用 PDF 签名",
                "Installieren und PDF-Signatur aktivieren",
            ),
            self.install_package,
        )
        self.install_button.setEnabled(False)
        for edit in (self.pin, self.uri, self.name):
            edit.textChanged.connect(self.clear_package)
        station_layout.addStretch()

        ca_form = self.group(
            issuer_layout,
            tr("Issuing authority", "签发机构", "Ausstellende Zertifizierungsstelle"),
        )
        pilot = Path(
            os.environ["LOCALAPPDATA"], "CapsuleVision-Report-PKI/Pilot/Authority"
        )
        self.ca = self.path_field(
            ca_form,
            tr("Issuer directory", "签发机构目录", "Ausstellerverzeichnis"),
            "ca",
            str(pilot / "issuing") if pilot.is_dir() else "",
            directory=True,
        )
        self.root = self.path_field(
            ca_form,
            tr("Root certificate", "根证书", "Stammzertifikat"),
            "root",
            str(pilot / "root/ca.pem") if pilot.is_dir() else "",
        )
        self.openssl = self.path_field(
            ca_form, "OpenSSL", "openssl", enrollment.locate_openssl()
        )
        approve = self.group(
            issuer_layout, tr("Device request", "设备申请", "Geräteantrag")
        )
        self.button(
            approve,
            tr("Paste device request", "粘贴设备申请", "Geräteantrag einfügen"),
            self.paste_request,
        )
        self.request_info = self.details(approve)
        self.confirm = QCheckBox(
            tr(
                "I verified the device identity and request fingerprint.",
                "我已核实设备身份和申请指纹。",
                "Ich habe Geräteidentität und Antragsfingerabdruck geprüft.",
            )
        )
        approve.addRow(self.confirm)
        self.issue_button = self.button(
            approve,
            tr(
                "Issue and copy package",
                "签发并复制证书包",
                "Ausstellen und Paket kopieren",
            ),
            self.issue_package,
        )
        self.confirm.toggled.connect(self.issue_button.setEnabled)
        self.confirm.setEnabled(False)
        self.issue_button.setEnabled(False)
        for path in (self.ca, self.root, self.openssl):
            path.textChanged.connect(lambda: self.confirm.setChecked(False))
        issuer_layout.addStretch()

        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.status.setAccessibleName(tr("Status", "状态", "Status"))
        self.status.setMinimumHeight(Style.touch)
        layout.addWidget(self.status)
        try:
            current = enrollment.configured_device()
            if current:
                self.name.setText(current[0] or self.name.text())
                self.uri.setText(current[1])
                self.pin.setText(current[2])
        except Exception:
            self.status.setText(
                tr(
                    "Check the existing machine signing policy before installation.",
                    "请在安装前检查现有机器签名策略。",
                    "Vor der Installation die vorhandene Signaturrichtlinie prüfen.",
                )
            )
        self.resize(880, self.sizeHint().height())

    def caption(self, en: str, zh: str, de: str) -> str:
        return {"en": en, "zh": zh, "de": de}[self.language]

    def saved(self, key: str, default: str = "") -> str:
        value = self.settings.value(key, default)
        return value if isinstance(value, str) else default

    def group(self, layout: QVBoxLayout, title: str) -> QFormLayout:
        box = QGroupBox(title)
        layout.addWidget(box)
        form = QFormLayout(box)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setVerticalSpacing(10)
        return form

    def field(self, form: QFormLayout, label: str, value: str) -> QLineEdit:
        edit = QLineEdit(value)
        edit.setAccessibleName(label)
        edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        form.addRow(label, edit)
        return edit

    def path_field(
        self,
        form: QFormLayout,
        label: str,
        key: str,
        default: str,
        *,
        directory: bool = False,
    ) -> QLineEdit:
        edit = QLineEdit(self.saved(key, default))
        edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        edit.setAccessibleName(label)
        edit.setCursorPosition(0)
        edit.setToolTip(edit.text())
        edit.textChanged.connect(edit.setToolTip)
        browse = QPushButton(text("browse", self.language))

        def choose() -> None:
            if directory:
                result = QFileDialog.getExistingDirectory(self, label, edit.text())
            else:
                result, _ = QFileDialog.getOpenFileName(self, label, edit.text())
            if result:
                edit.setText(result)

        browse.clicked.connect(choose)
        row = QHBoxLayout()
        row.setSpacing(Style.small)
        row.addWidget(edit)
        row.addWidget(browse)
        form.addRow(label, row)
        return edit

    def button(
        self, form: QFormLayout, label: str, fn: Callable[[], None]
    ) -> QPushButton:
        button = QPushButton(label)
        button.setMinimumHeight(Style.touch)
        button.setAutoDefault(False)
        button.clicked.connect(fn)
        form.addRow("", button)
        return button

    def details(self, form: QFormLayout) -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(label)
        label.hide()
        return label

    def detail_text(self, name: str, uri: str, digest: str) -> str:
        return f"{name}  ·  {uri}\nSHA-256  {digest[:32]} {digest[32:]}"

    def generate_request(self) -> None:
        name, uri, account = (
            self.name.text().strip(),
            self.uri.text().strip(),
            self.account.text().strip(),
        )
        self.start(
            "request", lambda: enrollment.workstation_request(name, uri, account)
        )

    @Slot()
    def clear_package(self) -> None:
        self.package = None
        self.install_button.setEnabled(False)
        self.package_info.hide()

    def paste_package(self) -> None:
        self.clear_package()
        try:
            package = enrollment.parse_package(
                QApplication.clipboard().text(), self.pin.text()
            )
            name, uri = enrollment.identity(package.leaf)
            if self.uri.text().strip() and (
                self.name.text().strip(),
                self.uri.text().strip(),
            ) != (name, uri):
                raise ValueError("The returned package is for a different device.")
            self.name.setText(name)
            self.uri.setText(uri)
            self.package_info.setText(
                self.detail_text(
                    name,
                    uri,
                    enrollment.fingerprint(package.leaf),
                )
            )
        except Exception as exc:
            self.show_error(exc)
            return
        self.package = package
        self.package_info.show()
        self.install_button.setEnabled(True)
        self.status.setText(
            self.caption(
                "Package verified against the approved root.",
                "证书包已通过指定根证书验证。",
                "Paket mit dem bestätigten Stammzertifikat geprüft.",
            )
        )

    def install_package(self) -> None:
        if self.package:
            package, pin, account = (
                self.package,
                self.pin.text(),
                self.account.text().strip(),
            )
            self.start("install", lambda: enrollment.install(package, pin, account))

    def paste_request(self) -> None:
        self.request = None
        self.confirm.setChecked(False)
        self.confirm.setEnabled(False)
        self.request_info.hide()
        try:
            req = enrollment.parse_request(QApplication.clipboard().text())
        except Exception as exc:
            self.show_error(exc)
            return
        self.request = req
        self.request_info.setText(self.detail_text(req.name, req.uri, req.pin))
        self.request_info.show()
        self.confirm.setEnabled(True)
        self.status.setText(
            self.caption(
                "Confirm these details with the workstation before issuing.",
                "签发前请与工作站核对上述信息。",
                "Diese Angaben vor der Ausstellung mit dem Arbeitsplatz abgleichen.",
            )
        )

    def issue_package(self) -> None:
        if self.request and self.confirm.isChecked():
            req, ca, root, exe = (
                self.request,
                Path(self.ca.text()),
                Path(self.root.text()),
                self.openssl.text(),
            )
            self.start("issue", lambda: enrollment.issue(req, ca, root, exe))

    def start(self, kind: str, job: Callable[[], object]) -> None:
        if self.busy:
            return
        self.busy = True
        self.tabs.setEnabled(False)
        self.status.setText(self.caption("Working…", "正在处理…", "Vorgang läuft…"))
        self.delivery.watch(kind, self.worker.submit(job))

    def show_error(self, error: object) -> None:
        detail = str(error) if isinstance(error, (ValueError, OSError)) else ""
        self.status.setText(
            self.caption(
                "Enrollment could not complete.",
                "无法完成证书注册。",
                "Registrierung nicht abgeschlossen.",
            )
            + " "
            + detail
        )

    @Slot(str, object, object)
    def completed(self, kind: str, value: object, error: object) -> None:
        self.busy = False
        self.tabs.setEnabled(True)
        if error:
            self.show_error(error)
            return
        tr = self.caption
        if isinstance(value, enrollment.DeviceRequest):
            QApplication.clipboard().setText(value.pem)
            self.status.setText(
                tr(
                    "Request copied. Send it to the issuer and confirm this SHA-256 independently.",
                    "申请已复制。请交给签发方，并独立核对以下 SHA-256。",
                    "Antrag kopiert. An den Aussteller senden und SHA-256 unabhängig bestätigen.",
                )
                + "\n"
                + value.pin
            )
            for key, val in (
                ("name", value.name),
                ("uri", value.uri),
                ("account", self.account.text()),
            ):
                self.settings.setValue(key, val)
        elif isinstance(value, enrollment.Package):
            QApplication.clipboard().setText(value.pem)
            self.confirm.setChecked(False)
            self.status.setText(
                tr(
                    "Public package copied. Return it to the workstation. Back up the CA after a new issuance.",
                    "公钥证书包已复制。请交回申请工作站。签发新证书后请备份 CA。",
                    "Öffentliches Paket kopiert. An den Arbeitsplatz senden. Nach einer Neuausstellung die CA sichern.",
                )
            )
            for key, edit in (
                ("ca", self.ca),
                ("root", self.root),
                ("openssl", self.openssl),
            ):
                self.settings.setValue(key, edit.text())
        elif kind == "install":
            self.settings.setValue("root_pin", self.pin.text())
            self.settings.setValue("account", self.account.text())
            self.status.setText(
                tr(
                    "PDF signing is enabled. Export a Records PDF under the runtime account to verify it.",
                    "PDF 签名已启用。请使用运行账户导出记录 PDF 进行验证。",
                    "PDF-Signatur aktiviert. Einen Bericht mit dem Laufzeitkonto exportieren und prüfen.",
                )
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            event.ignore()
            return
        self.delivery.detach()
        super().closeEvent(event)

    def reject(self) -> None:
        if not self.busy:
            super().reject()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    system = QLocale.system().name().split("_")[0]
    parser.add_argument(
        "--language",
        choices=("en", "zh", "de"),
        default=system if system in ("en", "zh", "de") else "en",
    )
    args = parser.parse_args(argv)
    app = QApplication(sys.argv[:1])
    with ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="ReportEnrollment"
    ) as worker:
        window = Manager(
            worker,
            QSettings("CapsuleVision", "ReportCertificateManager"),
            args.language,
        )
        window.show()
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
