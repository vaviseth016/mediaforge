"""Grouped application preferences and local authentication controls."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from mediaforge.core.autostart import is_autostart_supported
from mediaforge.services.system import open_directory
from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.widgets.common import (
    FluentComboBox,
    SettingsCard,
    ToggleSwitch,
    mapping_or_attr as _value,
)


class SettingsPage(QWidget):
    """Settings editor with safe defaults and explicit persistence."""

    save_requested = Signal(object)
    theme_preview_requested = Signal(str)
    cookie_import_requested = Signal(str)
    cookie_remove_requested = Signal()
    cookie_check_live_requested = Signal()
    authentication_test_requested = Signal(str)
    clear_cache_requested = Signal()
    export_diagnostics_requested = Signal()
    check_ytdlp_update_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()

    @staticmethod
    def _combo(items: list[tuple[str, str]]) -> FluentComboBox:
        combo = FluentComboBox()
        for label, data in items:
            combo.addItem(tr(label), data)
        return combo

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 25, 30, 25)
        root.setSpacing(14)
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel(tr("Settings"))
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            tr("Preferences are stored locally. Authentication material is never uploaded.")
        )
        subtitle.setObjectName("Muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        save = QPushButton(tr("Save Settings"))
        self._save_btn = save  # kept for refresh_icons()
        save.setIcon(get_sf_icon("check", on_accent=True, size=14))
        save.setIconSize(QSize(14, 14))
        save.setProperty("role", "primary")
        save.clicked.connect(self._save)
        top.addLayout(title_box)
        top.addStretch()
        top.addWidget(save)
        root.addLayout(top)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._general_tab(), get_sf_icon("settings", on_accent=True, size=14), tr("General"))
        self.tabs.addTab(self._downloads_tab(), get_sf_icon("intake", size=14), tr("Downloads"))
        self.tabs.addTab(self._media_tab(), get_sf_icon("video", size=14), tr("Video && Audio"))
        self.tabs.addTab(self._network_tab(), get_sf_icon("network", size=14), tr("Network"))
        self.tabs.addTab(self._authentication_tab(), get_sf_icon("lock", size=14), tr("Authentication"))
        self.tabs.addTab(self._advanced_tab(), get_sf_icon("sliders", size=14), tr("Advanced"))
        self.tabs.currentChanged.connect(self._update_tab_icons)
        root.addWidget(self.tabs, 1)
        self.saved_notice = QLabel("")
        self.saved_notice.setProperty("state", "success")
        self.saved_notice.setVisible(False)
        root.addWidget(self.saved_notice)

    def _tab_container(self, cards: list[QWidget]) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget()
        container.setObjectName("SettingsTabContainer")
        container.setStyleSheet("#SettingsTabContainer { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        for card in cards:
            layout.addWidget(card)
        layout.addStretch()

        scroll.setWidget(container)
        return scroll

    def _tab(self) -> tuple[QWidget, QFormLayout]:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(18, 18, 18, 18)
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(13)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return widget, form

    def _general_tab(self) -> QWidget:
        self.theme = self._combo(
            [
                ("System (Auto)", "system"),
                ("Light", "light"),
                ("Dark", "dark"),
            ]
        )
        self.theme.currentIndexChanged.connect(
            lambda _index: self.theme_preview_requested.emit(str(self.theme.currentData()))
        )
        self.language = self._combo([("English (United States)", "en")])
        self.clipboard = ToggleSwitch()
        self.notifications = ToggleSwitch()
        self.remember_window = ToggleSwitch()
        self.close_to_tray = ToggleSwitch()
        self.mini_widget_mode = self._combo(
            [
                ("Auto (When Minimized / Tray)", "auto"),
                ("Always Show (Floating Dock)", "always"),
                ("Off", "off"),
            ]
        )
        self.start_with_windows = ToggleSwitch()
        if not is_autostart_supported():
            self.start_with_windows.setEnabled(False)
            self.start_with_windows.setToolTip(tr("Automatic startup is only available on Windows."))

        self.ext_status_badge = QLabel("• Active (Port 8765)")
        self.ext_status_badge.setProperty("role", "status-success")

        ext_buttons = QWidget()
        ext_buttons_row = QHBoxLayout(ext_buttons)
        ext_buttons_row.setContentsMargins(0, 0, 0, 0)
        ext_buttons_row.setSpacing(8)

        open_ext_btn = QPushButton(tr("Extension Folder"))
        open_ext_btn.setIcon(get_sf_icon("folder", size=14))
        open_ext_btn.setIconSize(QSize(14, 14))
        open_ext_btn.clicked.connect(self._open_extension_folder)

        guide_btn = QPushButton(tr("Install Guide"))
        guide_btn.setIcon(get_sf_icon("file", size=14))
        guide_btn.setIconSize(QSize(14, 14))
        guide_btn.clicked.connect(self._open_extension_guide)

        ext_buttons_row.addWidget(open_ext_btn)
        ext_buttons_row.addWidget(guide_btn)

        cards = [
            SettingsCard(tr("Appearance Theme"), tr("Follow Windows Light/Dark mode automatically, or choose Light or Dark"), self.theme, icon_name="sliders"),
            SettingsCard(tr("Language"), tr("Interface language for labels, dialogs, and messages"), self.language, icon_name="settings"),
            SettingsCard(tr("Clipboard Monitor"), tr("Automatically detect supported media links from clipboard"), self.clipboard, icon_name="paste"),
            SettingsCard(
                tr("Browser Extension"),
                tr("Sniffer bridge and floating player bar for Brave, Chrome, Edge, Firefox, Opera & Vivaldi"),
                ext_buttons,
                icon_name="network",
                badge=self.ext_status_badge,
            ),
            SettingsCard(tr("System Tray"), tr("Keep MediaForge running in system tray notification area"), self.close_to_tray, icon_name="settings"),
            SettingsCard(
                tr("Mini Floating Progress"),
                tr("Compact always-on-top floating pill & drawer for live download progress and drag-and-drop links"),
                self.mini_widget_mode,
                icon_name="queue",
            ),
            SettingsCard(tr("Windows Startup"), tr("Launch MediaForge in background when Windows starts"), self.start_with_windows, icon_name="settings"),
            SettingsCard(tr("Desktop Notifications"), tr("Show Windows action center notifications upon completion"), self.notifications, icon_name="intake"),
            SettingsCard(tr("Window Geometry"), tr("Remember window size, splitters, and position across restarts"), self.remember_window, icon_name="settings"),
        ]
        return self._tab_container(cards)

    def _downloads_tab(self) -> QWidget:
        folder_row = QWidget()
        row = QHBoxLayout(folder_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.download_folder = QLineEdit()
        browse = QPushButton("Browse…")
        browse.setIcon(get_sf_icon("folder", size=14))
        browse.setIconSize(QSize(14, 14))
        browse.clicked.connect(self._choose_download_folder)
        row.addWidget(self.download_folder, 1)
        row.addWidget(browse)
        self.default_quality = self._combo(
            [
                ("Best Available Quality", "best"),
                ("Up to 4K Ultra HD (2160p)", "2160"),
                ("Up to 1440p (QHD)", "1440"),
                ("Up to 1080p (Full HD)", "1080"),
                ("Up to 720p (HD)", "720"),
                ("Audio Only (Best Stream)", "audio"),
            ]
        )
        self.default_container = self._combo(
            [
                ("Preserve Source Stream (Fastest)", "source"),
                ("Universal MP4 (H.264/AAC)", "mp4"),
                ("Modern MKV (All Streams & Tracks)", "mkv"),
                ("Web-Optimized WebM", "webm"),
                ("MP3 Audio", "mp3"),
                ("M4A Audio", "m4a"),
                ("Lossless FLAC Audio", "flac"),
            ]
        )
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 8)
        self.concurrency.setToolTip("Recommended: 2 concurrent downloads for steady network throughput")
        self.profile_item_limit = self._combo(
            [
                ("100 items (Fastest)", "100"),
                ("300 items (Recommended)", "300"),
                ("500 items", "500"),
                ("1,000 items", "1000"),
                ("2,000 items", "2000"),
                ("All items (Unlimited)", "0"),
            ]
        )
        self.profile_item_limit.setToolTip(
            tr(
                "Applies to YouTube channels/playlists, TikTok profiles/collections, Instagram tabs, and Facebook tabs. "
                "Very high limits (1,000+ or Unlimited) may trigger platform rate limits."
            )
        )
        self.retries = QSpinBox()
        self.retries.setRange(0, 20)
        self.filename_template = QLineEdit()
        self.filename_template.setPlaceholderText("%(title)s [%(id)s].%(ext)s")
        self.overwrite = self._combo(
            [
                ("Skip Existing Files", "skip"),
                ("Auto-Rename with Unique Suffix", "rename"),
                ("Overwrite Existing Files", "overwrite"),
            ]
        )

        self.confirm_downloads = ToggleSwitch()
        self.confirm_delete = ToggleSwitch()
        self.category_routing = ToggleSwitch()
        self.auto_resume_reconnect = ToggleSwitch()
        self.post_queue_action = self._combo(
            [
                ("Do Nothing", "none"),
                ("Open Download Folder", "open_folder"),
                ("Exit MediaForge", "exit_app"),
                ("Put Computer to Sleep", "sleep"),
            ]
        )

        cards = [
            SettingsCard(tr("Download Folder"), tr("Local directory where downloaded media files are saved"), folder_row, icon_name="folder"),
            SettingsCard(
                tr("Category Subfolders (IDM Style)"),
                tr("Automatically organize downloads into Video, Audio, Programs, Compressed, Documents, and Disk Images folders"),
                self.category_routing,
                icon_name="folder",
            ),
            SettingsCard(
                tr("Download Confirmation Dialog"),
                tr("Show IDM-style confirmation popup with filename and destination before downloading"),
                self.confirm_downloads,
                icon_name="intake",
            ),
            SettingsCard(
                tr("Deletion Confirmation Dialog"),
                tr("Ask before removing downloads from Queue or History, with an option to move files to Recycle Bin"),
                self.confirm_delete,
                icon_name="clear",
            ),
            SettingsCard(tr("Preferred Resolution"), tr("Default resolution target when analyzing media"), self.default_quality, icon_name="video"),
            SettingsCard(tr("Default File Format"), tr("Container format for video and audio remuxing"), self.default_container, icon_name="file"),
            SettingsCard(tr("Concurrent Downloads"), tr("Simultaneous parallel queue download streams"), self.concurrency, icon_name="queue"),
            SettingsCard(
                tr("Profile & Playlist Item Limit"),
                tr("Maximum items to load per YouTube, TikTok, Instagram, or Facebook profile or playlist"),
                self.profile_item_limit,
                icon_name="queue",
            ),
            SettingsCard(tr("Automatic Retries"), tr("Reconnection retry attempts upon transient network failure"), self.retries, icon_name="refresh"),
            SettingsCard(
                tr("Auto-Resume on Reconnect"),
                tr("Automatically resume interrupted downloads when internet connectivity returns"),
                self.auto_resume_reconnect,
                icon_name="network",
            ),
            SettingsCard(
                tr("Post-Queue Action"),
                tr("Automatic action to perform when all active downloads in the queue finish"),
                self.post_queue_action,
                icon_name="check",
            ),
            SettingsCard(tr("Filename Template"), tr("Output pattern utilizing yt-dlp metadata tags"), self.filename_template, icon_name="file"),
            SettingsCard(tr("Conflict Resolution"), tr("Action when a file with identical filename already exists"), self.overwrite, icon_name="sliders"),
        ]
        return self._tab_container(cards)

    def _media_tab(self) -> QWidget:
        self.codec = self._combo(
            [
                ("Maximum Compatibility (H.264 / AAC)", "h264"),
                ("Balanced Performance & Quality", "best"),
                ("Next-Gen Efficient Codecs (AV1 / VP9)", "av1"),
            ]
        )
        self.hdr = self._combo(
            [("Automatic Selection", "auto"), ("Standard Dynamic Range (SDR)", "prefer_sdr"), ("High Dynamic Range (HDR)", "prefer_hdr")]
        )
        self.audio_format = self._combo(
            [
                ("Best Quality (Source Stream)", "best"),
                ("MP3 (Universal Audio)", "mp3"),
                ("M4A / AAC (Fast & Efficient)", "m4a"),
                ("Opus (Efficient Streaming)", "opus"),
                ("FLAC (Lossless Studio Audio)", "flac"),
                ("WAV (Uncompressed PCM)", "wav"),
            ]
        )
        self.audio_bitrate = self._combo(
            [("128 kbps (Standard)", "128"), ("192 kbps (High Quality)", "192"), ("320 kbps (Maximum)", "320")]
        )
        self.embed_metadata = ToggleSwitch()
        self.embed_thumbnail = ToggleSwitch()
        self.download_subtitles = ToggleSwitch()
        self.auto_captions = ToggleSwitch()
        self.embed_subtitles = ToggleSwitch()
        self.subtitle_languages = QLineEdit()
        self.subtitle_languages.setPlaceholderText("en, en-US, es, fr")

        cards = [
            SettingsCard(tr("Video Codec"), tr("Target compression codec for video streams"), self.codec, icon_name="video"),
            SettingsCard(tr("Dynamic Range"), tr("Selection between Standard Dynamic Range and HDR"), self.hdr, icon_name="video"),
            SettingsCard(tr("Audio Encoding"), tr("Preferred codec format for extracted audio streams"), self.audio_format, icon_name="music"),
            SettingsCard(tr("Audio Bitrate"), tr("Target quality bitrate ceiling for audio extraction"), self.audio_bitrate, icon_name="music"),
            SettingsCard(tr("Metadata Tags"), tr("Embed title, uploader, description, and chapter markers"), self.embed_metadata, icon_name="file"),
            SettingsCard(tr("Cover Artwork"), tr("Embed album art or video thumbnail into audio/video container"), self.embed_thumbnail, icon_name="file"),
            SettingsCard(tr("Subtitle Tracks"), tr("Extract and download subtitle files when available"), self.download_subtitles, icon_name="file"),
            SettingsCard(tr("Auto-Generated Captions"), tr("Include machine-generated captions if human subtitles are unavailable"), self.auto_captions, icon_name="file"),
            SettingsCard(tr("Embed Subtitles"), tr("Mux subtitle streams directly into MP4/MKV video container"), self.embed_subtitles, icon_name="video"),
            SettingsCard(tr("Language Priority"), tr("Comma-separated language priority list (e.g. en, es, fr)"), self.subtitle_languages, icon_name="sliders"),
        ]
        return self._tab_container(cards)

    def _network_tab(self) -> QWidget:
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 600)
        self.timeout.setSuffix(" s")
        self.retry_delay = QSpinBox()
        self.retry_delay.setRange(0, 300)
        self.retry_delay.setSuffix(" s")
        self.fragment_concurrency = QSpinBox()
        self.fragment_concurrency.setRange(1, 32)
        self.fragment_concurrency.setToolTip(
            "Parallel HLS/DASH fragment connections (8 recommended; higher values may cause rate limiting)."
        )
        self.rate_limit = QLineEdit()
        self.rate_limit.setPlaceholderText("Unlimited (e.g. 5M, 500K)")
        self.proxy = QLineEdit()
        self.proxy.setPlaceholderText("http://host:port or socks5://host:port")
        self.proxy.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.proxy.setToolTip(
            "Proxy credentials are stored locally in your user profile and redacted from all logs"
        )
        self.aria2 = ToggleSwitch()
        self.aria2.setToolTip(
            "Enables multi-connection downloading for supported direct HTTP files."
        )

        cards = [
            SettingsCard(tr("Connection Timeout"), tr("Maximum seconds to wait for network server response"), self.timeout, icon_name="network"),
            SettingsCard(tr("Reconnect Delay"), tr("Duration to pause between failed connection attempts"), self.retry_delay, icon_name="refresh"),
            SettingsCard(tr("Parallel Fragments"), tr("Concurrent thread connections for HLS/DASH stream chunks"), self.fragment_concurrency, icon_name="network"),
            SettingsCard(tr("Speed Throttling"), tr("Global download speed limit ceiling (e.g. 5M, 500K)"), self.rate_limit, icon_name="sliders"),
            SettingsCard(tr("Proxy Server"), tr("SOCKS5 or HTTP proxy URL for restricted geo-locations"), self.proxy, icon_name="lock"),
            SettingsCard(tr("Aria2 Acceleration"), tr("Accelerate direct multi-connection downloads with aria2c"), self.aria2, icon_name="intake"),
        ]
        return self._tab_container(cards)

    def _authentication_tab(self) -> QWidget:
        warning = QLabel(
            "Authentication is strictly used to access your authorized subscriptions and private feeds. "
            "Cookies remain local, encrypted in your OS user profile, and excluded from diagnostics."
        )
        warning.setWordWrap(True)
        warning.setProperty("state", "warning")

        self.cookie_status = QLabel("No cookie file loaded")
        self.cookie_status.setObjectName("Muted")
        self.check_cookie_live_btn = QPushButton(tr("Check Cookie Live"))
        self.check_cookie_live_btn.setIcon(get_sf_icon("check", size=14))
        self.check_cookie_live_btn.setIconSize(QSize(14, 14))
        self.check_cookie_live_btn.setToolTip(
            tr("Inspect imported cookies, Browser Extension vault, and Browser Profile to verify live sessions")
        )
        self.check_cookie_live_btn.clicked.connect(self.cookie_check_live_requested)
        import_button = QPushButton("Import cookies.txt…")
        import_button.setIcon(get_sf_icon("file", size=14))
        import_button.setIconSize(QSize(14, 14))
        import_button.clicked.connect(self._choose_cookie_file)
        remove_button = QPushButton("Clear Cookies")
        remove_button.setIcon(get_sf_icon("clear", size=14))
        remove_button.setIconSize(QSize(14, 14))
        remove_button.setProperty("role", "danger")
        remove_button.clicked.connect(self.cookie_remove_requested)
        cookie_buttons = QWidget()
        cookie_row = QHBoxLayout(cookie_buttons)
        cookie_row.setContentsMargins(0, 0, 0, 0)
        cookie_row.addWidget(self.check_cookie_live_btn)
        cookie_row.addWidget(import_button)
        cookie_row.addWidget(remove_button)

        self.browser_cookies = self._combo(
            [
                ("Do not import browser cookies", ""),
                ("Brave Browser", "brave"),
                ("Google Chrome", "chrome"),
                ("Microsoft Edge", "edge"),
                ("Mozilla Firefox", "firefox"),
                ("Opera / Opera GX", "opera"),
                ("Vivaldi", "vivaldi"),
                ("Chromium", "chromium"),
                ("Naver Whale", "whale"),
            ]
        )

        test_row = QWidget()
        test_layout = QHBoxLayout(test_row)
        test_layout.setContentsMargins(0, 0, 0, 0)
        self.auth_test_url = QLineEdit()
        self.auth_test_url.setPlaceholderText("Enter a restricted media URL to test access…")
        test = QPushButton("Verify Access")
        test.setIcon(get_sf_icon("lock", size=14))
        test.setIconSize(QSize(14, 14))
        test.clicked.connect(
            lambda: self.authentication_test_requested.emit(self.auth_test_url.text().strip())
        )
        test_layout.addWidget(self.auth_test_url, 1)
        test_layout.addWidget(test)

        cards = [
            warning,
            SettingsCard(tr("Imported Cookies"), tr("Status of imported Netscape cookies.txt session file"), self.cookie_status, icon_name="file"),
            SettingsCard(tr("Manage Credentials"), tr("Import or remove session cookies"), cookie_buttons, icon_name="lock"),
            SettingsCard(tr("Browser Profile"), tr("Direct browser cookie extraction for authorized media sites"), self.browser_cookies, icon_name="network"),
            SettingsCard(tr("Verify Access"), tr("Test authentication against a protected media link"), test_row, icon_name="lock"),
        ]
        return self._tab_container(cards)

    def _advanced_tab(self) -> QWidget:
        self.ffmpeg_path = QLineEdit()
        self.ytdlp_path = QLineEdit()
        self.temp_directory = QLineEdit()
        self.extra_args = QTextEdit()
        self.extra_args.setMaximumHeight(70)
        self.extra_args.setPlaceholderText("One advanced CLI argument per line (e.g. --referer URL)")
        self.debug_logging = ToggleSwitch()
        self.auto_update_engine = ToggleSwitch()
        self.auto_update_engine.setToolTip(
            "Automatically check and hot-update yt-dlp and gallery-dl from PyPI on startup."
        )
        self.release_repo = QLineEdit()
        self.release_repo.setPlaceholderText("vaviseth016/mediaforge")
        self.release_repo.setToolTip(
            "Public GitHub repository (owner/repo) hosting MediaForge Releases installers for Check for App Updates."
        )
        tools = QWidget()
        tool_row = QHBoxLayout(tools)
        tool_row.setContentsMargins(0, 0, 0, 0)
        update = QPushButton("Update Engine")
        update.setIcon(get_sf_icon("refresh", size=14))
        update.setIconSize(QSize(14, 14))
        update.clicked.connect(self.check_ytdlp_update_requested)
        cache = QPushButton("Clear Cache")
        cache.setIcon(get_sf_icon("clear", size=14))
        cache.setIconSize(QSize(14, 14))
        cache.clicked.connect(self.clear_cache_requested)
        diagnostics = QPushButton("Export Diagnostics")
        diagnostics.setIcon(get_sf_icon("paste", size=14))
        diagnostics.setIconSize(QSize(14, 14))
        diagnostics.clicked.connect(self.export_diagnostics_requested)
        tool_row.addWidget(update)
        tool_row.addWidget(cache)
        tool_row.addWidget(diagnostics)

        cards = [
            SettingsCard(tr("FFmpeg Binary"), tr("Override system PATH with a custom FFmpeg binary"), self.ffmpeg_path, icon_name="sliders"),
            SettingsCard(
                tr("yt-dlp Binary"),
                tr("Optional external yt-dlp path for diagnostics (downloads use the built-in hot-swappable engine)"),
                self.ytdlp_path,
                icon_name="sliders",
            ),
            SettingsCard(tr("Temporary Directory"), tr("Working storage directory for downloading partial video chunks"), self.temp_directory, icon_name="folder"),
            SettingsCard(tr("Custom Engine Arguments"), tr("Additional CLI arguments passed directly to yt-dlp"), self.extra_args, icon_name="sliders"),
            SettingsCard(tr("Auto-Update Extraction Engine"), tr("Automatically hot-update yt-dlp and gallery-dl from PyPI on startup"), self.auto_update_engine, icon_name="refresh"),
            SettingsCard(tr("App Update Repository"), tr("GitHub Releases repository (owner/repo) used by Check for App Updates"), self.release_repo, icon_name="sites"),
            SettingsCard(tr("Diagnostic Logging"), tr("Write detailed technical diagnostics to local log file"), self.debug_logging, icon_name="file"),
            SettingsCard(tr("Maintenance Utilities"), tr("Update core binaries, purge cache, or export diagnostic logs"), tools, icon_name="refresh"),
        ]
        return self._tab_container(cards)

    def load_settings(self, settings: object) -> None:
        raw_theme = str(_value(settings, "theme", "system")).lower().strip()
        if raw_theme in ("windows_light", "fluent_light"):
            raw_theme = "light"
        elif raw_theme in ("windows_dark", "fluent_dark"):
            raw_theme = "dark"
        elif raw_theme not in ("system", "light", "dark"):
            raw_theme = "system"
        self._set_combo(self.theme, raw_theme)
        self._set_combo(self.language, _value(settings, "language", "en"))
        self.clipboard.setChecked(bool(_value(settings, "clipboard_detection", False)))
        self.notifications.setChecked(bool(_value(settings, "notifications_enabled", True)))
        self.remember_window.setChecked(bool(_value(settings, "remember_window_position", True)))
        self.close_to_tray.setChecked(bool(_value(settings, "close_to_tray", True)))
        self._set_combo(self.mini_widget_mode, _value(settings, "mini_widget_mode", "auto"))
        self.start_with_windows.setChecked(bool(_value(settings, "start_with_windows", False)))
        self.download_folder.setText(str(_value(settings, "download_directory", "")))
        self._set_combo(self.default_quality, _value(settings, "default_quality", "best"))
        self._set_combo(self.default_container, _value(settings, "default_container", "source"))
        self.concurrency.setValue(int(_value(settings, "concurrent_downloads", 2)))
        raw_limit = int(_value(settings, "profile_item_limit", 300))
        if self.profile_item_limit.findData(str(raw_limit)) < 0 and raw_limit > 0:
            self.profile_item_limit.addItem(f"{raw_limit:,} items", str(raw_limit))
        self._set_combo(self.profile_item_limit, str(raw_limit))
        self.retries.setValue(int(_value(settings, "retries", 3)))
        self.filename_template.setText(str(_value(settings, "filename_template", "")))
        self._set_combo(self.overwrite, _value(settings, "overwrite_behavior", "rename"))
        self.confirm_downloads.setChecked(bool(_value(settings, "confirm_downloads", True)))
        self.confirm_delete.setChecked(bool(_value(settings, "confirm_delete", True)))
        self.category_routing.setChecked(bool(_value(settings, "category_routing_enabled", True)))
        self.auto_resume_reconnect.setChecked(bool(_value(settings, "auto_resume_on_reconnect", True)))
        self._set_combo(self.post_queue_action, _value(settings, "post_queue_action", "none"))
        codecs = _value(settings, "preferred_video_codecs", "best")
        if isinstance(codecs, (list, tuple)):
            codecs = codecs[0] if codecs else "best"
        self._set_combo(self.codec, codecs)
        self._set_combo(self.hdr, _value(settings, "hdr_preference", "auto"))
        self._set_combo(self.audio_format, _value(settings, "preferred_audio_format", "best"))
        self._set_combo(self.audio_bitrate, str(_value(settings, "audio_bitrate", 192)))
        self.embed_metadata.setChecked(bool(_value(settings, "embed_metadata", True)))
        self.embed_thumbnail.setChecked(bool(_value(settings, "embed_thumbnail", True)))
        self.download_subtitles.setChecked(bool(_value(settings, "download_subtitles", False)))
        self.auto_captions.setChecked(bool(_value(settings, "download_auto_captions", False)))
        self.embed_subtitles.setChecked(bool(_value(settings, "embed_subtitles", False)))
        languages = _value(settings, "subtitle_languages", ["en"])
        self.subtitle_languages.setText(
            ", ".join(languages) if isinstance(languages, (list, tuple)) else str(languages)
        )
        self.timeout.setValue(int(_value(settings, "network_timeout_seconds", 30)))
        self.retry_delay.setValue(int(float(_value(settings, "retry_delay_seconds", 2))))
        self.fragment_concurrency.setValue(int(_value(settings, "fragment_concurrency", 8)))
        self.rate_limit.setText(str(_value(settings, "rate_limit", "") or ""))
        self.proxy.setText(str(_value(settings, "proxy_url", "") or ""))
        self.aria2.setChecked(bool(_value(settings, "aria2_enabled", False)))
        cookie_path = str(_value(settings, "cookies_file", "") or "")
        self.cookie_status.setText(
            Path(cookie_path).name if cookie_path else tr("No imported cookie file")
        )
        self._set_combo(self.browser_cookies, _value(settings, "browser_cookies", ""))
        self.ffmpeg_path.setText(str(_value(settings, "ffmpeg_path", "") or ""))
        self.ytdlp_path.setText(str(_value(settings, "ytdlp_path", "") or ""))
        self.temp_directory.setText(str(_value(settings, "temp_directory", "") or ""))
        args = _value(settings, "extra_ytdlp_args", [])
        self.extra_args.setPlainText(
            "\n".join(args) if isinstance(args, (list, tuple)) else str(args)
        )
        self.debug_logging.setChecked(bool(_value(settings, "debug_logging", False)))
        self.auto_update_engine.setChecked(bool(_value(settings, "auto_update_engine", True)))
        self.release_repo.setText(str(_value(settings, "release_repo", "") or ""))

    @staticmethod
    def _set_combo(combo: QComboBox, value: object) -> None:
        index = combo.findData(str(value))
        combo.setCurrentIndex(index if index >= 0 else 0)

    def values(self) -> dict[str, Any]:
        return {
            "theme": self.theme.currentData(),
            "language": self.language.currentData(),
            "clipboard_detection": self.clipboard.isChecked(),
            "notifications_enabled": self.notifications.isChecked(),
            "remember_window_position": self.remember_window.isChecked(),
            "close_to_tray": self.close_to_tray.isChecked(),
            "mini_widget_mode": self.mini_widget_mode.currentData() or "auto",
            "start_with_windows": self.start_with_windows.isChecked(),
            "download_directory": self.download_folder.text().strip(),
            "default_quality": self.default_quality.currentData(),
            "default_container": self.default_container.currentData(),
            "concurrent_downloads": self.concurrency.value(),
            "profile_item_limit": (
                int(self.profile_item_limit.currentData())
                if self.profile_item_limit.currentData() not in (None, "")
                else 300
            ),
            "retries": self.retries.value(),
            "filename_template": self.filename_template.text().strip(),
            "overwrite_behavior": self.overwrite.currentData(),
            "confirm_downloads": self.confirm_downloads.isChecked(),
            "confirm_delete": self.confirm_delete.isChecked(),
            "category_routing_enabled": self.category_routing.isChecked(),
            "auto_resume_on_reconnect": self.auto_resume_reconnect.isChecked(),
            "post_queue_action": self.post_queue_action.currentData() or "none",
            "preferred_video_codecs": [self.codec.currentData()],
            "hdr_preference": self.hdr.currentData(),
            "preferred_audio_format": self.audio_format.currentData() or "best",
            "audio_bitrate": int(self.audio_bitrate.currentData() or 192),
            "embed_metadata": self.embed_metadata.isChecked(),
            "embed_thumbnail": self.embed_thumbnail.isChecked(),
            "download_subtitles": self.download_subtitles.isChecked(),
            "download_auto_captions": self.auto_captions.isChecked(),
            "embed_subtitles": self.embed_subtitles.isChecked(),
            "subtitle_languages": [
                item.strip() for item in self.subtitle_languages.text().split(",") if item.strip()
            ],
            "network_timeout_seconds": self.timeout.value(),
            "retry_delay_seconds": self.retry_delay.value(),
            "fragment_concurrency": self.fragment_concurrency.value(),
            "rate_limit": self.rate_limit.text().strip() or None,
            "proxy_url": self.proxy.text().strip() or None,
            "aria2_enabled": self.aria2.isChecked(),
            "browser_cookies": self.browser_cookies.currentData() or None,
            "ffmpeg_path": self.ffmpeg_path.text().strip() or None,
            "ytdlp_path": self.ytdlp_path.text().strip() or None,
            "temp_directory": self.temp_directory.text().strip() or None,
            "extra_ytdlp_args": [
                line.strip() for line in self.extra_args.toPlainText().splitlines() if line.strip()
            ],
            "debug_logging": self.debug_logging.isChecked(),
            "auto_update_engine": self.auto_update_engine.isChecked(),
            "release_repo": self.release_repo.text().strip() or None,
        }

    def show_saved(self, message: str = "") -> None:
        message = message or tr("Settings saved")
        self.saved_notice.setText(message)
        self.saved_notice.setVisible(True)

    def set_cookie_status(self, status: str, *, is_live: bool | None = None) -> None:
        self.cookie_status.setText(status)
        if is_live is True:
            self.cookie_status.setProperty("role", "status-success")
        elif is_live is False:
            self.cookie_status.setProperty("role", "status-danger")
        else:
            self.cookie_status.setProperty("role", "")
        self.cookie_status.style().unpolish(self.cookie_status)
        self.cookie_status.style().polish(self.cookie_status)

    def _save(self) -> None:
        folder = self.download_folder.text().strip()
        if not folder:
            QMessageBox.warning(
                self, tr("Download folder required"), tr("Choose a default download folder.")
            )
            return
        self.save_requested.emit(self.values())

    def _choose_download_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, tr("Choose download folder"), self.download_folder.text()
        )
        if path:
            self.download_folder.setText(path)

    def _choose_cookie_file(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Import Netscape cookies", "", "Netscape cookies (*.txt);;All files (*)"
        )
        if path:
            self.cookie_import_requested.emit(path)

    @staticmethod
    def _accent_icon_color() -> str:
        """Return icon_on_accent token for the currently resolved theme.

        Safe to call during widget construction — returns a sensible default
        if apply_theme() has not yet been called.
        """
        try:
            from mediaforge.ui.theme import LIGHT, get_resolved_colors
            return get_resolved_colors().icon_on_accent
        except Exception:
            from mediaforge.ui.theme import LIGHT
            return LIGHT.icon_on_accent

    _TAB_ICONS: tuple[str, ...] = ("settings", "intake", "video", "network", "lock", "sliders")

    def _update_tab_icons(self, current_index: int = -1) -> None:
        if current_index < 0:
            current_index = self.tabs.currentIndex()
        for idx, icon_key in enumerate(self._TAB_ICONS):
            if idx < self.tabs.count():
                is_active = (idx == current_index)
                self.tabs.setTabIcon(idx, get_sf_icon(icon_key, size=14, on_accent=is_active))

    def refresh_icons(self) -> None:
        """Update tab and action icons to match current theme."""
        if hasattr(self, "_save_btn"):
            self._save_btn.setIcon(get_sf_icon("check", on_accent=True, size=14))
        self._update_tab_icons()

    def _open_extension_folder(self) -> None:
        candidates = [
            Path(sys.executable).parent / "browser_extension",
            Path(sys.executable).parent / "_internal" / "browser_extension",
            Path(__file__).resolve().parents[4] / "browser_extension",
            Path.cwd() / "browser_extension",
        ]
        folder = next((p for p in candidates if p.is_dir()), candidates[0]).resolve()
        try:
            from PySide6.QtGui import QGuiApplication

            clipboard = QGuiApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(str(folder))
        except Exception:
            pass
        open_directory(folder)

    def _open_extension_guide(self) -> None:
        candidates = [
            Path(sys.executable).parent / "browser_extension",
            Path(sys.executable).parent / "_internal" / "browser_extension",
            Path(__file__).resolve().parents[4] / "browser_extension",
            Path.cwd() / "browser_extension",
        ]
        folder = next((p for p in candidates if p.is_dir()), candidates[0]).resolve()
        try:
            from PySide6.QtGui import QGuiApplication

            clipboard = QGuiApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(str(folder))
        except Exception:
            pass

        msg = (
            f"Extension Folder Path (Copied to Clipboard!):\n{folder}\n\n"
            "1. Open your browser's Extensions page:\n"
            "   • Brave Browser:   brave://extensions\n"
            "   • Google Chrome:   chrome://extensions\n"
            "   • Microsoft Edge:  edge://extensions\n"
            "   • Opera / GX:      opera://extensions\n"
            "   • Vivaldi:         vivaldi://extensions\n"
            "   • Firefox:         about:debugging#/runtime/this-firefox\n\n"
            "2. Turn ON 'Developer mode' (top-right corner).\n"
            "3. Click 'Load unpacked' and paste/select the folder path above!"
        )
        QMessageBox.information(self, tr("Browser Extension Setup Guide"), msg)

    def set_bridge_status(self, text: str, running: bool = True) -> None:
        if hasattr(self, "ext_status_badge"):
            self.ext_status_badge.setText(text)
            self.ext_status_badge.setProperty("role", "status-success" if running else "status-danger")
            self.ext_status_badge.style().unpolish(self.ext_status_badge)
            self.ext_status_badge.style().polish(self.ext_status_badge)
