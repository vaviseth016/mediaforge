"""Small reusable, accessible widgets (Windows 11 Fluent Design / WinUI 3)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import Property, QEasingCurve, QMimeData, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen, QDragEnterEvent, QDropEvent, QFontMetrics, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from mediaforge.ui.icons import get_sf_icon, get_sf_pixmap
from mediaforge.ui.i18n import tr


def _resolved_colors():
    """Return the active ThemeColors from the running QApplication (or None)."""
    from mediaforge.ui.theme import get_resolved_colors
    return get_resolved_colors()


def _resolved_name() -> str:
    """Return the resolved theme name string, e.g. 'dark', 'windows_light'."""
    app = QApplication.instance()
    if app:
        return str(app.property("resolvedTheme") or "light").lower()
    return "light"


def _is_dark() -> bool:
    return _resolved_name() in ("dark", "windows_dark")


class Card(QFrame):
    """A Windows 11 Fluent card container with a ready-to-use vertical layout."""

    def __init__(self, parent: QWidget | None = None, *, margins: int = 18) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setProperty("card", True)
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(margins, margins, margins, margins)
        self.content_layout.setSpacing(12)


class ElidedLabel(QLabel):
    """A label that elides long single-line text while preserving a tooltip."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        metrics = QFontMetrics(self.font())
        width = max(30, self.contentsRect().width())
        super().setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))

    def resizeEvent(self, event: object) -> None:
        self.setText(self._full_text)
        super().resizeEvent(event)  # type: ignore[arg-type]


