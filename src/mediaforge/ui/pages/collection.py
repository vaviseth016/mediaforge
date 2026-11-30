"""Virtualized playlist/channel item review and selection."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.widgets.common import (
    FluentComboBox,
    format_duration as _duration,
    mapping_or_attr as _value,
)

ModelIndex = QModelIndex | QPersistentModelIndex
_INVALID_INDEX = QModelIndex()


def _is_video_entry(entry: object) -> bool:
    mt = _value(entry, "media_type", None)
    if mt is not None:
        val = getattr(mt, "value", str(mt)).lower()
        if val in ("video", "reel"):
            return True
        if val in ("post", "image"):
            return False
    url = str(_value(entry, "url", "")).lower()
    if any(p in url for p in ("/reel/", "/shorts/", "/watch?", "/video/")):
        return True
    if any(p in url for p in ("/p/", "/photo/", "/photos/", "/image/")):
        return False
    duration = _value(entry, "duration_seconds", _value(entry, "duration"))
    try:
        return float(str(duration)) > 0
    except (TypeError, ValueError):
        return False


def _is_profile_tab_entry(entry: object) -> bool:
    mt = _value(entry, "media_type", None)
    val = getattr(mt, "value", str(mt)).lower() if mt is not None else ""
    if val not in ("collection", "profile"):
        return False
    url = str(_value(entry, "url", "")).lower().rstrip("/")
    if any(
        url.endswith(suffix)
        for suffix in (
            "/posts",
            "/reels",
            "/highlights",
            "/tagged",
            "/photos",
            "/photos_albums",
            "/videos",
            "/shorts",
            "/streams",
        )
    ):
        return True
    if any(
        sk in url
        for sk in ("sk=photos", "sk=photos_albums", "sk=reels_tab", "sk=reels", "sk=videos")
    ):
        return True
    if "instagram.com/stories/" in url:
        # 2 path segments (/stories/<user>) is a Stories tab; 3 segments is an individual story
        path_tail = url.split("instagram.com/stories/", 1)[1].strip("/")
        return "/" not in path_tail
    return False


def _is_image_entry(entry: object) -> bool:
    if _is_profile_tab_entry(entry):
        return False
    mt = _value(entry, "media_type", None)
    if mt is not None:
        val = getattr(mt, "value", str(mt)).lower()
        if val in ("post", "image"):
            return True
        if val in ("video", "reel"):
            return False
    url = str(_value(entry, "url", "")).lower()
    if any(p in url for p in ("/p/", "/photo/", "/photos/", "/image/")):
        return True
    if any(url.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return True
    return not _is_video_entry(entry)


class CollectionTableModel(QAbstractTableModel):
    """A lightweight model that can represent thousands of media entries."""

    HEADERS = ("", "#", "Title", "Duration", "Date", "Status")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entries: list[object] = []
        self.selected: set[int] = set()

    def set_entries(self, entries: Sequence[object]) -> None:
        self.beginResetModel()
        self.entries = list(entries)
        self.selected = set(range(len(self.entries)))
        self.endResetModel()

    def rowCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object | None:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return tr(self.HEADERS[section])
        return None

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object | None:
        if not index.isValid() or not (0 <= index.row() < len(self.entries)):
            return None
        entry = self.entries[index.row()]
        column = index.column()
        if column == 0 and role == Qt.ItemDataRole.CheckStateRole:
            return (
                Qt.CheckState.Checked if index.row() in self.selected else Qt.CheckState.Unchecked
            )
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 1:
                return str(_value(entry, "index", index.row() + 1))
            if column == 2:
                return str(_value(entry, "title", "Untitled item"))
            if column == 3:
                if _is_profile_tab_entry(entry):
                    return tr("Tab")
                if str(_value(entry, "title", "")).startswith("[Carousel]"):
                    return tr("Carousel")
                if _is_image_entry(entry):
                    return tr("Photo")
                return _duration(_value(entry, "duration_seconds", _value(entry, "duration")))
            if column == 4:
                return str(_value(entry, "upload_date", "—") or "—")
            if column == 5:
                return tr("Unavailable") if not _value(entry, "url", "") else tr("Ready")
        if role == Qt.ItemDataRole.UserRole:
            return entry
        if role == Qt.ItemDataRole.ToolTipRole and column == 2:
            return str(_value(entry, "title", ""))
        if role == Qt.ItemDataRole.TextAlignmentRole and column in {0, 1, 3}:
            return int(Qt.AlignmentFlag.AlignCenter)
        return None

    def setData(
        self,
        index: ModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if index.column() != 0 or role != Qt.ItemDataRole.CheckStateRole:
            return False
        if getattr(value, "value", value) == Qt.CheckState.Checked.value:
            self.selected.add(index.row())
        else:
            self.selected.discard(index.row())
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        return True

    def flags(self, index: ModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.column() == 0:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def select_rows(self, rows: Sequence[int], selected: bool) -> None:
        if selected:
            self.selected.update(rows)
        else:
            self.selected.difference_update(rows)
        if self.entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self.entries) - 1, 0),
                [Qt.ItemDataRole.CheckStateRole],
            )

    def invert_rows(self, rows: Sequence[int]) -> None:
        for row in rows:
            if row in self.selected:
                self.selected.remove(row)
            else:
                self.selected.add(row)
        if self.entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self.entries) - 1, 0),
                [Qt.ItemDataRole.CheckStateRole],
            )


class CollectionFilterModel(QSortFilterProxyModel):
    """Efficient title, category, and Shorts filtering over collection metadata."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.search_text = ""
        self.shorts_mode = "all"
        self.category_mode = "all"
        self.setDynamicSortFilter(True)
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def set_search(self, text: str) -> None:
        self.search_text = text.casefold().strip()
        self.invalidate()

    def set_shorts_mode(self, mode: str) -> None:
        self.shorts_mode = mode
        self.invalidate()

    def set_category_mode(self, mode: str) -> None:
        self.category_mode = mode
        self.invalidate()

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        source = self.sourceModel()
        entry = source.index(source_row, 2, source_parent).data(Qt.ItemDataRole.UserRole)
        title = str(_value(entry, "title", "")).casefold()
        uploader = str(_value(entry, "uploader", "")).casefold()
        if self.search_text and self.search_text not in title and self.search_text not in uploader:
            return False

        # Category filter: All / Videos & Reels / Photos & Carousels
        if self.category_mode == "videos" and not _is_video_entry(entry):
            return False
        if self.category_mode == "images" and not _is_image_entry(entry):
            return False

        duration = _value(entry, "duration_seconds", _value(entry, "duration"))
        url = str(_value(entry, "url", ""))
        try:
            is_short = 0 < float(str(duration)) <= 60
        except (TypeError, ValueError):
            is_short = "/shorts/" in url or "/reel/" in url
        if self.shorts_mode == "exclude" and is_short:
            return False
        return not (self.shorts_mode == "only" and not is_short)


