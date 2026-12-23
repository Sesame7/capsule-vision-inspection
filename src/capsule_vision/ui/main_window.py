"""Localized production shell; application snapshots are authoritative."""

from collections.abc import Callable
from math import ceil
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEvent,
    QEventLoop,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QFont,
    QFontMetricsF,
    QIcon,
    QKeySequence,
    QMouseEvent,
    QPaintEvent,
    QPalette,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.application import (
    ApplicationError,
    ApplicationState,
    ModelPreparationSnapshot,
    PreparedConfiguration,
    ProductionApplicationSnapshot,
)
from capsule_vision.application.alarm_report import AlarmReportRequest
from capsule_vision.application.audit_report import AuditReportRequest
from capsule_vision.application.basler import CameraFailureEvidence
from capsule_vision.application.basler_connection import (
    ConnectionFailure,
    ConnectionState,
    SourceConnectionSnapshot,
)
from capsule_vision.application.editing import RecipeEditorSession
from capsule_vision.application.folder_replay import FolderSourceError
from capsule_vision.application.identity_models import Role
from capsule_vision.application.production_application import (
    SourceProductionApplication,
)
from capsule_vision.application.report_scope import ReportRequest
from capsule_vision.application.source_control import SourceControlState
from capsule_vision.communication.reporting import ReportingSnapshot, ReportOutcome
from capsule_vision.display import DisplayFrame, DisplaySnapshot
from capsule_vision.inspection import CameraId
from capsule_vision.inspection.production import (
    FindingSource,
    InspectionLayout,
    TechnicalStatus,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language, is_language
from capsule_vision.web.runtime import WebRuntime, WebState

from .alarm_page import AlarmPage
from .audit_page import AuditPage
from .batch_dialog import BatchDialog
from .batches_page import BatchesPage
from .camera_card import CameraCard
from .communication_page import CommunicationPage
from .direction import LTR, release_window_direction, technical_run
from .editing import EditingCoordinator
from .history_page import HistoryPage
from .identity_controls import IdentityControls
from .ng_capsules_page import NgCapsulesPage
from .permissions import failure_key, permits
from .production_bridge import QtProductionBridge
from .production_presentation import (
    Indicator,
    StartInteractionBlocker,
    controls,
    grid_columns,
    production_actions,
    start_hint,
)
from .production_recipes import ProductionRecipes
from .recipe_page import RecipePage
from .records_export import RecordsExport
from .records_filters import RecordsFilters
from .records_tabs import RecordsTabs
from .reporting_panel import reporting_detail
from .shell import PAGES, NavigationBar, StatusBar
from .style import (
    Style,
    Theme,
    apply_theme,
    camera_icon,
    indicator_icon,
    production_icon,
    set_status_tooltip,
    set_window_language,
    shell_icon,
    theme_colors,
)
from .vision_page import VisionPage

if TYPE_CHECKING:
    from capsule_vision.application.startup import StartupIssue

_START_WAIT_HINTS = (
    "preparing",
    "process_applying",
    "identity_working",
    "batch_pending",
    "source_connecting",
    "source_disconnecting",
)


def _camera_failure_text(
    failure: ConnectionFailure, language: Language, detail: str
) -> tuple[str, str]:
    captions = {
        "missing": "source_not_discovered",
        "duplicate": "source_multiple_matches",
        "inaccessible": "source_control_unavailable",
        "initialization": "source_init_failed",
    }
    reasons = {item.reason for item in failure.cameras}
    caption = text("source_connection_error", language)
    details: list[str] = []
    if failure.cameras:
        ids = ", ".join(str(item.camera_id) for item in failure.cameras)
        observed = " / ".join(
            text(key, language) for reason, key in captions.items() if reason in reasons
        )
        caption = f"{technical_run(ids, language)} · {observed}"
    for item in failure.cameras:
        row = (
            f"{technical_run(str(item.camera_id), language)} · {text('source_serial', language)} "
            f"{technical_run(item.serial, language)}"
        )
        if len(reasons) > 1:
            row += f" · {text(captions[item.reason], language)}"
        details.append(row)
    if reasons & {"missing", "duplicate"}:
        details.append(text("source_check_serials", language))
    if not reasons or reasons & {"inaccessible", "initialization"}:
        details.append(text("source_check_control", language))
    details.append(f"{failure.exception_type}: {failure.message}")
    details.extend(
        line for line in detail.splitlines() if line != failure.exception_type
    )
    return caption, "\n".join(details)


class _MetricGroup(QWidget):
    """Expose the value's current explanation on a tap anywhere in its tile."""

    def __init__(self) -> None:
        super().__init__()
        self.value = QLabel("0")

    @Slot()
    def show_help(self) -> None:
        QToolTip.showText(
            self.mapToGlobal(self.rect().center()),
            self.value.toolTip(),
            self,
            self.rect(),
        )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.show_help()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PlayerButton(QPushButton):
    """The existing native action button, with a fixed icon-above-caption drawing."""

    def content_rects(self) -> tuple[QRect, QRect]:
        # Leave room for the native focus border in either focus state. Content
        # stays stationary instead of following stylesheet focus-padding changes.
        # A four-pixel inset leaves 28 px for tall scripts such as Burmese.
        area = self.rect().adjusted(10, 4, -10, -4)
        icon = QRect(QPoint(), self.iconSize())
        icon.moveTop(area.top())
        icon.moveCenter(QPoint(area.center().x(), icon.center().y()))
        return icon, area.adjusted(0, self.iconSize().height() + 2, 0, 0)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text, option.icon = "", QIcon()
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        icon, caption = self.content_rects()
        painter.drawItemPixmap(
            icon,
            Qt.AlignmentFlag.AlignCenter,
            self.icon().pixmap(
                self.iconSize(),
                self.devicePixelRatioF(),
                QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled,
            ),
        )
        painter.drawItemText(
            caption,
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
            option.palette,
            self.isEnabled(),
            self.text(),
            QPalette.ColorRole.ButtonText,
        )
        painter.end()


class MainWindow(QMainWindow):
    closed = Signal()
    language_changed = Signal(str)

    def __init__(
        self,
        bridge: QtProductionBridge,
        *,
        language: Language = "zh",
        recipe_editor: RecipeEditorSession | None = None,
        layout: InspectionLayout | None = None,
        startup_notices: tuple[StartupIssue, ...] = (),
    ) -> None:
        super().__init__()
        snapshot = bridge.snapshot
        prepared = (
            snapshot.active_prepared
            if snapshot.state is ApplicationState.RUNNING
            else snapshot.candidate_prepared
        )
        if prepared is not None:
            layout = prepared.configuration.layout
        if (
            len(bridge.frames.cameras) not in (5, 6)
            and not (
                not bridge.frames.cameras
                and layout is None
                and snapshot.state is ApplicationState.UNCONFIGURED
            )
        ) or (layout is not None and layout.camera_ids != bridge.frames.cameras):
            raise ValueError(
                "Production screen requires five or six consistent camera identities"
            )
        self.bridge = bridge
        bridge.setParent(self)
        self.language: Language = language
        self.theme: Theme = "dark"
        self._service_presentation: tuple[object, ...] | None = None
        self._last_service_issues: tuple[tuple[str, str], ...] = ()
        self._operation_presentation: tuple[object, ...] | None = None
        self._displayed_actions: dict[str, str | None] = {}
        self._startup_notices = startup_notices
        self._recipe_footer_keys: frozenset[str] = frozenset()
        self._event_text = ""
        self.snapshot = snapshot
        self._frames: dict[CameraId, DisplayFrame] = {}
        self._columns = 0
        self._command_issues: dict[str, tuple[str, str | None]] = {}
        self._preferences_detail = ""
        self._source_issue: tuple[str | None, str] | None = None
        self._camera_failure: ConnectionFailure | None = None
        self._closing = False
        self._presenting_identity = False
        self.setMinimumSize(*Style.minimum)
        self.setWindowTitle("Capsule Vision Inspection")
        font = QFont()
        font.setFamilies(Style.font_families)
        self.setFont(font)
        apply_theme(self, self.theme)
        shell = QWidget()
        shell.setObjectName("shell")
        self.setCentralWidget(shell)
        root = QVBoxLayout(shell)
        root.setContentsMargins(Style.space, Style.space, Style.space, Style.space)
        root.setSpacing(Style.space)
        self.navbar = NavigationBar()
        self.navigation = self.navbar.buttons
        self.language_selector = self.navbar.language
        self.theme_button = self.navbar.theme
        self.navbar.page_selected.connect(self.navigate)
        self.navbar.language_selected.connect(self._select_language)
        self.navbar.theme_requested.connect(self._switch_theme)
        root.addWidget(self.navbar)
        self.identity_controls = IdentityControls(
            self.navbar, bridge.application.identity, self
        )
        bridge.timer.timeout.connect(self.identity_controls.refresh)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        production = QWidget()
        production.setObjectName("page_production")
        page = QVBoxLayout(production)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(Style.space)
        self.pages.addWidget(production)
        summary = self.summary = QFrame()
        summary.setObjectName("summary")
        summary_layout = self.summary_layout = QVBoxLayout(summary)
        summary_layout.setContentsMargins(
            Style.space, Style.small, Style.space, Style.small
        )
        summary_layout.setSpacing(Style.small)
        # Batch and player have physical anchors. Their equal-stretch columns
        # center the Recipe when there is room and yield to the wider side.
        player_header = QWidget()
        player_header.setLayoutDirection(LTR)
        header = self.summary_header = QGridLayout(player_header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setHorizontalSpacing(Style.space)
        header.setColumnStretch(0, 1)
        header.setColumnStretch(2, 1)
        self.identity_group = QWidget()
        identity_row = QVBoxLayout(self.identity_group)
        identity_row.setContentsMargins(0, 0, 0, 0)
        identity_row.setSpacing(2)
        self.identity_group.setMinimumHeight(60)
        header.addWidget(self.identity_group, 0, 1, Qt.AlignmentFlag.AlignHCenter)
        self.state_label = QLabel()
        self.state_label.setObjectName("productionState")
        self.state_label.setStyleSheet("font-weight: 600;")
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.identity_heading = QWidget()
        heading_row = QHBoxLayout(self.identity_heading)
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(Style.small)
        heading_row.addWidget(self.state_label)
        self.identity_label = QLabel()
        self.identity_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.identity_label.setTextFormat(Qt.TextFormat.PlainText)
        self.identity_label.setProperty("role", "secondary")
        heading_row.addWidget(self.identity_label, 1)
        identity_row.addWidget(self.identity_heading)
        self.batch_group = QFrame()
        self.batch_group.setObjectName("batchBadge")
        batch_row = QHBoxLayout(self.batch_group)
        batch_row.setContentsMargins(10, 4, 6, 4)
        batch_row.setSpacing(Style.small)
        header.addWidget(
            self.batch_group,
            0,
            0,
            Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignLeft,
        )
        self.batch_icon = QLabel()
        self.batch_icon.setFixedSize(Style.icon, Style.icon)
        batch_row.addWidget(self.batch_icon)
        batch_text = QVBoxLayout()
        batch_text.setSpacing(2)
        batch_text.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.batch_caption = QLabel()
        self.batch_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.batch_caption.setProperty("role", "secondary")
        self.batch_caption.setStyleSheet("font-size: 13px;")
        self.batch_caption.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        batch_text.addWidget(self.batch_caption)
        self.batch_label = QLabel()
        self.batch_label.setTextFormat(Qt.TextFormat.PlainText)
        self.batch_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.batch_label.setStyleSheet("font-size: 18px; font-weight: 600;")
        batch_text.addWidget(self.batch_label)
        batch_row.addLayout(batch_text, 1)
        batch = QPushButton()
        batch.setObjectName("productionBatch")
        batch.setFixedSize(Style.touch, Style.touch)
        batch.setIconSize(QSize(Style.icon, Style.icon))
        batch.clicked.connect(self._batch_dialog)
        batch_row.addWidget(batch)
        self.buttons = {"batch": batch}
        self.operation_group = QWidget()
        self.operation_group.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        operations = QHBoxLayout(self.operation_group)
        operations.setContentsMargins(0, 0, 0, 0)
        operations.setSpacing(Style.small)
        self.context_control = QStackedWidget()
        self.context_control.setFixedSize(Style.touch, 48)
        self.context_control.addWidget(QWidget())
        operations.addWidget(self.context_control)
        self._operation_buttons = QButtonGroup(self)
        self._operation_buttons.idClicked.connect(self._operate)
        for index, key in enumerate(("operation", "pause", "stop", "secondary")):
            button = QPushButton() if key == "secondary" else PlayerButton()
            button.setIconSize(QSize(Style.icon, Style.icon))
            self._operation_buttons.addButton(button, index)
            self.buttons[key] = button
            if key == "secondary":
                button.setProperty("iconAlignment", "leading")
                button.setFixedSize(Style.touch, 48)
                self.context_control.addWidget(button)
            else:
                assert isinstance(button, PlayerButton)
                button.setProperty("iconAlignment", "top")
                button.setFixedHeight(60)
                button.setObjectName(
                    "start" if key == "operation" else "productionAction"
                )
                operations.addWidget(button)
        header.addWidget(self.operation_group, 0, 2, Qt.AlignmentFlag.AlignRight)
        summary_layout.addWidget(player_header)
        metrics = self.metrics_frame = QFrame()
        metrics.setObjectName("productionMetrics")
        # Width follows the page; the current grid must not force a wider window
        # before it can wrap in response to fonts, translation or resize.
        metrics.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        metric_row = self.metric_row = QGridLayout(metrics)
        metric_row.setContentsMargins(12, 8, 12, 8)
        metric_row.setSpacing(12)
        self._metric_columns = 0
        self._metric_groups: list[QWidget] = []
        self.metrics: dict[str, tuple[QLabel, QLabel]] = {}
        self.metric_icons: dict[str, QLabel] = {}
        for column, key in enumerate(
            ("cycles", "channel_ok", "channel_ng", "channel_empty", "processing")
        ):
            group = _MetricGroup()
            self._metric_groups.append(group)
            if key == "channel_ok":
                QShortcut(QKeySequence(Qt.Key.Key_F1), metrics).activated.connect(
                    group.show_help
                )
            row = QHBoxLayout(group)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(12)
            icon = self.metric_icons[key] = QLabel()
            icon.setFixedSize(28, 28)
            row.addWidget(icon)
            labels = QVBoxLayout()
            labels.setSpacing(2)
            caption = QLabel()
            caption.setProperty("role", "secondary")
            caption.setStyleSheet("font-size: 13px;")
            value = group.value
            value.setLayoutDirection(LTR)
            value.setStyleSheet("font-size: 24px; font-weight: 600;")
            labels.addWidget(caption)
            labels.addWidget(value)
            row.addLayout(labels, 1)
            metric_row.addWidget(group, 0, column)
            self.metrics[key] = (value, caption)
        summary_layout.addWidget(metrics)
        page.addWidget(summary)
        workspace = QWidget()
        workspace.setLayoutDirection(LTR)
        self.grid = QGridLayout(workspace)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(Style.space)
        self.cards: tuple[CameraCard, ...] = (
            tuple(CameraCard(camera) for camera in layout.cameras) if layout else ()
        )
        self.configuration_placeholder = QLabel()
        self.configuration_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.configuration_placeholder.setWordWrap(True)
        if not self.cards:
            self.grid.addWidget(self.configuration_placeholder, 0, 0, 1, 3)
        else:
            self.configuration_placeholder.hide()
        page.addWidget(workspace, 1)
        self.editing = EditingCoordinator(bridge, recipe_editor, parent=self)
        self.vision_workspace: VisionPage | None = None
        self.vision_page = QWidget()
        self._vision_layout = QVBoxLayout(self.vision_page)
        self._vision_layout.setContentsMargins(0, 0, 0, 0)
        self.recipe_page = RecipePage(
            bridge,
            self.editing,
            startup_feedback=lambda language: self._startup_feedback(
                language,
                exclude="startup_communication",
                omit_captions=self._recipe_footer_keys,
            ),
        )
        self.production_recipes = ProductionRecipes(self.editing)
        identity_row.addWidget(
            self.production_recipes, 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.production_recipes.feedback_changed.connect(self._render)
        self.editing.applied.connect(self._recipe_applied)
        self.editing.work_changed.connect(self._vision_work_changed)
        self.editing.changed.connect(self._refresh_vision)
        self.editing.changed.connect(self._render)
        bridge.snapshot_changed.connect(self._reconcile_vision)
        bridge.source_connection_changed.connect(self._reconcile_vision)
        bridge.model_preparation_changed.connect(self._refresh_vision)
        bridge.frames_changed.connect(self._refresh_vision)
        self.communication = CommunicationPage(application=bridge.application)
        self.recipe_page.bind_process_reader(self.communication.read_process_parameters)
        self.communication.preferences_validated.connect(self._communication_validated)
        self.identity_controls.session_changed.connect(self._session_changed)
        self.history = HistoryPage(bridge.application.history, bridge.application)
        self.ng_capsules = NgCapsulesPage(bridge.application.history)
        self.batches_page = BatchesPage(bridge.application)
        self.records_export = RecordsExport(bridge.application)
        self.records_export.feedback_changed.connect(self._render)
        self.audit_page = AuditPage(
            bridge.application.identity, bridge.application.history
        )
        self.alarm_page = AlarmPage(bridge.application)
        self.history.timer.timeout.connect(self.alarm_page.refresh_status)
        self.history.timer.timeout.connect(self.audit_page.refresh_status)
        self.history_tabs = RecordsTabs(
            (
                ("batches", self.batches_page),
                ("ng_capsules", self.ng_capsules),
                ("cycles", self.history),
                ("audit", self.audit_page),
                ("alarms", self.alarm_page),
            )
        )
        # QTabWidget reserves its corner from sizeHint(). A bare button's
        # language-specific hint can be smaller than its fixed touch area.
        report_corner = QWidget()
        report_layout = QHBoxLayout(report_corner)
        report_layout.setContentsMargins(0, 0, 0, 0)
        report_layout.addWidget(self.records_export)
        self.history_tabs.setCornerWidget(report_corner, Qt.Corner.TopRightCorner)
        self.records_export.show()
        self.history_tabs.currentChanged.connect(self._history_tab_changed)
        self.records_filters = RecordsFilters(
            bridge.application.history, bridge.application.identity
        )
        self.records_filters.changed.connect(self._records_filter_changed)
        self.ng_capsules.selection_changed.connect(self._report_context)
        self.batches_page.selection_changed.connect(self._report_context)
        self.audit_page.accounts.changed.connect(self._report_context)
        self.alarm_page.kind.activated.connect(self._report_context)
        self.batches_page.filter_bar.insertWidget(0, self.records_filters)
        self._history_access()
        if self.communication.reporting_panel is not None:
            self.communication.reporting_panel.update_state(self.snapshot.state)
        for name in PAGES[1:]:
            if name == "page_recipe":
                self.pages.addWidget(self.recipe_page)
                continue
            if name == "page_vision":
                self.pages.addWidget(self.vision_page)
                continue
            if name == "page_communication":
                self.pages.addWidget(self.communication)
                continue
            if name == "page_history":
                self.pages.addWidget(self.history_tabs)
        self.event_frame = StatusBar()
        self.event_icon = self.event_frame.event_icon
        self.event_label = self.event_frame.event_label
        root.addWidget(self.event_frame)
        self.recipe_page.setup_changed.connect(self._render)
        self.recipe_page.preview_changed.connect(self._render)
        bridge.snapshot_changed.connect(self._snapshot_changed)
        bridge.model_preparation_changed.connect(self._controls_changed)
        bridge.archive_changed.connect(self._controls_changed)
        bridge.control_changed.connect(self._controls_changed)
        bridge.source_connection_changed.connect(self._source_ready_changed)
        bridge.frames_changed.connect(self._frames_changed)
        bridge.presentation_ready.connect(self._render_cards)
        bridge.command_failed.connect(self._command_failed)
        bridge.command_finished.connect(self._command_finished)
        bridge.shutdown_finished.connect(self._shutdown_finished)
        bridge.reporting_changed.connect(self._refresh_status)
        bridge.timer.timeout.connect(self._refresh_status)
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)
        self.navigate(0)
        self.set_language(language)
        self._arrange()
        bridge.refresh()

    @property
    def columns(self) -> int:
        return self._columns

    def _arrange(self) -> None:
        columns = grid_columns(self.width(), self.height())
        if columns == self._columns:
            return
        self._columns = columns
        for card in self.cards:
            self.grid.removeWidget(card)
        for i in range(3):
            self.grid.setRowStretch(
                i, 1 if i < (len(self.cards) + columns - 1) // columns else 0
            )
            self.grid.setColumnStretch(i, 1 if i < columns else 0)
        for index, card in enumerate(self.cards):
            self.grid.addWidget(card, index // columns, index % columns)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._arrange()
        self._arrange_metrics()
        super().resizeEvent(event)

    def _arrange_metrics(self) -> None:
        if not hasattr(self, "_metric_groups"):
            return
        margins = self.metric_row.contentsMargins()
        available = self.metrics_frame.width() - margins.left() - margins.right()
        widths = [group.minimumSizeHint().width() for group in self._metric_groups]
        columns = 1
        for candidate in (5, 3, 2):
            required = sum(max(widths[i::candidate]) for i in range(candidate))
            required += (candidate - 1) * self.metric_row.horizontalSpacing()
            if required <= available:
                columns = candidate
                break
        if columns == self._metric_columns:
            return
        self._metric_columns = columns
        for group in self._metric_groups:
            self.metric_row.removeWidget(group)
        for index in range(5):
            self.metric_row.setColumnStretch(index, int(index < columns))
        for index, group in enumerate(self._metric_groups):
            self.metric_row.addWidget(group, index // columns, index % columns)

    def open_vision(self) -> None:
        session = self.editing.session
        if (
            session is None
            or session.machine_path is None
            or self.editing.closing
            or self.vision_workspace is not None
        ):
            return
        pending = self.editing.pending_roi_input
        cameras = session.machine_editor.camera_ids
        workspace = VisionPage(
            self.editing,
            pending.camera if pending and pending.camera in cameras else cameras[0],
            self.bridge.frames,
            self._vision_closed,
            language=self.language,
            parent=self.vision_page,
            connection=self.bridge.source_connection,
        )
        self.vision_workspace = workspace
        workspace.setup_saved.connect(self._setup_saved)
        workspace.feedback_changed.connect(self._render)
        self._vision_layout.addWidget(workspace, 1)
        workspace.switch_camera()

    def _vision_closed(self) -> None:
        if self.vision_workspace is not None:
            workspace, self.vision_workspace = self.vision_workspace, None
            self._vision_layout.removeWidget(workspace)
            workspace.deleteLater()

    def _session_changed(self) -> None:
        if self._closing or self.bridge.closed:
            return
        self.bridge.refresh()
        self.recipe_page.identity_changed()
        if self.vision_workspace is not None:
            self.vision_workspace.identity_changed()
        self.communication.identity_changed()
        self.records_export.present()
        self._history_access()
        self._render()

    def _history_access(self) -> None:
        self.records_filters.identity_changed()
        self.audit_page.clear()
        self.alarm_page.clear()
        identity = self.bridge.application.identity
        role = identity.snapshot().role if identity else Role.GUEST
        allowed = role >= Role.ENGINEER
        alarms = role >= Role.OPERATOR
        tabs = self.history_tabs
        page = tabs.currentWidget()
        if (page is self.audit_page and not allowed) or (
            page is self.alarm_page and not alarms
        ):
            tabs.setCurrentWidget(self.batches_page)
        tabs.setTabEnabled(tabs.indexOf(self.audit_page), allowed)
        tabs.setTabEnabled(tabs.indexOf(self.alarm_page), alarms)
        if allowed and page is self.audit_page:
            self.audit_page.refresh()
        if alarms and page is self.alarm_page:
            self.alarm_page.refresh()

    def _records_filter_changed(self) -> None:
        scope = self.records_filters.scope
        for _, page in self.history_tabs.entries:
            page.scope = scope
        self._history_tab_changed(self.history_tabs.currentIndex())

    def _history_tab_changed(self, index: int) -> None:
        _, page = self.history_tabs.entries[index]
        self.history_tabs.place_filters(page, self.records_filters)
        page.refresh()
        self._report_context()

    def _report_context(self) -> None:
        page = self.history_tabs.currentWidget()
        action = self.records_export
        action.setVisible(page is not self.history)
        action.batch_label = (
            self.records_filters.label if self.records_filters.scope.batch else ""
        )
        action.missing = ("customer_batch", "customer_select_batch")
        if page is self.audit_page:
            action.request = AuditReportRequest(
                self.records_filters.scope, self.audit_page.accounts.selected
            )
        elif page is self.alarm_page:
            action.request = AlarmReportRequest(
                self.records_filters.scope,
                str(self.alarm_page.kind.currentData() or ""),
            )
        elif page is self.batches_page and (batch := self.batches_page.selected_batch):
            action.request = ReportRequest("batch", batch=batch[0])
            action.batch_label = batch[1]
        elif (
            page is self.ng_capsules
            and (row := self.ng_capsules.selected_capsule) is not None
            and not row.filtered
            and row.batch_uuid
        ):
            action.request = ReportRequest("defects", batch=row.batch_uuid)
            action.batch_label = row.batch_label or ""
        else:
            action.request = None
            if page is self.ng_capsules:
                action.missing = (
                    "customer_defects",
                    "records_no_batch"
                    if self.ng_capsules.selected_capsule
                    and not self.ng_capsules.selected_capsule.filtered
                    else "unavailable",
                )
        action.present()

    def _history_language(self) -> None:
        self.records_export.language = self.language
        self.records_export.present()
        self.records_filters.set_language(self.language)
        self.history_tabs.set_language(self.language)
        self.batches_page.set_language(self.language)
        self.ng_capsules.set_language(self.language)
        self.alarm_page.set_language(self.language)
        self.audit_page.set_language(self.language)

    def _vision_work_changed(self) -> None:
        if self.vision_workspace is not None:
            self.vision_workspace.update_observations()

    def _reconcile_vision(self) -> None:
        if self.vision_workspace is not None:
            self.vision_workspace.reconcile()

    def _refresh_vision(self) -> None:
        if self.vision_workspace is not None:
            self.vision_workspace.refresh()

    def leave_vision(self, after: Callable[[], None], *, closing: bool = False) -> None:
        if self.editing.busy:
            self.editing.when_idle(lambda: self.leave_vision(after, closing=closing))
        elif self.vision_workspace is None:
            after()
        else:
            self.vision_workspace.request_back(after, closing=closing)

    def navigate(self, index: int) -> None:
        if self.editing.closing:
            return
        # Keep the actual destination selected while a dirty-draft decision is pending.
        self.navigation[self.pages.currentIndex()].setChecked(True)
        if (
            self.pages.currentWidget() is self.recipe_page
            and index != 1
            and self.recipe_page.preview is not None
        ):
            self.recipe_page.leave_preview(lambda: self.navigate(index))
            return
        if (
            self.pages.currentWidget() is self.vision_page
            and index != 4
            and self.vision_workspace is not None
        ):
            self.leave_vision(lambda: self.navigate(index))
            return
        if index == 4:
            self.open_vision()
        if index == 3:
            if (
                self.pages.currentWidget() is not self.history_tabs
                and self.history_tabs.currentIndex() != 0
            ):
                self.history_tabs.setCurrentIndex(0)
            else:
                self._history_tab_changed(self.history_tabs.currentIndex())
        if index == 0:
            self.production_recipes.reload()
            if self.pages.currentIndex() != 0:
                # Observe any completed cycle before Show converts the cards.
                self.bridge.refresh()
        if index == 2:
            self._command_issues.pop("communication_save", None)
        self.pages.setCurrentIndex(index)
        self.navigation[index].setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh_theme_icons()
        for i, button in enumerate(self.navigation):
            button.setChecked(i == index)
        self._render()

    @Slot(str)
    def _select_language(self, language: str) -> None:
        if is_language(language):
            self.set_language(language)

    @Slot()
    def _switch_theme(self) -> None:
        self.set_theme("light" if self.theme == "dark" else "dark")

    def set_theme(self, theme: Theme) -> None:
        self.theme = theme
        apply_theme(self, theme)
        self.recipe_page.refresh_theme()
        self._refresh_theme_icons()
        self.communication.set_language(self.language)
        self.history.set_language(self.language)
        self._history_language()
        self._render()

    def _refresh_theme_icons(self) -> None:
        self.navbar.present(self.language, self.theme, self.pages.currentIndex())
        self.identity_controls.present(self.language)
        workspace = self.vision_workspace
        if workspace is not None:
            workspace.refresh_theme()
        preview = self.recipe_page.preview
        if preview is not None:
            preview.refresh_theme()
        colors = theme_colors(self)
        for key, icon in self.metric_icons.items():
            state = {
                "channel_ok": Indicator.OK,
                "channel_ng": Indicator.NG,
                "channel_empty": Indicator.EMPTY,
            }.get(key)
            icon.setPixmap(
                (
                    indicator_icon(
                        state,
                        colors.ok
                        if state is Indicator.OK
                        else colors.ng
                        if state is Indicator.NG
                        else colors.secondary,
                    )
                    if state is not None
                    else production_icon(
                        "clock" if key == "processing" else "cycles", colors.secondary
                    )
                ).pixmap(28, 28)
            )

        self.communication.refresh_icons()

    def set_language(self, language: Language) -> None:
        set_window_language(self, language)
        self.language = language
        self.identity_group.setLayoutDirection(self.layoutDirection())
        self.batch_group.setLayoutDirection(self.layoutDirection())
        # Align the painted text to its icon even when the number or caption
        # has a different reading direction from the metrics row.
        metric_alignment = QStyle.visualAlignment(
            self.layoutDirection(),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        for value, caption in self.metrics.values():
            value.setAlignment(metric_alignment)
            caption.setAlignment(metric_alignment)
        self.production_recipes.language = language
        self.production_recipes.refresh_state()
        self.recipe_page.set_language(language)
        if self.vision_workspace is not None:
            self.vision_workspace.set_language(language)
        self.communication.set_language(language)
        self.history.set_language(language)
        self._history_language()
        self._refresh_theme_icons()
        self.buttons["batch"].setToolTip(text("batch", language))
        self.buttons["batch"].setAccessibleName(text("batch", language))
        self._render()
        self.language_changed.emit(language)

    def _render_metric_captions(self) -> None:
        language = self.language
        pilot = self.snapshot.pilot_counting
        for key, (value, caption) in self.metrics.items():
            full = text(
                {
                    "channel_ok": "production_ok",
                    "channel_ng": "production_ng",
                    "channel_empty": "production_empty",
                }.get(key, key),
                language,
            )
            caption.setText(
                text("pilot_batches" if pilot else "short_cycles", language)
                if key == "cycles"
                else {
                    "channel_ok": "OK",
                    "channel_ng": "NG",
                    "channel_empty": "EMPTY",
                    "processing": text("batch_duration", language) if pilot else "Δt",
                }[key]
            )
            caption.setToolTip(full)
            caption.setAccessibleName(full)
            caption.setAccessibleDescription("")
            if key == "processing":
                value.setToolTip(full)
                value.setAccessibleDescription("")
        if pilot:
            batches = self.metrics["cycles"][1]
            groups_help = text("pilot_batches_help", language)
            batches.setToolTip(groups_help)
            batches.setAccessibleName(text("pilot_batches", language))
            batches.setAccessibleDescription(groups_help)
            duration_value, duration = self.metrics["processing"]
            duration_help = text("batch_duration_help", language)
            for widget in (duration_value, duration):
                widget.setToolTip(duration_help)
                widget.setAccessibleDescription(duration_help)
            duration.setAccessibleName(text("batch_duration", language))
        diagnostic = text("pilot_raw_cycles", language).format(
            count=technical_run(
                f"{self.snapshot.counters.cycles_completed:,}", language
            )
        )
        count_help = (
            f"{text('pilot_batches_help', language)}\n{diagnostic}"
            if pilot
            else text("cycles", language)
        )
        self.metrics["cycles"][0].setToolTip(count_help)
        self.metrics["cycles"][0].setAccessibleDescription(count_help)
        # The effective counting basis follows the snapshot, even during Stop
        # or while an operator edits the settings for a later run.
        basis = text("pilot_channels_help" if pilot else "channel_count_help", language)
        for key in ("channel_ok", "channel_ng", "channel_empty"):
            value, caption = self.metrics[key]
            set_status_tooltip(value, basis)
            value.setAccessibleDescription(basis)
            caption.setAccessibleDescription(basis)
            if pilot:
                caption.setToolTip(basis)

    @Slot(int)
    def _operate(self, index: int) -> None:
        key = ("operation", "pause", "stop", "secondary")[index]
        if self._closing or not self.buttons[key].isEnabled():
            return
        action = self._displayed_actions.get(key)
        current = self.bridge.application.snapshot()
        if (
            action != self._current_actions(current)[key]
            or current.generation != self.snapshot.generation
            or (
                action == "start"
                and (
                    current.start_blocker is not None
                    or self._start_interaction_blocker() is not None
                )
            )
        ):
            # Never reinterpret a stale displayed action as a new Start/session.
            self.bridge.refresh()
            self._render_operations(self.bridge.application.preparation_snapshot())
            return
        if action == "start":
            self.bridge.start()
        elif action == "stop":
            self.bridge.stop()
        elif action == "reset":
            self.bridge.reset()
        elif action == "replay_pause":
            self.bridge.pause_source()
        elif action == "replay_continue":
            self.bridge.resume_source()
        elif action == "replay_step":
            self.bridge.step_source()

    def _actions(self, preparation: ModelPreparationSnapshot) -> dict[str, str | None]:
        replay = self.bridge.control_observation
        return production_actions(
            self.snapshot,
            preparation,
            (replay.state if replay else SourceControlState.STOPPED)
            if self.bridge.controls_enabled
            else None,
        )

    def _current_actions(
        self, snapshot: ProductionApplicationSnapshot
    ) -> dict[str, str | None]:
        replay = self.bridge.control_snapshot()
        return production_actions(
            snapshot,
            self.bridge.application.preparation_snapshot(),
            (replay.state if replay else SourceControlState.STOPPED)
            if self.bridge.controls_enabled
            else None,
        )

    def _start_interaction_blocker(self) -> StartInteractionBlocker | None:
        if self._closing or self.editing.closing:
            return StartInteractionBlocker.CLOSING
        if self.editing.vision_dirty:
            return StartInteractionBlocker.VISION_DRAFT
        return StartInteractionBlocker.EDITING if self.editing.busy else None

    def _render_operations(self, preparation: ModelPreparationSnapshot) -> None:
        actions = self._actions(preparation)
        replay = self.bridge.control_observation
        middle_step = bool(
            self.bridge.controls_enabled
            and replay
            and replay.state in (SourceControlState.PAUSED, SourceControlState.STEPPING)
        )
        app = self.bridge.application
        basler = isinstance(app, SourceProductionApplication) and app.basler_available
        operator = permits(app, Role.OPERATOR)
        interaction = self._start_interaction_blocker()
        can_start = controls(self.snapshot, preparation).start and interaction is None
        guidance = start_hint(
            self.snapshot, self.production_recipes.setup_guidance_key, interaction
        )
        identity = (
            basler,
            operator,
            middle_step,
            self.language,
            self.theme,
            self._closing,
            can_start,
            guidance,
        )
        if (
            identity == self._operation_presentation
            and actions == self._displayed_actions
        ):
            return
        self._operation_presentation = identity
        self._displayed_actions = actions
        self.buttons["pause"].setVisible(not basler)
        for key, action in actions.items():
            button = self.buttons[key]
            enabled = action is not None and not self._closing
            if action == "start":
                enabled = enabled and can_start
            permitted = operator or action in (None, "start", "stop")
            button.setEnabled(bool(enabled and permitted))
            label = text(
                "replay_continue"
                if key == "operation" and action == "replay_continue"
                else {
                    "operation": "replay_start",
                    "pause": "replay_step" if middle_step else "replay_pause",
                    "stop": "production_stop",
                    "secondary": "reset",
                }[key],
                self.language,
            )
            button.setText("" if key == "secondary" else label)
            button.setAccessibleName(label)
            tip = (
                text("permission_operator", self.language)
                if not permitted
                else text(guidance, self.language)
                if key == "operation" and action != "replay_continue" and guidance
                else text("pause_unsupported", self.language)
                if key == "pause" and not self.bridge.controls_enabled
                else text("software_stop", self.language)
                if key == "stop"
                else label
            )
            button.setToolTip(tip)
            button.setAccessibleDescription(tip if tip != label else "")
            kind = {
                "operation": "start",
                "pause": "replay_step" if middle_step else "replay_pause",
                "stop": "stop",
                "secondary": "reset",
            }[key]
            button.setIcon(
                production_icon(
                    kind,
                    "#ffffff" if key == "operation" else theme_colors(self).primary,
                )
            )
            button.ensurePolished()
        # Reserve each source's alternate actions before Start or Pause changes.
        variants = ("replay_start", "production_stop")
        if not basler:
            variants += ("replay_continue", "replay_pause", "replay_step")
        metrics = QFontMetricsF(self.buttons["operation"].font())
        widest_caption = max(
            metrics.horizontalAdvance(text(key, self.language)) for key in variants
        )
        player_width = max(120, ceil(widest_caption) + 20)
        for key in ("operation", "pause", "stop"):
            button = self.buttons[key]
            button.setFixedWidth(player_width)
            button.setText(
                QFontMetricsF(button.font()).elidedText(
                    button.accessibleName(),
                    Qt.TextElideMode.ElideRight,
                    button.width() - 20,
                )
            )
        self.context_control.setCurrentIndex(1 if actions["secondary"] else 0)
        # The header measures this group before the next Qt layout event.
        # Refresh its fixed-width hint when a translated action is wider.
        self.operation_group.updateGeometry()

    @Slot(object)
    def _source_ready_changed(self, source: object) -> None:
        failure = (
            source.failure if isinstance(source, SourceConnectionSnapshot) else None
        )
        changed = failure != self._camera_failure
        self._camera_failure = failure
        if (
            changed
            and failure is None
            and self._command_issues.get("start", ("", None))[0] == "source_fault"
        ):
            self._command_issues.pop("start")
        if changed or self.snapshot.state is ApplicationState.STARTING:
            self._render()

    @Slot(object)
    def _controls_changed(self, _snapshot: object) -> None:
        self._render()

    @Slot(object)
    def _recipe_applied(self, prepared: object) -> None:
        if not isinstance(prepared, PreparedConfiguration):
            return
        # Preparation verifies the selected dependency chain. Other catalog
        # entries, acquisition and independent settings have their own evidence.
        self._resolve_startup_notices(
            "camera_setup",
            "startup_machine",
            "startup_sources",
            "startup_models",
            "startup_recipes",
            "startup_recipe_identity",
            "startup_artifact",
            "startup_configuration",
            blocking_only=True,
        )
        self._render()

    def _startup_feedback(
        self,
        language: Language,
        *,
        exclude: str | None = None,
        omit_captions: frozenset[str] = frozenset(),
    ) -> tuple[str, str]:
        notices = [notice for notice in self._startup_notices if notice.key != exclude]
        keys = dict.fromkeys(
            notice.key for notice in notices if notice.key not in omit_captions
        )
        return (
            " · ".join(text(key, language) for key in keys),
            "\n".join(notice.detail for notice in notices),
        )

    def _resolve_startup_notices(self, *keys: str, blocking_only: bool = False) -> None:
        unresolved = tuple(
            notice
            for notice in self._startup_notices
            if notice.key not in keys or (blocking_only and not notice.blocking)
        )
        if unresolved != self._startup_notices:
            self._startup_notices = unresolved
            self.recipe_page.refresh_state()

    @Slot()
    def _communication_validated(self) -> None:
        self._command_issues.pop("communication_save", None)
        self._resolve_startup_notices("startup_communication")
        self._render()

    @Slot(bool, bool)
    def _setup_saved(self, machine: bool, sources: bool) -> None:
        cleared: set[str] = {"startup_machine"} if machine else set()
        if sources:
            cleared.add("startup_sources")
        session = self.editing.session
        if session is not None:
            self.bridge.application.observe_saved_vision(
                session.machine_editor.saved_definition if machine else None,
                session.camera_sources.saved
                if sources and session.camera_sources is not None
                else None,
                machine_known=machine,
                sources_known=sources,
            )
            self.bridge.refresh()
        if (
            (machine or sources)
            and session is not None
            and session.machine_editor.persisted
            and session.camera_sources is not None
            and session.camera_sources.persisted
        ):
            cleared.add("camera_setup")
        self._resolve_startup_notices(*cleared)
        self._render()

    @Slot()
    def _batch_dialog(self) -> None:
        revision = self.bridge.application.session_revision
        selection = self.bridge.application.snapshot()
        if (
            self._closing
            or not permits(self.bridge.application, Role.OPERATOR)
            or selection.state is not ApplicationState.READY
            or selection.batch_pending
        ):
            return
        dialog = BatchDialog(selection, self.language, self, self.bridge.application)
        try:
            if dialog.exec():
                if dialog.action == "clear":
                    self.bridge.clear_statistics(revision, selection.generation)
                elif dialog.action == "end":
                    self.bridge.end_batch(revision, selection.batch_uuid)
                else:
                    self.bridge.start_batch(
                        dialog.label.text(),
                        revision,
                        expected=dialog.expected,
                        information=dialog.information,
                    )
        finally:
            dialog.deleteLater()

    @Slot(object)
    def _snapshot_changed(self, snapshot: object) -> None:
        if isinstance(snapshot, ProductionApplicationSnapshot):
            recovered = (
                (
                    self.snapshot.state is ApplicationState.FAULT
                    or self.snapshot.candidate_requires_preparation
                    and not snapshot.candidate_requires_preparation
                )
                and snapshot.state
                in (ApplicationState.READY, ApplicationState.UNCONFIGURED)
                and snapshot.last_issue is None
                and not snapshot.runtime_owned
            )
            started = (
                snapshot.state is ApplicationState.RUNNING
                and self.snapshot.state is not ApplicationState.RUNNING
            )
            if started or recovered:
                self._command_issues.pop("start", None)
            reset = recovered and self.snapshot.state is ApplicationState.FAULT
            if reset:
                self.bridge.clear_recovered_player_feedback()
                for command in (
                    "close",
                    "stop",
                    "reset",
                    "source_pause",
                    "source_resume",
                    "source_step",
                ):
                    self._command_issues.pop(command, None)
            if started or reset:
                self._source_issue = None
                self._command_issues.pop("source_step", None)
            if started:
                self._resolve_startup_notices("startup_source_unavailable")
            self.snapshot = snapshot
            panel = self.communication.reporting_panel
            if panel is not None and panel.state is not snapshot.state:
                panel.update_state(snapshot.state)
            self._render()

    @Slot(object)
    def _frames_changed(self, frames: object) -> None:
        if isinstance(frames, DisplaySnapshot):
            self._frames = {frame.frame_id.camera_id: frame for frame in frames.frames}
            self._render_cards()

    @Slot(str, object)
    def _command_failed(self, command: str, error: object) -> None:
        source_error = error if command == "folder_source" else None
        if command in ("start", "source_step") and isinstance(error, BaseException):
            cause: BaseException | None = error
            for _ in range(8):  # Existing lifecycle wrapping preserves source causes.
                if isinstance(cause, FolderSourceError):
                    source_error = cause
                    break
                if cause is None:
                    break
                cause = cause.__cause__
        if source_error is not None:
            description = str(source_error)
            camera = next(
                (
                    str(c)
                    for c in self.bridge.frames.cameras
                    if description.startswith((f"{c}:", f"{c} / "))
                ),
                None,
            )
            # Keep factual camera/type only, not paths, raw errors or exception objects.
            self._source_issue = (camera, type(source_error).__name__)
        if command == "close" and not self.bridge.closing:
            self._closing = False
            self.identity_controls.resume()
            self.editing.resume()
            if not self.bridge.closed:
                self.communication.resume()
                self.records_export.resume()
        if command != "folder_source":
            # Retain one sanitized outcome per command so independent failures survive.
            key = failure_key(error, command, "permission_operator")
            diagnostic = (
                type(error).__name__ if isinstance(error, BaseException) else None
            )
            if (
                command in ("start", "source_step")
                and isinstance(error, ApplicationError)
                and (cause := error.__cause__) is not None
            ):
                # A first replay Step can also complete with the Start owner's failure.
                # A later admission rejection must keep its own evidence.
                issue = self.bridge.application.snapshot().last_issue
                if CameraFailureEvidence.from_error(cause) is not None and (
                    issue is None or issue.code != "camera_connection"
                ):
                    # Delivery can follow a successful reconnect.
                    self._render()
                    return
                if (
                    issue
                    and issue.stage == "startup"
                    and (issue.exception_type, issue.message)
                    == (type(cause).__name__, str(cause))
                ):
                    key = (
                        "source_fault"
                        if issue.code == "camera_connection"
                        else "source_error"
                        if source_error is not None
                        else "startup_error"
                    )
                    diagnostic = "\n".join(
                        dict.fromkeys((issue.exception_type, type(error).__name__))
                    )
            self._command_issues.pop(command, None)
            self._command_issues[command] = (key, diagnostic)
        if command == "preferences":
            self._preferences_detail = str(error)
        self._render()

    @Slot(str)
    def _command_finished(self, command: str) -> None:
        if command == "start":
            self._source_issue = None
        self._command_issues.pop(command, None)
        if command == "preferences":
            self._preferences_detail = ""
            self._resolve_startup_notices("startup_language", "startup_preferences")
        self._render()

    def _render_cards(self) -> None:
        if self.bridge.refreshing:
            return  # Snapshot and latest pixels are presented together after refresh.
        prepared = (
            self.snapshot.active_prepared
            if self.snapshot.state is ApplicationState.RUNNING
            else self.snapshot.candidate_prepared
        )
        if prepared is not None:
            layouts = prepared.configuration.layout.cameras
            if tuple(card.camera_layout.camera_id for card in self.cards) != tuple(
                camera.camera_id for camera in layouts
            ):
                # The display store invalidates old cameras. Preserve its latest
                # pixels, already delivered in this bridge refresh batch.
                if not self.cards:
                    self.grid.removeWidget(self.configuration_placeholder)
                    self.configuration_placeholder.hide()
                for card in self.cards:
                    self.grid.removeWidget(card)
                    card.hide()
                    card.deleteLater()
                self.cards = tuple(CameraCard(camera) for camera in layouts)
                self._columns = 0
                self._arrange()
                for card in self.cards:
                    card.show()
            for card, camera in zip(self.cards, layouts, strict=True):
                card.camera_layout = camera
        for card in self.cards:
            card.present(
                self._frames.get(card.camera_layout.camera_id),
                self.snapshot,
                self.language,
            )

    def _render(self) -> None:
        self.batches_page.refresh_state(self.snapshot)
        self.production_recipes.refresh_state()
        colors = theme_colors(self)
        self.navbar.present(self.language, self.theme, self.pages.currentIndex())
        snapshot, language = self.snapshot, self.language
        session = self.editing.session
        sources = session.camera_sources if session else None
        folder_controls = self.bridge.controls_enabled and (
            sources is None
            or (session is not None and session.cli_sources)
            or sources.saved.mode == "folder"
        )
        self.configuration_placeholder.setText(
            text(self.production_recipes.setup_guidance_key, language)
        )
        preparation = self.bridge.application.preparation_snapshot()
        availability = controls(snapshot, preparation)
        self._render_operations(preparation)
        operator = permits(self.bridge.application, Role.OPERATOR)
        self.buttons["batch"].setEnabled(
            operator
            and availability.batch
            and not snapshot.batch_pending
            and not self._closing
        )
        self.buttons["batch"].setToolTip(
            text("batch" if operator else "permission_operator", language)
        )
        state = "closing" if self._closing else snapshot.state.name
        if state == "READY" and snapshot.candidate_requires_preparation:
            state = "report_stopped"
        if (
            not self._closing
            and snapshot.state is ApplicationState.STARTING
            and self.bridge.source_connection is not None
            and self.bridge.source_connection.source_snapshot().state
            is ConnectionState.CONNECTING
        ):
            state = "source_connecting"
        if (
            not self._closing
            and snapshot.state is ApplicationState.RUNNING
            and self.bridge.control_observation is not None
        ):
            state = {
                SourceControlState.PAUSED: "replay_paused"
                if folder_controls
                else "source_paused",
                SourceControlState.PAUSING: "source_pausing",
                SourceControlState.STEPPING: "source_stepping",
                SourceControlState.RESUMING: "source_resuming",
            }.get(self.bridge.control_observation.state, state)
        self.state_label.setText(
            text(
                f"state_{state}"
                if state
                in (
                    "STARTING",
                    "RUNNING",
                    "replay_paused",
                    "source_paused",
                    "source_pausing",
                    "source_stepping",
                    "source_resuming",
                    "STOPPING",
                    "FAULT",
                    "closing",
                )
                else state,
                language,
            )
        )
        color = {
            "READY": colors.secondary,
            "STARTING": colors.accent,
            "source_connecting": colors.accent,
            "RUNNING": colors.ok,
            "replay_paused": colors.warning,
            "source_paused": colors.warning,
            "source_pausing": colors.warning,
            "source_stepping": colors.accent,
            "source_resuming": colors.accent,
            "STOPPING": colors.warning,
            "FAULT": colors.fault,
        }.get(state, colors.secondary)
        self.state_label.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.state_label.setAccessibleName(text(state, language))
        self._render_identity()
        self._render_metric_captions()
        counts = snapshot.counters
        pilot = snapshot.pilot_counters
        for key, count in (
            (
                "cycles",
                pilot.batches_completed
                if snapshot.pilot_counting
                else counts.cycles_completed,
            ),
            (
                "channel_ok",
                pilot.channel_ok if snapshot.pilot_counting else counts.business_ok,
            ),
            (
                "channel_ng",
                pilot.channel_ng if snapshot.pilot_counting else counts.business_ng,
            ),
            (
                "channel_empty",
                pilot.channel_empty
                if snapshot.pilot_counting
                else counts.business_empty,
            ),
        ):
            self.metrics[key][0].setText(f"{count:,}")
            self.metrics[key][0].setAccessibleName(
                f"{self.metrics[key][1].text()}: {count:,}"
            )
        result = snapshot.latest_production_result
        duration = (
            "--"
            if result is None or result.inspection_started_at is None
            else f"{(result.result_ready_at - result.inspection_started_at) * 1000:.0f} ms"
        )
        if snapshot.pilot_counting:
            duration = (
                "--"
                if snapshot.batch_duration_ms is None
                else f"{snapshot.batch_duration_ms:.0f} ms"
            )
        self.metrics["processing"][0].setText(duration)
        self.metrics["processing"][0].setAccessibleName(
            f"{self.metrics['processing'][1].text()}: {duration}"
        )
        self._arrange_metrics()
        self._refresh_status(refresh_feedback=True)
        self._render_cards()

    def _render_status(self, service_issues: tuple[tuple[str, str], ...]) -> None:
        colors = theme_colors(self)
        snapshot, language = self.snapshot, self.language
        page = self.pages.currentIndex()
        result = snapshot.latest_production_result
        event_key = snapshot.state.name
        if snapshot.batch_uncertain:
            event_key = "batch_uncertain"
        elif snapshot.unbatched_run_uncertain:
            event_key = "run_uncertain"
        if result and result.assessment.technical_status is TechnicalStatus.ERROR:
            event_key = "technical_note"
        issue = snapshot.last_issue
        if issue:
            event_key = "issue_note"
        command = next(
            (
                name
                for name in reversed(self._command_issues)
                if (name != "recipe" or page in (1, 4))
                and (name != "batch" or page == 0)
            ),
            None,
        )
        if command is not None or self._source_issue:
            event_key = "command_error"
        if snapshot.state is ApplicationState.FAULT:
            event_key = "fault_note"
        if self._closing:
            event_key = "close_wait" if "close" in self._command_issues else "closing"
        warning = event_key in {
            "batch_uncertain",
            "run_uncertain",
            "technical_note",
            "issue_note",
            "command_error",
            "close_wait",
        }
        fault = snapshot.state is ApplicationState.FAULT
        detail = ""
        camera_feedback = False
        guidance_key: str | None = None
        if event_key in ("fault_note", "issue_note"):
            key = {
                "startup": "startup_error",
                "runtime": "runtime_error",
                "shutdown": "shutdown_error",
                "model_preparation": "cache_failed",
                "process_application": "process_apply_failed",
                "history": "run_uncertain",
            }.get(issue.stage if issue else "", "operation_error")
            message = text(key, language)
            if issue:
                detail = issue.exception_type
                camera_feedback = issue.code == "camera_connection" and not fault
        elif warning or fault:
            message = self._status_message(
                event_key, text(event_key, language), command
            )
        elif page == 0 and snapshot.state is ApplicationState.UNCONFIGURED:
            guidance_key = "configure_first"
            message = text(guidance_key, language)
        else:
            message = ""
        inline_guidance = ""
        production_feedback = self.production_recipes.feedback if page == 0 else None
        if production_feedback and not (warning or fault or self._closing):
            key, detail = production_feedback
            guidance_key = key
            message = text(key, language)
            warning = key not in ("preparing", "process_applying")
        elif (
            page == 0
            and snapshot.state
            in (ApplicationState.READY, ApplicationState.UNCONFIGURED)
            and not (warning or fault or self._closing)
            and (
                hint := start_hint(
                    snapshot,
                    self.production_recipes.setup_guidance_key,
                    self._start_interaction_blocker(),
                )
            )
            not in (None, "permission_operator")
        ):
            guidance_key = hint
            if (
                hint == "recipe_reprepare_hint"
                and self.production_recipes.shows_reselection_placeholder
            ):
                inline_guidance = text(hint, language)
                message = ""
            else:
                message = text(hint, language)
                warning = hint not in _START_WAIT_HINTS
                camera_feedback = hint == "source_connection_error"
        # The empty camera area already shows this instruction. Leave the
        # footer available for independent file, service or device warnings.
        if (
            not self.cards
            and guidance_key == self.production_recipes.setup_guidance_key
        ):
            inline_guidance = message
            message = ""
            warning = False
        command_issue = (
            self._command_issues[command]
            if command and event_key == "command_error"
            else None
        )
        if command_issue and command_issue[0] in (
            "startup_error",
            "source_error",
            "source_fault",
        ):
            detail = command_issue[1] or ""
            camera_feedback = command_issue[0] == "source_fault"
        if self._source_issue and event_key == "command_error":
            camera, exception_type = self._source_issue
            source_caption = " · ".join(
                filter(None, (camera, text("source_error", language)))
            )
            source_message = f"{source_caption} · {exception_type}"
            if command_issue and command_issue[0] == "source_error":
                detail = "\n".join(
                    dict.fromkeys(
                        (
                            text("startup_error", language),
                            *detail.splitlines(),
                            exception_type,
                        )
                    )
                )
                message = source_caption
            elif command is None or (
                command in ("start", "source_step")
                and self._command_issues[command][0] == command
            ):
                message = source_message
            else:
                detail = "\n".join(filter(None, (detail, source_message)))
        if event_key == "command_error" and command == "preferences":
            detail = "\n".join(filter(None, (detail, self._preferences_detail)))
        # Expected first-run setup stays on Production; genuine saved-file
        # issues remain available alongside the owning page's feedback.
        configuration_message, configuration_issue = self._startup_feedback(
            language,
            exclude="camera_setup" if page != 0 else None,
            omit_captions=frozenset() if self.cards else frozenset({"camera_setup"}),
        )
        footer_keys: frozenset[str] = frozenset()
        if configuration_message and not (warning or fault or self._closing):
            message, detail = configuration_message, configuration_issue
            warning = True
            if page == 1:
                footer_keys = frozenset(
                    notice.key
                    for notice in self._startup_notices
                    if notice.key != "camera_setup"
                )
        if self._recipe_footer_keys != footer_keys:
            self._recipe_footer_keys = footer_keys
            self.recipe_page.refresh_feedback()
        workspace = self.vision_workspace
        vision_feedback = (
            workspace.feedback if workspace is not None and page == 4 else None
        )
        if vision_feedback is not None and not (
            fault
            or self._closing
            or snapshot.last_issue
            or self._source_issue
            or (
                vision_feedback[0] == "source_fault" and warning and not camera_feedback
            )
        ):
            key, detail = vision_feedback
            message, warning = text(key, language), True
            camera_feedback = key == "source_fault"
            if detail == message:
                detail = ""
        archive = self.bridge.archive_snapshot
        archive_caption = text("archive_issue", language)
        archive_issue = archive.last_issue if archive is not None else ""
        if archive_issue and not (warning or fault or self._closing):
            message, detail = archive_caption, archive_issue
            warning = True
        if not (warning or fault or self._closing) and service_issues:
            message, detail = service_issues[0]
            warning = True
        if (
            page == 3
            and self.records_export.feedback
            and not (warning or fault or self._closing)
        ):
            key, detail = self.records_export.feedback
            message = text(key, language)
            warning = key not in ("report_writing", "report_saved", "report_cancelled")
        if self._camera_failure is not None and (
            camera_feedback
            or (
                not (message or warning or fault or self._closing)
                and page in (0, 4)
                and isinstance(self.bridge.application, SourceProductionApplication)
                and self.bridge.application.basler_available
            )
        ):
            message, detail = _camera_failure_text(
                self._camera_failure, language, detail
            )
            warning = True
        self._event_text = message
        reset_help = (
            text("fault_reset_available", language)
            if fault and not self._closing and self.buttons["secondary"].isEnabled()
            else ""
        )
        configuration_detail = ""
        if not self._closing:
            if not configuration_message:
                configuration_detail = configuration_issue
            elif configuration_message != message:
                configuration_detail = "\n".join(
                    (configuration_message, configuration_issue)
                )
        service_details = (
            "\n".join(part for part in issue if part)
            for issue in service_issues
            if issue[0] != message and not self._closing
        )
        archive_detail = (
            f"{archive_caption}\n{archive_issue}"
            if archive_issue and archive_caption != message and not self._closing
            else ""
        )
        description = "\n".join(
            part
            for part in (
                reset_help,
                detail,
                configuration_detail,
                *service_details,
                archive_detail,
            )
            if part
        )
        announcement = message or inline_guidance
        tooltip = "\n".join(part for part in (announcement, description) if part)
        set_status_tooltip(self.event_label, tooltip)
        self.event_label.setAccessibleName(announcement)
        self.event_label.setAccessibleDescription(description)
        self.state_label.setToolTip("")
        self.event_label.setStyleSheet(
            f"color: {colors.fault if fault else colors.warning if warning else colors.secondary};"
        )
        self.event_frame.event_separator.setVisible(bool(message))
        self.event_icon.setVisible(bool(message))
        self.event_icon.setToolTip("")
        self.event_icon.setAccessibleName(message)
        if message:
            in_progress = self._closing or any(
                message == text(hint, language) for hint in _START_WAIT_HINTS
            )
            icon = (
                production_icon("FAULT", colors.fault)
                if fault
                else indicator_icon(Indicator.ERROR, colors.warning)
                if warning
                else production_icon(
                    "STARTING" if in_progress else "unknown", colors.secondary
                )
            )
            self.event_icon.setPixmap(icon.pixmap(Style.icon, Style.icon))
        self._render_status_text()

    def bind_web_runtime(self, runtime: WebRuntime) -> None:
        self.communication.bind_web_runtime(runtime)
        self._refresh_status()

    @Slot()
    def _refresh_status(self, *, refresh_feedback: bool = False) -> None:
        report = self.bridge.reporting_snapshot
        issues: list[tuple[str, str]] = []
        report_detail = reporting_detail(report, self.language)
        if report:
            outcome = report.last_outcome
            failed = outcome and outcome.outcome in (
                ReportOutcome.FAILED,
                ReportOutcome.REJECTED,
            )
            if report_detail or failed:
                issues.append((text("plc_report_failed", self.language), report_detail))
        web_panel = self.communication.web_panel
        runtime = web_panel.runtime
        observed = runtime.snapshot() if runtime else None
        if observed and (observed.error or observed.state is WebState.FAILED):
            key = (
                "web_restart_restored"
                if observed.restored and observed.state is WebState.RUNNING
                else "web_failed"
            )
            issues.append((text(key, self.language), observed.error))

        service_issues = tuple(issues)
        if refresh_feedback or service_issues != self._last_service_issues:
            self._last_service_issues = service_issues
            self._render_status(service_issues)
        web_panel.present(observed)
        self._render_services(report, report_detail)

    def _render_services(
        self, report: ReportingSnapshot | None, report_detail: str
    ) -> None:
        bar, colors = self.event_frame, theme_colors(self)
        bar.refresh_icons(self.language)
        for widget in (bar.state, bar.plc, bar.plc_icon):
            if widget.toolTip():
                widget.setToolTip("")
        selection = (
            self.bridge.reporting.reporting_selection()
            if self.bridge.reporting
            else None
        )
        if self.communication.reporting_panel is not None and selection is not None:
            self.communication.reporting_panel.present_health(
                report, report_detail, enabled=selection.enabled
            )
        settings = (
            self.bridge.application.reporting_for_generation(report.generation)
            if report
            and isinstance(self.bridge.application, SourceProductionApplication)
            else None
        )
        acknowledged = report.last_acknowledged if report and settings else None
        target = settings or (selection.settings if selection else None)
        register = (
            ("HR " if target.endpoint.protocol == "modbus_tcp" else "W")
            + (str(target.base_address) if target.base_address is not None else "—")
            if target
            else "—"
        )
        plc = f"{register} · {acknowledged.sequence if acknowledged and acknowledged.sequence is not None else '—'}"
        alarms = self.bridge.application.alarm_snapshot()
        self.communication.alarm_panel.set_snapshot(alarms)
        state_text = self.state_label.text()
        state = self.snapshot.state
        compact_fault = (
            state is ApplicationState.FAULT
            and self.pages.currentIndex() == 0
            and not self._closing
        )
        state_tip = self.state_label.accessibleName() if compact_fault else ""
        set_status_tooltip(bar.state_icon, state_tip)
        requires_preparation = (
            state is ApplicationState.READY
            and self.snapshot.candidate_requires_preparation
        )
        state_color = (
            colors.fault
            if state is ApplicationState.FAULT
            else colors.ok
            if state in (ApplicationState.READY, ApplicationState.RUNNING)
            and not requires_preparation
            else colors.secondary
        )
        state_icon = production_icon(
            "unknown" if requires_preparation else state.name, state_color
        )
        session = self.editing.session
        sources = (
            session.camera_sources.saved if session and session.camera_sources else None
        )
        if (
            sources is not None
            and session is not None
            and not session.cli_sources
            and self.snapshot.state
            in (ApplicationState.READY, ApplicationState.RUNNING)
            and not (
                self._closing
                or self.event_label.accessibleName()
                or self.snapshot.last_issue
            )
        ):
            if sources.mode == "folder":
                state_text, state_color = (
                    text("source_folder_status", self.language),
                    colors.secondary,
                )
                state_icon = shell_icon("folder", state_color)
            else:
                connection = self.bridge.source_connection
                snapshot = connection.source_snapshot() if connection else None
                count = (
                    sum(
                        any(
                            c.camera_id == row.camera_id
                            and c.basler_serial == row.serial
                            for c in sources.cameras
                        )
                        for row in snapshot.cameras
                    )
                    if snapshot
                    else 0
                )
                connected = (
                    snapshot is not None and snapshot.state is ConnectionState.CONNECTED
                )
                state_text = f"{count}/{len(sources.cameras)}"
                state_color = (
                    colors.ok
                    if connected and count == len(sources.cameras)
                    else colors.warning
                    if snapshot and snapshot.state is not ConnectionState.DISCONNECTED
                    else colors.secondary
                )
                state_icon = camera_icon(state_color)
        identity = (
            self.theme,
            self.language,
            self.snapshot.state,
            state_text,
            compact_fault,
            state_color,
            plc,
            report_detail,
            alarms,
        )
        if identity == self._service_presentation:
            return
        self._service_presentation = identity
        bar.state.setText("" if compact_fault else state_text)
        bar.state.setAccessibleName(state_text)
        bar.state_icon.setAccessibleName(state_tip or state_text)
        bar.state_icon.setPixmap(state_icon.pixmap(20, 20))
        bar.state.setStyleSheet(f"color: {state_color};")
        bar.plc.setText(plc)
        bar.plc.setAccessibleDescription(text("plc_commit_observation", self.language))
        bar.plc.setStyleSheet(
            f"color: {colors.warning if report_detail else colors.secondary};"
        )
        bar.plc_icon.setAccessibleName(text("short_reporting", self.language))
        alarm_key = (
            "alarm_count"
            if alarms.read_ok and alarms.active
            else "alarm_online"
            if alarms.read_ok
            else "alarm_unavailable"
            if alarms.state == "partial"
            else "alarm_" + alarms.state
        )
        alarm_text = text(alarm_key, self.language).format(count=len(alarms.active))
        bar.alarm.setText(alarm_text)
        bar.alarm_icon.setPixmap(
            shell_icon(
                "alarm"
                if alarm_key in ("alarm_count", "alarm_unavailable")
                else "status",
                colors.secondary,
            ).pixmap(20, 20)
        )
        bar.alarm_icon.setAccessibleName(text("alarm_monitor", self.language))
        alarm_detail = "\n".join(
            filter(
                None,
                (
                    f"{text('alarm_monitor', self.language)} · {alarm_text}",
                    alarms.issue,
                    text("alarm_last_known", self.language)
                    if not alarms.read_ok and alarms.active
                    else "",
                    *(s.label(self.language) for s in alarms.active),
                ),
            )
        )
        bar.alarm.setToolTip(alarm_detail)
        bar.alarm.setAccessibleDescription(alarm_detail)
        bar.alarm.setStyleSheet(
            f"color: {colors.warning if alarms.active or alarms.issue else colors.secondary};"
        )

    def _status_message(
        self, event_key: str, fallback: str, command: str | None
    ) -> str:
        """Describe existing technical evidence; never guess a cause or show raw SDK text."""
        language = self.language
        if event_key == "command_error":
            summary = text("operation_error", language)
            if command is not None:
                key, exception_type = self._command_issues[command]
                if key != command:
                    return text(key, language)
                if key == "preferences":
                    return text("preferences_error", language) + (
                        f" · {exception_type}" if exception_type else ""
                    )
                if command in {"start", "stop", "reset", "recipe", "batch"}:
                    summary = f"{text(command, language)} · {summary}"
                if exception_type:
                    summary += f" · {exception_type}"
            return summary
        if event_key != "technical_note":
            return fallback
        result = self.snapshot.latest_production_result
        if result is None:
            return text("inspection_issue", language)
        for camera in result.cameras:
            if camera.assessment.technical_status is not TechnicalStatus.ERROR:
                continue
            reason = camera.collection_issue or next(
                (
                    reason
                    for channel in camera.channels
                    for check in channel.checks
                    if check.required
                    and check.assessment.technical_status is TechnicalStatus.ERROR
                    for reason in check.reasons
                ),
                None,
            )
            if reason is None:
                return f"{camera.camera_id} · {text('inspection_issue', language)}"
            key = {
                "execution_error": "execution_error",
                "capsule.execution_error": "execution_error",
                "invalid_result": "invalid_result",
                "result_unavailable": "result_unavailable",
                "cycle_timed_out": "cycle_timeout",
                "cycle_shutdown": "cycle_shutdown",
                "cycle_failed": "inspection_issue",
            }.get(reason.code)
            summary = (
                text(key, language)
                if key is not None
                else f"{text('inspection_issue', language)} ({reason.code})"
            )
            source = (
                "ViMo"
                if reason.source is FindingSource.VIMO
                else text("traditional_short", language)
                if reason.source is FindingSource.TRADITIONAL
                else text("collection_short", language)
            )
            detail = f" · {reason.exception_type}" if reason.exception_type else ""
            return f"{camera.camera_id} · {source} {summary}{detail}"
        return text("inspection_issue", language)

    def _render_status_text(self) -> None:
        self.event_label.setText(
            self.event_label.fontMetrics().elidedText(
                " ".join(self._event_text.split()),
                Qt.TextElideMode.ElideRight,
                self.event_label.width(),
            )
        )

    def _render_identity(self) -> None:
        # Child resize events must not interrupt a partially updated header layout.
        if self._presenting_identity:
            return
        self._presenting_identity = True
        try:
            self._update_identity()
        finally:
            self._presenting_identity = False

    def _update_identity(self) -> None:
        snapshot, language = self.snapshot, self.language
        inline, details = self.production_recipes.present(snapshot)
        self.identity_label.setVisible(bool(inline))
        self.identity_label.setToolTip(details)
        self.identity_label.setAccessibleName(details)
        batch_caption = text("batch_input", language)
        batch_value = snapshot.batch_id or "—"
        batch = f"{batch_caption} {batch_value}"
        if snapshot.batch_uncertain:
            batch += "\n" + text("batch_uncertain", language)
        elif snapshot.unbatched_run_uncertain:
            batch += "\n" + text("run_uncertain", language)
        self.batch_label.ensurePolished()
        self.batch_caption.ensurePolished()
        batch_padding = 16 + 2 * self.batch_group.frameWidth()
        self.state_label.ensurePolished()
        state_width = max(
            self.state_label.fontMetrics().horizontalAdvance(text(key, language))
            for key in (
                "UNCONFIGURED",
                "CLOSED",
                "READY",
                "report_stopped",
                "state_STARTING",
                "source_connecting",
                "state_RUNNING",
                "state_replay_paused",
                "state_source_paused",
                "state_source_pausing",
                "state_source_stepping",
                "state_source_resuming",
                "state_STOPPING",
                "state_FAULT",
                "state_closing",
            )
        )
        self.state_label.setMinimumWidth(state_width)
        # Reserve one line across fallback fonts, keeping the player vertically stable.
        self.identity_heading.setFixedHeight(
            max(
                Style.icon + Style.small,
                self.state_label.fontMetrics().height(),
                self.identity_label.fontMetrics().height(),
            )
            + 2
        )
        batch_fixed = (
            self.buttons["batch"].width()
            + self.batch_icon.width()
            + batch_padding
            + 2 * Style.small
        )
        margins = self.summary_layout.contentsMargins()
        header_width = (
            self.summary.contentsRect().width()
            - margins.left()
            - margins.right()
            - 2 * self.summary_header.horizontalSpacing()
        )
        natural_batch_width = min(
            180,
            1
            + max(
                ceil(
                    QFontMetricsF(self.batch_label.font()).horizontalAdvance(
                        batch_value
                    )
                ),
                ceil(
                    QFontMetricsF(self.batch_caption.font()).horizontalAdvance(
                        batch_caption
                    )
                ),
            ),
        )
        identity_minimum = max(
            state_width
            + Style.small
            + self.identity_label.fontMetrics().horizontalAdvance(
                f"{text('active_recipe', language)}: …"
            ),
            self.production_recipes.minimumSizeHint().width(),
        )
        # Leave room for the active Recipe and player before eliding a long Batch ID.
        batch_width = max(
            1,
            header_width
            - self.operation_group.sizeHint().width()
            - identity_minimum
            - batch_fixed,
        )
        self.batch_label.setFixedWidth(min(batch_width, natural_batch_width))
        self.batch_caption.setFixedWidth(self.batch_label.width())
        self.batch_group.setFixedWidth(self.batch_label.width() + batch_fixed)
        self.identity_group.updateGeometry()
        self.summary_header.activate()
        self.identity_group.setMaximumWidth(max(290, state_width))
        for group in (self.batch_group, self.identity_group, self.identity_heading):
            layout = group.layout()
            if layout is not None:
                layout.activate()
        identity_layout = self.identity_group.layout()
        if identity_layout is not None:
            self.identity_group.setMinimumHeight(
                max(60, identity_layout.minimumSize().height())
            )
        # Respect the actual player/identity minimum instead of clipping controls
        # when a restored window or larger font requests too little width.
        # Refresh the stacked widget's cached layout-item hint after translated
        # child sizes change, before promoting that hint to a window constraint.
        self.pages.updateGeometry()
        shell = self.centralWidget()
        if shell is not None:
            shell.updateGeometry()
        self.setMinimumWidth(max(Style.minimum[0], self.minimumSizeHint().width()))
        self.identity_label.setText(
            self.identity_label.fontMetrics().elidedText(
                inline, Qt.TextElideMode.ElideRight, self.identity_label.width()
            )
        )
        self.buttons["batch"].setIcon(
            production_icon("batch", theme_colors(self).secondary)
        )
        self.batch_icon.setPixmap(
            production_icon("tag", theme_colors(self).secondary).pixmap(
                Style.icon, Style.icon
            )
        )
        self.batch_label.setText(
            QFontMetricsF(self.batch_label.font()).elidedText(
                batch_value, Qt.TextElideMode.ElideRight, self.batch_label.width()
            )
        )
        self.batch_caption.setText(
            QFontMetricsF(self.batch_caption.font()).elidedText(
                batch_caption, Qt.TextElideMode.ElideRight, self.batch_caption.width()
            )
        )
        self.batch_caption.setAccessibleName(batch_caption)
        self.batch_caption.setToolTip(batch)
        self.batch_label.setToolTip(batch)
        self.batch_label.setAccessibleName(batch)
        self.batch_group.setToolTip(batch)
        self.batch_group.setAccessibleName(batch)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.centralWidget()
            and event.type() is QEvent.Type.LayoutRequest
        ):
            # Keep page controls usable when larger fonts need vertical space.
            self.setMinimumHeight(
                max(Style.minimum[1], self.minimumSizeHint().height())
            )
        if watched is self.metrics_frame and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.LayoutRequest,
        ):
            self._arrange_metrics()
        if event.type() is QEvent.Type.Resize and watched in (
            self.summary,
            self.identity_label,
            self.production_recipes,
            self.batch_label,
        ):
            self._render_identity()
        if event.type() is QEvent.Type.Resize and watched is self.event_label:
            self._render_status_text()
        if event.type() is QEvent.Type.Quit and not (
            self.bridge.closed and self.communication.closed
        ):
            self.close()
            return True
        return super().eventFilter(watched, event)

    @Slot()
    def _shutdown_finished(self) -> None:
        # An idle Communication page can call back inside the first closeEvent.
        # Reclosing there hides a native window before deferred cleanup finishes.
        if self._closing and self.bridge.closed and self.communication.closed:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.recipe_page.process_parameters.end_plc_preview()
        if self.bridge.closed and self.communication.closed:
            application = QApplication.instance()
            if application is not None:
                application.removeEventFilter(self)
            self.bridge.detach()
            self.records_export.dispose()
            self.identity_controls.dispose()
            self.communication.dispose()
            self.batches_page.dispose()
            self.records_filters.dispose()
            self.history.dispose()
            self.ng_capsules.dispose()
            self.audit_page.dispose()
            self.alarm_page.dispose()
            self.recipe_page.dispose()
            self.editing.dispose()
            event.accept()
            release_window_direction(self)
            self.closed.emit()
        else:
            event.ignore()
            if not self._closing:
                self.request_editing_close(self._begin_close)

    def finish_close(self) -> None:
        """Drain the normal Close path after the outer event loop has exited."""
        if self.bridge.closed and self.communication.closed:
            return
        loop = QEventLoop()
        self.closed.connect(loop.quit)
        try:
            self.close()
            if not (self.bridge.closed and self.communication.closed):
                loop.exec()
        finally:
            self.closed.disconnect(loop.quit)
        if not (self.bridge.closed and self.communication.closed):
            raise RuntimeError("Window resource owners did not finish closing")

    def request_editing_close(self, final: Callable[[], None]) -> None:
        def proceed() -> None:
            self._command_issues.pop("communication_save", None)
            self.request_editing_close(final)

        def show_failure(key: str) -> None:
            if self.pages.currentWidget() is not self.communication:
                # Reveal the settings failure without navigating away from another draft.
                self._command_issues["communication_save"] = (key, None)
                self._render()

        def connections_pending() -> bool:
            return self.communication.confirm_close_if_dirty(proceed, show_failure)

        def admit() -> None:
            # Other editors may have settled asynchronously since the first check.
            if connections_pending():
                self.editing.resume()
            else:
                final()

        if not connections_pending():
            self.editing.drain(
                lambda: self.recipe_page.settle(
                    lambda: self._guard_editing_close(admit)
                )
            )

    def _guard_editing_close(self, final: Callable[[], None]) -> None:
        # Jobs are actually joined before Save/Discard dialogs admit new work.
        self.editing.resume(notify=False)
        if self.vision_workspace is None and self.editing.vision_dirty:
            self.open_vision()
        self.leave_vision(
            lambda: self.recipe_page.guard_dirty(
                lambda: self.editing.drain(lambda: self.recipe_page.settle(final))
            ),
            closing=True,
        )

    def _begin_close(self) -> None:
        self._closing = True
        self.records_export.begin_close()
        self.identity_controls.begin_close()
        self.editing.closing = True
        self._render()
        self.communication.request_close(self._shutdown_finished)
        self.bridge.close()
