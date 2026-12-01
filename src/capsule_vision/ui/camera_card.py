"""Inspect camera card with a source image and six channel indicators."""

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from capsule_vision.application import ApplicationState, ProductionApplicationSnapshot
from capsule_vision.display import DisplayFrame, matching_camera
from capsule_vision.inspection.production import (
    CameraInspectionResult,
    CameraLayout,
    TechnicalStatus,
)
from capsule_vision.localization.catalog import text
from capsule_vision.localization.languages import Language

from .direction import technical_run
from .production_presentation import (
    Indicator,
    channel_indicator,
    image_transform,
)
from .style import (
    Style,
    ThemeColors,
    camera_icon,
    indicator_icon,
    theme_colors,
)


class CameraViewport(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(120, 120)
        self.image = QImage()
        self.revision = -1
        self.conversions = 0

    def set_frame(self, frame: DisplayFrame | None) -> None:
        revision = frame.revision if frame else -1
        if revision == self.revision:
            return
        self.revision = revision
        if frame is None:
            self.image = QImage()
        else:
            height, width, _ = frame.image.shape
            # Format_BGR888 avoids a color conversion; copy owns Qt's pixel buffer.
            self.image = QImage(
                frame.image.data,
                width,
                height,
                frame.image.strides[0],
                QImage.Format.Format_BGR888,
            ).copy()
            self.conversions += 1
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d0f12"))
        if not self.image.isNull() and min(self.width(), self.height()) > 0:
            transform = image_transform(
                self.image.width(), self.image.height(), self.width(), self.height()
            )
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(
                QRectF(transform.x, transform.y, transform.width, transform.height),
                self.image,
            )
        painter.end()


class ChannelIndicator(QLabel):
    """A per-cycle icon or four exposure lamps in admission order."""

    states: tuple[str, ...] | None = None

    def paintEvent(self, event: QPaintEvent) -> None:
        if self.states is None:
            super().paintEvent(event)
            return
        colors = theme_colors(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tones = {"ok": colors.ok, "ng": colors.ng, "empty": colors.secondary}
        lamp_size = 11
        pitch = lamp_size + 2
        extent = pitch + lamp_size
        left, top = (self.width() - extent) / 2, (self.height() - extent) / 2
        painter.setPen(QPen(QColor(colors.border), 1))
        for index, state in enumerate(self.states):
            painter.setBrush(
                QColor(tones[state]) if state in tones else Qt.BrushStyle.NoBrush
            )
            painter.drawRoundedRect(
                QRectF(
                    left + (index % 2) * pitch,
                    top + (index // 2) * pitch,
                    lamp_size,
                    lamp_size,
                ),
                2,
                2,
            )
        painter.end()


class CameraCard(QFrame):
    def __init__(self, layout: CameraLayout, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.camera_layout = layout
        self.setObjectName("camera")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._snapshot: ProductionApplicationSnapshot | None = None
        self._observation: tuple[DisplayFrame | None, CameraInspectionResult | None] = (
            None,
            None,
        )
        self._hidden_frame: DisplayFrame | None = None
        self.result: CameraInspectionResult | None = None
        self.language: Language = "zh"
        self._indicator_styles: list[
            tuple[Indicator, bool, ThemeColors, float] | None
        ] = [None] * len(layout.slots)
        self._icon_style: tuple[str, float] | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)
        root.setSpacing(Style.small)
        header = QGridLayout()
        header.setHorizontalSpacing(Style.small)
        header.setColumnStretch(0, 1)
        header.setColumnStretch(2, 1)
        self.identity_group = QWidget()
        identity_row = QHBoxLayout(self.identity_group)
        identity_row.setContentsMargins(0, 0, 0, 0)
        identity_row.setSpacing(Style.small)
        self.camera_icon = QLabel()
        self.camera_icon.setFixedSize(Style.icon, Style.icon)
        self.camera_icon.setPixmap(camera_icon().pixmap(Style.icon, Style.icon))
        identity_row.addWidget(self.camera_icon)
        self.identity = QLabel(str(layout.camera_id).removeprefix("CAM"))
        identity_row.addWidget(self.identity)
        header.addWidget(self.identity_group, 0, 0, Qt.AlignmentFlag.AlignLeft)
        self.indicator_group = QWidget()
        self._slots = QHBoxLayout(self.indicator_group)
        self._slots.setContentsMargins(0, 0, 0, 0)
        self._slots.setSpacing(2)
        header.addWidget(self.indicator_group, 0, 1, Qt.AlignmentFlag.AlignCenter)
        self.indicators: list[ChannelIndicator] = []
        for slot in layout.slots:
            button = ChannelIndicator()
            button.setAlignment(Qt.AlignmentFlag.AlignCenter)
            button.setFixedSize(Style.touch, Style.touch)
            button.setAccessibleName(f"{layout.camera_id} CH{slot.channel_id}")
            self._slots.addWidget(button)
            self.indicators.append(button)
        self.timing = QLabel("--")
        self.timing.setProperty("role", "secondary")
        self.timing.setStyleSheet("font-size: 13px;")
        header.addWidget(self.timing, 0, 2, Qt.AlignmentFlag.AlignRight)
        root.addLayout(header)
        self.viewport = CameraViewport()
        root.addWidget(self.viewport, 1)

    def present(
        self,
        frame: DisplayFrame | None,
        snapshot: ProductionApplicationSnapshot,
        language: Language,
    ) -> None:
        # Generation zero is launcher reference/warm-up data, never production evidence.
        frame = frame if frame is not None and frame.generation > 0 else None
        was_four_cycle = (
            self._snapshot is not None and self._snapshot.four_cycle_display
        )
        if snapshot.four_cycle_display != was_four_cycle:
            size = 28 if snapshot.four_cycle_display else Style.touch
            padding = 1 if snapshot.four_cycle_display else 0
            self._slots.setContentsMargins(0, padding, 0, padding)
            self._slots.setSpacing(6 if snapshot.four_cycle_display else 2)
            for indicator in self.indicators:
                indicator.setFixedSize(size, size)
            self.indicator_group.updateGeometry()
        self._snapshot, self.language = snapshot, language
        # Retain Stop pixels, but hide a previous generation during new runtime work.
        if (
            frame is not None
            and frame.generation != snapshot.generation
            and snapshot.state
            in (
                ApplicationState.STARTING,
                ApplicationState.RUNNING,
                ApplicationState.STOPPING,
            )
        ):
            frame = None
        result = matching_camera(frame, snapshot)
        visible = self.isVisible()
        last_hidden = self._hidden_frame
        self._hidden_frame = frame if not visible or frame is last_hidden else None
        latest = snapshot.latest_production_result
        if (
            frame is not None
            and frame is self._hidden_frame
            and result is None
            and not snapshot.four_cycle_display
            and latest is not None
            and latest.cycle_id != frame.frame_id.cycle_id
        ):
            # A terminal can settle the previous raw image in the same poll that
            # delivers newer pixels. Keep the newest compatible complete pair.
            previous, evidence = self._observation
            candidate = last_hidden or previous
            if candidate is not frame:
                settled = matching_camera(candidate, snapshot)
                if settled is not None:
                    previous, evidence = candidate, settled
            if (
                previous is not None
                and evidence is not None
                and previous.generation == frame.generation == snapshot.generation
                and previous.frame_id.camera_id == frame.frame_id.camera_id
                and previous.source_key == frame.source_key
                and previous.image.shape == frame.image.shape
                and previous.frame_id.cycle_id <= latest.cycle_id
                and (
                    previous is frame
                    or previous.frame_id.cycle_id < frame.frame_id.cycle_id
                )
            ):
                frame, result = previous, evidence
        self._observation = frame, result
        if visible:
            self._present_visible()

    def _present_visible(self) -> None:
        frame, self.result = self._observation
        self.viewport.set_frame(frame)
        self._render_card(frame)

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if (
            event.type() in (QEvent.Type.Show, QEvent.Type.DevicePixelRatioChange)
            and self.isVisible()
            and self._snapshot is not None
        ):
            self._present_visible()
        return handled

    def _render_card(self, frame: DisplayFrame | None) -> None:
        palette = theme_colors(self)
        dpr = self.devicePixelRatioF()
        if self._icon_style != (palette.primary, dpr):
            self._icon_style = palette.primary, dpr
            self.camera_icon.setPixmap(
                camera_icon(palette.primary).pixmap(QSize(Style.icon, Style.icon), dpr)
            )
        colors = {
            Indicator.PENDING: palette.secondary,
            Indicator.DISABLED: "#727985",
            Indicator.OK: palette.ok,
            Indicator.NG: palette.ng,
            Indicator.ERROR: palette.warning,
            Indicator.ERROR_NG: palette.ng,
            Indicator.UNKNOWN: palette.warning,
            Indicator.EMPTY: palette.secondary,
        }
        # A retained result belongs to its own layout, not a newly selected Recipe.
        layout = self.result.layout if self.result else self.camera_layout
        for index, (slot, button) in enumerate(
            zip(layout.slots, self.indicators, strict=True)
        ):
            snapshot = self._snapshot
            if snapshot is not None and snapshot.four_cycle_display:
                progress = snapshot.group_progress
                if (
                    progress is not None
                    and progress.identity.generation != snapshot.generation
                ):
                    progress = None
                button.states = (
                    progress.channel_states(slot.channel_id)
                    if progress
                    else ("pending",) * 4
                )
                cycles = progress.cycles if progress else ()
                descriptions: list[str] = []
                for i, state in enumerate(button.states):
                    cycle = cycles[i] if i < len(cycles) else "—"
                    number = technical_run(f"#{cycle}", self.language)
                    descriptions.append(f"{number}: {text(state, self.language)}")
                detail = "; ".join(descriptions)
                identity = technical_run(
                    f"{layout.camera_id} CH{slot.channel_id}", self.language
                )
                button.setToolTip(f"{identity} · {detail}")
                button.setAccessibleName(button.toolTip())
                button.setStyleSheet("")
                self._indicator_styles[index] = None
                button.update()
                continue
            button.states = None
            channel = self.result.channels[index] if self.result else None
            state = channel_indicator(channel)
            error = (
                channel is not None
                and channel.assessment.technical_status is TechnicalStatus.ERROR
            )
            presentation = state, error, palette, dpr
            if presentation != self._indicator_styles[index]:
                self._indicator_styles[index] = presentation
                button.setPixmap(
                    indicator_icon(state, colors[state]).pixmap(QSize(24, 24), dpr)
                )
                button.setStyleSheet(
                    f"border: 1px solid {palette.warning if error else 'transparent'}; border-radius: 8px;"
                )
            camera = technical_run(str(layout.camera_id), self.language)
            position = technical_run(str(slot.channel_id), self.language)
            description = f"{camera} · {text('channel', self.language)} {position} · {text(state.value, self.language)}"
            button.setToolTip(description)
            button.setAccessibleName(description)
        result = self.result
        technical = (
            result is not None
            and result.assessment.technical_status is TechnicalStatus.ERROR
        )
        number = str(self.camera_layout.camera_id).removeprefix("CAM")
        self.identity.setText(f"{number}{' !' if technical else ''}")
        name = (
            f"{text('camera_number', self.language).format(number=number)} "
            + technical_run(f"({self.camera_layout.camera_id})", self.language)
        )
        for widget in (self.identity_group, self.identity, self.camera_icon):
            widget.setToolTip(name)
        self.identity.setAccessibleName(name)
        self.identity_group.setAccessibleName(name)
        identity_style = f"color: {palette.warning if technical else palette.primary}; font-weight: 600;"
        if self.identity.styleSheet() != identity_style:
            self.identity.setStyleSheet(identity_style)
        card_style = f"QFrame#camera {{ border-color: {palette.warning if technical else palette.border}; }}"
        if self.styleSheet() != card_style:
            self.setStyleSheet(card_style)
        self.timing.setText(
            f"{result.timing.total_ms:.1f} ms"
            if result
            and (
                result.timing.vimo_ms is not None
                or result.timing.traditional_ms is not None
            )
            else "--"
        )
        self.viewport.setAccessibleName(
            f"{name} · {text('no_display_frame', self.language)}"
            if self.viewport.image.isNull()
            else name
        )
        self.viewport.setToolTip(
            f"{name} · "
            + technical_run(
                f"#{frame.frame_id.cycle_id} · {frame.frame_id.sequence}", self.language
            )
            if frame is not None and not self.viewport.image.isNull()
            else name
        )
