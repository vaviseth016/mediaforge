"""Compact always-on-top Mini Floating Progress Widget (2026 Fluent Pill <-> Drawer).

Implements a single lightweight non-focus-stealing floating dock (`1 HWND`) that:
1. Auto-hides during Windows fullscreen apps, games, and presentation mode (`SHQueryUserNotificationState`).
2. Displays a compact floating pill (`↓ 3/10 · 62% · 18.4 MB/s`) expandable into a scrollable
   multi-file drawer with per-file progress, Pause/Resume/Cancel/Retry, Open File, and Open Folder.
3. Auto-hides cleanly on full completion (pausing countdown on hover), while staying open with a
   one-click `Retry Failed` action whenever any job fails.
4. Supports Drag & Drop URLs directly onto the pill or drawer to queue downloads immediately.
5. Remembers user-dragged position across restarts and safely clamps to available screen geometry
   on multi-monitor setups, expanding upward when anchored near the bottom edge.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QEnterEvent,
    QGuiApplication,
    QMouseEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mediaforge import APP_DISPLAY_NAME
from mediaforge.ui.i18n import tr
from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.theme import ThemeColors, get_resolved_colors

logger = logging.getLogger("mediaforge.ui.mini_widget")

_ACTIVE_STATES = frozenset({"downloading", "post_processing", "analyzing", "preparing"})
_QUEUED_STATES = frozenset({"queued", "created"})
_PAUSED_STATES = frozenset({"paused"})
_FAILED_STATES = frozenset({"failed"})
_COMPLETED_STATES = frozenset({"completed", "skipped"})

_URL_TEXT_RE = re.compile(r"(?:https?://[^\s<>\"']+|magnet:\?[^\s<>\"']+)", re.IGNORECASE)

_PILL_WIDTH = 316
_PILL_HEIGHT = 52
_DRAWER_WIDTH = 384
_DRAWER_MIN_HEIGHT = 176
_DRAWER_MAX_HEIGHT = 390
_SCREEN_MARGIN = 14
_DRAG_THRESHOLD_PX = 5
_AUTO_HIDE_DELAY_MS = 6000
_FULLSCREEN_POLL_MS = 2500

# Win32 QUERY_USER_NOTIFICATION_STATE values that mean "do not disturb / fullscreen"
_QUNS_BUSY = 2
_QUNS_RUNNING_D3D_FULL_SCREEN = 3
_QUNS_PRESENTATION_MODE = 4


def is_fullscreen_or_dnd_active() -> bool:
    """Return True when Windows reports a fullscreen app, D3D game, or presentation mode."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        state = ctypes.c_int(0)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        return hr == 0 and state.value in (
            _QUNS_BUSY,
            _QUNS_RUNNING_D3D_FULL_SCREEN,
            _QUNS_PRESENTATION_MODE,
        )
    except Exception:
        return False


def extract_dropped_urls(mime_data: QMimeData | None) -> list[str]:
    """Extract unique HTTP(S) or magnet URLs from Qt drag-and-drop MIME data."""
    if mime_data is None:
        return []
    candidates: list[str] = []
    if mime_data.hasUrls():
        for qurl in mime_data.urls():
            raw = qurl.toString().strip()
            if raw.lower().startswith(("http://", "https://", "magnet:?")):
                candidates.append(raw)
    if mime_data.hasText():
        text = mime_data.text() or ""
        for match in _URL_TEXT_RE.findall(text):
            cleaned = match.rstrip(".,);]>'\"")
            if cleaned:
                candidates.append(cleaned)
    seen: set[str] = set()
    unique: list[str] = []
    for url in candidates:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def clamp_point_to_screens(
    pos: QPoint,
    size: QSize,
    screens: Sequence[QRect],
    *,
    margin: int = _SCREEN_MARGIN,
) -> QPoint:
    """Clamp a top-level widget position inside the nearest valid screen rectangle."""
    if not screens:
        return QPoint(max(margin, pos.x()), max(margin, pos.y()))

    center = QPoint(pos.x() + size.width() // 2, pos.y() + size.height() // 2)
    target = screens[0]
    best_dist_sq: int | None = None
    for rect in screens:
        if rect.contains(center):
            target = rect
            break
        cx = max(rect.left(), min(center.x(), rect.right()))
        cy = max(rect.top(), min(center.y(), rect.bottom()))
        dist_sq = (center.x() - cx) ** 2 + (center.y() - cy) ** 2
        if best_dist_sq is None or dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            target = rect

    min_x = target.left() + margin
    max_x = max(min_x, target.right() - size.width() - margin)
    min_y = target.top() + margin
    max_y = max(min_y, target.bottom() - size.height() - margin)

    clamped_x = max(min_x, min(pos.x(), max_x))
    clamped_y = max(min_y, min(pos.y(), max_y))
    return QPoint(clamped_x, clamped_y)


def _format_speed(speed_bps: float | int | None) -> str:
    if not speed_bps or speed_bps <= 0:
        return ""
    val = float(speed_bps)
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB/s"
    if val >= 1024:
        return f"{val / 1024:.0f} KB/s"
    return f"{int(val)} B/s"


def _format_bytes(size_bytes: float | int | None) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.1f} {unit}" if unit in ("MB", "GB", "TB") else f"{int(val)} {unit}"
        val /= 1024.0
    return f"{val:.1f} GB"


def _format_eta(eta_seconds: float | int | None) -> str:
    if eta_seconds is None or eta_seconds < 0:
        return ""
    secs = int(eta_seconds)
    if secs >= 3600:
        return f"{secs // 3600}h {(secs % 3600) // 60:02d}m"
    if secs >= 60:
        return f"{secs // 60}:{secs % 60:02d}"
    return f"{secs}s"


def _state_sort_rank(state: str) -> int:
    if state in _ACTIVE_STATES:
        return 0
    if state in _QUEUED_STATES:
        return 1
    if state in _PAUSED_STATES:
        return 2
    if state in _FAILED_STATES:
        return 3
    if state in _COMPLETED_STATES:
        return 4
    return 5


