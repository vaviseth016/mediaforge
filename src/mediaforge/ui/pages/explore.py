"""Supported extractor, saved-source, and About pages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mediaforge import APP_DISPLAY_NAME, BUILD_VERSION, __version__
from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.widgets.common import Card, EmptyState


class SupportedSitesPage(QWidget):
    """Searchable view populated from the installed yt-dlp extractors."""

    refresh_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = QStandardItemModel(self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy.setFilterKeyColumn(0)
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)
        top = QHBoxLayout()
        box = QVBoxLayout()
        title = QLabel("Supported Websites")
        title.setObjectName("PageTitle")
        detail = QLabel(
            "Extraction engine supports thousands of video platforms, streaming services, and audio sites through yt-dlp."
        )
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        box.addWidget(title)
        box.addWidget(detail)
        refresh = QPushButton("Refresh Site List")
        refresh.setIcon(get_sf_icon("refresh", size=14))
        refresh.setIconSize(QSize(14, 14))
        refresh.clicked.connect(self.refresh_requested)
        top.addLayout(box)
        top.addStretch()
        top.addWidget(refresh)
        root.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search platform, website domain, or extractor...")
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        root.addWidget(self.search)
        self.list_view = QListView()
        self.list_view.setModel(self.proxy)
        self.list_view.setAlternatingRowColors(True)
        self.list_view.setAccessibleName("yt-dlp supported extractors")
        root.addWidget(self.list_view, 1)
        self.count_label = QLabel("Loading installed extractors...")
        self.count_label.setObjectName("Muted")
        root.addWidget(self.count_label)

    def set_extractors(self, names: Sequence[str]) -> None:
        self.model.clear()
        site_icon = get_sf_icon("sites", size=14)
        for name in sorted(set(names), key=str.casefold):
            item = QStandardItem(name)
            item.setIcon(site_icon)
            item.setEditable(False)
            self.model.appendRow(item)
        self.count_label.setText(
            f"{self.model.rowCount():,} supported platforms loaded"
        )


class SavedSourcesPage(QWidget):
    """User-controlled, manual channel/profile/playlist bookmarks."""

    add_requested = Signal(str, str)
    remove_requested = Signal(object)
    refresh_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)
        title = QLabel("Saved Channels & Feeds")
        title.setObjectName("PageTitle")
        detail = QLabel(
            "Bookmark creator channels, playlists, or profiles to check for new videos on demand."
        )
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(detail)
        add_card = Card()
        row = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Channel or Creator Name")
        self.url = QLineEdit()
        self.url.setPlaceholderText("Channel, profile, or playlist URL...")
        add = QPushButton("Bookmark Channel")
        add.setIcon(get_sf_icon("sources", on_accent=True, size=14))
        add.setIconSize(QSize(14, 14))
        add.setProperty("role", "primary")
        add.clicked.connect(self._add)
        row.addWidget(self.name)
        row.addWidget(self.url, 1)
        row.addWidget(add)
        add_card.content_layout.addLayout(row)
        root.addWidget(add_card)
        self.empty = EmptyState(
            "No Saved Channels",
            "Add your favorite video creators or playlists above to monitor updates.",
            icon_name="sources",
        )
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Channel Name", "Source URL", "Last Checked"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.doubleClicked.connect(lambda _idx: self._emit_record(self.refresh_requested))
        root.addWidget(self.empty, 1)
        root.addWidget(self.table, 1)
        controls = QHBoxLayout()
        refresh = QPushButton("Check for Updates")
        refresh.setIcon(get_sf_icon("refresh", size=14))
        refresh.setIconSize(QSize(14, 14))
        refresh.clicked.connect(lambda: self._emit_record(self.refresh_requested))
        remove = QPushButton("Remove Channel")
        remove.setIcon(get_sf_icon("clear", size=14))
        remove.setIconSize(QSize(14, 14))
        remove.clicked.connect(lambda: self._emit_record(self.remove_requested))
        controls.addWidget(refresh)
        controls.addStretch()
        controls.addWidget(remove)
        root.addLayout(controls)

    def set_sources(self, records: Sequence[Mapping[str, Any]]) -> None:
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            for column, value in enumerate(
                (
                    record.get("name", "Untitled"),
                    record.get("source_url") or record.get("url", ""),
                    record.get("last_checked_at") or record.get("last_checked", tr("Never")),
                )
            ):
                item = QTableWidgetItem(str(value or tr("Never")))
                item.setData(Qt.ItemDataRole.UserRole, dict(record))
                self.table.setItem(row, column, item)
        self.empty.setVisible(not records)
        self.table.setVisible(bool(records))

    def _add(self) -> None:
        url = self.url.text().strip()
        if not url:
            return
        self.add_requested.emit(self.name.text().strip() or tr("Saved source"), url)
        self.name.clear()
        self.url.clear()

    def _emit_record(self, signal: object) -> None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item is not None:
            signal.emit(item.data(Qt.ItemDataRole.UserRole))  # type: ignore[attr-defined]


class AboutPage(QWidget):
    """Application, privacy, legal, and detected-tool information."""

    open_logs_requested = Signal()
    copy_diagnostics_requested = Signal()
    check_app_update_requested = Signal()
    update_engine_requested = Signal()

    def __init__(self, icon_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(15)
        hero = Card()
        row = QHBoxLayout()
        icon = QLabel()
        pixmap = QPixmap(str(icon_path))
        icon.setPixmap(
            pixmap.scaled(
                88,
                88,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        text = QVBoxLayout()
        name = QLabel(APP_DISPLAY_NAME)
        name.setObjectName("PageTitle")
        version = QLabel(
            f"Version {__version__} • Build {BUILD_VERSION}"
        )
        version.setObjectName("Muted")
        tagline = QLabel("A native, privacy-focused media downloader with Windows 11 Fluent design and yt-dlp performance.")
        tagline.setWordWrap(True)
        text.addWidget(name)
        text.addWidget(version)
        text.addWidget(tagline)
        row.addWidget(icon)
        row.addLayout(text, 1)
        hero.content_layout.addLayout(row)
        root.addWidget(hero)
        info = Card()
        info_title = QLabel("System Components")
        info_title.setObjectName("SectionTitle")
        self.tools_form = QFormLayout()
        self.tool_labels: dict[str, QLabel] = {}
        for key, label in (
            ("yt-dlp", "yt-dlp Video Engine"),
            ("gallery-dl", "gallery-dl Gallery Engine"),
            ("ffmpeg", "FFmpeg Post-Processor"),
            ("ffprobe", "ffprobe Stream Analyzer"),
            ("aria2c", "aria2c Accelerator"),
            ("playwright", "Playwright Browser Engine"),
            ("node", "JavaScript Runtime (Node)"),
        ):
            value = QLabel("Detecting...")
            value.setObjectName("Muted")
            self.tool_labels[key] = value
            self.tools_form.addRow(label, value)
        info.content_layout.addWidget(info_title)
        info.content_layout.addLayout(self.tools_form)
        root.addWidget(info)
        privacy = Card()
        privacy_title = QLabel("Privacy & Local Processing")
        privacy_title.setObjectName("SectionTitle")
        privacy_body = QLabel(
            "MediaForge contains zero telemetry, analytics, or background tracking. URLs, history, "
            "files, and authentication credentials remain strictly on your local computer. It is designed "
            "exclusively for authorized personal media archiving."
        )
        privacy_body.setWordWrap(True)
        privacy.content_layout.addWidget(privacy_title)
        privacy.content_layout.addWidget(privacy_body)
        root.addWidget(privacy)
        buttons = QHBoxLayout()
        check_app_update = QPushButton("Check for App Updates")
        check_app_update.setObjectName("PrimaryButton")
        check_app_update.setIcon(get_sf_icon("refresh", on_accent=True, size=14))
        check_app_update.setIconSize(QSize(14, 14))
        check_app_update.clicked.connect(self.check_app_update_requested)

        update_engine = QPushButton("Update Extraction Engine")
        update_engine.setIcon(get_sf_icon("refresh", size=14))
        update_engine.setIconSize(QSize(14, 14))
        update_engine.clicked.connect(self.update_engine_requested)

        logs = QPushButton("Open Log Directory")
        logs.setIcon(get_sf_icon("folder", size=14))
        logs.setIconSize(QSize(14, 14))
        logs.clicked.connect(self.open_logs_requested)
        diagnostics = QPushButton("Copy System Diagnostics")
        diagnostics.setIcon(get_sf_icon("paste", size=14))
        diagnostics.setIconSize(QSize(14, 14))
        diagnostics.clicked.connect(self.copy_diagnostics_requested)
        buttons.addWidget(check_app_update)
        buttons.addWidget(update_engine)
        buttons.addWidget(logs)
        buttons.addWidget(diagnostics)
        buttons.addStretch()
        root.addLayout(buttons)
        root.addStretch()

    def set_tools(self, tools: Mapping[str, object]) -> None:
        for name, label in self.tool_labels.items():
            tool = tools.get(name)
            if isinstance(tool, Mapping):
                found = bool(tool.get("available", tool.get("found", False)))
                version = tool.get("version") or tr("Detected")
                path = tool.get("path") or ""
                label.setText(f"{version}  •  {path}" if found else tr("Not installed"))
                label.setProperty("state", "success" if found else "warning")
            elif tool:
                label.setText(str(tool))
            else:
                label.setText(tr("Not installed"))
