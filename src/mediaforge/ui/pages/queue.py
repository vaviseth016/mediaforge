"""Persistent download queue presentation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, overload

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from mediaforge.ui.icons import get_menu_icon, get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.theme import get_resolved_colors, is_dark_theme
from mediaforge.ui.widgets.common import (
    EmptyState,
    TypeFilterHeaderView,
    classify_date_bucket,
    classify_eta_bucket,
    classify_progress_bucket,
    classify_size_bucket,
    classify_speed_bucket,
    classify_title_bucket,
    describe_media_type,
    format_bytes as _format_bytes,
    format_date as _format_date,
    parse_sort_timestamp as _parse_sort_timestamp,
    show_type_filter_popup,
)

ModelIndex = QModelIndex | QPersistentModelIndex
_INVALID_INDEX = QModelIndex()


def _format_eta(value: object) -> str:
    try:
        seconds = max(0, int(float(str(value))))
    except (TypeError, ValueError):
        return "—"
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}h {minute:02d}m" if hours else f"{minute}:{sec:02d}"


@dataclass(slots=True)
class _QueueNode:
    value: dict[str, Any]
    parent_node: _QueueNode | None = None
    children: list[_QueueNode] = field(default_factory=list)


class QueueTableModel(QAbstractItemModel):
    """Tree model receiving controller-owned immutable parent/child snapshots."""

    HEADERS = (
        "Title",
        "Status",
        "Progress",
        "Transferred",
        "Speed",
        "ETA",
        "Type",
        "Date Download",
        "Destination",
    )
    PROGRESS_COLUMN = 2
    TYPE_COLUMN = 6
    DATE_COLUMN = 7

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.jobs: list[dict[str, Any]] = []
        self._roots: list[_QueueNode] = []
        self._sort_column: int = self.DATE_COLUMN
        self._sort_order: Qt.SortOrder = Qt.SortOrder.DescendingOrder

    @staticmethod
    def _job_timestamp(job: Mapping[str, Any]) -> float:
        return _parse_sort_timestamp(
            job.get("date_download")
            or job.get("completed_at")
            or job.get("updated_at")
            or job.get("created_at")
            or job.get("timestamp")
        )

    @staticmethod
    def column_filter_value(job: Mapping[str, Any], column: int) -> str:
        if column == 0:
            return classify_title_bucket(job.get("title") or job.get("url") or "")
        if column == 1:
            if job.get("status_text"):
                return str(job["status_text"])
            if job.get("result_status") == "skipped":
                return tr("Already downloaded")
            state_val = str(job.get("state") or "").lower()
            if state_val in {"completed", "failed", "cancelled", "paused", "queued"}:
                status = state_val.replace("_", " ").title()
            else:
                status = str(job.get("stage") or state_val or "Waiting").replace("_", " ").title()
            return tr(status)
        if column == 2:
            return classify_progress_bucket(job.get("progress", 0.0))
        if column == 3:
            if job.get("result_status") == "skipped":
                return "Unspecified"
            return classify_size_bucket(
                job.get("total_bytes") or job.get("downloaded_bytes")
            )
        if column == 4:
            return classify_speed_bucket(job.get("speed"))
        if column == 5:
            return classify_eta_bucket(job.get("eta"))
        if column == 6:
            return describe_media_type(job)
        if column == 7:
            return classify_date_bucket(
                job.get("date_download")
                or job.get("completed_at")
                or job.get("updated_at")
                or job.get("created_at")
                or job.get("timestamp")
            )
        if column == 8:
            return str(job.get("destination") or job.get("output_path") or "—")
        return ""

    @classmethod
    def column_filter_matches(
        cls, job: Mapping[str, Any], column: int, allowed: set[str]
    ) -> bool:
        if not allowed:
            return True
        bucket_val = cls.column_filter_value(job, column)
        if bucket_val in allowed:
            return True
        if column == 0:
            raw_title = str(job.get("title") or job.get("url") or tr("Untitled download"))
            return raw_title in allowed
        if column == 2:
            try:
                pct = int(float(str(job.get("progress", 0.0))))
            except (TypeError, ValueError):
                pct = 0
            return f"{pct}%" in allowed
        if column == 3:
            downloaded = _format_bytes(job.get("downloaded_bytes"))
            total = _format_bytes(job.get("total_bytes"))
            raw_trans = f"{downloaded} / {total}" if total != "—" else downloaded
            return raw_trans in allowed
        if column == 7:
            raw_date = _format_date(
                job.get("date_download")
                or job.get("completed_at")
                or job.get("updated_at")
                or job.get("created_at")
                or job.get("timestamp")
            )
            return raw_date in allowed
        if column == 8:
            raw_dest = str(job.get("output_path") or job.get("destination") or "—")
            return raw_dest in allowed
        return False

    def _sort_key_for_job(self, job: Mapping[str, Any]) -> Any:
        col = self._sort_column
        if col == 0:
            return str(job.get("title") or job.get("url") or "").casefold()
        if col == 1:
            return str(job.get("status_text") or job.get("state") or "").casefold()
        if col == 2:
            try:
                return float(str(job.get("progress", 0.0)))
            except (TypeError, ValueError):
                return 0.0
        if col == 3:
            try:
                return float(str(job.get("downloaded_bytes") or job.get("total_bytes") or 0.0))
            except (TypeError, ValueError):
                return 0.0
        if col == 4:
            try:
                return float(str(job.get("speed") or 0.0))
            except (TypeError, ValueError):
                return 0.0
        if col == 5:
            try:
                return float(str(job.get("eta") or 0.0))
            except (TypeError, ValueError):
                return 0.0
        if col == 6:
            return describe_media_type(job).casefold()
        if col == 7:
            return self._job_timestamp(job)
        if col == 8:
            return str(job.get("output_path") or job.get("destination") or "").casefold()
        return self._job_timestamp(job)

    def _rebuild_roots(self) -> None:
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        self.jobs.sort(key=self._sort_key_for_job, reverse=reverse)
        self._roots = []
        for job in self.jobs:
            root = _QueueNode(job)
            root.children = [
                _QueueNode(dict(child), root)
                for child in job.get("children", ())
                if isinstance(child, Mapping)
            ]
            self._roots.append(root)

    def set_jobs(self, jobs: Sequence[Mapping[str, Any]]) -> None:
        self.beginResetModel()
        self.jobs = [dict(job) for job in jobs]
        self._rebuild_roots()
        self.endResetModel()

    def sort(
        self, column: int, order: Qt.SortOrder = Qt.SortOrder.DescendingOrder
    ) -> None:
        if column < 0 or column >= len(self.HEADERS):
            return
        self._sort_column = column
        self._sort_order = order
        self.beginResetModel()
        self._rebuild_roots()
        self.endResetModel()

    def rowCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        if parent.isValid() and parent.column() != 0:
            return 0
        if not parent.isValid():
            return len(self._roots)
        node = self._node(parent)
        return len(node.children) if node else 0

    def columnCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        del parent
        return len(self.HEADERS)

    def index(self, row: int, column: int, parent: ModelIndex = _INVALID_INDEX) -> QModelIndex:
        if row < 0 or column < 0 or column >= len(self.HEADERS):
            return _INVALID_INDEX
        nodes = self._roots
        if parent.isValid():
            parent_node = self._node(parent)
            if parent_node is None or parent.column() != 0:
                return _INVALID_INDEX
            nodes = parent_node.children
        if row >= len(nodes):
            return _INVALID_INDEX
        return self.createIndex(row, column, nodes[row])

    @overload
    def parent(self) -> QObject | None: ...

    @overload
    def parent(self, index: ModelIndex, /) -> QModelIndex: ...

    def parent(self, index: ModelIndex | None = None) -> QObject | QModelIndex | None:
        if index is None:
            return super().parent()
        node = self._node(index)
        if node is None or node.parent_node is None:
            return _INVALID_INDEX
        parent_node = node.parent_node
        grandparent = parent_node.parent_node
        siblings = grandparent.children if grandparent else self._roots
        try:
            row = siblings.index(parent_node)
        except ValueError:
            return _INVALID_INDEX
        return self.createIndex(row, 0, parent_node)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object | None:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(self.HEADERS[section])
        return None

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object | None:
        node = self._node(index)
        if node is None:
            return None
        job = node.value
        column = index.column()
        if role == Qt.ItemDataRole.UserRole:
            return job
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return job.get("title") or job.get("url") or tr("Untitled download")
            if column == 1:
                if job.get("status_text"):
                    return str(job["status_text"])
                if job.get("result_status") == "skipped":
                    return tr("Already downloaded")
                state_val = str(job.get("state") or "").lower()
                if state_val in {"completed", "failed", "cancelled", "paused", "queued"}:
                    status = state_val.replace("_", " ").title()
                else:
                    status = (
                        str(job.get("stage") or state_val or "Waiting").replace("_", " ").title()
                    )
                return tr(status)
            if column == 2:
                return float(str(job.get("progress", 0.0)))
            if column == 3:
                if job.get("result_status") == "skipped":
                    return "—"
                downloaded = _format_bytes(job.get("downloaded_bytes"))
                total = _format_bytes(job.get("total_bytes"))
                state_val = str(job.get("state") or "").lower()
                if state_val == "completed" or downloaded == total or total == "—":
                    return downloaded if downloaded != "—" else total
                if downloaded == "—":
                    return total
                return f"{downloaded} / {total}"
            if column == 4:
                speed = _format_bytes(job.get("speed"))
                return f"{speed}/s" if speed != "—" else "—"
            if column == 5:
                return _format_eta(job.get("eta"))
            if column == 6:
                return describe_media_type(job)
            if column == 7:
                return _format_date(
                    job.get("date_download")
                    or job.get("completed_at")
                    or job.get("updated_at")
                    or job.get("created_at")
                    or job.get("timestamp")
                )
            if column == 8:
                return str(job.get("output_path") or job.get("destination") or "—")
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 0:
                title_txt = str(job.get("title") or job.get("url") or "")
                url_txt = str(job.get("url") or "")
                dest_txt = str(job.get("output_path") or job.get("destination") or "")
                lines = [line for line in (title_txt, url_txt, dest_txt) if line]
                return "\n".join(dict.fromkeys(lines))
            if column == 6:
                return describe_media_type(job)
            if column == 7:
                return str(
                    job.get("date_download")
                    or job.get("completed_at")
                    or job.get("updated_at")
                    or job.get("created_at")
                    or job.get("timestamp")
                    or ""
                )
            if column == 8:
                return str(job.get("output_path") or job.get("destination") or "")
            if column == 1 and job.get("error"):
                return str(job["error"])
            if column in {2, 4}:
                conn = int(job.get("connection_count") or 1)
                engine = str(job.get("transfer_engine") or "").strip()
                proto = str(job.get("transfer_protocol") or "").strip()
                parts = []
                if engine:
                    parts.append(f"Engine: {engine}")
                if proto:
                    parts.append(f"Protocol: {proto}")
                if conn > 1:
                    parts.append(f"Connections: {conn} active segments")
                if parts:
                    return " · ".join(parts)
        if role == Qt.ItemDataRole.ForegroundRole and column == 1:
            state = str(job.get("state", "")).lower()
            c = get_resolved_colors()
            if state == "failed":
                return QColor(c.danger)
            if state == "completed":
                return QColor(c.success)
            if state in {"skipped", "not_processed"}:
                return QColor(c.muted)
        if role == Qt.ItemDataRole.TextAlignmentRole and column in {1, 2, 3, 4, 5, 7}:
            return int(Qt.AlignmentFlag.AlignCenter)
        return None

    def job_at(self, row: int) -> dict[str, Any] | None:
        return self.jobs[row] if 0 <= row < len(self.jobs) else None

    def job_for_index(self, index: ModelIndex) -> dict[str, Any] | None:
        node = self._node(index)
        return node.value if node else None

    def root_index_for_id(self, job_id: str) -> QModelIndex:
        for row, node in enumerate(self._roots):
            if str(node.value.get("id", "")) == job_id:
                return self.createIndex(row, 0, node)
        return _INVALID_INDEX

    @staticmethod
    def _node(index: ModelIndex) -> _QueueNode | None:
        if not index.isValid():
            return None
        node = index.internalPointer()
        return node if isinstance(node, _QueueNode) else None


class StatusBadgeDelegate(QStyledItemDelegate):
    """Windows 11 WinUI 3 InfoBadge status delegate (clean dot + typography)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: ModelIndex) -> None:
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, option, painter, widget)

        raw_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()
        if not raw_text:
            return
        if raw_text == "—":
            painter.save()
            pen_role = (
                QPalette.ColorRole.HighlightedText
                if (option.state & QStyle.StateFlag.State_Selected)
                else QPalette.ColorRole.Text
            )
            painter.setPen(option.palette.color(pen_role))
            painter.drawText(option.rect, int(Qt.AlignmentFlag.AlignCenter), "—")
            painter.restore()
            return

        job = index.data(Qt.ItemDataRole.UserRole)
        state = str(job.get("state", "")).lower() if isinstance(job, dict) else ""
        text_lower = raw_text.lower()

        c = get_resolved_colors()

        if any(w in text_lower for w in ("completed", "finished", "success", "already downloaded")) or state in ("completed", "finished"):
            dot_color = QColor(c.success)
        elif any(w in text_lower for w in ("downloading", "fetching", "extracting", "converting", "active")) or state in ("downloading", "active"):
            dot_color = QColor(c.accent)
        elif any(w in text_lower for w in ("paused", "waiting", "queued", "stopped")) or state in ("paused", "queued"):
            dot_color = QColor(c.warning)
        elif any(w in text_lower for w in ("failed", "error", "cancelled", "aborted")) or state in ("failed", "cancelled"):
            dot_color = QColor(c.danger)
        else:
            dot_color = QColor(c.muted)

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            rect = option.rect
            dot_size = 7
            dot_x = rect.left() + 8
            dot_y = rect.top() + (rect.height() - dot_size) // 2

            # Draw clean indicator dot
            painter.setBrush(dot_color)
            if option.state & QStyle.StateFlag.State_Selected:
                if dot_color == QColor(c.accent):
                    painter.setBrush(QColor(c.accent_text))
                    painter.setPen(Qt.PenStyle.NoPen)
                else:
                    painter.setPen(QPen(QColor(c.accent_text), 1.0))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(dot_x, dot_y, dot_size, dot_size)

            # Draw label
            font = QFont(option.font)
            font.setPointSize(10)
            font.setWeight(QFont.Weight.Medium)
            painter.setFont(font)
            pen_role = (
                QPalette.ColorRole.HighlightedText
                if (option.state & QStyle.StateFlag.State_Selected)
                else QPalette.ColorRole.Text
            )
            painter.setPen(option.palette.color(pen_role))

            text_rect = QRect(dot_x + dot_size + 8, rect.top(), rect.width() - (dot_size + 16), rect.height())
            painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), raw_text)
        finally:
            painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: ModelIndex) -> QSize:
        return QSize(140, 38)