class _MiniJobRow(QFrame):
    """Compact single-job row inside the Mini Floating Progress Drawer."""

    pause_clicked = Signal(str)
    resume_clicked = Signal(str)
    cancel_clicked = Signal(str)
    retry_clicked = Signal(str)
    open_file_clicked = Signal(str)
    open_folder_clicked = Signal(str)

    def __init__(self, job_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.job_id = job_id
        self._output_path: str | None = None
        self._destination: str | None = None
        self._state: str = "queued"
        self.setObjectName("MiniJobRow")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 7, 10, 7)
        outer.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        self.title_label = QLabel()
        self.title_label.setObjectName("MiniRowTitle")
        self.title_label.setMinimumWidth(140)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        top_row.addWidget(self.title_label, 1)

        self.primary_btn = QToolButton()
        self.primary_btn.setObjectName("MiniIconBtn")
        self.primary_btn.setFixedSize(22, 22)
        self.primary_btn.setIconSize(QSize(13, 13))
        self.primary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_btn.clicked.connect(self._on_primary_clicked)
        top_row.addWidget(self.primary_btn)

        self.secondary_btn = QToolButton()
        self.secondary_btn.setObjectName("MiniIconBtn")
        self.secondary_btn.setFixedSize(22, 22)
        self.secondary_btn.setIconSize(QSize(13, 13))
        self.secondary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.secondary_btn.clicked.connect(self._on_secondary_clicked)
        top_row.addWidget(self.secondary_btn)

        outer.addLayout(top_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("MiniRowProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(4)
        outer.addWidget(self.progress_bar)

        self.meta_label = QLabel()
        self.meta_label.setObjectName("MiniRowMeta")
        outer.addWidget(self.meta_label)

    def update_snapshot(self, snapshot: Mapping[str, Any], colors: ThemeColors) -> None:
        state = str(snapshot.get("state") or "queued").lower()
        self._state = state
        self._output_path = str(snapshot.get("output_path") or "") or None
        self._destination = str(snapshot.get("destination") or "") or None

        raw_title = str(snapshot.get("title") or snapshot.get("url") or "Download").strip()
        metrics = self.title_label.fontMetrics()
        elided = metrics.elidedText(raw_title, Qt.TextElideMode.ElideMiddle, 250)
        self.title_label.setText(elided)
        self.title_label.setToolTip(raw_title)

        pct = max(0, min(100, int(round(float(snapshot.get("progress") or 0.0)))))
        if state in _COMPLETED_STATES:
            pct = 100
        self.progress_bar.setValue(pct)

        # Progress bar color by state
        if state in _COMPLETED_STATES:
            bar_color = colors.success
        elif state in _FAILED_STATES:
            bar_color = colors.danger
        elif state in _PAUSED_STATES:
            bar_color = colors.warning
        else:
            bar_color = colors.accent

        self.progress_bar.setStyleSheet(
            f"QProgressBar#MiniRowProgress {{"
            f"  background: {colors.border}; border: none; border-radius: 2px;"
            f"}}"
            f"QProgressBar#MiniRowProgress::chunk {{"
            f"  background: {bar_color}; border-radius: 2px;"
            f"}}"
        )

        # Compact status metadata
        if state in _ACTIVE_STATES:
            parts = [f"{pct}%"]
            spd = _format_speed(snapshot.get("speed"))
            if spd:
                parts.append(spd)
            eta = _format_eta(snapshot.get("eta"))
            if eta:
                parts.append(f"ETA {eta}")
            elif state == "post_processing":
                parts.append(tr("Processing…"))
            self.meta_label.setText(" · ".join(parts))
        elif state in _QUEUED_STATES:
            self.meta_label.setText(tr("Queued"))
        elif state in _PAUSED_STATES:
            self.meta_label.setText(tr("Paused · {pct}%", pct=pct))
        elif state in _COMPLETED_STATES:
            size_txt = _format_bytes(snapshot.get("downloaded_bytes") or snapshot.get("total_bytes"))
            self.meta_label.setText(
                f"{tr('Completed')} · {size_txt}" if size_txt else tr("Completed")
            )
        elif state in _FAILED_STATES:
            err = str(snapshot.get("error") or tr("Download failed")).splitlines()[0]
            short_err = err if len(err) <= 44 else err[:41] + "…"
            self.meta_label.setText(f"{tr('Failed')} · {short_err}")
            self.meta_label.setToolTip(err)
        else:
            self.meta_label.setText(state.replace("_", " ").title())

        # Contextual action buttons
        if state in _ACTIVE_STATES or state in _QUEUED_STATES:
            self.primary_btn.setIcon(get_sf_icon("pause", size=13))
            self.primary_btn.setToolTip(tr("Pause"))
            self.primary_btn.setVisible(True)
            self.secondary_btn.setIcon(get_sf_icon("cancel", size=13))
            self.secondary_btn.setToolTip(tr("Cancel"))
            self.secondary_btn.setVisible(True)
        elif state in _PAUSED_STATES:
            self.primary_btn.setIcon(get_sf_icon("play", size=13))
            self.primary_btn.setToolTip(tr("Resume"))
            self.primary_btn.setVisible(True)
            self.secondary_btn.setIcon(get_sf_icon("cancel", size=13))
            self.secondary_btn.setToolTip(tr("Cancel"))
            self.secondary_btn.setVisible(True)
        elif state in _FAILED_STATES:
            self.primary_btn.setIcon(get_sf_icon("refresh", size=13))
            self.primary_btn.setToolTip(tr("Retry"))
            self.primary_btn.setVisible(True)
            self.secondary_btn.setIcon(get_sf_icon("cancel", size=13))
            self.secondary_btn.setToolTip(tr("Cancel"))
            self.secondary_btn.setVisible(True)
        elif state in _COMPLETED_STATES:
            self.primary_btn.setIcon(get_sf_icon("file", size=13))
            self.primary_btn.setToolTip(tr("Open File"))
            self.primary_btn.setVisible(bool(self._output_path))
            self.secondary_btn.setIcon(get_sf_icon("folder", size=13))
            self.secondary_btn.setToolTip(tr("Open Folder"))
            self.secondary_btn.setVisible(True)
        else:
            self.primary_btn.setVisible(False)
            self.secondary_btn.setVisible(False)

    def _on_primary_clicked(self) -> None:
        if self._state in _ACTIVE_STATES or self._state in _QUEUED_STATES:
            self.pause_clicked.emit(self.job_id)
        elif self._state in _PAUSED_STATES:
            self.resume_clicked.emit(self.job_id)
        elif self._state in _FAILED_STATES:
            self.retry_clicked.emit(self.job_id)
        elif self._state in _COMPLETED_STATES and self._output_path:
            self.open_file_clicked.emit(self._output_path)

    def _on_secondary_clicked(self) -> None:
        if self._state in _COMPLETED_STATES:
            self.open_folder_clicked.emit(self._output_path or self._destination or "")
        else:
            self.cancel_clicked.emit(self.job_id)


class MiniProgressWidget(QWidget):
    """Single always-on-top Fluent Mini Floating Progress Pill & Expandable Drawer."""

    pause_job_requested = Signal(str)
    resume_job_requested = Signal(str)
    cancel_job_requested = Signal(str)
    retry_job_requested = Signal(str)
    pause_all_requested = Signal()
    resume_all_requested = Signal()
    retry_failed_requested = Signal()
    open_file_requested = Signal(str)
    open_folder_requested = Signal(str)
    open_main_window_requested = Signal()
    urls_dropped = Signal(list)
    position_changed = Signal(int, int)

    def __init__(
        self,
        *,
        mode: str = "auto",
        saved_position: tuple[int, int] | None = None,
        fullscreen_checker: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("MiniProgressWidget")
        self.setWindowTitle(tr("{app} Mini Progress", app=APP_DISPLAY_NAME))
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAcceptDrops(True)

        self._mode: str = mode if mode in ("auto", "always", "off") else "auto"
        self._main_window_visible: bool = True
        self._expanded: bool = False
        self._user_hidden: bool = False
        self._manual_pinned: bool = False
        self._hovered: bool = False
        self._drag_highlight: bool = False
        self._had_active_session: bool = False
        self._completion_banner_active: bool = False
        self._fullscreen_suppressed: bool = False
        self._fullscreen_checker: Callable[[], bool] = (
            fullscreen_checker or is_fullscreen_or_dnd_active
        )

        self._saved_position: QPoint | None = (
            QPoint(int(saved_position[0]), int(saved_position[1]))
            if saved_position is not None
            else None
        )
        self._has_positioned: bool = False

        # Drag state
        self._drag_press_global: QPoint | None = None
        self._drag_origin_pos: QPoint | None = None
        self._is_dragging: bool = False
        self._drag_started_on_pill: bool = False

        # Job snapshot & row widget cache (only actionable rows: active/queued/paused/failed)
        self._snapshots: list[dict[str, Any]] = []
        self._rows: dict[str, _MiniJobRow] = {}
        self._session_job_ids: set[str] = set()
        self._session_completed_ids: set[str] = set()
        self._latest_folder: str = ""
        self._has_active_or_queued: bool = False
        self._has_paused: bool = False
        self._failed_count: int = 0
        self._completed_count: int = 0

        # Auto-hide timer (paused while hovered)
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(_AUTO_HIDE_DELAY_MS)
        self._auto_hide_timer.timeout.connect(self._on_auto_hide_timeout)

        # Fullscreen / Do-Not-Disturb polling timer (runs only when widget wants visibility)
        self._dnd_timer = QTimer(self)
        self._dnd_timer.setInterval(_FULLSCREEN_POLL_MS)
        self._dnd_timer.timeout.connect(self._check_fullscreen_dnd)

        self._build_ui()
        self.apply_theme_styles()
        self._sync_geometry_for_state(initial=True)

    # ── UI Construction ────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(4, 4, 4, 4)
        root_layout.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("MiniCard")
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)
        root_layout.addWidget(self._card)

        # ── Compact Pill Bar ──────────────────────────────────────────────
        self._pill_container = QWidget(self._card)
        self._pill_container.setObjectName("MiniPillBar")
        self._pill_container.setFixedHeight(_PILL_HEIGHT - 8)
        self._pill_container.setCursor(Qt.CursorShape.OpenHandCursor)
        pill_outer = QVBoxLayout(self._pill_container)
        pill_outer.setContentsMargins(12, 7, 8, 6)
        pill_outer.setSpacing(5)

        pill_row = QHBoxLayout()
        pill_row.setContentsMargins(0, 0, 0, 0)
        pill_row.setSpacing(7)

        self._pill_icon = QLabel()
        self._pill_icon.setFixedSize(16, 16)
        pill_row.addWidget(self._pill_icon)

        self._pill_label = QLabel(tr("Ready · Drop link here"))
        self._pill_label.setObjectName("MiniPillText")
        self._pill_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        pill_row.addWidget(self._pill_label, 1)

        self._pill_expand_btn = QToolButton()
        self._pill_expand_btn.setObjectName("MiniHeaderBtn")
        self._pill_expand_btn.setFixedSize(24, 24)
        self._pill_expand_btn.setText("▴")
        self._pill_expand_btn.setToolTip(tr("Expand download list"))
        self._pill_expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pill_expand_btn.clicked.connect(lambda: self.set_expanded(True))
        pill_row.addWidget(self._pill_expand_btn)

        self._pill_open_btn = QToolButton()
        self._pill_open_btn.setObjectName("MiniHeaderBtn")
        self._pill_open_btn.setFixedSize(24, 24)
        self._pill_open_btn.setIconSize(QSize(13, 13))
        self._pill_open_btn.setToolTip(tr("Open MediaForge"))
        self._pill_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pill_open_btn.clicked.connect(self.open_main_window_requested.emit)
        pill_row.addWidget(self._pill_open_btn)

        self._pill_hide_btn = QToolButton()
        self._pill_hide_btn.setObjectName("MiniHeaderBtn")
        self._pill_hide_btn.setFixedSize(24, 24)
        self._pill_hide_btn.setIconSize(QSize(12, 12))
        self._pill_hide_btn.setToolTip(tr("Hide mini widget"))
        self._pill_hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pill_hide_btn.clicked.connect(self.dismiss_temporarily)
        pill_row.addWidget(self._pill_hide_btn)

        pill_outer.addLayout(pill_row)

        self._pill_progress = QProgressBar()
        self._pill_progress.setObjectName("MiniPillProgress")
        self._pill_progress.setTextVisible(False)
        self._pill_progress.setRange(0, 100)
        self._pill_progress.setValue(0)
        self._pill_progress.setFixedHeight(3)
        pill_outer.addWidget(self._pill_progress)

        card_layout.addWidget(self._pill_container)

        # ── Expanded Drawer Container ─────────────────────────────────────
        self._drawer_container = QWidget(self._card)
        self._drawer_container.setObjectName("MiniDrawer")
        drawer_layout = QVBoxLayout(self._drawer_container)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        drawer_layout.setSpacing(0)

        # Draggable header bar
        self._drawer_header = QFrame(self._drawer_container)
        self._drawer_header.setObjectName("MiniDrawerHeader")
        self._drawer_header.setCursor(Qt.CursorShape.OpenHandCursor)
        hdr_layout = QHBoxLayout(self._drawer_header)
        hdr_layout.setContentsMargins(12, 9, 8, 9)
        hdr_layout.setSpacing(6)

        self._drawer_icon = QLabel()
        self._drawer_icon.setFixedSize(16, 16)
        hdr_layout.addWidget(self._drawer_icon)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        self._drawer_title = QLabel(tr("Downloads"))
        self._drawer_title.setObjectName("MiniDrawerTitle")
        self._drawer_subtitle = QLabel(tr("Drop links here to download"))
        self._drawer_subtitle.setObjectName("MiniDrawerSub")
        title_col.addWidget(self._drawer_title)
        title_col.addWidget(self._drawer_subtitle)
        hdr_layout.addLayout(title_col, 1)

        self._pause_resume_all_btn = QToolButton()
        self._pause_resume_all_btn.setObjectName("MiniHeaderBtn")
        self._pause_resume_all_btn.setFixedSize(26, 26)
        self._pause_resume_all_btn.setIconSize(QSize(13, 13))
        self._pause_resume_all_btn.setToolTip(tr("Pause All Downloads"))
        self._pause_resume_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pause_resume_all_btn.clicked.connect(self._on_pause_resume_all_clicked)
        hdr_layout.addWidget(self._pause_resume_all_btn)

        self._drawer_open_btn = QToolButton()
        self._drawer_open_btn.setObjectName("MiniHeaderBtn")
        self._drawer_open_btn.setFixedSize(26, 26)
        self._drawer_open_btn.setIconSize(QSize(13, 13))
        self._drawer_open_btn.setToolTip(tr("Open MediaForge"))
        self._drawer_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_open_btn.clicked.connect(self.open_main_window_requested.emit)
        hdr_layout.addWidget(self._drawer_open_btn)

        self._drawer_collapse_btn = QToolButton()
        self._drawer_collapse_btn.setObjectName("MiniHeaderBtn")
        self._drawer_collapse_btn.setFixedSize(26, 26)
        self._drawer_collapse_btn.setText("▾")
        self._drawer_collapse_btn.setToolTip(tr("Collapse to compact pill"))
        self._drawer_collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_collapse_btn.clicked.connect(lambda: self.set_expanded(False))
        hdr_layout.addWidget(self._drawer_collapse_btn)

        self._drawer_hide_btn = QToolButton()
        self._drawer_hide_btn.setObjectName("MiniHeaderBtn")
        self._drawer_hide_btn.setFixedSize(26, 26)
        self._drawer_hide_btn.setIconSize(QSize(12, 12))
        self._drawer_hide_btn.setToolTip(tr("Hide mini widget"))
        self._drawer_hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_hide_btn.clicked.connect(self.dismiss_temporarily)
        hdr_layout.addWidget(self._drawer_hide_btn)

        drawer_layout.addWidget(self._drawer_header)

        # Scrollable rows list
        self._scroll = QScrollArea(self._drawer_container)
        self._scroll.setObjectName("MiniScroll")
        self._scroll.setMinimumHeight(0)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)

        self._rows_host = QWidget()
        self._rows_host.setObjectName("MiniRowsHost")
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(8, 6, 8, 6)
        self._rows_layout.setSpacing(5)
        self._empty_label = QLabel(tr("Drag & drop a link here to start downloading"))
        self._empty_label.setObjectName("MiniEmptyHint")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._rows_layout.addWidget(self._empty_label)
        self._rows_layout.addStretch(1)

        self._scroll.setWidget(self._rows_host)
        drawer_layout.addWidget(self._scroll, 1)

        # Footer action bar (Open Folder / Retry Failed)
        self._footer = QFrame(self._drawer_container)
        self._footer.setObjectName("MiniFooter")
        footer_layout = QHBoxLayout(self._footer)
        footer_layout.setContentsMargins(10, 7, 10, 8)
        footer_layout.setSpacing(8)

        self._footer_status = QLabel("")
        self._footer_status.setObjectName("MiniFooterStatus")
        footer_layout.addWidget(self._footer_status, 1)

        self._retry_failed_btn = QPushButton(tr("Retry Failed"))
        self._retry_failed_btn.setObjectName("MiniDangerBtn")
        self._retry_failed_btn.setIconSize(QSize(13, 13))
        self._retry_failed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._retry_failed_btn.clicked.connect(self.retry_failed_requested.emit)
        self._retry_failed_btn.setVisible(False)
        footer_layout.addWidget(self._retry_failed_btn)

        self._open_folder_btn = QPushButton(tr("Open Folder"))
        self._open_folder_btn.setObjectName("MiniSecondaryBtn")
        self._open_folder_btn.setIconSize(QSize(13, 13))
        self._open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._open_folder_btn.clicked.connect(
            lambda: self.open_folder_requested.emit(self._latest_folder)
        )
        footer_layout.addWidget(self._open_folder_btn)

        self._footer.setVisible(False)
        drawer_layout.addWidget(self._footer)

        self._drawer_container.setVisible(False)
        card_layout.addWidget(self._drawer_container)

    # ── Theme & Icon Refresh ───────────────────────────────────────────────

    def refresh_icons(self) -> None:
        """Re-apply theme stylesheet and icons (called automatically by apply_theme)."""
        self.apply_theme_styles()
        self._sync_icons()
        colors = get_resolved_colors()
        for snap in self._snapshots:
            jid = str(snap.get("id") or "")
            row = self._rows.get(jid)
            if row is not None:
                row.update_snapshot(snap, colors)

    def _sync_icons(self) -> None:
        self._pill_open_btn.setIcon(get_sf_icon("queue", size=13))
        self._pill_hide_btn.setIcon(get_sf_icon("cancel", size=12))
        self._drawer_open_btn.setIcon(get_sf_icon("queue", size=13))
        self._drawer_hide_btn.setIcon(get_sf_icon("cancel", size=12))
        self._retry_failed_btn.setIcon(get_sf_icon("refresh", size=13))
        self._open_folder_btn.setIcon(get_sf_icon("folder", size=13))

        if self._has_active_or_queued:
            icon_key = "intake"
        elif self._failed_count > 0:
            icon_key = "warning"
        elif self._completed_count > 0:
            icon_key = "check"
        else:
            icon_key = "intake"
        pix = get_sf_icon(icon_key, size=15).pixmap(15, 15)
        self._pill_icon.setPixmap(pix)
        self._drawer_icon.setPixmap(pix)

        if self._has_active_or_queued:
            self._pause_resume_all_btn.setIcon(get_sf_icon("pause", size=13))
            self._pause_resume_all_btn.setToolTip(tr("Pause All Downloads"))
        else:
            self._pause_resume_all_btn.setIcon(get_sf_icon("play", size=13))
            self._pause_resume_all_btn.setToolTip(tr("Resume All Downloads"))

    def apply_theme_styles(self) -> None:
        c = get_resolved_colors()
        border_rule = (
            f"2px dashed {c.accent}" if self._drag_highlight else f"1px solid {c.border_strong}"
        )
        card_radius = "12px" if self._expanded else "14px"
        self.setStyleSheet(
            f"""
            QFrame#MiniCard {{
                background: {c.surface_elevated};
                border: {border_rule};
                border-radius: {card_radius};
            }}
            QFrame#MiniDrawerHeader {{
                background: {c.raised};
                border-top-left-radius: 11px;
                border-top-right-radius: 11px;
                border-bottom: 1px solid {c.border};
            }}
            QFrame#MiniFooter {{
                background: {c.raised};
                border-bottom-left-radius: 11px;
                border-bottom-right-radius: 11px;
                border-top: 1px solid {c.border};
            }}
            QScrollArea#MiniScroll, QWidget#MiniRowsHost {{
                background: transparent;
                border: none;
            }}
            QFrame#MiniJobRow {{
                background: {c.surface};
                border: 1px solid {c.border};
                border-radius: 8px;
            }}
            QLabel#MiniPillText {{
                color: {c.text};
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#MiniDrawerTitle {{
                color: {c.text};
                font-size: 12px;
                font-weight: 700;
            }}
            QLabel#MiniDrawerSub, QLabel#MiniRowMeta, QLabel#MiniEmptyHint, QLabel#MiniFooterStatus {{
                color: {c.muted};
                font-size: 11px;
            }}
            QLabel#MiniRowTitle {{
                color: {c.text};
                font-size: 12px;
                font-weight: 600;
            }}
            QToolButton#MiniHeaderBtn, QToolButton#MiniIconBtn {{
                background: transparent;
                color: {c.text};
                border: none;
                border-radius: 6px;
                padding: 2px;
                font-size: 12px;
            }}
            QToolButton#MiniHeaderBtn:hover, QToolButton#MiniIconBtn:hover {{
                background: {c.table_row_hover};
            }}
            QPushButton#MiniSecondaryBtn {{
                background: {c.surface};
                color: {c.text};
                border: 1px solid {c.border_strong};
                border-radius: 6px;
                min-height: 24px;
                max-height: 28px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#MiniSecondaryBtn:hover {{
                background: {c.table_row_hover};
            }}
            QPushButton#MiniDangerBtn {{
                background: {c.danger_bg};
                color: {c.danger};
                border: 1px solid {c.danger_border};
                border-radius: 6px;
                min-height: 24px;
                max-height: 28px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#MiniDangerBtn:hover {{
                background: {c.danger_hover_bg};
            }}
            QProgressBar#MiniPillProgress {{
                background: {c.border};
                border: none;
                border-radius: 1.5px;
            }}
            QProgressBar#MiniPillProgress::chunk {{
                background: {c.accent};
                border-radius: 1.5px;
            }}
            """
        )
        self._sync_icons()

    # ── Configuration & Lifecycle Controls ─────────────────────────────────

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    @property
    def auto_hide_timer_active(self) -> bool:
        return self._auto_hide_timer.isActive()

    def set_mode(self, mode: str) -> None:
        normalized = mode if mode in ("auto", "always", "off") else "auto"
        self._mode = normalized
        if normalized == "off":
            self._manual_pinned = False
            self._auto_hide_timer.stop()
            self._dnd_timer.stop()
            self.hide()
            return
        if normalized == "always":
            self._user_hidden = False
        self._evaluate_visibility()

    def set_main_window_visible(self, visible: bool) -> None:
        self._main_window_visible = bool(visible)
        if not visible:
            # Main window was minimized/hidden to tray; allow auto-display again
            self._user_hidden = False
        self._evaluate_visibility()

    def toggle_manual_visibility(self) -> None:
        """Toggle visibility when user clicks 'Toggle Mini Progress Widget' in system tray."""
        if self.isVisible():
            self._manual_pinned = False
            self._user_hidden = True
            self._auto_hide_timer.stop()
            self._dnd_timer.stop()
            self.hide()
        else:
            self._user_hidden = False
            self._manual_pinned = True
            self._show_safely()

    def dismiss_temporarily(self) -> None:
        self._user_hidden = True
        self._manual_pinned = False
        self._auto_hide_timer.stop()
        self._dnd_timer.stop()
        if not self._has_active_or_queued and not self._has_paused:
            self._completion_banner_active = False
            self._had_active_session = False
            self._session_job_ids.clear()
            self._session_completed_ids.clear()
        self.hide()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self._expanded == expanded:
            return
        old_bottom = self.y() + self.height()
        old_right = self.x() + self.width()
        self._expanded = expanded
        self._pill_container.setVisible(not expanded)
        self._drawer_container.setVisible(expanded)
        self.apply_theme_styles()
        self._sync_geometry_for_state(anchor_bottom=old_bottom, anchor_right=old_right)

    # ── Live Queue Updates ─────────────────────────────────────────────────

    def update_jobs(self, snapshots: Sequence[Mapping[str, Any]]) -> None:
        """Refresh pill summary, actionable drawer rows (active/queued/paused/failed), and lifecycle."""
        ordered = sorted(
            (dict(s) for s in snapshots if s.get("id")),
            key=lambda s: _state_sort_rank(str(s.get("state") or "").lower()),
        )

        active = [s for s in ordered if str(s.get("state") or "").lower() in _ACTIVE_STATES]
        queued = [s for s in ordered if str(s.get("state") or "").lower() in _QUEUED_STATES]
        paused = [s for s in ordered if str(s.get("state") or "").lower() in _PAUSED_STATES]
        failed = [s for s in ordered if str(s.get("state") or "").lower() in _FAILED_STATES]
        completed = [s for s in ordered if str(s.get("state") or "").lower() in _COMPLETED_STATES]

        # Track ONLY jobs that ran during the current download session so old historical
        # completed entries restored from SQLite never bloat the Mini Widget or skew counts.
        existing_ids = {str(s["id"]) for s in ordered}
        self._session_job_ids.intersection_update(existing_ids)
        self._session_completed_ids.intersection_update(existing_ids)

        for s in active + queued + paused:
            jid = str(s["id"])
            self._session_job_ids.add(jid)
            self._session_completed_ids.discard(jid)
        for s in failed:
            jid = str(s["id"])
            self._session_completed_ids.discard(jid)
        for s in completed:
            jid = str(s["id"])
            if jid in self._session_job_ids:
                self._session_completed_ids.add(jid)

        session_completed = [s for s in completed if str(s["id"]) in self._session_completed_ids]
        # Drawer displays ONLY actionable rows (downloading, queued, paused, failed — never completed history)
        actionable_rows = active + queued + paused + failed
        self._snapshots = actionable_rows

        prev_had_active = self._has_active_or_queued or self._has_paused
        self._has_active_or_queued = bool(active or queued)
        self._has_paused = bool(paused)
        self._failed_count = len(failed)
        self._completed_count = len(session_completed)

        # Remember latest destination folder for quick Open Folder button
        for group in (session_completed, active, queued, paused, failed, completed):
            if group:
                candidate = str(group[0].get("output_path") or group[0].get("destination") or "")
                if candidate:
                    self._latest_folder = candidate
                    break

        batch_items = actionable_rows + session_completed
        total_tracked = len(batch_items)
        total_speed = sum(
            float(s.get("speed") or 0.0)
            for s in active
            if isinstance(s.get("speed"), (int, float))
        )

        # Aggregate progress percentage across current batch only (excluding historical completed items)
        if total_tracked > 0:
            pct_sum = sum(
                100.0
                if str(s.get("state") or "").lower() in _COMPLETED_STATES
                else max(0.0, min(100.0, float(s.get("progress") or 0.0)))
                for s in batch_items
            )
            agg_pct = int(round(pct_sum / total_tracked))
        else:
            agg_pct = 0

        # Update Pill & Drawer Header text
        colors = get_resolved_colors()
        pill_bar_color = colors.accent

        if active or queued:
            self._had_active_session = True
            self._completion_banner_active = False
            self._auto_hide_timer.stop()
            # New active download wakes up widget even if dismissed earlier
            if not prev_had_active:
                self._user_hidden = False
            spd_text = _format_speed(total_speed)
            in_flight = len(active) + len(queued)
            count_text = (
                f"{len(active)}/{total_tracked}" if total_tracked > 1 else f"{agg_pct}%"
            )
            pill_parts = [f"↓ {count_text}"]
            if total_tracked > 1:
                pill_parts.append(f"{agg_pct}%")
            if spd_text:
                pill_parts.append(spd_text)
            self._pill_label.setText(" · ".join(pill_parts))
            self._drawer_title.setText(
                tr("Downloading {active} of {total}", active=max(1, len(active)), total=total_tracked)
                if active
                else tr("{count} queued", count=in_flight)
            )
            self._drawer_subtitle.setText(
                f"{agg_pct}% · {spd_text}" if spd_text else f"{agg_pct}%"
            )
        elif paused:
            self._had_active_session = True
            self._completion_banner_active = False
            self._auto_hide_timer.stop()
            pill_bar_color = colors.warning
            self._pill_label.setText(tr("Paused · {count} file(s)", count=len(paused)))
            self._drawer_title.setText(tr("Downloads Paused"))
            self._drawer_subtitle.setText(tr("{count} paused · {pct}%", count=len(paused), pct=agg_pct))
        elif failed:
            # Never auto-hide when failures exist — keep Retry Failed accessible!
            self._completion_banner_active = True
            self._auto_hide_timer.stop()
            pill_bar_color = colors.danger
            if session_completed:
                summary = tr(
                    "{done} done · {failed} failed",
                    done=len(session_completed),
                    failed=len(failed),
                )
            else:
                summary = tr("{failed} failed", failed=len(failed))
            self._pill_label.setText(summary)
            self._drawer_title.setText(tr("Action Needed"))
            self._drawer_subtitle.setText(summary)
        elif session_completed and self._had_active_session:
            self._completion_banner_active = True
            pill_bar_color = colors.success
            summary = tr("{count} completed", count=len(session_completed))
            self._pill_label.setText(summary)
            self._drawer_title.setText(tr("Downloads Complete"))
            self._drawer_subtitle.setText(summary)
            # Start auto-hide countdown on clean transition from active -> all done
            if prev_had_active and self._mode == "auto" and not self._manual_pinned:
                if not self._hovered:
                    self._auto_hide_timer.start()
        else:
            self._completion_banner_active = False
            self._auto_hide_timer.stop()
            self._pill_label.setText(tr("Drop link to download"))
            self._drawer_title.setText(APP_DISPLAY_NAME)
            self._drawer_subtitle.setText(tr("Drag & drop any link here"))

        self._pill_progress.setValue(
            100 if (session_completed and not active and not queued and not paused and not failed) else agg_pct
        )
        self._pill_progress.setStyleSheet(
            f"QProgressBar#MiniPillProgress {{ background: {colors.border}; border: none; border-radius: 1.5px; }}"
            f"QProgressBar#MiniPillProgress::chunk {{ background: {pill_bar_color}; border-radius: 1.5px; }}"
        )

        # Update empty hint text when no actionable rows are displayed
        if not actionable_rows and session_completed and self._had_active_session:
            self._empty_label.setText(
                tr("All {n} download(s) finished — click Open Folder to view", n=len(session_completed))
            )
        else:
            self._empty_label.setText(tr("Drag & drop a link here to start downloading"))

        # Update footer
        show_footer = bool(failed or (session_completed and self._had_active_session and not active and not queued))
        self._footer.setVisible(show_footer)
        self._retry_failed_btn.setVisible(bool(failed))
        if failed:
            self._retry_failed_btn.setText(tr("Retry Failed ({n})", n=len(failed)))
            self._footer_status.setText(tr("{n} failed", n=len(failed)))
        elif session_completed:
            self._footer_status.setText(tr("{n} completed", n=len(session_completed)))
        else:
            self._footer_status.setText("")

        self._pause_resume_all_btn.setVisible(bool(active or queued or paused))
        self._sync_icons()
        self._sync_rows(actionable_rows, colors)

        if self._expanded:
            self._sync_geometry_for_state(
                anchor_bottom=self.y() + self.height(),
                anchor_right=self.x() + self.width(),
            )
        self._evaluate_visibility()

    def _sync_rows(self, ordered: list[dict[str, Any]], colors: ThemeColors) -> None:
        visible_ids = [str(s["id"]) for s in ordered]
        visible_set = set(visible_ids)

        # Remove rows no longer present
        for stale_id in [jid for jid in self._rows if jid not in visible_set]:
            stale_row = self._rows.pop(stale_id)
            self._rows_layout.removeWidget(stale_row)
            stale_row.deleteLater()

        self._empty_label.setVisible(not ordered)

        # Create/update rows in sorted order (keep trailing stretch at the end)
        for idx, snap in enumerate(ordered):
            jid = str(snap["id"])
            existing_row = self._rows.get(jid)
            if existing_row is None:
                row = _MiniJobRow(jid, self._rows_host)
                row.pause_clicked.connect(self.pause_job_requested.emit)
                row.resume_clicked.connect(self.resume_job_requested.emit)
                row.cancel_clicked.connect(self.cancel_job_requested.emit)
                row.retry_clicked.connect(self.retry_job_requested.emit)
                row.open_file_clicked.connect(self.open_file_requested.emit)
                row.open_folder_clicked.connect(self.open_folder_requested.emit)
                self._rows[jid] = row
                self._rows_layout.insertWidget(idx, row)
            else:
                row = existing_row
                current_idx = self._rows_layout.indexOf(row)
                if current_idx != idx:
                    self._rows_layout.removeWidget(row)
                    self._rows_layout.insertWidget(idx, row)
            row.update_snapshot(snap, colors)

    # ── Visibility, Fullscreen DND, and Auto-Hide Logic ────────────────────

    def _wants_visibility(self) -> bool:
        if self._mode == "off":
            return False
        if self._user_hidden:
            return False
        if self._manual_pinned:
            return True
        if self._mode == "always":
            return True
        # mode == "auto": show when main window is hidden/minimized AND we have active/paused/failed/banner state
        if self._main_window_visible:
            return False
        return bool(
            self._has_active_or_queued
            or self._has_paused
            or self._failed_count > 0
            or self._completion_banner_active
        )

    def _evaluate_visibility(self) -> None:
        if not self._wants_visibility():
            self._dnd_timer.stop()
            if self.isVisible():
                self.hide()
            return

        # Poll fullscreen/presentation DND while widget wants to be shown
        if not self._dnd_timer.isActive():
            self._dnd_timer.start()

        if self._fullscreen_checker():
            self._fullscreen_suppressed = True
            if self.isVisible():
                self.hide()
            return

        self._fullscreen_suppressed = False
        if not self.isVisible():
            self._show_safely()

    def _check_fullscreen_dnd(self) -> None:
        if not self._wants_visibility():
            self._dnd_timer.stop()
            if self.isVisible():
                self.hide()
            return
        dnd = bool(self._fullscreen_checker())
        if dnd and self.isVisible():
            self._fullscreen_suppressed = True
            self.hide()
        elif not dnd and self._fullscreen_suppressed:
            self._fullscreen_suppressed = False
            self._show_safely()

    def _show_safely(self) -> None:
        if not self._has_positioned:
            self._position_initial()
        else:
            self._clamp_to_screen()
        self.show()

    def _on_auto_hide_timeout(self) -> None:
        if self._hovered or self._has_active_or_queued or self._has_paused or self._failed_count > 0:
            return
        self._completion_banner_active = False
        self._had_active_session = False
        self._session_job_ids.clear()
        self._session_completed_ids.clear()
        self._evaluate_visibility()

    def _on_pause_resume_all_clicked(self) -> None:
        if self._has_active_or_queued:
            self.pause_all_requested.emit()
        else:
            self.resume_all_requested.emit()

    # ── Geometry, Positioning & Multi-Monitor Clamping ─────────────────────

    def _available_screen_rects(self) -> list[QRect]:
        rects: list[QRect] = []
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            rects.append(primary.availableGeometry())
        for screen in QGuiApplication.screens():
            rect = screen.availableGeometry()
            if rect not in rects:
                rects.append(rect)
        return rects

    def _desired_size(self) -> QSize:
        if not self._expanded:
            return QSize(_PILL_WIDTH, _PILL_HEIGHT)
        row_count = len(self._snapshots)
        if row_count == 0:
            content_h = 68
        else:
            content_h = min(244, row_count * 66 + 14)
        footer_h = 44 if self._footer.isVisible() else 0
        header_h = 56
        total_h = max(_DRAWER_MIN_HEIGHT, min(_DRAWER_MAX_HEIGHT, header_h + content_h + footer_h))
        return QSize(_DRAWER_WIDTH, total_h)

    def _position_initial(self) -> None:
        size = self._desired_size()
        self.setFixedSize(size)
        screens = self._available_screen_rects()
        if self._saved_position is not None:
            target = clamp_point_to_screens(self._saved_position, size, screens)
        elif screens:
            primary = screens[0]
            target = QPoint(
                primary.right() - size.width() - _SCREEN_MARGIN,
                primary.bottom() - size.height() - _SCREEN_MARGIN,
            )
            target = clamp_point_to_screens(target, size, screens)
        else:
            target = QPoint(40, 40)
        self.move(target)
        self._has_positioned = True

    def _clamp_to_screen(self) -> None:
        screens = self._available_screen_rects()
        clamped = clamp_point_to_screens(self.pos(), self.size(), screens)
        if clamped != self.pos():
            self.move(clamped)

    def _sync_geometry_for_state(
        self,
        *,
        initial: bool = False,
        anchor_bottom: int | None = None,
        anchor_right: int | None = None,
    ) -> None:
        new_size = self._desired_size()
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.setFixedSize(new_size)
        if initial or not self._has_positioned:
            self._position_initial()
            return
        screens = self._available_screen_rects()
        # Grow upward / leftward from bottom-right anchor when toggling Pill <-> Drawer
        new_x = (anchor_right - new_size.width()) if anchor_right is not None else self.x()
        new_y = (anchor_bottom - new_size.height()) if anchor_bottom is not None else self.y()
        clamped = clamp_point_to_screens(QPoint(new_x, new_y), new_size, screens)
        self.move(clamped)

    # ── Hover (Auto-Hide Pause) & Smooth Dragging ──────────────────────────

    def enterEvent(self, event: QEnterEvent) -> None:
        self._hovered = True
        if self._auto_hide_timer.isActive():
            self._auto_hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        if (
            self._completion_banner_active
            and not self._has_active_or_queued
            and not self._has_paused
            and self._failed_count == 0
            and self._mode == "auto"
            and not self._manual_pinned
        ):
            self._auto_hide_timer.start()
        super().leaveEvent(event)

    def _is_drag_region(self, local_pos: QPoint) -> bool:
        child = self.childAt(local_pos)
        if isinstance(child, (QToolButton, QPushButton)):
            return False
        if not self._expanded:
            return True
        # In expanded mode, allow dragging by header bar
        header_rect = self._drawer_header.geometry()
        mapped = self._drawer_header.mapFrom(self, local_pos)
        return header_rect.contains(self._drawer_header.mapToParent(mapped))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._is_drag_region(
            event.position().toPoint()
        ):
            self._drag_press_global = event.globalPosition().toPoint()
            self._drag_origin_pos = self.pos()
            self._is_dragging = False
            self._drag_started_on_pill = not self._expanded
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_press_global is not None
            and self._drag_origin_pos is not None
            and bool(event.buttons() & Qt.MouseButton.LeftButton)
        ):
            delta = event.globalPosition().toPoint() - self._drag_press_global
            if not self._is_dragging and delta.manhattanLength() >= _DRAG_THRESHOLD_PX:
                self._is_dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._is_dragging:
                self.move(self._drag_origin_pos + delta)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_press_global is not None:
            was_dragging = self._is_dragging
            started_on_pill = self._drag_started_on_pill
            self._drag_press_global = None
            self._drag_origin_pos = None
            self._is_dragging = False
            self._drag_started_on_pill = False
            self.unsetCursor()
            if was_dragging:
                self._clamp_to_screen()
                self._saved_position = self.pos()
                self.position_changed.emit(self.x(), self.y())
            elif started_on_pill:
                self.set_expanded(True)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ── Drag & Drop URL Dropzone ───────────────────────────────────────────

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = extract_dropped_urls(event.mimeData())
        if urls:
            self._drag_highlight = True
            self.apply_theme_styles()
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        if self._drag_highlight:
            self._drag_highlight = False
            self.apply_theme_styles()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if self._drag_highlight:
            self._drag_highlight = False
            self.apply_theme_styles()
        urls = extract_dropped_urls(event.mimeData())
        if urls:
            self.urls_dropped.emit(urls)
            event.acceptProposedAction()
            return
        event.ignore()


__all__ = [
    "MiniProgressWidget",
    "clamp_point_to_screens",
    "extract_dropped_urls",
    "is_fullscreen_or_dnd_active",
]