class CollectionPage(QWidget):
    """Review page shown before any collection items are queued."""

    back_requested = Signal()
    download_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.metadata: object | None = None
        self.model = CollectionTableModel(self)
        self.proxy = CollectionFilterModel(self)
        self.proxy.setSourceModel(self.model)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)
        top = QHBoxLayout()
        back = QPushButton(" Back to Hub")
        back.setIcon(get_sf_icon("back", size=14))
        back.setIconSize(QSize(14, 14))
        back.clicked.connect(self.back_requested)
        title_box = QVBoxLayout()
        self.title = QLabel("Playlist & Channel Selection")
        self.title.setObjectName("PageTitle")
        self.summary = QLabel("Review media items and select which tracks or episodes to download.")
        self.summary.setObjectName("Muted")
        title_box.addWidget(self.title)
        title_box.addWidget(self.summary)
        top.addWidget(back, alignment=Qt.AlignmentFlag.AlignTop)
        top.addLayout(title_box, 1)
        root.addLayout(top)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter items by title or creator…")
        self.search.setAccessibleName("Filter collection items")
        self.search.textChanged.connect(self.proxy.set_search)

        self.category_combo = FluentComboBox()
        self.category_combo.addItem("All Categories", "all")
        self.category_combo.addItem("🎬 Reels & Videos", "videos")
        self.category_combo.addItem("📷 Photos & Carousels", "images")
        self.category_combo.currentIndexChanged.connect(
            lambda _index: self.proxy.set_category_mode(str(self.category_combo.currentData()))
        )

        self.shorts = FluentComboBox()
        self.shorts.addItem("All Durations", "all")
        self.shorts.addItem("Exclude Short Videos", "exclude")
        self.shorts.addItem("Only Short Videos", "only")
        self.shorts.currentIndexChanged.connect(
            lambda _index: self.proxy.set_shorts_mode(str(self.shorts.currentData()))
        )
        self.maximum = QSpinBox()
        self.maximum.setRange(0, 100_000)
        self.maximum.setSpecialValueText("Download All Selected")
        self.maximum.setToolTip("Maximum number of selected items to add to queue")
        filters.addWidget(self.search, 1)
        filters.addWidget(self.category_combo)
        filters.addWidget(self.shorts)
        filters.addWidget(self.maximum)
        root.addLayout(filters)

        selection = QHBoxLayout()
        self.btn_select_all = QPushButton("Select All")
        self.btn_select_all.setIcon(get_sf_icon("check", size=13))
        self.btn_select_all.setIconSize(QSize(13, 13))
        self.btn_select_all.clicked.connect(self._select_all)
        selection.addWidget(self.btn_select_all)

        self.btn_select_videos = QPushButton("Select Videos")
        self.btn_select_videos.setIcon(get_sf_icon("video", size=13))
        self.btn_select_videos.setIconSize(QSize(13, 13))
        self.btn_select_videos.clicked.connect(self._select_videos)
        selection.addWidget(self.btn_select_videos)

        self.btn_select_photos = QPushButton("Select Photos")
        self.btn_select_photos.setIcon(get_sf_icon("image", size=13))
        self.btn_select_photos.setIconSize(QSize(13, 13))
        self.btn_select_photos.clicked.connect(self._select_photos)
        selection.addWidget(self.btn_select_photos)

        self.btn_deselect_all = QPushButton("Deselect All")
        self.btn_deselect_all.setIcon(get_sf_icon("cancel", size=13))
        self.btn_deselect_all.setIconSize(QSize(13, 13))
        self.btn_deselect_all.clicked.connect(self._select_none)
        selection.addWidget(self.btn_deselect_all)

        self.btn_invert = QPushButton("Invert")
        self.btn_invert.setIcon(get_sf_icon("refresh", size=13))
        self.btn_invert.setIconSize(QSize(13, 13))
        self.btn_invert.clicked.connect(self._invert)
        selection.addWidget(self.btn_invert)

        selection.addStretch()
        self.selected_label = QLabel("0 selected")
        self.selected_label.setObjectName("Muted")
        selection.addWidget(self.selected_label)
        root.addLayout(selection)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setAccessibleName("Collection items")
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setColumnWidth(0, 42)
        self.table.setColumnWidth(1, 54)
        self.table.setColumnWidth(3, 88)
        self.table.setColumnWidth(4, 104)
        self.table.setColumnWidth(5, 94)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(
            2, self.table.horizontalHeader().ResizeMode.Stretch
        )
        self.model.dataChanged.connect(lambda *_args: self._update_selected())
        root.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.archive_check = QPushButton("Skip Previously Downloaded: On")
        self.archive_check.setIcon(get_sf_icon("check", size=14))
        self.archive_check.setIconSize(QSize(14, 14))
        self.archive_check.setCheckable(True)
        self.archive_check.setChecked(True)
        self.archive_check.toggled.connect(
            lambda on: self.archive_check.setText(
                "Skip Previously Downloaded: On" if on else "Skip Previously Downloaded: Off"
            )
        )
        self.download_button = QPushButton("Download Selected Media")
        self.download_button.setIcon(get_sf_icon("queue", on_accent=True, size=15))
        self.download_button.setIconSize(QSize(15, 15))
        self.download_button.setProperty("role", "primary")
        self.download_button.clicked.connect(self._download)
        bottom.addWidget(self.archive_check)
        bottom.addStretch()
        bottom.addWidget(self.download_button)
        root.addLayout(bottom)

    def set_collection(
        self,
        metadata: object,
        *,
        summary_text: str | None = None,
        action_text: str = "",
    ) -> None:
        self.metadata = metadata
        self.search.clear()
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.shorts.setCurrentIndex(0)
        self.maximum.setValue(0)
        entries = list(_value(metadata, "entries", ()) or ())
        self.model.set_entries(entries)

        video_count = sum(1 for e in entries if _is_video_entry(e))
        image_count = sum(1 for e in entries if _is_image_entry(e))

        # Populate category dropdown with live counts
        self.category_combo.addItem(tr("All Categories ({count})", count=f"{len(entries):,}"), "all")
        if video_count > 0:
            self.category_combo.addItem(tr("🎬 Reels & Videos ({count})", count=f"{video_count:,}"), "videos")
        if image_count > 0:
            self.category_combo.addItem(tr("📷 Photos & Carousels ({count})", count=f"{image_count:,}"), "images")
        self.category_combo.setCurrentIndex(0)
        self.category_combo.blockSignals(False)
        self.proxy.set_category_mode("all")

        # Show/hide category controls based on whether mixed media exists
        has_mixed = video_count > 0 and image_count > 0
        self.category_combo.setVisible(has_mixed)
        self.btn_select_videos.setVisible(has_mixed)
        self.btn_select_photos.setVisible(has_mixed)
        self.shorts.setVisible(video_count > 0)

        # Dynamic summary text
        if summary_text:
            summary = summary_text
        elif has_mixed:
            summary = tr(
                "{count} items discovered ({videos} reels/videos, {images} photos). Select category or items to download.",
                count=f"{len(entries):,}",
                videos=f"{video_count:,}",
                images=f"{image_count:,}",
            )
        elif image_count > 0:
            summary = tr(
                "{count} photo items discovered. Nothing downloads until you confirm.",
                count=f"{len(entries):,}",
            )
        else:
            summary = tr(
                "{count} video items discovered. Nothing downloads until you confirm.",
                count=f"{len(entries):,}",
            )

        self.title.setText(str(_value(metadata, "title", tr("Review collection"))))
        self.summary.setText(summary)
        self.summary.setProperty("state", "")
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)
        self.download_button.setText(action_text or tr("Download Selected"))
        self.download_button.setEnabled(True)
        self._update_selected()

    def show_loading(self, message: str) -> None:
        self.summary.setText(message)
        self.download_button.setText(tr("Loading tabs…"))
        self.download_button.setEnabled(False)

    def show_error(self, message: str) -> None:
        self.summary.setText(message)
        self.summary.setProperty("state", "danger")
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)
        self.download_button.setText(tr("Try Again"))
        self.download_button.setEnabled(True)

    def _visible_source_rows(self) -> list[int]:
        return [
            self.proxy.mapToSource(self.proxy.index(row, 0)).row()
            for row in range(self.proxy.rowCount())
        ]

    def _select_all(self) -> None:
        self.model.select_rows(self._visible_source_rows(), True)
        self._update_selected()

    def _select_videos(self) -> None:
        video_rows = [
            i for i, entry in enumerate(self.model.entries)
            if _is_video_entry(entry)
        ]
        self.model.select_rows(range(len(self.model.entries)), False)
        self.model.select_rows(video_rows, True)
        self._update_selected()

    def _select_photos(self) -> None:
        photo_rows = [
            i for i, entry in enumerate(self.model.entries)
            if _is_image_entry(entry)
        ]
        self.model.select_rows(range(len(self.model.entries)), False)
        self.model.select_rows(photo_rows, True)
        self._update_selected()

    def _select_none(self) -> None:
        self.model.select_rows(self._visible_source_rows(), False)
        self._update_selected()

    def _invert(self) -> None:
        self.model.invert_rows(self._visible_source_rows())
        self._update_selected()

    def _update_selected(self) -> None:
        self.selected_label.setText(tr("{count} selected", count=f"{len(self.model.selected):,}"))

    def _download(self) -> None:
        rows = sorted(self.model.selected)
        maximum = self.maximum.value()
        if maximum:
            rows = rows[:maximum]
        entries = [self.model.entries[row] for row in rows]
        self.download_requested.emit(
            {
                "metadata": self.metadata,
                "entries": entries,
                "skip_archive": self.archive_check.isChecked(),
            }
        )
