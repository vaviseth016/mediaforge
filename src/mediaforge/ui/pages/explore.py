"""Supported extractor, saved-source, and About pages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

from PySide6.QtCore import QSize, QSortFilterProxyModel, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mediaforge import (
    APP_DEVELOPER,
    APP_DEVELOPER_ORIGIN,
    APP_DISPLAY_NAME,
    APP_LICENSE,
    APP_REPO_URL,
    BUILD_VERSION,
    __version__,
)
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


_VERSION_RE = re.compile(r"\bv?(\d+(?:\.\d+)+)\b", re.IGNORECASE)


def _format_component_version(raw_version: object) -> str:
    """Return a concise version string such as ``v9.0.1`` from raw tool output."""
    text = str(raw_version or "").strip()
    if not text:
        return tr("Detected")
    match = _VERSION_RE.search(text)
    if match:
        return f"v{match.group(1)}"
    return text if len(text) <= 28 else f"{text[:27]}…"


def _set_pill_role(label: QLabel, role: str) -> None:
    """Apply a theme pill role property and refresh QSS styling immediately."""
    label.setProperty("role", role)
    style = label.style()
    if style is not None:
        style.unpolish(label)
        style.polish(label)


class AboutPage(QWidget):
    """Application, developer, privacy, and detected-tool information."""

    open_logs_requested = Signal()
    copy_diagnostics_requested = Signal()
    check_app_update_requested = Signal()
    update_engine_requested = Signal()

    def __init__(self, icon_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget(scroll)
        container.setObjectName("AboutScrollContainer")
        container.setStyleSheet("#AboutScrollContainer { background: transparent; }")
        root = QVBoxLayout(container)
        root.setContentsMargins(30, 24, 30, 24)
        root.setSpacing(14)

        # ── 1. Hero Card ───────────────────────────────────────────────────
        hero = Card()
        hero_row = QHBoxLayout()
        hero_row.setSpacing(18)

        icon = QLabel()
        pixmap = QPixmap(str(icon_path))
        icon.setPixmap(
            pixmap.scaled(
                76,
                76,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        icon.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        hero_text = QVBoxLayout()
        hero_text.setSpacing(6)
        name = QLabel(APP_DISPLAY_NAME)
        name.setObjectName("PageTitle")

        badges_row = QHBoxLayout()
        badges_row.setSpacing(8)
        ver_pill = QLabel(f"v{__version__}")
        ver_pill.setProperty("role", "status-info")
        build_label = QLabel(f"Build {BUILD_VERSION}")
        build_label.setObjectName("Muted")
        sep_label = QLabel("•")
        sep_label.setObjectName("Muted")
        license_label = QLabel(APP_LICENSE)
        license_label.setObjectName("Muted")
        badges_row.addWidget(ver_pill)
        badges_row.addWidget(build_label)
        badges_row.addWidget(sep_label)
        badges_row.addWidget(license_label)
        badges_row.addStretch()

        tagline = QLabel(
            "A native, privacy-focused universal media downloader with Windows 11 Fluent design."
        )
        tagline.setWordWrap(True)

        self.developer_hero_label = QLabel(
            f"Developed by <b>{APP_DEVELOPER}</b> &nbsp;•&nbsp; {APP_DEVELOPER_ORIGIN}"
        )
        self.developer_hero_label.setObjectName("Muted")
        self.developer_hero_label.setTextFormat(Qt.TextFormat.RichText)
        self.developer_hero_label.setWordWrap(True)

        hero_text.addWidget(name)
        hero_text.addLayout(badges_row)
        hero_text.addWidget(tagline)
        hero_text.addWidget(self.developer_hero_label)

        hero_actions = QVBoxLayout()
        hero_actions.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        self.check_app_update_btn = QPushButton("Check for App Updates")
        self.check_app_update_btn.setProperty("role", "primary")
        self.check_app_update_btn.setIcon(get_sf_icon("refresh", on_accent=True, size=14))
        self.check_app_update_btn.setIconSize(QSize(14, 14))
        self.check_app_update_btn.clicked.connect(self.check_app_update_requested)
        hero_actions.addWidget(self.check_app_update_btn)

        hero_row.addWidget(icon)
        hero_row.addLayout(hero_text, 1)
        hero_row.addLayout(hero_actions)
        hero.content_layout.addLayout(hero_row)
        root.addWidget(hero)

        # ── 2. Developer & Project Card ────────────────────────────────────
        dev_card = Card()
        dev_title = QLabel("Developer & Project")
        dev_title.setObjectName("SectionTitle")
        dev_card.content_layout.addWidget(dev_title)

        dev_grid = QGridLayout()
        dev_grid.setHorizontalSpacing(24)
        dev_grid.setVerticalSpacing(6)
        dev_grid.setColumnStretch(1, 1)

        k_dev = QLabel("Developer")
        k_dev.setObjectName("Muted")
        self.developer_value_label = QLabel(f"<b>{APP_DEVELOPER}</b> — Creator &amp; Maintainer")
        self.developer_value_label.setTextFormat(Qt.TextFormat.RichText)
        self.developer_value_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        k_origin = QLabel("Origin")
        k_origin.setObjectName("Muted")
        self.origin_value_label = QLabel(APP_DEVELOPER_ORIGIN)

        k_copy = QLabel("Copyright")
        k_copy.setObjectName("Muted")
        copy_value = QLabel(f"© 2026 {APP_DEVELOPER} • Released under the {APP_LICENSE}")
        copy_value.setObjectName("Muted")
        copy_value.setWordWrap(True)

        dev_grid.addWidget(k_dev, 0, 0)
        dev_grid.addWidget(self.developer_value_label, 0, 1)
        dev_grid.addWidget(k_origin, 1, 0)
        dev_grid.addWidget(self.origin_value_label, 1, 1)
        dev_grid.addWidget(k_copy, 2, 0)
        dev_grid.addWidget(copy_value, 2, 1)
        dev_card.content_layout.addLayout(dev_grid)

        links_row = QHBoxLayout()
        links_row.setSpacing(8)
        github_btn = QPushButton("GitHub Repository")
        github_btn.setIcon(get_sf_icon("sites", size=14))
        github_btn.setIconSize(QSize(14, 14))
        github_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_REPO_URL)))

        releases_btn = QPushButton("Releases")
        releases_btn.setIcon(get_sf_icon("intake", size=14))
        releases_btn.setIconSize(QSize(14, 14))
        releases_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"{APP_REPO_URL}/releases"))
        )

        issue_btn = QPushButton("Report an Issue")
        issue_btn.setIcon(get_sf_icon("warning", size=14))
        issue_btn.setIconSize(QSize(14, 14))
        issue_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"{APP_REPO_URL}/issues"))
        )

        links_row.addWidget(github_btn)
        links_row.addWidget(releases_btn)
        links_row.addWidget(issue_btn)
        links_row.addStretch()
        dev_card.content_layout.addLayout(links_row)
        root.addWidget(dev_card)

        # ── 3. System Components Card ──────────────────────────────────────
        info = Card()
        info_header = QHBoxLayout()
        info_title = QLabel("System Components")
        info_title.setObjectName("SectionTitle")
        self.components_summary_badge = QLabel("Detecting...")
        self.components_summary_badge.setProperty("role", "status-info")
        info_header.addWidget(info_title)
        info_header.addStretch()
        info_header.addWidget(self.components_summary_badge)
        info.content_layout.addLayout(info_header)

        self.tools_grid = QGridLayout()
        self.tools_grid.setHorizontalSpacing(16)
        self.tools_grid.setVerticalSpacing(8)
        self.tools_grid.setColumnStretch(0, 2)
        self.tools_grid.setColumnStretch(1, 2)
        self.tools_grid.setColumnStretch(2, 0)

        self.tool_name_labels: dict[str, QLabel] = {}
        self.tool_labels: dict[str, QLabel] = {}
        self.tool_status_badges: dict[str, QLabel] = {}
        for row_idx, (key, label_text) in enumerate(
            (
                ("yt-dlp", "yt-dlp Video Engine"),
                ("gallery-dl", "gallery-dl Gallery Engine"),
                ("ffmpeg", "FFmpeg Post-Processor"),
                ("ffprobe", "ffprobe Stream Analyzer"),
                ("aria2c", "aria2c Accelerator"),
                ("playwright", "Playwright Browser Engine"),
                ("node", "JavaScript Runtime (Node)"),
            )
        ):
            name_lbl = QLabel(label_text)
            ver_lbl = QLabel("Detecting...")
            ver_lbl.setObjectName("Muted")
            ver_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            status_lbl = QLabel("Checking")
            status_lbl.setProperty("role", "status-info")
            status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self.tool_name_labels[key] = name_lbl
            self.tool_labels[key] = ver_lbl
            self.tool_status_badges[key] = status_lbl

            self.tools_grid.addWidget(name_lbl, row_idx, 0)
            self.tools_grid.addWidget(ver_lbl, row_idx, 1)
            self.tools_grid.addWidget(
                status_lbl,
                row_idx,
                2,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )

        info.content_layout.addLayout(self.tools_grid)
        tools_hint = QLabel("Hover any component to inspect its full version and executable path.")
        tools_hint.setObjectName("Muted")
        info.content_layout.addWidget(tools_hint)
        root.addWidget(info)

        # ── 4. Privacy & Maintenance Card ──────────────────────────────────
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

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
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

        buttons.addWidget(update_engine)
        buttons.addWidget(logs)
        buttons.addWidget(diagnostics)
        buttons.addStretch()
        privacy.content_layout.addLayout(buttons)
        root.addWidget(privacy)

        root.addStretch()
        scroll.setWidget(container)
        outer.addWidget(scroll)

    def set_tools(self, tools: Mapping[str, object]) -> None:
        ready_count = 0
        total_count = len(self.tool_labels)
        for name, version_label in self.tool_labels.items():
            tool = tools.get(name)
            name_label = self.tool_name_labels[name]
            status_badge = self.tool_status_badges[name]
            if isinstance(tool, Mapping):
                found = bool(tool.get("available", tool.get("found", False)))
                raw_ver = str(tool.get("version") or "").strip()
                path = str(tool.get("path") or "").strip()
                if found:
                    ready_count += 1
                    version_label.setText(_format_component_version(raw_ver))
                    _set_pill_role(status_badge, "status-success")
                    status_badge.setText("● Ready")
                    tooltip_parts = [p for p in (raw_ver, path) if p]
                    tooltip_text = "\n".join(tooltip_parts)
                else:
                    version_label.setText("—")
                    _set_pill_role(status_badge, "status-warning")
                    status_badge.setText(tr("Not installed"))
                    tooltip_text = tr("Component not detected on this system.")
                name_label.setToolTip(tooltip_text)
                version_label.setToolTip(tooltip_text)
                status_badge.setToolTip(tooltip_text)
            elif tool:
                ready_count += 1
                raw_ver = str(tool).strip()
                version_label.setText(_format_component_version(raw_ver))
                _set_pill_role(status_badge, "status-success")
                status_badge.setText("● Ready")
                name_label.setToolTip(raw_ver)
                version_label.setToolTip(raw_ver)
                status_badge.setToolTip(raw_ver)
            else:
                version_label.setText("—")
                _set_pill_role(status_badge, "status-warning")
                status_badge.setText(tr("Not installed"))
                tooltip_text = tr("Component not detected on this system.")
                name_label.setToolTip(tooltip_text)
                version_label.setToolTip(tooltip_text)
                status_badge.setToolTip(tooltip_text)

        self.components_summary_badge.setText(f"{ready_count} / {total_count} Ready")
        _set_pill_role(
            self.components_summary_badge,
            "status-success" if ready_count == total_count else "status-warning",
        )
