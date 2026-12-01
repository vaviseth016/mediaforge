"""Searchable local download history."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediaforge.ui.icons import get_menu_icon, get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.widgets.common import (
    EmptyState,
    TypeFilterHeaderView,
    classify_date_bucket,
    classify_size_bucket,
    classify_title_bucket,
    describe_media_type,
    format_bytes,
    parse_sort_timestamp as _parse_history_timestamp,
    show_type_filter_popup,
)

ModelIndex = QModelIndex | QPersistentModelIndex
_INVALID_INDEX = QModelIndex()


class HistoryModel(QAbstractTableModel):
    HEADERS = ("Title", "Platform", "Quality", "Type", "Size", "Downloaded")
    TYPE_COLUMN = 3
    SIZE_COLUMN = 4
    DATE_COLUMN = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.records: list[dict[str, Any]] = []

    def set_records(self, records: Sequence[Mapping[str, Any]]) -> None:
        self.beginResetModel()
        items = [dict(record) for record in records]
        items.sort(
            key=lambda rec: _parse_history_timestamp(
                rec.get("timestamp")
                or rec.get("completed_at")
                or rec.get("date_download")
                or rec.get("created_at")
            ),
            reverse=True,
        )
        self.records = items
        self.endResetModel()

    def rowCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        return 0 if parent.isValid() else len(self.records)

    def columnCount(self, parent: ModelIndex = _INVALID_INDEX) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object | None:
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return tr(self.HEADERS[section])
            if role == Qt.ItemDataRole.TextAlignmentRole:
                if section in (1, 2):  # Platform, Quality
                    return int(Qt.AlignmentFlag.AlignCenter)
                if section == self.SIZE_COLUMN:  # Size
                    return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if section == self.DATE_COLUMN:  # Downloaded
                    return int(Qt.AlignmentFlag.AlignCenter)
                return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object | None:
        if not index.isValid() or not (0 <= index.row() < len(self.records)):
            return None
        record = self.records[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return record

        if role == Qt.ItemDataRole.TextAlignmentRole:
            col = index.column()
            if col in (1, 2):  # Platform, Quality
                return int(Qt.AlignmentFlag.AlignCenter)
            if col == self.SIZE_COLUMN:  # Size
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col == self.DATE_COLUMN:  # Downloaded
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.DisplayRole:
            values: tuple[object, ...] = (
                record.get("title") or record.get("source_url") or tr("Untitled"),
                record.get("platform") or "—",
                record.get("quality") or "—",
                describe_media_type(record),
                self._size(
                    record.get("size_bytes") or record.get("size") or record.get("file_size")
                ),
                self._date(record.get("timestamp") or record.get("completed_at")),
            )
            return values[index.column()]

        if role == Qt.ItemDataRole.ToolTipRole:
            return str(record.get("output_path") or record.get("source_url") or "")
        return None

    @staticmethod
    def _size(value: object) -> str:
        return format_bytes(value, allow_zero=False)

    @staticmethod
    def _date(value: object) -> str:
        if not value:
            return "—"
        text = str(value)
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return text

    @classmethod
    def column_filter_value(cls, record: Mapping[str, Any], column: int) -> str:
        if column == 0:
            return classify_title_bucket(
                record.get("title") or record.get("source_url") or ""
            )
        if column == 1:
            return str(record.get("platform") or "—")
        if column == 2:
            return str(record.get("quality") or "—")
        if column == cls.TYPE_COLUMN:
            return describe_media_type(record)
        if column == cls.SIZE_COLUMN:
            return classify_size_bucket(
                record.get("size_bytes") or record.get("size") or record.get("file_size")
            )
        if column == cls.DATE_COLUMN:
            return classify_date_bucket(
                record.get("timestamp")
                or record.get("completed_at")
                or record.get("date_download")
                or record.get("created_at")
            )
        return ""

    @classmethod
    def column_filter_matches(
        cls, record: Mapping[str, Any], column: int, allowed: set[str]
    ) -> bool:
        if not allowed:
            return True
        bucket_val = cls.column_filter_value(record, column)
        if bucket_val in allowed:
            return True
        if column == 0:
            raw_title = str(record.get("title") or record.get("source_url") or tr("Untitled"))
            return raw_title in allowed
        if column == cls.SIZE_COLUMN:
            raw_size = cls._size(
                record.get("size_bytes") or record.get("size") or record.get("file_size")
            )
            return raw_size in allowed
        if column == cls.DATE_COLUMN:
            raw_date = cls._date(record.get("timestamp") or record.get("completed_at"))
            return raw_date in allowed
        return False

    def record_at(self, row: int) -> dict[str, Any] | None:
        return self.records[row] if 0 <= row < len(self.records) else None


class HistoryFilter(QSortFilterProxyModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.query = ""
        self.selected_types: set[str] = set()
        self.column_filters: dict[int, set[str]] = {}

    def _apply_filter_change(self, mutate: Callable[[], None]) -> None:
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            try:
                mutate()
            finally:
                direction_enum = getattr(QSortFilterProxyModel, "Direction", None)
                if direction_enum is not None:
                    self.endFilterChange(direction_enum.Rows)
                else:
                    self.endFilterChange()
        else:
            mutate()
            self.invalidateFilter()

    def set_query(self, query: str) -> None:
        normalized = query.casefold().strip()

        def _update() -> None:
            self.query = normalized

        self._apply_filter_change(_update)

    def set_column_filter(self, column: int, values: Iterable[str]) -> None:
        cleaned = {str(v) for v in values if v}

        def _update() -> None:
            if cleaned:
                self.column_filters[column] = cleaned
            else:
                self.column_filters.pop(column, None)
            self.selected_types = set(self.column_filters.get(HistoryModel.TYPE_COLUMN, set()))

        self._apply_filter_change(_update)

    def set_type_filter(self, types: Iterable[str]) -> None:
        self.set_column_filter(HistoryModel.TYPE_COLUMN, types)

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        record = (
            self.sourceModel().index(source_row, 0, source_parent).data(Qt.ItemDataRole.UserRole)
        )
        if not isinstance(record, Mapping):
            return False
        for col, allowed in self.column_filters.items():
            if allowed and not HistoryModel.column_filter_matches(record, col, allowed):
                return False
        type_label = describe_media_type(record)
        haystack = (
            " ".join(
                str(record.get(key, ""))
                for key in ("title", "platform", "source_url", "output_path", "quality", "format")
            )
            + " "
            + type_label
        ).casefold()
        return not self.query or self.query in haystack

    def lessThan(self, left: ModelIndex, right: ModelIndex) -> bool:
        col = left.column()
        source_model = self.sourceModel()
        rec_left = source_model.data(left, Qt.ItemDataRole.UserRole)
        rec_right = source_model.data(right, Qt.ItemDataRole.UserRole)
        if not isinstance(rec_left, Mapping) or not isinstance(rec_right, Mapping):
            return super().lessThan(left, right)

        # Column 4: Type
        if col == HistoryModel.TYPE_COLUMN:
            return describe_media_type(rec_left).casefold() < describe_media_type(rec_right).casefold()

        # Column 5: Size - sort numerically by byte count
        if col == HistoryModel.SIZE_COLUMN:
            return self._extract_size(rec_left) < self._extract_size(rec_right)

        # Column 6: Date - sort chronologically by ISO timestamp
        if col == HistoryModel.DATE_COLUMN:
            ts_l = _parse_history_timestamp(
                rec_left.get("timestamp")
                or rec_left.get("completed_at")
                or rec_left.get("date_download")
                or rec_left.get("created_at")
            )
            ts_r = _parse_history_timestamp(
                rec_right.get("timestamp")
                or rec_right.get("completed_at")
                or rec_right.get("date_download")
                or rec_right.get("created_at")
            )
            return ts_l < ts_r

        # Other columns: natural string comparison
        val_l = str(source_model.data(left, Qt.ItemDataRole.DisplayRole) or "")
        val_r = str(source_model.data(right, Qt.ItemDataRole.DisplayRole) or "")
        return val_l.casefold() < val_r.casefold()

    @staticmethod
    def _extract_size(rec: Mapping[str, Any]) -> float:
        val = rec.get("size_bytes") or rec.get("size") or rec.get("file_size")
        try:
            num = float(str(val))
            return num if num > 0 else -1.0
        except (TypeError, ValueError):
            return -1.0


class HistoryPage(QWidget):
    """History browsing with Windows 11 Fluent DataGrid, right-click menu, and file management."""

    refresh_requested = Signal()
    redownload_requested = Signal(object)
    open_file_requested = Signal(object)
    open_folder_requested = Signal(object)
    copy_url_requested = Signal(str)
    remove_requested = Signal(object)
    remove_batch_requested = Signal(list)
    delete_file_requested = Signal(object)
    delete_files_batch_requested = Signal(list)
    details_requested = Signal(object)
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = HistoryModel(self)
        self.proxy = HistoryFilter(self)
        self.proxy.setSourceModel(self.model)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)

        top = QHBoxLayout()
        box = QVBoxLayout()
        title = QLabel(tr("Download History"))
        title.setObjectName("PageTitle")
        self.summary = QLabel(tr("Downloaded files stay organized locally on your device."))
        self.summary.setObjectName("Muted")
        box.addWidget(title)
        box.addWidget(self.summary)

        refresh = QPushButton(tr("Refresh"))
        refresh.setIcon(get_sf_icon("refresh", size=14))
        refresh.setIconSize(QSize(14, 14))
        refresh.clicked.connect(self.refresh_requested)

        self.clear_btn = QPushButton(tr("Clear History"))
        self.clear_btn.setIcon(get_sf_icon("clear", size=14))
        self.clear_btn.setIconSize(QSize(14, 14))
        self.clear_btn.setMinimumWidth(155)
        self.clear_btn.setProperty("role", "danger")
        self.clear_btn.clicked.connect(self._handle_clear_clicked)

        top.addLayout(box)
        top.addStretch()
        top.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignBottom)
        top.addWidget(self.clear_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        root.addLayout(top)

        # Search Bar with Windows 11 Fluent search icon & clear button
        self.search = QLineEdit()
        self.search.setObjectName("CapsuleInput")
        self.search.setPlaceholderText(tr("Search library by title, site, format, or filename…"))
        self.search.setAccessibleName(tr("Search download history"))
        self.search.addAction(get_sf_icon("search", size=14), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.proxy.set_query)
        root.addWidget(self.search)

        self.empty = EmptyState(
            tr("No Download History"),
            tr(
                "Completed downloads will appear here for easy playback and file management. "
                "Clearing history does not delete files from your disk."
            ),
            icon_name="history",
        )

        # Windows 11 Fluent DataGrid Table
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.header_view = TypeFilterHeaderView(HistoryModel.TYPE_COLUMN, self.table)
        self.header_view.column_filter_requested.connect(self._open_column_filter_menu)
        self.table.setHorizontalHeader(self.header_view)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(HistoryModel.DATE_COLUMN, Qt.SortOrder.DescendingOrder)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setWordWrap(False)
        self.table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)

        # 44px row height gives comfortable breathing room for Khmer scripts & accents
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)

        # Double click to play media
        self.table.doubleClicked.connect(lambda _index: self._emit(self.open_file_requested))

        # Context Menu (Right Click)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        if self.table.selectionModel() is not None:
            self.table.selectionModel().selectionChanged.connect(
                lambda _sel, _desel: self._update_selection_buttons()
            )

        # Column sizing: Title stretches, other columns have fixed comfortable widths
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(header.ResizeMode.Interactive)
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 110)  # Platform
        self.table.setColumnWidth(2, 85)   # Quality
        self.table.setColumnWidth(3, 140)  # Type
        self.table.setColumnWidth(4, 95)   # Size
        self.table.setColumnWidth(5, 160)  # Downloaded (wide enough for YYYY-MM-DD HH:MM on 1 line)

        root.addWidget(self.empty, 1)
        root.addWidget(self.table, 1)

        # Bottom toolbar actions
        actions = QHBoxLayout()
        for text, signal, icon_key in (
            ("Re-download", self.redownload_requested, "refresh"),
            ("Play Media", self.open_file_requested, "play"),
            ("Reveal in Explorer", self.open_folder_requested, "folder"),
        ):
            button = QPushButton(tr(text))
            button.setIcon(get_sf_icon(icon_key, size=14))
            button.setIconSize(QSize(14, 14))
            button.clicked.connect(lambda _checked=False, target=signal: self._emit(target))
            actions.addWidget(button)
        actions.addStretch()

        copy = QPushButton(tr("Copy Source Link"))
        copy.setIcon(get_sf_icon("paste", size=14))
        copy.setIconSize(QSize(14, 14))
        copy.clicked.connect(self._copy_url)

        self.remove_btn = QPushButton(tr("Delete Record"))
        self.remove_btn.setIcon(get_sf_icon("clear", size=14))
        self.remove_btn.setIconSize(QSize(14, 14))
        self.remove_btn.setMinimumWidth(145)
        self.remove_btn.clicked.connect(self._emit_remove_selected)

        actions.addWidget(copy)
        actions.addWidget(self.remove_btn)
        root.addLayout(actions)

    def set_records(self, records: Sequence[Mapping[str, Any]]) -> None:
        self.model.set_records(records)
        self.summary.setText(
            f"{len(records):,} " + tr("downloaded items. Removing history does not delete media.")
        )
        self.empty.setVisible(not records)
        self.table.setVisible(bool(records))
        self._update_selection_buttons()

    def current_column_filter(self, column: int) -> set[str]:
        return set(self.proxy.column_filters.get(column, set()))

    def set_column_filter(self, column: int, values: Iterable[str]) -> None:
        self.proxy.set_column_filter(column, values)
        if hasattr(self, "header_view"):
            self.header_view.set_active_filter_columns(self.proxy.column_filters.keys())
        self._update_selection_buttons()

    def current_type_filter(self) -> set[str]:
        return self.current_column_filter(HistoryModel.TYPE_COLUMN)

    def set_type_filter(self, types: Iterable[str]) -> None:
        self.set_column_filter(HistoryModel.TYPE_COLUMN, types)

    def _open_column_filter_menu(self, column: int, global_pos: QPoint) -> None:
        if not (0 <= column < len(HistoryModel.HEADERS)):
            return
        available = [HistoryModel.column_filter_value(rec, column) for rec in self.model.records]
        col_title = HistoryModel.HEADERS[column]
        show_type_filter_popup(
            self,
            global_pos,
            available,
            self.current_column_filter(column),
            lambda checked, c=column: self.set_column_filter(c, checked),
            column_title=col_title,
        )

    def _open_type_filter_menu(self, global_pos: QPoint) -> None:
        self._open_column_filter_menu(HistoryModel.TYPE_COLUMN, global_pos)

    def _handle_clear_clicked(self) -> None:
        if self._selected_records():
            self._emit_remove_selected()
        else:
            self.clear_requested.emit()

    def _update_selection_buttons(self) -> None:
        count = len(self._selected_records())
        if hasattr(self, "clear_btn"):
            self.clear_btn.setText(
                f"{tr('Clear Selected')} ({count})" if count > 0 else tr("Clear History")
            )
        if hasattr(self, "remove_btn"):
            self.remove_btn.setText(
                f"{tr('Delete Selected')} ({count})" if count > 0 else tr("Delete Record")
            )

    def _selected_records(self) -> list[dict[str, Any]]:
        sel = self.table.selectionModel()
        if not sel:
            return []
        records: list[dict[str, Any]] = []
        for row_idx in sel.selectedRows():
            source = self.proxy.mapToSource(row_idx)
            rec = self.model.record_at(source.row())
            if rec:
                records.append(rec)
        return records

    def _selected(self) -> dict[str, Any] | None:
        records = self._selected_records()
        return records[0] if records else None

    def _emit_remove_selected(self) -> None:
        records = self._selected_records()
        if records:
            self.remove_batch_requested.emit(records)

    def _emit_delete_files_selected(self) -> None:
        records = self._selected_records()
        if records:
            self.delete_files_batch_requested.emit(records)

    def _emit(self, signal: Any) -> None:
        records = self._selected_records()
        if not records:
            return
        if signal in (self.remove_requested, self.redownload_requested, self.delete_file_requested):
            for rec in records:
                signal.emit(rec)
        else:
            signal.emit(records[0])

    def _copy_url(self) -> None:
        records = self._selected_records()
        urls = [str(r["source_url"]) for r in records if r.get("source_url")]
        if urls:
            joined = "\n".join(urls)
            cb = QApplication.clipboard()
            if cb:
                cb.setText(joined)
            self.copy_url_requested.emit(joined)

    def _copy_text(self, text: str) -> None:
        if text:
            cb = QApplication.clipboard()
            if cb:
                cb.setText(text)

    def _show_context_menu(self, point: QPoint) -> None:
        index = self.table.indexAt(point)
        menu = QMenu(self)
        if not index.isValid():
            # Empty area right click
            refresh_act = QAction(tr("Refresh"), menu)
            refresh_act.setIcon(get_menu_icon("refresh", size=14))
            refresh_act.triggered.connect(self.refresh_requested)
            menu.addAction(refresh_act)

            clear_act = QAction(tr("Clear All History"), menu)
            clear_act.setIcon(get_menu_icon("clear", size=14))
            clear_act.triggered.connect(self.clear_requested)
            menu.addAction(clear_act)

            menu.exec(self.table.viewport().mapToGlobal(point))
            return

        sel = self.table.selectionModel()
        if sel and not sel.isRowSelected(index.row(), _INVALID_INDEX):
            self.table.selectRow(index.row())
        source = self.proxy.mapToSource(index)
        record = self.model.record_at(source.row())
        if not record:
            return
        selected_records = self._selected_records() or [record]
        suffix = f" ({len(selected_records)})" if len(selected_records) > 1 else ""

        titles = [
            str(r.get("title") or r.get("source_url") or tr("Untitled")) for r in selected_records
        ]
        urls = [str(r.get("source_url") or "") for r in selected_records if r.get("source_url")]
        output_paths = [
            str(r.get("output_path") or "") for r in selected_records if r.get("output_path")
        ]

        # 1. Play Media (Primary Action, Bold)
        play_act = QAction(tr("Play Media"), menu)
        play_act.setIcon(get_menu_icon("play", size=14))
        font = play_act.font()
        font.setBold(True)
        play_act.setFont(font)
        play_act.triggered.connect(lambda: self.open_file_requested.emit(record))
        menu.addAction(play_act)

        # 2. Reveal in File Explorer
        reveal_act = QAction(tr("Reveal in Explorer"), menu)
        reveal_act.setIcon(get_menu_icon("folder", size=14))
        reveal_act.triggered.connect(lambda: self.open_folder_requested.emit(record))
        menu.addAction(reveal_act)

        menu.addSeparator()

        # 3. Copy submenu
        copy_menu = menu.addMenu(get_menu_icon("paste", size=14), tr("Copy Information"))

        copy_url_act = QAction(f"{tr('Copy Source Link')}{suffix}", copy_menu)
        copy_url_act.setIcon(get_menu_icon("paste", size=14))
        copy_url_act.setEnabled(bool(urls))
        copy_url_act.triggered.connect(lambda: self._copy_text("\n".join(urls)))
        copy_menu.addAction(copy_url_act)

        copy_path_act = QAction(f"{tr('Copy File Path')}{suffix}", copy_menu)
        copy_path_act.setIcon(get_menu_icon("folder", size=14))
        copy_path_act.setEnabled(bool(output_paths))
        copy_path_act.triggered.connect(lambda: self._copy_text("\n".join(output_paths)))
        copy_menu.addAction(copy_path_act)

        copy_title_act = QAction(f"{tr('Copy Title')}{suffix}", copy_menu)
        copy_title_act.setIcon(get_menu_icon("file", size=14))
        copy_title_act.triggered.connect(lambda: self._copy_text("\n".join(titles)))
        copy_menu.addAction(copy_title_act)

        # 4. Re-download Media
        redownload_act = QAction(f"{tr('Re-download')}{suffix}", menu)
        redownload_act.setIcon(get_menu_icon("refresh", size=14))
        redownload_act.setEnabled(bool(urls))
        redownload_act.triggered.connect(
            lambda: [self.redownload_requested.emit(r) for r in selected_records]
        )
        menu.addAction(redownload_act)

        # 5. Media Details Dialog
        details_act = QAction(tr("Media Details…"), menu)
        details_act.setIcon(get_menu_icon("about", size=14))
        details_act.triggered.connect(lambda: self._show_details(record))
        menu.addAction(details_act)

        menu.addSeparator()

        # 6. Delete Record from History
        remove_act = QAction(f"{tr('Delete Record from History')}{suffix}", menu)
        remove_act.setIcon(get_menu_icon("clear", size=14))
        remove_act.triggered.connect(
            lambda _checked=False, recs=list(selected_records): self.remove_batch_requested.emit(
                recs
            )
        )
        menu.addAction(remove_act)

        # 7. Delete File from Disk permanently
        delete_file_act = QAction(f"{tr('Delete File from Disk…')}{suffix}", menu)
        delete_file_act.setIcon(get_menu_icon("clear", size=14))
        delete_file_act.triggered.connect(
            lambda _checked=False, recs=list(selected_records): (
                self.delete_files_batch_requested.emit(recs)
            )
        )
        menu.addAction(delete_file_act)

        menu.exec(self.table.viewport().mapToGlobal(point))

    def _show_details(self, record: dict[str, Any]) -> None:
        from mediaforge.ui.dialogs import JobDetailsDialog

        details_payload = dict(record)
        details_payload.setdefault("state", record.get("status") or "Completed")
        details_payload.setdefault("total_bytes", record.get("size_bytes") or record.get("size"))
        details_payload.setdefault("downloaded_bytes", record.get("size_bytes") or record.get("size"))
        details_payload.setdefault("created_at", record.get("timestamp"))
        details_payload.setdefault("completed_at", record.get("timestamp") or record.get("completed_at"))
        details_payload.setdefault("url", record.get("source_url"))
        JobDetailsDialog(details_payload, self.window() or self).exec()

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._emit(self.open_file_requested)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            self._emit_remove_selected()
            event.accept()
            return
        super().keyPressEvent(event)
