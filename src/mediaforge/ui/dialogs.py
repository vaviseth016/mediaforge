"""Focused application dialogs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from mediaforge import APP_DISPLAY_NAME
from mediaforge.downloader.paths import sanitize_filename
from mediaforge.ui.i18n import tr
from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.widgets.common import FluentComboBox


class FirstRunWizard(QWizard):
    """Compact onboarding that keeps advanced choices out of the first run."""

    def __init__(
        self, icon_path: Path, default_directory: Path, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Welcome to {app}", app=APP_DISPLAY_NAME))
        self.setWindowIcon(QIcon(str(icon_path)))
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setMinimumSize(620, 410)
        self._default_directory = default_directory
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)

        self.addPage(self._welcome_page(icon_path))
        self.addPage(self._folder_page())
        self.addPage(self._tools_page())
        self.addPage(self._mode_page())
        self.addPage(self._finish_page())

    def _welcome_page(self, icon_path: Path) -> QWizardPage:
        page = QWizardPage()
        page.setTitle(tr("Welcome to {app}", app=APP_DISPLAY_NAME))
        page.setSubTitle(
            tr("A private desktop app for downloading media you are authorized to access.")
        )
        layout = QVBoxLayout(page)
        image = QLabel()
        image.setPixmap(
            QPixmap(str(icon_path)).scaled(
                112,
                112,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = QLabel(
            "MediaForge uses yt-dlp and FFmpeg locally. It does not send your URLs, history, "
            "cookies, or filenames to an analytics service."
        )
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()
        layout.addWidget(image)
        layout.addWidget(text)
        layout.addStretch()
        return page

    def _folder_page(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle(tr("Choose download folder"))
        page.setSubTitle(tr("You can change this later in Settings."))
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        self.folder_label = QLabel(str(self._default_directory))
        self.folder_label.setWordWrap(True)
        button = QPushButton(tr("Browse…"))
        button.clicked.connect(self._choose_folder)
        row.addWidget(self.folder_label, 1)
        row.addWidget(button)
        layout.addLayout(row)
        layout.addStretch()
        return page

    def _tools_page(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle(tr("Required tools"))
        page.setSubTitle(tr("MediaForge will detect these after the window opens."))
        layout = QVBoxLayout(page)
        text = QLabel(
            "• yt-dlp extracts metadata and downloads media.\n"
            "• FFmpeg merges separate video/audio streams and performs conversions.\n\n"
            "If FFmpeg is missing, downloads that do not need merging can still work. Settings "
            "will show installation guidance for unavailable operations."
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch()
        return page

    def _mode_page(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle(tr("Choose your default"))
        page.setSubTitle(tr("Analyze always lets you choose another format."))
        layout = QFormLayout(page)
        self.default_mode = FluentComboBox()
        self.default_mode.addItem(tr("Best video"), "best")
        self.default_mode.addItem("Up to 1080p", "1080")
        self.default_mode.addItem(tr("Best audio"), "audio")
        layout.addRow(tr("Default download"), self.default_mode)
        return page

    @staticmethod
    def _finish_page() -> QWizardPage:
        page = QWizardPage()
        page.setTitle(tr("You're ready"))
        page.setSubTitle(tr("Paste a supported media link and choose Analyze."))
        layout = QVBoxLayout(page)
        text = QLabel(
            "Website support changes over time and depends on the installed yt-dlp version. "
            "Only download content you own, public-domain media, or content whose owner has "
            "authorized you to download."
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch()
        return page

    def _choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, tr("Download folder"), self.folder_label.text()
        )
        if selected:
            self.folder_label.setText(selected)

    @property
    def selected_directory(self) -> str:
        return self.folder_label.text()

    @property
    def selected_quality(self) -> str:
        return str(self.default_mode.currentData())


class FluentContentDialog(QDialog):
    """Windows 11 WinUI 3 ContentDialog base with native backdrop and Fluent styling."""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentDialog")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        if title:
            self.setWindowTitle(title)

        self._dialog_layout = QVBoxLayout(self)
        self._dialog_layout.setContentsMargins(24, 20, 24, 20)
        self._dialog_layout.setSpacing(14)

        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("SectionTitle")
            self.title_label.setStyleSheet("font-size: 16px; font-weight: 600;")
            self._dialog_layout.addWidget(self.title_label)

        if subtitle:
            self.subtitle_label = QLabel(subtitle)
            self.subtitle_label.setObjectName("Muted")
            self.subtitle_label.setWordWrap(True)
            self._dialog_layout.addWidget(self.subtitle_label)

        self.content_layout = QVBoxLayout()
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(10)
        self._dialog_layout.addLayout(self.content_layout, 1)

        self.button_box = QDialogButtonBox()
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        self._dialog_layout.addWidget(self.button_box)


class BatchReviewDialog(FluentContentDialog):
    """Explicit review gate for multiple pasted URLs."""

    def __init__(self, urls: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(
            title=tr("{count} unique candidate URLs", count=f"{len(urls):,}"),
            subtitle=tr("Uncheck any URL you do not want to analyze. Invalid entries are not included."),
            parent=parent,
        )
        self.setWindowTitle(tr("Review batch URLs"))
        self.setMinimumSize(650, 430)

        self.list = QListWidget()
        for url in urls:
            item = QListWidgetItem(url)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(item)
        self.content_layout.addWidget(self.list, 1)

        select_row = QHBoxLayout()
        select_all = QPushButton(tr("Select All"))
        select_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        select_none = QPushButton(tr("Select None"))
        select_none.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        select_row.addWidget(select_all)
        select_row.addWidget(select_none)
        select_row.addStretch()
        self.content_layout.addLayout(select_row)

        self.button_box.setStandardButtons(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        ok_btn = self.button_box.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn:
            ok_btn.setText(tr("Analyze Selected"))
            ok_btn.setProperty("role", "primary")
            ok_btn.setDefault(True)

    def _set_all(self, state: Qt.CheckState) -> None:
        for row in range(self.list.count()):
            self.list.item(row).setCheckState(state)

    @property
    def selected_urls(self) -> list[str]:
        return [
            self.list.item(row).text()
            for row in range(self.list.count())
            if self.list.item(row).checkState() == Qt.CheckState.Checked
        ]


class ConfirmDeleteDialog(FluentContentDialog):
    """IDM-style confirmation dialog for removing Queue/History downloads and optional disk files."""

    def __init__(
        self,
        *,
        item_count: int,
        single_title: str | None = None,
        disk_file_count: int = 0,
        source_label: str = "MediaForge list of downloads",
        default_delete_files: bool = False,
        show_dont_ask_again: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        normalized_count = max(1, int(item_count))
        if normalized_count <= 1 and single_title:
            subtitle = tr(
                'Are you sure you want to delete "{title}" from {source}?',
                title=single_title,
                source=source_label,
            )
        else:
            subtitle = tr(
                "Are you sure you want to delete {count} selected downloads from {source}?",
                count=f"{normalized_count:,}",
                source=source_label,
            )
        super().__init__(
            title=tr("Confirm deletion of downloads"),
            subtitle=subtitle,
            parent=parent,
        )
        self.setMinimumWidth(480)
        self._show_dont_ask_again = bool(show_dont_ask_again)

        self.delete_files_checkbox = QCheckBox(
            tr("Delete completely downloaded files from your hard disk as well. Be careful!")
        )
        has_disk_files = disk_file_count > 0
        self.delete_files_checkbox.setEnabled(has_disk_files)
        self.delete_files_checkbox.setChecked(bool(default_delete_files and has_disk_files))
        self.content_layout.addWidget(self.delete_files_checkbox)

        if has_disk_files:
            hint = tr(
                "{count} downloaded file(s) found on disk — will be moved to the Recycle Bin.",
                count=f"{disk_file_count:,}",
            )
        else:
            hint = tr("No completed downloaded files found on disk for the selected item(s).")
        self.disk_hint_label = QLabel(hint)
        self.disk_hint_label.setObjectName("Muted")
        self.disk_hint_label.setWordWrap(True)
        self.disk_hint_label.setContentsMargins(24, 0, 0, 2)
        self.content_layout.addWidget(self.disk_hint_label)

        self.dont_ask_checkbox = QCheckBox(tr("Don't show this dialog again"))
        self.dont_ask_checkbox.setVisible(self._show_dont_ask_again)
        self.content_layout.addWidget(self.dont_ask_checkbox)

        self.button_box.setStandardButtons(
            QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No
        )
        yes_btn = self.button_box.button(QDialogButtonBox.StandardButton.Yes)
        no_btn = self.button_box.button(QDialogButtonBox.StandardButton.No)
        assert yes_btn is not None and no_btn is not None
        self.yes_button: QPushButton = yes_btn
        self.no_button: QPushButton = no_btn
        self.no_button.setText(tr("No"))
        if self.delete_files_checkbox.isChecked():
            self.no_button.setFocus()
            self.no_button.setDefault(True)
        else:
            self.yes_button.setDefault(True)

        self.delete_files_checkbox.toggled.connect(self._sync_ui_state)
        self._sync_ui_state()

    def _sync_ui_state(self) -> None:
        deleting_files = self.delete_files
        if deleting_files:
            self.dont_ask_checkbox.setChecked(False)
            self.dont_ask_checkbox.setEnabled(False)
            self.dont_ask_checkbox.setToolTip(
                tr("Disabled while disk deletion is checked so files are never deleted silently.")
            )
            self.yes_button.setText(tr("Delete Files"))
            self.yes_button.setProperty("role", "danger")
        else:
            self.dont_ask_checkbox.setEnabled(self._show_dont_ask_again)
            self.dont_ask_checkbox.setToolTip("")
            self.yes_button.setText(tr("Yes"))
            self.yes_button.setProperty("role", "primary")
        self.yes_button.style().unpolish(self.yes_button)
        self.yes_button.style().polish(self.yes_button)

    @property
    def delete_files(self) -> bool:
        return bool(
            self.delete_files_checkbox.isEnabled() and self.delete_files_checkbox.isChecked()
        )

    @property
    def dont_show_again(self) -> bool:
        return bool(
            self._show_dont_ask_again
            and not self.dont_ask_checkbox.isHidden()
            and self.dont_ask_checkbox.isEnabled()
            and self.dont_ask_checkbox.isChecked()
        )


class JobDetailsDialog(FluentContentDialog):
    """Inspectable job state without exposing cookie or header values."""

    def __init__(self, job: Mapping[str, Any], parent: QWidget | None = None) -> None:
        title = str(job.get("title") or tr("Untitled download"))
        super().__init__(
            title=title,
            subtitle=tr("Download details and technical metadata"),
            parent=parent,
        )
        self.setWindowTitle(tr("Download details"))
        self.setMinimumSize(660, 470)

        tabs = QTabWidget()
        groups = {
            "General": ("id", "state", "stage", "created_at", "completed_at", "attempts"),
            "Media": ("title", "platform", "uploader", "duration", "format", "quality"),
            "Download": (
                "progress",
                "downloaded_bytes",
                "total_bytes",
                "speed",
                "eta",
                "output_path",
            ),
            "Source": ("url", "source_url", "extractor"),
            "Technical": ("error_category", "error", "technical_details"),
        }
        for tab_name, fields in groups.items():
            page = QWidget()
            form = QFormLayout(page)
            for field in fields:
                value = job.get(field)
                if value in (None, ""):
                    continue
                label = QLabel(str(value))
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                form.addRow(field.replace("_", " ").title(), label)
            if tab_name == "Download":
                output_path_str = str(job.get("output_path") or "").strip()
                if output_path_str and Path(output_path_str).is_file():
                    hash_row = QWidget()
                    hash_layout = QHBoxLayout(hash_row)
                    hash_layout.setContentsMargins(0, 0, 0, 0)
                    hash_layout.setSpacing(8)
                    hash_edit = QLineEdit()
                    hash_edit.setReadOnly(True)
                    hash_edit.setPlaceholderText(tr("Click Calculate to compute SHA-256…"))
                    calc_btn = QPushButton(tr("Calculate SHA-256"))

                    def _compute_hash(
                        target_file: str = output_path_str,
                        target_edit: QLineEdit = hash_edit,
                        btn: QPushButton = calc_btn,
                    ) -> None:
                        from mediaforge.downloader.verification import compute_file_checksum

                        try:
                            btn.setEnabled(False)
                            digest = compute_file_checksum(target_file, "sha256")
                            target_edit.setText(digest)
                        except Exception as exc:
                            target_edit.setText(f"Error: {exc}")
                        finally:
                            btn.setEnabled(True)

                    calc_btn.clicked.connect(lambda _checked=False: _compute_hash())
                    hash_layout.addWidget(hash_edit, 1)
                    hash_layout.addWidget(calc_btn)
                    form.addRow(tr("SHA-256 Checksum"), hash_row)
            tabs.addTab(page, tr(tab_name))
        self.content_layout.addWidget(tabs, 1)

        self.button_box.setStandardButtons(QDialogButtonBox.StandardButton.Close)


class DownloadConfirmDialog(FluentContentDialog):
    """IDM-style 'Download File Info' confirmation dialog.

    Prompts the user before starting any download:
    - Allows inspecting and editing the suggested file name
    - Displays automatic file category with matching vector icon
    - Provides destination folder selector with instant Browse dialog
    - Displays full source URL and detected file size
    - Offers 'Start Download' (Enter), 'Download Later' (queue paused), and 'Cancel' (Esc).
    """

    _size_detected = Signal(str)

    def __init__(
        self,
        url: str,
        filename: str = "",
        default_directory: Path | None = None,
        filesize: int | None = None,
        parent: QWidget | None = None,
        *,
        category_routing_enabled: bool = False,
    ) -> None:
        super().__init__(
            title=tr("Download File Info"),
            subtitle=tr("Review file details and choose destination before downloading."),
            parent=parent,
        )
        self.setWindowTitle(tr("Download File Info — {app}", app=APP_DISPLAY_NAME))
        self.setMinimumSize(640, 410)
        self.resize(700, 445)

        self._action = "cancel"
        self._url = url
        self._default_directory = default_directory or Path.home() / "Downloads"
        self._category_routing_enabled = bool(category_routing_enabled)
        self._user_customized_folder = False

        clean_filename = sanitize_filename(filename, fallback="download")
        category_name, icon_name = self._detect_category(clean_filename, url)
        self._current_icon_name = icon_name
        initial_target_dir = self.resolve_category_directory(
            self._default_directory,
            clean_filename,
            url,
            enabled=self._category_routing_enabled,
        )

        # Main form
        form = QFormLayout()
        form.setSpacing(14)
        form.setContentsMargins(0, 8, 0, 8)

        # Category row
        cat_widget = QWidget()
        cat_layout = QHBoxLayout(cat_widget)
        cat_layout.setContentsMargins(0, 0, 0, 0)
        cat_layout.setSpacing(8)
        self.cat_icon = QLabel()
        self.cat_icon.setPixmap(get_sf_icon(icon_name, size=16).pixmap(16, 16))
        self.cat_label = QLabel(category_name)
        self.cat_label.setStyleSheet("font-weight: 600;")
        cat_layout.addWidget(self.cat_icon)
        cat_layout.addWidget(self.cat_label)
        cat_layout.addStretch()
        form.addRow(tr("Category:"), cat_widget)

        # URL row (read-only, tooltip for full text)
        self.url_edit = QLineEdit(url)
        self.url_edit.setReadOnly(True)
        self.url_edit.setToolTip(url)
        form.addRow(tr("URL:"), self.url_edit)

        # File name row (editable input, focused)
        self.filename_edit = QLineEdit(clean_filename)
        self.filename_edit.setStyleSheet("font-weight: 600; font-size: 13px;")
        self.filename_edit.textChanged.connect(self._on_filename_changed)
        form.addRow(tr("File Name:"), self.filename_edit)

        # Save to row (path input + browse button)
        save_widget = QWidget()
        save_layout = QHBoxLayout(save_widget)
        save_layout.setContentsMargins(0, 0, 0, 0)
        save_layout.setSpacing(8)
        self.folder_edit = QLineEdit(str(initial_target_dir))
        self.browse_btn = QPushButton(tr("Browse…"))
        self.browse_btn.setIcon(get_sf_icon("folder", size=14))
        self.browse_btn.setIconSize(QSize(14, 14))
        self.browse_btn.clicked.connect(self._choose_folder)
        save_layout.addWidget(self.folder_edit, 1)
        save_layout.addWidget(self.browse_btn)
        form.addRow(tr("Save To:"), save_widget)

        # Optional Checksum row (SHA-256 / MD5)
        self.checksum_edit = QLineEdit()
        self.checksum_edit.setPlaceholderText(tr("Optional SHA-256 or MD5 hash for integrity check"))
        form.addRow(tr("Checksum:"), self.checksum_edit)

        # File Size row
        self.size_label = QLabel(self._format_size(filesize))
        form.addRow(tr("File Size:"), self.size_label)

        self.content_layout.addLayout(form, 1)

        # Rapid-batch convenience: allow auto-starting subsequent links for 5 minutes
        self.auto_accept_checkbox = QCheckBox(
            tr("Auto-start next downloads for 5 minutes (skip this confirmation popup)")
        )
        self.auto_accept_checkbox.setChecked(False)
        self.content_layout.addWidget(self.auto_accept_checkbox)

        # Custom Action Buttons: Start Download (Enter), Download Later, Cancel (Esc)
        button_row = QHBoxLayout()
        button_row.setSpacing(10)

        self.start_btn = QPushButton(tr("Start Download"))
        self.start_btn.setIcon(get_sf_icon("play", size=14, on_accent=True))
        self.start_btn.setIconSize(QSize(14, 14))
        self.start_btn.setProperty("role", "primary")
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self._on_start)

        self.later_btn = QPushButton(tr("Download Later"))
        self.later_btn.setIcon(get_sf_icon("queue", size=14))
        self.later_btn.setIconSize(QSize(14, 14))
        self.later_btn.clicked.connect(self._on_later)

        self.cancel_btn = QPushButton(tr("Cancel"))
        self.cancel_btn.setIcon(get_sf_icon("cancel", size=14))
        self.cancel_btn.setIconSize(QSize(14, 14))
        self.cancel_btn.clicked.connect(self._on_cancel)

        button_row.addWidget(self.start_btn)
        button_row.addWidget(self.later_btn)
        button_row.addStretch()
        button_row.addWidget(self.cancel_btn)

        # Hide standard button_box and attach custom action row
        self.button_box.setVisible(False)
        self._dialog_layout.addLayout(button_row)

        # Connect async size signal
        self._size_detected.connect(self.size_label.setText)

        # Focus filename edit and select all
        self.filename_edit.setFocus()
        self.filename_edit.selectAll()

        if filesize is None or filesize <= 0:
            self._probe_size_async(url)

    def _choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, tr("Choose download folder"), self.folder_edit.text()
        )
        if selected:
            self._user_customized_folder = True
            self.folder_edit.setText(selected)

    def _on_filename_changed(self, text: str) -> None:
        cat_name, icon_name = self._detect_category(text, self._url)
        self._current_icon_name = icon_name
        self.cat_label.setText(cat_name)
        self.cat_icon.setPixmap(get_sf_icon(icon_name, size=16).pixmap(16, 16))
        if self._category_routing_enabled and not self._user_customized_folder:
            from mediaforge.services.automation import CategoryRouter

            curr = Path(self.folder_edit.text().strip() or str(self._default_directory))
            if CategoryRouter.is_auto_category_subpath(curr, self._default_directory):
                new_dir = self.resolve_category_directory(
                    self._default_directory,
                    text,
                    self._url,
                    enabled=True,
                )
                self.folder_edit.setText(str(new_dir))

    def refresh_icons(self) -> None:
        """Re-tint category and button icons when the application theme changes live."""
        self.cat_icon.setPixmap(get_sf_icon(self._current_icon_name, size=16).pixmap(16, 16))
        self.browse_btn.setIcon(get_sf_icon("folder", size=14))
        self.start_btn.setIcon(get_sf_icon("play", size=14, on_accent=True))
        self.later_btn.setIcon(get_sf_icon("queue", size=14))
        self.cancel_btn.setIcon(get_sf_icon("cancel", size=14))

    def _on_start(self) -> None:
        self._action = "start"
        self.accept()

    def _on_later(self) -> None:
        self._action = "later"
        self.accept()

    def _on_cancel(self) -> None:
        self._action = "cancel"
        self.reject()

    def reject(self) -> None:
        self._action = "cancel"
        super().reject()

    @property
    def action(self) -> str:
        return self._action

    @property
    def file_name(self) -> str:
        name = self.filename_edit.text().strip()
        return sanitize_filename(name, fallback="download")

    @property
    def expected_checksum(self) -> str | None:
        val = self.checksum_edit.text().strip()
        return val or None

    @property
    def auto_accept_batch_minutes(self) -> int:
        return 5 if self.auto_accept_checkbox.isChecked() else 0

    @staticmethod
    def resolve_category_directory(
        base_directory: Path,
        filename: str,
        url: str,
        *,
        enabled: bool = True,
    ) -> Path:
        from mediaforge.services.automation import CategoryRouter

        return CategoryRouter.resolve_directory(
            base_directory,
            filename,
            url,
            enabled=enabled,
        )

    @property
    def target_directory(self) -> Path:
        val = self.folder_edit.text().strip()
        p = Path(val).expanduser() if val else self._default_directory
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            p = self._default_directory
        return p

    _HTML_PLATFORM_HOSTS = (
        "youtube.com",
        "youtu.be",
        "tiktok.com",
        "facebook.com",
        "fb.watch",
        "instagram.com",
        "x.com",
        "twitter.com",
        "vimeo.com",
        "twitch.tv",
        "bilibili.com",
        "reddit.com",
        "dailymotion.com",
    )

    def _probe_size_async(self, url: str) -> None:
        from urllib.parse import urlsplit

        try:
            host = (urlsplit(url).hostname or "").lower()
            if any(host == d or host.endswith("." + d) for d in self._HTML_PLATFORM_HOSTS):
                return
        except Exception:
            pass

        import threading
        from mediaforge.downloader.content_types import probe_url_content_type

        def run() -> None:
            try:
                res = probe_url_content_type(url, timeout_seconds=4.0)
                if res and res.content_length:
                    text = self._format_size(res.content_length)
                    self._size_detected.emit(text)
            except Exception:
                pass

        threading.Thread(target=run, name="mediaforge-confirm-size", daemon=True).start()

    @staticmethod
    def _detect_category(filename: str, url: str) -> tuple[str, str]:
        from mediaforge.services.automation import CategoryRouter

        descriptor = CategoryRouter.classify(filename, url)
        return tr(descriptor.display_name), descriptor.icon_name

    @staticmethod
    def _format_size(size_bytes: int | None) -> str:
        if size_bytes is None or size_bytes <= 0:
            return tr("Unknown (probed during download)")
        size = float(size_bytes)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                return f"{size:.2f} {unit}" if unit in ("MB", "GB", "TB") else f"{int(size)} {unit}"
            size /= 1024.0
        return f"{size:.2f} GB"