class UrlDropEdit(QPlainTextEdit):
    """Fluent-styled URL capsule input accepting drag & drop and clipboard text."""

    content_dropped = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("UrlInput")
        self.setAcceptDrops(True)
        self.setAccessibleName("Media URL input")
        self.setPlaceholderText(
            "Enter or paste video, audio, playlist, or channel URL here..."
        )
        self.setMinimumHeight(76)
        self.setMaximumHeight(140)

    @staticmethod
    def _can_accept(mime: QMimeData) -> bool:
        if mime.hasText():
            return True
        if not mime.hasUrls():
            return False
        paths = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
        return bool(paths) and all(path.suffix.lower() == ".txt" for path in paths)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._can_accept(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        chunks: list[str] = []
        if mime.hasText():
            chunks.append(mime.text())
        for url in mime.urls() if mime.hasUrls() else []:
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            try:
                if path.suffix.lower() == ".txt" and path.stat().st_size <= 1_048_576:
                    chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        if chunks:
            text = "\n".join(chunks)
            self.setPlainText(text)
            self.content_dropped.emit(text)
            event.acceptProposedAction()
            return
        event.ignore()


class StatusBadge(QLabel):
    """Windows 11 Fluent Design capsule status badge.

    Colors are driven by the active ThemeColors tokens — all 4 themes are
    supported. Calling set_badge() re-reads the current resolved colors so
    a re-call after a theme switch updates the badge correctly.
    """

    # Maps status state → ThemeColors attribute names for (fg, bg, border)
    _STATE_TOKENS: dict[str, tuple[str, str, str]] = {
        "downloading": ("info",    "info_bg",     "info_border"),
        "completed":   ("success", "success_bg",  "success_border"),
        "failed":      ("danger",  "danger_bg",   "danger_border"),
        "warning":     ("warning", "warning_bg",  "warning_border"),
        "neutral":     ("muted",   "",            ""),
    }

    def __init__(self, text: str = "", state: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._state = state
        self.set_badge(text, state)

    def set_badge(self, text: str, state: str = "neutral") -> None:
        self.setText(text)
        self._state = state
        self._refresh_style()

    def _refresh_style(self) -> None:
        """Re-read ThemeColors from the app and reapply badge styling."""
        c = _resolved_colors()
        tokens = self._STATE_TOKENS.get(self._state, self._STATE_TOKENS["neutral"])
        fg_attr, bg_attr, border_attr = tokens

        fg = getattr(c, fg_attr, c.muted)
        bg = getattr(c, bg_attr, "transparent") if bg_attr else "transparent"
        bdr = getattr(c, border_attr, "transparent") if border_attr else "transparent"

        self.setStyleSheet(
            f"border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
            f" color: {fg}; background: {bg}; border: 1px solid {bdr};"
        )


class EmptyState(QWidget):
    """Windows 11 Fluent Design empty state with centered content."""

    primary_clicked = Signal()
    secondary_clicked = Signal()

    def __init__(
        self,
        title: str,
        detail: str,
        *,
        primary_text: str = "",
        secondary_text: str = "",
        icon_name: str = "intake",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(12)

        self.glyph = QLabel()
        self.glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.glyph.setPixmap(get_sf_pixmap(icon_name, size=48))

        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        body = QLabel(detail)
        body.setObjectName("Muted")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setMaximumWidth(460)

        layout.addWidget(self.glyph)
        layout.addWidget(heading)
        layout.addWidget(body)

        if primary_text or secondary_text:
            row = QHBoxLayout()
            row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.setSpacing(10)
            if primary_text:
                primary = QPushButton(primary_text)
                if "paste" in primary_text.lower():
                    icon_clr = _resolved_colors().icon_on_accent
                    primary.setIcon(get_sf_icon("paste", color_hex=icon_clr, size=15))
                    primary.setIconSize(QSize(15, 15))
                elif "add" in primary_text.lower():
                    icon_clr = _resolved_colors().icon_on_accent
                    primary.setIcon(get_sf_icon("intake", color_hex=icon_clr, size=15))
                    primary.setIconSize(QSize(15, 15))
                primary.setProperty("role", "primary")
                primary.clicked.connect(self.primary_clicked)
                row.addWidget(primary)
            if secondary_text:
                secondary = QPushButton(secondary_text)
                if "website" in secondary_text.lower() or "site" in secondary_text.lower():
                    secondary.setIcon(get_sf_icon("sites", size=15))
                    secondary.setIconSize(QSize(15, 15))
                secondary.clicked.connect(self.secondary_clicked)
                row.addWidget(secondary)
            layout.addLayout(row)

    def refresh_icon(self) -> None:
        """Refresh vector icon pixmap if theme changes."""
        self.glyph.setPixmap(get_sf_pixmap(self._icon_name, size=48))


class BusyPanel(Card):
    """Windows 11 Fluent Design indeterminate loading panel."""

    def __init__(self, message: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        label = QLabel(message)
        label.setObjectName("SectionTitle")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        detail = QLabel("Processing stream in background — application remains fully responsive.")
        detail.setObjectName("Muted")
        detail.setAlignment(Qt.AlignmentFlag.AlignCenter)

        progress = QProgressBar()
        progress.setRange(0, 0)
        progress.setAccessibleName(message)

        self.content_layout.addStretch()
        self.content_layout.addWidget(label)
        self.content_layout.addWidget(detail)
        self.content_layout.addWidget(progress)
        self.content_layout.addStretch()


def set_thumbnail(label: QLabel, pixmap: QPixmap, width: int = 196, height: int = 110) -> None:
    """Place a cropped, high-quality thumbnail in ``label``."""

    scaled = pixmap.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - width) // 2)
    y = max(0, (scaled.height() - height) // 2)
    label.setPixmap(scaled.copy(x, y, width, height))




class ToggleSwitch(QWidget):
    """Windows 11 Fluent ToggleSwitch with 200ms animated knob slide."""

    toggled = Signal(bool)

    _OFF_X = 5.0
    _ON_X = 23.0

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self._knob_x: float = self._ON_X if checked else self._OFF_X
        self.setFixedSize(40, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

        self._anim = QPropertyAnimation(self, b"knobPosition", self)
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    # ---------- Qt property for QPropertyAnimation ----------
    def _get_knob_position(self) -> float:
        return self._knob_x

    def _set_knob_position(self, value: float) -> None:
        self._knob_x = value
        self.update()

    knobPosition = Property(float, _get_knob_position, _set_knob_position)

    # ---------- Public API ----------
    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool, animated: bool = True) -> None:
        if self._checked != checked:
            self._checked = checked
            self.toggled.emit(self._checked)
            target = self._ON_X if checked else self._OFF_X
            if animated and self.isVisible():
                self._anim.stop()
                self._anim.setStartValue(self._knob_x)
                self._anim.setEndValue(target)
                self._anim.start()
            else:
                self._knob_x = target
                self.update()

    def mousePressEvent(self, event: object) -> None:
        self.setChecked(not self._checked)

    def keyPressEvent(self, event: Any) -> None:
        if hasattr(event, "key") and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.setChecked(not self._checked)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if not self.isEnabled():
            painter.setOpacity(0.4)

        # Use theme tokens for all colours — supports all 4 themes
        dark = _is_dark()
        accent_color = self.palette().color(QPalette.ColorRole.Highlight)

        # Track geometry: perfectly centered capsule pill (radius = height / 2)
        track_rect = QRectF(1.0, 1.0, 38.0, 18.0)
        track_radius = track_rect.height() / 2.0  # Exactly 9.0

        # Interpolate track color based on knob position
        progress = (self._knob_x - self._OFF_X) / (self._ON_X - self._OFF_X)

        if progress > 0.5:
            painter.setBrush(accent_color)
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            # Off-state track: theme-aware alpha on dark/light surface
            border_color = QColor(255, 255, 255, 55) if dark else QColor(0, 0, 0, 65)
            fill_color   = QColor(255, 255, 255, 8)  if dark else QColor(0, 0, 0, 8)
            painter.setBrush(fill_color)
            painter.setPen(QPen(border_color, 1.0))
        painter.drawRoundedRect(track_rect, track_radius, track_radius)

        # Focus ring for keyboard accessibility (only shown during Tab navigation)
        if self.hasFocus():
            focus_pen = QPen(
                QColor(255, 255, 255, 210) if dark else QColor(0, 0, 0, 190),
                1.0,
                Qt.PenStyle.DashLine,
            )
            painter.setPen(focus_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                track_rect.adjusted(-0.5, -0.5, 0.5, 0.5),
                track_radius + 0.5,
                track_radius + 0.5,
            )

        # Knob colour: on accent use accent_text token; off-state use contrast alpha
        c = _resolved_colors()
        if progress > 0.5:
            knob_color = QColor(c.icon_on_accent)
        else:
            knob_color = QColor(255, 255, 255, 175) if dark else QColor(0, 0, 0, 155)
        painter.setBrush(knob_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(self._knob_x, 4.0, 12.0, 12.0))

class SettingsCard(QFrame):
    """Windows 11 WinUI 3 SettingsCard row with icon, title, description, and action control."""

    def __init__(
        self,
        title: str,
        description: str = "",
        control: QWidget | None = None,
        icon_name: str = "",
        badge: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setProperty("card", True)
        ctrl_h = control.sizeHint().height() if control is not None else 0
        self.setMinimumHeight(max(64, ctrl_h + 24))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(14)

        if icon_name:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(get_sf_pixmap(icon_name, size=20))
            icon_lbl.setFixedSize(24, 24)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon_lbl)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(3)
        if badge is not None:
            title_row = QHBoxLayout()
            title_row.setContentsMargins(0, 0, 0, 0)
            title_row.setSpacing(8)
            title_lbl = QLabel(title)
            title_lbl.setStyleSheet("font-size: 13px; font-weight: 600;")
            title_row.addWidget(title_lbl)
            title_row.addWidget(badge)
            title_row.addStretch()
            text_layout.addLayout(title_row)
        else:
            title_lbl = QLabel(title)
            title_lbl.setStyleSheet("font-size: 13px; font-weight: 600;")
            text_layout.addWidget(title_lbl)
        if description:
            desc_lbl = QLabel(description)
            desc_lbl.setObjectName("Muted")
            desc_lbl.setStyleSheet("font-size: 11px;")
            text_layout.addWidget(desc_lbl)
        layout.addLayout(text_layout, 1)

        if control is not None:
            layout.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        else:
            chevron = QLabel()
            chevron.setPixmap(get_sf_pixmap("chevron-right", size=14))
            chevron.setObjectName("Muted")
            layout.addWidget(chevron, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), max(self.minimumHeight(), hint.height()))

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(hint.width(), max(self.minimumHeight(), hint.height()))


class FluentComboBox(QComboBox):
    """Windows 11 Fluent ComboBox with a non-overlapping 8px flyout popup."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setView(QListView())
        self.view().viewport().setAutoFillBackground(True)
        self._container_setup_done = False

    def _setup_container(self) -> None:
        container = self.view().parentWidget()
        if container and not self._container_setup_done:
            container.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            if isinstance(container, QFrame):
                container.setFrameShape(QFrame.Shape.NoFrame)
                container.setLineWidth(0)
            self.view().viewport().setAutoFillBackground(True)
            self.view().viewport().setStyleSheet("background-color: palette(base); border-radius: 6px;")
            self._container_setup_done = True

    def showPopup(self) -> None:
        self._setup_container()
        super().showPopup()
        container = self.view().parentWidget()
        if container:
            target_pos = self.mapToGlobal(QPoint(0, self.height() + 4))
            screen = self.screen() or QApplication.primaryScreen()
            if screen:
                screen_geo = screen.availableGeometry()
                if target_pos.y() + container.height() > screen_geo.bottom():
                    target_pos.setY(self.mapToGlobal(QPoint(0, 0)).y() - container.height() - 4)
                if target_pos.x() + container.width() > screen_geo.right():
                    target_pos.setX(screen_geo.right() - container.width())
                if target_pos.x() < screen_geo.left():
                    target_pos.setX(screen_geo.left())
            container.move(target_pos)
            if container.width() < self.width():
                container.setFixedWidth(self.width())


_EXTENSION_TYPE_MAP: dict[str, str] = {
    "mp4": "MP4 Video File",
    "m4v": "M4V Video File",
    "webm": "WEBM Video File",
    "mkv": "MKV Video File",
    "mov": "MOV Video File",
    "avi": "AVI Video File",
    "flv": "FLV Video File",
    "ts": "TS Video Stream",
    "mp3": "MP3 File",
    "m4a": "M4A Audio File",
    "wav": "WAV File",
    "flac": "FLAC Audio File",
    "aac": "AAC Audio File",
    "opus": "OPUS Audio File",
    "ogg": "OGG Audio File",
    "jpg": "JPG File",
    "jpeg": "JPEG File",
    "png": "PNG File",
    "gif": "GIF File",
    "webp": "WEBP Image File",
    "svg": "SVG File",
    "pdf": "PDF Document",
    "txt": "Text Document",
    "md": "Markdown Source File",
    "json": "JSON File",
    "csv": "CSV File",
    "xlsx": "Microsoft Excel Worksheet",
    "xls": "Microsoft Excel Worksheet",
    "docx": "Microsoft Word Document",
    "doc": "Microsoft Word Document",
    "pptx": "Microsoft PowerPoint Presentation",
    "zip": "ZIP Archive",
    "rar": "RAR Archive",
    "7z": "7Z Archive",
    "tar": "TAR Archive",
    "gz": "GZ Archive",
    "exe": "Application",
    "msi": "Windows Installer Package",
    "msix": "MSIX File",
    "apk": "Android Package",
    "iso": "Disk Image File",
    "html": "HTML Document",
    "htm": "HTML Document",
}


def _clean_ext(path_or_name: str) -> str:
    cleaned = path_or_name.strip()
    for temp_suffix in (".part", ".ytdl", ".temp", ".tmp"):
        if cleaned.lower().endswith(temp_suffix):
            cleaned = cleaned[: -len(temp_suffix)]
    ext = Path(cleaned).suffix.lower().lstrip(".")
    return ext if (1 <= len(ext) <= 8 and ext.isalnum()) else ""


def describe_media_type(item: Mapping[str, Any]) -> str:
    """Return a Windows Explorer-style file type label for a queue job or history record."""
    explicit = str(item.get("file_type") or item.get("type") or "").strip()
    if explicit:
        lower_exp = explicit.lower().lstrip(".")
        if lower_exp in _EXTENSION_TYPE_MAP:
            return _EXTENSION_TYPE_MAP[lower_exp]
        return explicit

    children = item.get("children")
    if isinstance(children, (list, tuple)) and len(children) > 0:
        return "File folder"

    for key in ("output_path", "downloaded_filename", "filename"):
        val = str(item.get(key) or "").strip()
        if val:
            ext = _clean_ext(val)
            if ext:
                return _EXTENSION_TYPE_MAP.get(ext, f"{ext.upper()} File")

    for key in ("format", "format_name", "container", "ext"):
        fmt = str(item.get(key) or "").strip().lower().lstrip(".")
        if fmt and fmt not in {"source", "best", "auto", "none", "—", "-"}:
            if fmt in _EXTENSION_TYPE_MAP:
                return _EXTENSION_TYPE_MAP[fmt]
            if 1 <= len(fmt) <= 8 and fmt.isalnum():
                return f"{fmt.upper()} File"

    title_val = str(item.get("title") or "").strip()
    if "." in title_val:
        ext = _clean_ext(title_val)
        if ext in _EXTENSION_TYPE_MAP:
            return _EXTENSION_TYPE_MAP[ext]

    for url_key in ("url", "source_url"):
        raw_url = str(item.get(url_key) or "").strip()
        if raw_url:
            try:
                url_path = unquote(urlsplit(raw_url).path or "")
            except Exception:
                url_path = raw_url
            ext = _clean_ext(url_path)
            if ext in _EXTENSION_TYPE_MAP:
                return _EXTENSION_TYPE_MAP[ext]

    mode = str(item.get("mode") or "").strip().lower()
    if mode == "audio":
        return "MP3 File"
    return "MP4 Video File"


class TypeFilterHeaderView(QHeaderView):
    """Horizontal header view with Windows 11 Explorer-style dropdown chevrons on all columns."""

    filter_requested = Signal(QPoint)
    column_filter_requested = Signal(int, QPoint)

    def __init__(self, filter_column: int = 0, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._filter_column = filter_column
        self._active_columns: set[int] = set()
        self._hovered_section = -1
        self._hover_on_dropdown = False
        self.setMouseTracking(True)
        self.setSectionsClickable(True)

    @property
    def filter_column(self) -> int:
        return self._filter_column

    def set_filter_active(self, active: bool) -> None:
        self.set_column_filter_active(self._filter_column, active)

    def set_column_filter_active(self, column: int, active: bool) -> None:
        changed = (column in self._active_columns) != active
        if active:
            self._active_columns.add(column)
        else:
            self._active_columns.discard(column)
        if changed:
            self.viewport().update()

    def set_active_filter_columns(self, columns: Iterable[int]) -> None:
        new_set = {int(c) for c in columns}
        if new_set != self._active_columns:
            self._active_columns = new_set
            self.viewport().update()

    def _dropdown_rect(self, section_rect: QRect) -> QRect:
        btn_w = min(22, max(16, section_rect.width() // 4))
        return QRect(
            section_rect.right() - btn_w,
            section_rect.top() + 1,
            btn_w,
            max(1, section_rect.height() - 2),
        )

    def paintSection(self, painter: QPainter, rect: QRect, logicalIndex: int) -> None:
        super().paintSection(painter, rect, logicalIndex)
        if logicalIndex < 0 or rect.width() < 42:
            return

        is_hovered = self._hovered_section == logicalIndex
        is_active = logicalIndex in self._active_columns
        if not (is_hovered or is_active):
            return

        c = _resolved_colors()
        drop_rect = self._dropdown_rect(rect)

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.fillRect(drop_rect, QColor(c.surface))
            bg = QColor(c.accent)
            bg.setAlpha(42 if (is_hovered and self._hover_on_dropdown) else 22)
            painter.fillRect(drop_rect, bg)

            divider_color = QColor(c.border)
            painter.setPen(QPen(divider_color, 1.0))
            painter.drawLine(
                drop_rect.left(),
                drop_rect.top() + 4,
                drop_rect.left(),
                drop_rect.bottom() - 4,
            )

            # Draw crisp down chevron '⌄'
            cx = drop_rect.center().x()
            cy = drop_rect.center().y()
            chev_color = (
                QColor(c.accent)
                if (is_active or (is_hovered and self._hover_on_dropdown))
                else QColor(c.muted)
            )
            pen = QPen(chev_color, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawLine(cx - 4, cy - 1, cx, cy + 3)
            painter.drawLine(cx, cy + 3, cx + 4, cy - 1)

            if is_active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(c.accent))
                painter.drawEllipse(cx + 3, drop_rect.top() + 4, 4, 4)
        finally:
            painter.restore()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        logical = self.logicalIndexAt(pos)
        on_drop = False
        if logical >= 0:
            sec_left = self.sectionViewportPosition(logical)
            sec_w = self.sectionSize(logical)
            sec_rect = QRect(sec_left, 0, sec_w, self.height())
            on_drop = self._dropdown_rect(sec_rect).contains(pos)
        if logical != self._hovered_section or on_drop != self._hover_on_dropdown:
            self._hovered_section = logical
            self._hover_on_dropdown = on_drop
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: object) -> None:
        self._hovered_section = -1
        self._hover_on_dropdown = False
        self.viewport().update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        logical = self.logicalIndexAt(pos)
        if logical >= 0:
            sec_left = self.sectionViewportPosition(logical)
            sec_w = self.sectionSize(logical)
            sec_rect = QRect(sec_left, 0, sec_w, self.height())
            drop_rect = self._dropdown_rect(sec_rect)
            if event.button() == Qt.MouseButton.RightButton or drop_rect.adjusted(-4, 0, 2, 0).contains(pos):
                global_pos = self.viewport().mapToGlobal(QPoint(max(0, sec_left), self.height()))
                self.column_filter_requested.emit(logical, global_pos)
                if logical == self._filter_column:
                    self.filter_requested.emit(global_pos)
                event.accept()
                return
        super().mousePressEvent(event)


SIZE_BUCKETS_ORDER: tuple[str, ...] = (
    "Tiny (0 - 16 KB)",
    "Small (16 KB - 1 MB)",
    "Medium (1 - 128 MB)",
    "Large (128 MB - 1 GB)",
    "Huge (1-4 GB)",
    "Gigantic (> 4 GB)",
    "Unspecified",
)

DATE_BUCKETS_ORDER: tuple[str, ...] = (
    "Today",
    "Yesterday",
    "Earlier this week",
    "Last week",
    "Earlier this month",
    "Last month",
    "Earlier this year",
    "A long time ago",
    "Unspecified",
)

TITLE_BUCKETS_ORDER: tuple[str, ...] = (
    "0 - 9",
    "A - H",
    "I - P",
    "Q - Z",
    "Khmer & Unicode (ក - អ)",
    "Symbols & Other",
)

PROGRESS_BUCKETS_ORDER: tuple[str, ...] = (
    "Completed (100%)",
    "Almost Done (75% - 99%)",
    "Halfway (25% - 74%)",
    "Starting (1% - 24%)",
    "Not Started (0%)",
)

SPEED_BUCKETS_ORDER: tuple[str, ...] = (
    "Fast (> 5 MB/s)",
    "Medium (500 KB/s - 5 MB/s)",
    "Slow (< 500 KB/s)",
    "Idle (—)",
)

ETA_BUCKETS_ORDER: tuple[str, ...] = (
    "Almost Done (< 1 min)",
    "Short (1 - 5 min)",
    "Medium (5 - 30 min)",
    "Long (> 30 min)",
    "Unspecified (—)",
)

STATUS_BUCKETS_ORDER: tuple[str, ...] = (
    "Downloading",
    "Queued",
    "Paused",
    "Completed",
    "Already downloaded",
    "Failed",
    "Cancelled",
)


def classify_size_bucket(size_bytes: object) -> str:
    """Classify a byte count into Windows 11 File Explorer size rank buckets."""
    try:
        b = float(str(size_bytes))
    except (TypeError, ValueError):
        return "Unspecified"
    if b <= 0:
        return "Unspecified"
    if b <= 16 * 1024:
        return "Tiny (0 - 16 KB)"
    if b <= 1024 * 1024:
        return "Small (16 KB - 1 MB)"
    if b <= 128 * 1024 * 1024:
        return "Medium (1 - 128 MB)"
    if b <= 1024**3:
        return "Large (128 MB - 1 GB)"
    if b <= 4 * (1024**3):
        return "Huge (1-4 GB)"
    return "Gigantic (> 4 GB)"


def classify_date_bucket(value: object) -> str:
    """Classify a timestamp into Windows 11 File Explorer date rank buckets."""
    if not value:
        return "Unspecified"
    raw = str(value).strip()
    if not raw or raw.lower() in {"none", "—", "-"}:
        return "Unspecified"
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        now = datetime.now(dt.tzinfo)
        delta_days = (now.date() - dt.date()).days
        if delta_days <= 0:
            return "Today"
        if delta_days == 1:
            return "Yesterday"
        if delta_days < 7:
            return "Earlier this week"
        if delta_days < 14:
            return "Last week"
        if dt.year == now.year and dt.month == now.month:
            return "Earlier this month"
        prev_month = 12 if now.month == 1 else now.month - 1
        prev_year = now.year - 1 if now.month == 1 else now.year
        if dt.year == prev_year and dt.month == prev_month:
            return "Last month"
        if dt.year == now.year:
            return "Earlier this year"
        return "A long time ago"
    except Exception:
        return "Unspecified"


def classify_title_bucket(title: object) -> str:
    """Classify a title/filename into Windows 11 alphabetical/script range buckets."""
    text = str(title or "").strip()
    if not text:
        return "Symbols & Other"
    first = text[0]
    for ch in text:
        if ch.isalnum() or ord(ch) > 127:
            first = ch
            break
    if first.isdigit():
        return "0 - 9"
    upper = first.upper()
    if "A" <= upper <= "H":
        return "A - H"
    if "I" <= upper <= "P":
        return "I - P"
    if "Q" <= upper <= "Z":
        return "Q - Z"
    if ord(first) > 127:
        return "Khmer & Unicode (ក - អ)"
    return "Symbols & Other"


def classify_progress_bucket(progress: object) -> str:
    try:
        pct = float(str(progress))
    except (TypeError, ValueError):
        pct = 0.0
    if pct >= 100.0:
        return "Completed (100%)"
    if pct >= 75.0:
        return "Almost Done (75% - 99%)"
    if pct >= 25.0:
        return "Halfway (25% - 74%)"
    if pct > 0.0:
        return "Starting (1% - 24%)"
    return "Not Started (0%)"


def classify_speed_bucket(speed_bps: object) -> str:
    try:
        spd = float(str(speed_bps))
    except (TypeError, ValueError):
        return "Idle (—)"
    if spd <= 0:
        return "Idle (—)"
    if spd > 5 * 1024 * 1024:
        return "Fast (> 5 MB/s)"
    if spd >= 500 * 1024:
        return "Medium (500 KB/s - 5 MB/s)"
    return "Slow (< 500 KB/s)"


def classify_eta_bucket(eta_seconds: object) -> str:
    try:
        sec = float(str(eta_seconds))
    except (TypeError, ValueError):
        return "Unspecified (—)"
    if sec <= 0:
        return "Unspecified (—)"
    if sec < 60:
        return "Almost Done (< 1 min)"
    if sec <= 300:
        return "Short (1 - 5 min)"
    if sec <= 1800:
        return "Medium (5 - 30 min)"
    return "Long (> 30 min)"


def _rank_sort_values(values: Iterable[str], column_title: str) -> list[str]:
    col = column_title.strip().lower()
    present = {str(v).strip() for v in values if v is not None and str(v).strip()}

    if col in {"size", "transferred"}:
        # Always show standard Windows 11 Size rank buckets in rank order
        base = [
            "Tiny (0 - 16 KB)",
            "Small (16 KB - 1 MB)",
            "Medium (1 - 128 MB)",
            "Large (128 MB - 1 GB)",
            "Huge (1-4 GB)",
        ]
        if "Gigantic (> 4 GB)" in present:
            base.append("Gigantic (> 4 GB)")
        base.append("Unspecified")
        return base

    if col in {"date download", "downloaded"}:
        ordered = [b for b in DATE_BUCKETS_ORDER if b in present]
        return ordered if ordered else ["Today", "Yesterday", "Earlier this week", "Earlier this month", "Unspecified"]

    if col == "title":
        ordered = [b for b in TITLE_BUCKETS_ORDER if b in present]
        return ordered if ordered else list(TITLE_BUCKETS_ORDER)

    if col == "progress":
        ordered = [b for b in PROGRESS_BUCKETS_ORDER if b in present]
        return ordered if ordered else list(PROGRESS_BUCKETS_ORDER)

    if col == "speed":
        ordered = [b for b in SPEED_BUCKETS_ORDER if b in present]
        return ordered if ordered else list(SPEED_BUCKETS_ORDER)

    if col == "eta":
        ordered = [b for b in ETA_BUCKETS_ORDER if b in present]
        return ordered if ordered else list(ETA_BUCKETS_ORDER)

    if col == "status":
        rank_map = {name.lower(): idx for idx, name in enumerate(STATUS_BUCKETS_ORDER)}
        items = sorted(present, key=lambda v: (rank_map.get(v.lower(), 99), v.casefold()))
        return items if items else list(STATUS_BUCKETS_ORDER[:5])

    if col == "quality":
        def _quality_rank(q: str) -> tuple[int, str]:
            digits = "".join(ch for ch in q if ch.isdigit())
            if digits:
                return (-int(digits), q.casefold())
            if "4k" in q.lower():
                return (-2160, q.casefold())
            if "2k" in q.lower():
                return (-1440, q.casefold())
            if "audio" in q.lower():
                return (-1, q.casefold())
            return (0, q.casefold())
        items = sorted(present, key=_quality_rank)
        return items if items else ["1080p", "720p", "480p", "360p", "Audio Only"]

    sorted_vals = sorted(present, key=str.casefold)
    if not sorted_vals:
        return ["MP4 Video File", "MP3 File", "WEBM Video File"] if col == "type" else ["—"]
    return sorted_vals


def _icon_for_type_label(type_label: str, column_title: str = ""):
    lower = type_label.lower()
    col_lower = column_title.lower()
    c = _resolved_colors()
    if "destination" in col_lower or "folder" in lower or ":\\" in lower or lower.startswith("/"):
        return get_sf_icon("folder", color_hex=c.accent, size=15)
    if "status" in col_lower:
        if "completed" in lower or "already" in lower:
            return get_sf_icon("check", color_hex=c.success, size=15)
        if "failed" in lower or "cancelled" in lower:
            return get_sf_icon("clear", color_hex=c.danger, size=15)
        if "paused" in lower:
            return get_sf_icon("pause", color_hex=c.warning, size=15)
        return get_sf_icon("intake", color_hex=c.accent, size=15)
    if "platform" in col_lower:
        return get_sf_icon("sites", color_hex=c.accent, size=15)
    if "date" in col_lower or "downloaded" in col_lower or "eta" in col_lower:
        return get_sf_icon("history", color_hex=c.accent, size=15)
    if "video" in lower or "quality" in col_lower:
        return get_sf_icon("video", color_hex=c.accent, size=15)
    return get_sf_icon("file", color_hex=c.accent, size=15)


def show_type_filter_popup(
    parent: QWidget,
    global_pos: QPoint,
    available_types: Iterable[str],
    selected_types: set[str],
    on_changed: Callable[[set[str]], None],
    *,
    column_title: str = "Type",
) -> QMenu:
    """Display a Windows 11 Explorer-style checkbox list popup for filtering any column."""
    values_sorted = _rank_sort_values(available_types, column_title)

    menu = QMenu(parent)
    container = QWidget(menu)
    container.setStyleSheet("background: transparent;")
    layout = QVBoxLayout(container)
    layout.setContentsMargins(4, 4, 4, 4)
    layout.setSpacing(4)

    list_widget = QListWidget(container)
    list_widget.setObjectName("FilterPopupList")
    list_widget.setFrameShape(QFrame.Shape.NoFrame)
    list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    list_widget.setSelectionMode(QListWidget.SelectionMode.NoSelection)
    list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    list_widget.setIconSize(QSize(16, 16))

    for t_label in values_sorted:
        item = QListWidgetItem(_icon_for_type_label(t_label, column_title), t_label)
        item.setToolTip(t_label)
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
        )
        item.setCheckState(
            Qt.CheckState.Checked if t_label in selected_types else Qt.CheckState.Unchecked
        )
        item.setSizeHint(QSize(240, 28))
        list_widget.addItem(item)

    row_count = max(1, len(values_sorted))
    list_height = min(340, row_count * 29 + 8)
    list_widget.setFixedSize(260, list_height)
    layout.addWidget(list_widget)

    if selected_types:
        clear_btn = QPushButton(tr(f"Show All ({column_title})"), container)
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(lambda: (on_changed(set()), menu.close()))
        layout.addWidget(clear_btn)

    def _handle_item_changed(_item: QListWidgetItem) -> None:
        checked: set[str] = set()
        for idx in range(list_widget.count()):
            it = list_widget.item(idx)
            if it and it.checkState() == Qt.CheckState.Checked:
                checked.add(it.text())
        on_changed(checked)

    list_widget.itemChanged.connect(_handle_item_changed)

    widget_action = QWidgetAction(menu)
    widget_action.setDefaultWidget(container)
    menu.addAction(widget_action)
    menu.exec(global_pos)
    return menu


def mapping_or_attr(item: object, name: str, default: Any = None) -> Any:
    """Read `name` from a Mapping or object attribute."""
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def format_duration(value: object, *, empty_text: str = "—") -> str:
    """Format seconds as M:SS or H:MM:SS."""
    try:
        seconds = max(0, int(float(str(value))))
    except (TypeError, ValueError):
        return empty_text
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_bytes(value: object, *, allow_zero: bool = True) -> str:
    """Format byte count using IEC units (B, KiB, MiB, GiB, TiB)."""
    try:
        raw = float(str(value))
    except (TypeError, ValueError):
        return "—"
    if not allow_zero and raw <= 0:
        return "—"
    size = max(0.0, raw)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            break
        size /= 1024
    return f"{size:.0f} {unit}" if unit == "B" and allow_zero else f"{size:.1f} {unit}"


def format_date(value: object) -> str:
    """Format ISO-8601 timestamp into YYYY-MM-DD HH:MM."""
    if not value:
        return "—"
    raw = str(value).strip()
    if not raw or raw.lower() == "none":
        return "—"
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw[:16].replace("T", " ") if len(raw) >= 16 else raw


def parse_sort_timestamp(value: object) -> float:
    """Parse an ISO-8601 timestamp string into a sortable UTC epoch float."""
    if not value:
        return 0.0
    raw = str(value).strip()
    if not raw or raw.lower() == "none":
        return 0.0
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


__all__ = [
    "BusyPanel",
    "Card",
    "DATE_BUCKETS_ORDER",
    "ETA_BUCKETS_ORDER",
    "ElidedLabel",
    "EmptyState",
    "FluentComboBox",
    "PROGRESS_BUCKETS_ORDER",
    "SIZE_BUCKETS_ORDER",
    "SPEED_BUCKETS_ORDER",
    "STATUS_BUCKETS_ORDER",
    "SettingsCard",
    "StatusBadge",
    "TITLE_BUCKETS_ORDER",
    "ToggleSwitch",
    "TypeFilterHeaderView",
    "UrlDropEdit",
    "classify_date_bucket",
    "classify_eta_bucket",
    "classify_progress_bucket",
    "classify_size_bucket",
    "classify_speed_bucket",
    "classify_title_bucket",
    "describe_media_type",
    "format_bytes",
    "format_date",
    "format_duration",
    "mapping_or_attr",
    "parse_sort_timestamp",
    "set_thumbnail",
    "show_type_filter_popup",
]