class ProgressDelegate(QStyledItemDelegate):
    """Windows 11 WinUI 3 progress display (3px slim bar / checkmark on completion)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: ModelIndex) -> None:
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, option, painter, widget)

        try:
            progress = min(100, max(0, int(float(str(index.data(Qt.ItemDataRole.DisplayRole))))))
        except (TypeError, ValueError):
            progress = 0

        job = index.data(Qt.ItemDataRole.UserRole)
        state = str(job.get("state", "")).lower() if isinstance(job, dict) else ""

        app = QApplication.instance()
        resolved = str(app.property("resolvedTheme") or "light").lower() if app else "light"
        is_dark = is_dark_theme(resolved)
        c = get_resolved_colors()

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = option.rect

        # When completed: display clean checkmark + 100% without bulky redundant bar
        if state in ("completed", "finished") or progress >= 100:
            font = QFont(option.font)
            font.setPointSize(9)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            check_pen = (
                QColor(c.accent_text)
                if (option.state & QStyle.StateFlag.State_Selected)
                else QColor(c.success)
            )
            painter.setPen(check_pen)
            painter.drawText(
                rect.adjusted(8, 0, -8, 0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                "✓  100%",
            )
            painter.restore()
            return

        # Active / Paused / Downloading: WinUI 3 Slim 3px ProgressBar
        pad_x = 8
        text_width = 38
        bar_height = 3  # Official WinUI 3 3px thickness

        text_rect = QRect(rect.right() - pad_x - text_width, rect.top(), text_width, rect.height())
        bar_x = rect.left() + pad_x
        bar_w = max(10, text_rect.left() - 8 - bar_x)
        bar_y = rect.top() + (rect.height() - bar_height) // 2
        bar_rect = QRect(bar_x, bar_y, bar_w, bar_height)

        # 1. Background Track
        if option.state & QStyle.StateFlag.State_Selected:
            track_color = QColor(0, 0, 0, 45) if is_dark else QColor(255, 255, 255, 120)
        else:
            track_color = QColor(255, 255, 255, 25) if is_dark else QColor(0, 0, 0, 20)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(bar_rect, 1.5, 1.5)

        # 2. Filled Chunk
        chunk_w = int(bar_w * (progress / 100.0))
        if chunk_w > 0:
            if state == "failed":
                chunk_color = QColor(c.danger)
            elif state in ("paused", "stopped"):
                chunk_color = QColor(c.warning)
            elif option.state & QStyle.StateFlag.State_Selected:
                chunk_color = QColor(c.accent_text)
            else:
                chunk_color = QColor(c.accent)

            chunk_rect = QRect(bar_x, bar_y, chunk_w, bar_height)
            painter.setBrush(chunk_color)
            painter.drawRoundedRect(chunk_rect, 1.5, 1.5)

            # IDM-style multi-connection segment dividers when connection_count > 1
            try:
                conn_count = int(job.get("connection_count") or 1) if isinstance(job, dict) else 1
            except (TypeError, ValueError):
                conn_count = 1
            if conn_count > 1 and bar_w >= 24:
                segments = min(conn_count, 16)
                divider_color = QColor(18, 18, 18, 180) if is_dark else QColor(255, 255, 255, 210)
                painter.setPen(QPen(divider_color, 1.0))
                for seg_i in range(1, segments):
                    seg_x = bar_x + int((bar_w * seg_i) / segments)
                    if bar_x < seg_x < bar_x + chunk_w:
                        painter.drawLine(seg_x, bar_y, seg_x, bar_y + bar_height)

        # 3. Percentage Text
        font = QFont(option.font)
        font.setPointSize(9)
        painter.setFont(font)
        pct_role = (
            QPalette.ColorRole.HighlightedText
            if (option.state & QStyle.StateFlag.State_Selected)
            else QPalette.ColorRole.Text
        )
        painter.setPen(option.palette.color(pct_role))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"{progress}%",
        )

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: ModelIndex) -> QSize:
        return QSize(140, 38)


class QueuePage(QWidget):
    """Queue list with state-aware actions and context menu."""

    pause_requested = Signal(str)
    resume_requested = Signal(str)
    pause_all_requested = Signal()
    resume_all_requested = Signal()
    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    remove_requested = Signal(str)
    remove_batch_requested = Signal(list)
    open_file_requested = Signal(str)
    open_folder_requested = Signal(str)
    copy_url_requested = Signal(str)
    details_requested = Signal(object)
    clear_completed_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = QueueTableModel(self)
        self._filter = "all"
        self._type_filter: set[str] = set()
        self._column_filters: dict[int, set[str]] = {}
        self._all_jobs: list[dict[str, Any]] = []
        self._filter_buttons: dict[str, QPushButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        self.title = QLabel("Download Queue")
        self.title.setObjectName("PageTitle")
        self.summary = QLabel("All downloads up to date")
        self.summary.setObjectName("Muted")
        title_box.addWidget(self.title)
        title_box.addWidget(self.summary)

        pause_all_btn = QPushButton(tr("Pause All"))
        pause_all_btn.setIcon(get_sf_icon("pause", size=14))
        pause_all_btn.setIconSize(QSize(14, 14))
        pause_all_btn.clicked.connect(self.pause_all_requested)

        resume_all_btn = QPushButton(tr("Resume All"))
        resume_all_btn.setIcon(get_sf_icon("play", size=14))
        resume_all_btn.setIconSize(QSize(14, 14))
        resume_all_btn.clicked.connect(self.resume_all_requested)

        self.clear_btn = QPushButton(tr("Clear Completed"))
        self.clear_btn.setIcon(get_sf_icon("clear", size=14))
        self.clear_btn.setIconSize(QSize(14, 14))
        self.clear_btn.setMinimumWidth(155)
        self.clear_btn.clicked.connect(self._handle_clear_clicked)

        top.addLayout(title_box)
        top.addStretch()
        top.addWidget(pause_all_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        top.addWidget(resume_all_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        top.addWidget(self.clear_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        root.addLayout(top)

        # Filter bar: All / Active & Paused / Completed / Failed
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        for key, label in (
            ("all", tr("All")),
            ("active", tr("Active & Paused").replace("&", "&&")),
            ("completed", tr("Completed")),
            ("failed", tr("Failed")),
        ):
            fbtn = QPushButton(label)
            fbtn.setCheckable(True)
            fbtn.setChecked(key == "all")
            fbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            visible_text = label.replace("&&", "&")
            bold_font = QFont(fbtn.font())
            bold_font.setPixelSize(13)
            bold_font.setWeight(QFont.Weight.DemiBold)
            text_w = fbtn.fontMetrics().horizontalAdvance(visible_text)
            from PySide6.QtGui import QFontMetrics

            bold_w = QFontMetrics(bold_font).horizontalAdvance(visible_text)
            fbtn.setMinimumWidth(max(64, max(text_w, bold_w) + 36))
            fbtn.clicked.connect(lambda _checked=False, k=key: self.set_filter(k))
            self._filter_buttons[key] = fbtn
            filter_row.addWidget(fbtn)
        filter_row.addStretch()
        root.addLayout(filter_row)

        self.empty = EmptyState(
            "No Active Downloads",
            "Analyzed media and downloads will appear here with real-time speed, progress, and file status.",
            icon_name="queue",
        )
        self.table = QTreeView()
        self.table.setModel(self.model)
        self.header_view = TypeFilterHeaderView(QueueTableModel.TYPE_COLUMN, self.table)
        self.header_view.column_filter_requested.connect(self._open_column_filter_menu)
        self.header_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.header_view.customContextMenuRequested.connect(self._show_header_context_menu)
        self.table.setHeader(self.header_view)
        self.table.setItemDelegateForColumn(
            1, StatusBadgeDelegate(self.table)
        )
        self.table.setItemDelegateForColumn(
            QueueTableModel.PROGRESS_COLUMN, ProgressDelegate(self.table)
        )
        self.table.setSelectionBehavior(QTreeView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(
            QueueTableModel.DATE_COLUMN, Qt.SortOrder.DescendingOrder
        )
        self.table.setAlternatingRowColors(True)
        self.table.setRootIsDecorated(True)
        self.table.setItemsExpandable(True)
        self.table.setUniformRowHeights(True)
        self.table.setIndentation(24)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.doubleClicked.connect(self._handle_double_click)
        if self.table.selectionModel() is not None:
            self.table.selectionModel().selectionChanged.connect(
                lambda _sel, _desel: self._update_selection_buttons()
            )
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(header.ResizeMode.Interactive)
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 115)  # Status
        self.table.setColumnWidth(2, 105)  # Progress
        self.table.setColumnWidth(3, 105)  # Transferred
        self.table.setColumnWidth(4, 80)   # Speed
        self.table.setColumnWidth(5, 65)   # ETA
        self.table.setColumnWidth(6, 120)  # Type
        self.table.setColumnWidth(7, 135)  # Date Download
        self.table.setColumnWidth(8, 160)  # Destination
        self.table.setColumnHidden(8, True)
        root.addWidget(self.empty, 1)
        root.addWidget(self.table, 1)

        controls = QHBoxLayout()
        for text, signal, icon_key in (
            ("Pause", self.pause_requested, "pause"),
            ("Resume", self.resume_requested, "play"),
            ("Retry", self.retry_requested, "refresh"),
            ("Cancel", self.cancel_requested, "cancel"),
            ("Remove", self.remove_requested, "clear"),
        ):
            button = QPushButton(tr(text))
            button.setIcon(get_sf_icon(icon_key, size=14))
            button.setIconSize(QSize(14, 14))
            if text == "Remove":
                button.setMinimumWidth(120)
                self.remove_btn = button
                button.clicked.connect(self._emit_remove_selected)
            else:
                button.clicked.connect(
                    lambda _checked=False, target=signal: self._emit_selected(target)
                )
            controls.addWidget(button)
        controls.addStretch()
        open_file_btn = QPushButton(tr("Open File"))
        open_file_btn.setIcon(get_sf_icon("play", size=14))
        open_file_btn.setIconSize(QSize(14, 14))
        open_file_btn.clicked.connect(lambda: self._emit_selected(self.open_file_requested))
        controls.addWidget(open_file_btn)

        open_folder_btn = QPushButton(tr("Open Folder"))
        open_folder_btn.setIcon(get_sf_icon("folder", size=14))
        open_folder_btn.setIconSize(QSize(14, 14))
        open_folder_btn.clicked.connect(lambda: self._emit_selected(self.open_folder_requested))
        controls.addWidget(open_folder_btn)

        details = QPushButton(tr("File Details"))
        details.setIcon(get_sf_icon("about", size=14))
        details.setIconSize(QSize(14, 14))
        details.clicked.connect(lambda: self._emit_details(self._selected_index()))
        controls.addWidget(details)
        root.addLayout(controls)

    def current_filter(self) -> str:
        return self._filter

    def current_column_filter(self, column: int) -> set[str]:
        return set(self._column_filters.get(column, set()))

    def set_column_filter(self, column: int, values: Iterable[str]) -> None:
        cleaned = {str(v) for v in values if v}
        if cleaned:
            self._column_filters[column] = cleaned
        else:
            self._column_filters.pop(column, None)
        self._type_filter = set(self._column_filters.get(QueueTableModel.TYPE_COLUMN, set()))
        if hasattr(self, "header_view"):
            self.header_view.set_active_filter_columns(self._column_filters.keys())
        self._apply_filter()

    def current_type_filter(self) -> set[str]:
        return self.current_column_filter(QueueTableModel.TYPE_COLUMN)

    def set_type_filter(self, types: Iterable[str]) -> None:
        self.set_column_filter(QueueTableModel.TYPE_COLUMN, types)

    def _open_column_filter_menu(self, column: int, global_pos: QPoint) -> None:
        if not (0 <= column < len(QueueTableModel.HEADERS)):
            return
        available = [QueueTableModel.column_filter_value(job, column) for job in self._all_jobs]
        col_title = QueueTableModel.HEADERS[column]
        show_type_filter_popup(
            self,
            global_pos,
            available,
            self.current_column_filter(column),
            lambda checked, c=column: self.set_column_filter(c, checked),
            column_title=col_title,
        )

    def _open_type_filter_menu(self, global_pos: QPoint) -> None:
        self._open_column_filter_menu(QueueTableModel.TYPE_COLUMN, global_pos)

    def set_filter(self, state_filter: str) -> None:
        self._filter = state_filter
        for key, btn in self._filter_buttons.items():
            btn.setChecked(key == state_filter)
        labels = {
            "active": "Active Downloads",
            "completed": "Completed Downloads",
            "failed": "Failed & Cancelled Downloads",
            "all": "Download Queue",
        }
        self.title.setText(labels.get(state_filter, "Download Queue"))
        if hasattr(self, "clear_btn"):
            self.clear_btn.setText(
                tr("Clear Failed") if state_filter == "failed" else tr("Clear Completed")
            )
        if hasattr(self, "table"):
            hide_live_metrics = state_filter in {"completed", "failed"}
            self.table.setColumnHidden(4, hide_live_metrics)  # Speed
            self.table.setColumnHidden(5, hide_live_metrics)  # ETA
        self._apply_filter()

    def set_jobs(self, jobs: Sequence[Mapping[str, Any]]) -> None:
        self._all_jobs = [dict(job) for job in jobs]
        self._apply_filter()

    def _apply_filter(self) -> None:
        expanded = self._expanded_job_ids()
        terminal = {"completed", "failed", "cancelled"}
        if self._filter == "completed":
            jobs = [
                job for job in self._all_jobs if str(job.get("state", "")).lower() == "completed"
            ]
        elif self._filter == "failed":
            jobs = [
                job
                for job in self._all_jobs
                if str(job.get("state", "")).lower() in {"failed", "cancelled"}
            ]
        elif self._filter == "active":
            jobs = [
                job for job in self._all_jobs if str(job.get("state", "")).lower() not in terminal
            ]
        else:
            jobs = self._all_jobs
        for col, allowed in self._column_filters.items():
            if allowed:
                jobs = [
                    job
                    for job in jobs
                    if QueueTableModel.column_filter_matches(job, col, allowed)
                ]
        self.model.set_jobs(jobs)
        for job_id in expanded:
            index = self.model.root_index_for_id(job_id)
            if index.isValid():
                self.table.setExpanded(index, True)
        active = sum(str(job.get("state", "")).lower() not in terminal for job in self._all_jobs)
        completed_count = sum(
            str(job.get("state", "")).lower() == "completed" for job in self._all_jobs
        )
        self.summary.setText(
            tr(
                "{total} total · {active} active · {completed} completed",
                total=f"{len(self._all_jobs):,}",
                active=f"{active:,}",
                completed=f"{completed_count:,}",
            )
        )
        self.empty.setVisible(not jobs)
        self.table.setVisible(bool(jobs))
        self._update_selection_buttons()

    def _handle_clear_clicked(self) -> None:
        if self._selected_jobs():
            self._emit_remove_selected()
        else:
            self.clear_completed_requested.emit()

    def _update_selection_buttons(self) -> None:
        count = len(self._selected_jobs())
        if hasattr(self, "clear_btn"):
            if count > 0:
                self.clear_btn.setText(f"{tr('Clear Selected')} ({count})")
            else:
                self.clear_btn.setText(
                    tr("Clear Failed") if self._filter == "failed" else tr("Clear Completed")
                )
        if hasattr(self, "remove_btn"):
            self.remove_btn.setText(f"{tr('Remove')} ({count})" if count > 0 else tr("Remove"))

    def _selected_indexes(self) -> list[QModelIndex]:
        sel = self.table.selectionModel()
        return list(sel.selectedRows(0)) if sel else []

    def _selected_index(self) -> QModelIndex:
        rows = self._selected_indexes()
        return rows[0] if rows else _INVALID_INDEX

    def _selected_jobs(self) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for idx in self._selected_indexes():
            job = self.model.job_for_index(idx)
            if job:
                jobs.append(job)
        return jobs

    def _selected_job(self) -> dict[str, Any] | None:
        return self.model.job_for_index(self._selected_index())

    def _selected_job_ids(self) -> list[str]:
        ids: list[str] = []
        seen: set[str] = set()
        for job in self._selected_jobs():
            job_id = str(job.get("parent_id") or job.get("id") or "")
            if job_id and job_id not in seen:
                seen.add(job_id)
                ids.append(job_id)
        return ids

    def _emit_remove_selected(self) -> None:
        ids = self._selected_job_ids()
        if ids:
            self.remove_batch_requested.emit(ids)

    def _emit_selected(self, signal: Any) -> None:
        for job_id in self._selected_job_ids():
            signal.emit(job_id)

    def _emit_details(self, index: ModelIndex) -> None:
        job = self.model.job_for_index(index)
        if job:
            self.details_requested.emit(job)

    def _handle_double_click(self, index: QModelIndex) -> None:
        root = index.siblingAtColumn(0)
        if self.model.rowCount(root):
            self.table.setExpanded(root, not self.table.isExpanded(root))
        else:
            self._emit_details(index)

    def _expanded_job_ids(self) -> set[str]:
        result: set[str] = set()
        for row in range(self.model.rowCount()):
            index = self.model.index(row, 0)
            job = self.model.job_for_index(index)
            if job and self.table.isExpanded(index) and job.get("id"):
                result.add(str(job["id"]))
        return result

    def _show_context_menu(self, point: QPoint) -> None:
        index = self.table.indexAt(point)
        job = self.model.job_for_index(index)
        if not job:
            return
        selected_jobs = self._selected_jobs()
        if not selected_jobs or job not in selected_jobs:
            selected_jobs = [job]
        job_ids: list[str] = []
        for j in selected_jobs:
            jid = str(j.get("parent_id") or j.get("id", ""))
            if jid and jid not in job_ids:
                job_ids.append(jid)
        urls = [str(j.get("url", "")) for j in selected_jobs if j.get("url")]
        suffix = f" ({len(job_ids)})" if len(job_ids) > 1 else ""
        menu = QMenu(self)
        batch_actions: list[tuple[str, Any, list[str]]] = [
            (f"{tr('Pause')}{suffix}", self.pause_requested, job_ids),
            (f"{tr('Resume')}{suffix}", self.resume_requested, job_ids),
            (f"{tr('Retry')}{suffix}", self.retry_requested, job_ids),
            (f"{tr('Cancel')}{suffix}", self.cancel_requested, job_ids),
            (tr("Open File"), self.open_file_requested, job_ids[:1]),
            (tr("Open Folder"), self.open_folder_requested, job_ids[:1]),
            (
                f"{tr('Copy Source URL')}{suffix}",
                self.copy_url_requested,
                ["\n".join(urls)] if urls else [],
            ),
            (f"{tr('Remove')}{suffix}", self.remove_batch_requested, job_ids),
        ]
        action_icons: list[str] = [
            "pause",
            "play",
            "refresh",
            "cancel",
            "file",
            "folder",
            "paste",
            "clear",
        ]
        for (label, signal, values), icon_key in zip(batch_actions, action_icons):
            action = QAction(label, menu)
            action.setIcon(get_menu_icon(icon_key, size=14))
            if signal is self.remove_batch_requested:
                action.triggered.connect(
                    lambda _checked=False, vals=values: (
                        self.remove_batch_requested.emit(vals) if vals else None
                    )
                )
            else:
                action.triggered.connect(
                    lambda _checked=False, s=signal, vals=values: [s.emit(v) for v in vals if v]
                )
            menu.addAction(action)
        menu.addSeparator()
        columns_menu = menu.addMenu(tr("Columns"))
        self._populate_columns_menu(columns_menu)
        details = QAction(tr("Show Details"), menu)
        details.setIcon(get_menu_icon("about", size=14))
        details.triggered.connect(lambda: self.details_requested.emit(job))
        menu.addAction(details)
        menu.exec(self.table.viewport().mapToGlobal(point))

    def _populate_columns_menu(self, menu: QMenu) -> None:
        for col_idx in range(1, len(QueueTableModel.HEADERS)):
            col_name = QueueTableModel.HEADERS[col_idx]
            act = QAction(tr(col_name), menu)
            act.setCheckable(True)
            act.setChecked(not self.table.isColumnHidden(col_idx))
            act.toggled.connect(
                lambda checked, c=col_idx: self.table.setColumnHidden(c, not checked)
            )
            menu.addAction(act)

    def _show_header_context_menu(self, point: QPoint) -> None:
        menu = QMenu(self)
        self._populate_columns_menu(menu)
        menu.exec(self.header_view.mapToGlobal(point))

    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key.Key_Delete:
            self._emit_remove_selected()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            job = self._selected_job()
            if job and str(job.get("state", "")).lower() == "completed":
                self._emit_selected(self.open_file_requested)
            else:
                self._emit_details(self._selected_index())
            event.accept()
            return
        super().keyPressEvent(event)

