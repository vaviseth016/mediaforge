"""Qt-facing application controller and background execution policy."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from mediaforge.core.autostart import set_autostart_enabled
from mediaforge.core.config import Settings, SettingsStore
from mediaforge.core.diagnostics import (
    EnvironmentDiagnostics,
    collect_environment_diagnostics,
    format_environment_report,
)
from mediaforge.core.logging import export_sanitized_logs, iter_log_files
from mediaforge.core.paths import AppPaths
from mediaforge.database.database import Database
from mediaforge.downloader.analyzer import YtdlpAnalyzer
from mediaforge.downloader.cookies import (
    CookieConfig,
    CookieHealthReport,
    cookie_file_has_domain,
    inspect_cookie_health,
    merge_netscape_cookies,
    restrict_cookie_file_permissions,
    save_protected_cookie_vault,
    validate_cookie_file,
)
from mediaforge.downloader.engine import YtdlpDownloadEngine
from mediaforge.downloader.errors import ErrorCategory, ErrorDetails, categorize_exception
from mediaforge.downloader.content_types import is_generic_file
from mediaforge.downloader.direct_downloader import (
    DirectFileDownloader,
    is_direct_file_candidate,
)
from mediaforge.downloader.gallery_dl_backend import (
    GalleryDlDownloadEngine,
    is_gallery_dl_candidate,
    is_tiktok_short_url,
    resolve_tiktok_short_url,
    _is_direct_cdn_media_url,
    _parse_facebook_profile_url,
    _parse_instagram_profile_url,
)
from mediaforge.downloader.torrent_downloader import is_torrent_candidate
from mediaforge.downloader.jobs import DownloadJob, InvalidStateTransition
from mediaforge.downloader.models import (
    AnalysisOptions,
    AudioFormat,
    CodecPreference,
    DownloadMode,
    DownloadOptions,
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    DynamicRangePreference,
    JobState,
    MediaEntry,
    MediaMetadata,
    MediaType,
    MetadataOptions,
    OverwritePolicy,
    QualityPreset,
    ResultStatus,
    SubtitleOptions,
    VideoContainer,
    utc_now,
)
from mediaforge.downloader.paths import sanitize_filename
from mediaforge.downloader.progress import CancellationToken, ProgressEvent
from mediaforge.downloader.queue import DownloadQueue, QueueEvent
from mediaforge.downloader.urls import extract_url_candidates, validate_media_url
from mediaforge.services.system import delete_local_path, open_directory, open_file
from mediaforge.services.thumbnails import ThumbnailCache
from mediaforge.services.browser_bridge import BrowserBridgeServer
from mediaforge.services.clipboard_monitor import ClipboardMonitor
from mediaforge.services.app_updater import AppUpdateCheckResult, AppUpdateService
from mediaforge.services.engine_updater import (
    EngineUpdateReport,
    EngineUpdateService,
    activate_hot_swapped_engines,
)
from mediaforge.services.automation import (
    CategoryRouter,
    NetworkConnectivityMonitor,
    QueueScheduler,
)
from mediaforge import APP_DISPLAY_NAME
from mediaforge.ui.dialogs import BatchReviewDialog, ConfirmDeleteDialog, JobDetailsDialog
from mediaforge.ui.i18n import tr
from mediaforge.ui.main_window import MainWindow
from mediaforge.ui.theme import apply_theme

_GENERIC_BROWSER_TITLES: frozenset[str] = frozenset(
    {
        "download",
        "downloads",
        "video",
        "untitled",
        "playlist",
        "master",
        "index",
        "stream",
        "manifest",
        "third-party download services",
    }
)

_STRIPPABLE_MEDIA_EXTS: tuple[str, ...] = (
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".flv",
    ".avi",
    ".ts",
    ".m4v",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".wav",
    ".opus",
    ".ogg",
)


def _apply_clean_browser_output_template(
    payload_copy: dict[str, Any], raw_title: str | None
) -> None:
    """Set a clean ``output_template`` from *raw_title* unless already set or generic."""
    if payload_copy.get("output_template") or not raw_title:
        return
    stem = str(raw_title).strip()
    if len(stem) < 2:
        return
    lower = stem.lower()
    if lower.startswith(("http://", "https://")) or lower in _GENERIC_BROWSER_TITLES:
        return
    if "third-party download" in lower:
        return
    for media_ext in _STRIPPABLE_MEDIA_EXTS:
        if lower.endswith(media_ext) and len(stem) > len(media_ext):
            stem = stem[: -len(media_ext)].rstrip()
            break
    if not stem or len(stem) < 2 or stem.lower() in _GENERIC_BROWSER_TITLES:
        return
    safe_stem = sanitize_filename(stem, fallback="download").replace("%", "%%")
    payload_copy["output_template"] = f"{safe_stem}.%(ext)s"


class _UiBridge(QObject):
    analysis_ready = Signal(object)
    analysis_failed = Signal(str, str)
    thumbnail_ready = Signal(bytes)
    queue_changed = Signal()
    history_changed = Signal()
    extractors_ready = Signal(object)
    diagnostics_ready = Signal(object)
    background_error = Signal(str, str)
    profile_tabs_ready = Signal(object)
    profile_tabs_failed = Signal(object)
    engine_update_finished = Signal(object)
    app_update_check_finished = Signal(object)
    app_update_install_finished = Signal(object)
    notification_requested = Signal(str, str, bool)
    post_queue_action_requested = Signal(str)
    cookie_health_changed = Signal()


class _ProgressPublicationThrottle:
    """Limit expensive database snapshots and full queue-model refreshes."""

    def __init__(self, ui_interval: float = 0.1, persist_interval: float = 0.75) -> None:
        self._ui_interval = ui_interval
        self._persist_interval = persist_interval
        self._lock = threading.Lock()
        self._updates: dict[UUID, tuple[float, float, tuple[str | None, DownloadStage]]] = {}

    def decisions(
        self, job_id: UUID, event: ProgressEvent, *, now: float | None = None
    ) -> tuple[bool, bool]:
        current = time.monotonic() if now is None else now
        marker = (event.item_id, event.stage)
        with self._lock:
            previous = self._updates.get(job_id)
            phase_changed = previous is None or previous[2] != marker
            force = phase_changed or event.stage in {
                DownloadStage.COMPLETED,
                DownloadStage.FAILED,
                DownloadStage.CANCELLED,
            }
            previous_ui, previous_persist, _ = previous or (0.0, 0.0, marker)
            publish_ui = force or current - previous_ui >= self._ui_interval
            persist = force or current - previous_persist >= self._persist_interval
            self._updates[job_id] = (
                current if publish_ui else previous_ui,
                current if persist else previous_persist,
                marker,
            )
        return publish_ui, persist

    def discard(self, job_id: UUID) -> None:
        with self._lock:
            self._updates.pop(job_id, None)


class ApplicationController(QObject):
    """Coordinates UI, local persistence, yt-dlp adapters, and worker threads."""

    def __init__(
        self,
        app: QApplication,
        window: MainWindow,
        paths: AppPaths,
        settings_store: SettingsStore,
        settings: Settings,
        database: Database,
        log_file: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.app = app
        self.window = window
        self.paths = paths
        self.settings_store = settings_store
        self.settings = settings
        self.database = database
        self.log_file = log_file
        self.logger = logging.getLogger("mediaforge.controller")
        activate_hot_swapped_engines(paths.engine_packages_dir)
        self.bridge = _UiBridge(self)
        self.analyzer = YtdlpAnalyzer(logger=self.logger)
        self.thumbnail_cache = ThumbnailCache(paths.thumbnail_cache_dir)
        self.engine = YtdlpDownloadEngine(archive=cast(Any, database), logger=self.logger)
        self.gallery_engine = GalleryDlDownloadEngine(logger=self.logger)
        self.direct_file_engine = DirectFileDownloader(logger_instance=self.logger)
        self.engine_updater = EngineUpdateService(
            engine_packages_dir=paths.engine_packages_dir, logger_instance=self.logger
        )
        self.app_updater = AppUpdateService(
            release_repo=getattr(settings, "release_repo", None),
            updates_dir=paths.updates_dir,
            logger_instance=self.logger,
        )
        self.network_monitor = NetworkConnectivityMonitor(self)
        self.network_monitor.connectivity_restored.connect(self._handle_network_restored)
        self.queue_scheduler = QueueScheduler(self)
        self.queue_scheduler.scheduled_start_triggered.connect(self.resume_all)
        self.queue_scheduler.scheduled_stop_triggered.connect(self.pause_all)
        self.queue_scheduler.configure(
            enabled=getattr(settings, "schedule_enabled", False),
            start_time=getattr(settings, "schedule_start_time", None),
            stop_time=getattr(settings, "schedule_stop_time", None),
        )
        self.queue = DownloadQueue(
            event_callback=cast(Any, self._queue_event),
            snapshot_callback=cast(Any, self._persist_snapshot),
            delete_snapshot_callback=self._delete_snapshot,
        )
        self._tokens: dict[UUID, CancellationToken] = {}
        self._tokens_lock = threading.Lock()
        self._progress_throttle = _ProgressPublicationThrottle()
        self._stop = threading.Event()
        self._analysis_generation = 0
        self._analysis_lock = threading.Lock()
        self._pending_collection_options: dict[str, Any] | None = None
        self._profile_tabs_by_url: dict[str, MediaMetadata] = {}
        self._profile_entry_sources: dict[int, str] = {}
        self._profile_generation = 0
        self._diagnostics: EnvironmentDiagnostics | None = None
        self._max_concurrent_downloads = max(1, int(settings.concurrent_downloads))
        self._worker_threads: list[tuple[int, threading.Thread]] = []
        self._confirm_bypass_until: float = 0.0
        self._apply_debug_logging(bool(getattr(settings, "debug_logging", False)))
        self._wire_ui()
        self._restore_queue()
        self._refresh_all_views()
        self._sync_download_workers(self._max_concurrent_downloads)
        self.browser_bridge = BrowserBridgeServer(self)
        self.browser_bridge.download_requested.connect(
            self._handle_browser_download, Qt.ConnectionType.QueuedConnection
        )
        self.browser_bridge.server_started.connect(self._on_bridge_started)
        self.browser_bridge.server_stopped.connect(self._on_bridge_stopped)
        bridge_started = self.browser_bridge.start()
        if not bridge_started:
            self._on_bridge_stopped()
        self.clipboard_monitor = ClipboardMonitor(
            self, enabled=bool(getattr(settings, "clipboard_detection", False))
        )
        self.clipboard_monitor.url_detected.connect(self._handle_clipboard_url)

        # Setup System Tray Manager (runs in background like IDM)
        from mediaforge.ui.mini_widget import MiniProgressWidget
        from mediaforge.ui.tray import SystemTrayManager

        app_icon = self.window.windowIcon()
        self.tray_manager = SystemTrayManager(app_icon, self.window, parent=self)
        self.window._tray_manager = self.tray_manager
        self.window._tray_active = self.tray_manager.is_available
        self.tray_manager.pause_all_requested.connect(self.pause_all)
        self.tray_manager.resume_all_requested.connect(self.resume_all)
        self.tray_manager.quit_requested.connect(self.quit_application)

        # Setup single lightweight Mini Floating Progress Widget (2026 Fluent Pill <-> Drawer)
        saved_mini_pos = (
            (int(settings.mini_widget_x), int(settings.mini_widget_y))
            if settings.mini_widget_x is not None and settings.mini_widget_y is not None
            else None
        )
        mini_mode = (
            "off"
            if os.environ.get("MEDIAFORGE_SMOKE_TEST") == "1"
            else str(getattr(settings, "mini_widget_mode", "auto") or "auto")
        )
        self.mini_widget = MiniProgressWidget(
            mode=mini_mode,
            saved_position=saved_mini_pos,
        )
        self.mini_widget.pause_job_requested.connect(self.pause_job)
        self.mini_widget.resume_job_requested.connect(self.resume_job)
        self.mini_widget.cancel_job_requested.connect(self.cancel_job)
        self.mini_widget.retry_job_requested.connect(self.retry_job)
        self.mini_widget.pause_all_requested.connect(self.pause_all)
        self.mini_widget.resume_all_requested.connect(self.resume_all)
        self.mini_widget.retry_failed_requested.connect(self.retry_failed_jobs)
        self.mini_widget.open_file_requested.connect(self._handle_mini_open_file)
        self.mini_widget.open_folder_requested.connect(self._handle_mini_open_folder)
        self.mini_widget.open_main_window_requested.connect(self._handle_mini_open_main_window)
        self.mini_widget.urls_dropped.connect(self._handle_mini_urls_dropped)
        self.mini_widget.position_changed.connect(self._handle_mini_position_changed)
        if hasattr(self.window, "visibility_changed"):
            self.window.visibility_changed.connect(self.mini_widget.set_main_window_visible)
        self.tray_manager.mini_widget_toggle_requested.connect(
            self.mini_widget.toggle_manual_visibility
        )
        self.mini_widget.set_main_window_visible(
            self.window.isVisible() and not self.window.isMinimized()
        )
        self.mini_widget.update_jobs([_queue_snapshot(job) for job in self.queue.list_jobs()])

        # Live Windows 11 system theme listener (reacts instantly when user toggles Light/Dark in Windows Settings)
        try:
            hints = self.app.styleHints()
            if hasattr(hints, "colorSchemeChanged"):
                hints.colorSchemeChanged.connect(self._handle_system_color_scheme_changed)
        except Exception:
            pass

        # Let the first window paint before loading every extractor and probing tools.
        if not os.environ.get("MEDIAFORGE_SMOKE_TEST"):
            QTimer.singleShot(1800, self._prewarm_confirm_dialog)
        QTimer.singleShot(900, self.refresh_extractors)
        QTimer.singleShot(1400, self.refresh_diagnostics)
        if getattr(settings, "auto_update_engine", False) and not os.environ.get("MEDIAFORGE_SMOKE_TEST"):
            QTimer.singleShot(8000, self._maybe_auto_update_engines)

    def _prewarm_confirm_dialog(self) -> None:
        """Pre-warm DownloadConfirmDialog QSS/DirectWrite layout & icon cache off the click path.

        Constructing the very first themed DownloadConfirmDialog warms Qt6's global stylesheet
        selector and font-fallback caches (~2.5-3.5s cold vs ~20ms warm). Doing this once in
        the background after startup makes the very first YouTube Download click instant.
        """
        if self._stop.is_set():
            return
        try:
            from mediaforge.ui.dialogs import DownloadConfirmDialog

            warm = DownloadConfirmDialog(
                url="https://www.youtube.com/watch?v=prewarm",
                filename="Prewarm វីដេអូ.mp4",
                default_directory=Path(self.settings.download_directory),
                filesize=1,
                parent=None,
                category_routing_enabled=False,
            )
            warm.deleteLater()
        except Exception as exc:
            self.logger.debug("Confirm dialog prewarm skipped: %s", exc)

    def _apply_debug_logging(self, enabled: bool) -> None:
        level = logging.DEBUG if enabled else logging.INFO
        mf_logger = logging.getLogger("mediaforge")
        mf_logger.setLevel(level)
        for handler in mf_logger.handlers:
            handler.setLevel(level)

    @Slot(int)
    def _on_bridge_started(self, port: int) -> None:
        if hasattr(self.window, "settings_page") and hasattr(
            self.window.settings_page, "set_bridge_status"
        ):
            self.window.settings_page.set_bridge_status(f"● Active (Port {port})", running=True)

    @Slot()
    def _on_bridge_stopped(self) -> None:
        if hasattr(self.window, "settings_page") and hasattr(
            self.window.settings_page, "set_bridge_status"
        ):
            self.window.settings_page.set_bridge_status("● Offline", running=False)

    def _maybe_auto_update_engines(self) -> None:
        """Quietly check & apply extraction engine updates on startup when enabled."""
        if self._stop.is_set() or not getattr(self.settings, "auto_update_engine", False):
            return
        if self._has_active_downloads():
            return

        def run() -> None:
            try:
                report = self.engine_updater.update_engines()
                if report.updated_packages:
                    self.logger.info("Auto-updated extraction engines: %s", report.message)
                    self.bridge.extractors_ready.emit(
                        [
                            item.description
                            for item in self.analyzer.list_supported_extractors()
                            if item.working
                        ]
                    )
            except Exception as exc:
                self.logger.debug("Startup auto engine update skipped: %s", exc)

        threading.Thread(
            target=run, name="mediaforge-auto-engine-updater", daemon=True
        ).start()

    def _has_active_downloads(self) -> bool:
        return any(
            job.state in (JobState.DOWNLOADING, JobState.POST_PROCESSING, JobState.ANALYZING)
            for job in self.queue.list_jobs()
        )

    def _handle_system_color_scheme_changed(self, scheme: Qt.ColorScheme) -> None:
        """Dynamically adapt when Windows 11 switches between Dark and Light mode."""
        current = str(self.settings.theme).lower().strip()
        if current == "system":
            self.logger.info("System theme active — OS scheme changed: %s", scheme)
            apply_theme(self.app, "system")
            if hasattr(self.window, "refresh_icons"):
                self.window.refresh_icons()

    def _wire_ui(self) -> None:
        home = self.window.home_page
        home.analyze_requested.connect(self.analyze_text)
        home.quick_download_requested.connect(self.quick_download)
        home.download_requested.connect(self.handle_home_download)
        home.paste_requested.connect(self.paste_clipboard)
        home.supported_sites_requested.connect(lambda: self.window.show_page("sites"))
        self.window.collection_page.back_requested.connect(self._leave_collection)
        self.window.collection_page.download_requested.connect(self.handle_collection_download)

        queue = self.window.queue_page
        queue.pause_requested.connect(self.pause_job)
        queue.resume_requested.connect(self.resume_job)
        queue.pause_all_requested.connect(self.pause_all)
        queue.resume_all_requested.connect(self.resume_all)
        queue.cancel_requested.connect(self.cancel_job)
        queue.retry_requested.connect(self.retry_job)
        queue.remove_requested.connect(self.remove_job)
        queue.remove_batch_requested.connect(self.remove_jobs)
        queue.open_file_requested.connect(self.open_job_file)
        queue.open_folder_requested.connect(self.open_job_folder)
        queue.copy_url_requested.connect(self.copy_text)
        queue.details_requested.connect(self.show_job_details)
        queue.clear_completed_requested.connect(self.clear_completed)

        history = self.window.history_page
        history.refresh_requested.connect(self.refresh_history)
        history.redownload_requested.connect(self.redownload_history)
        history.open_file_requested.connect(self.open_history_file)
        history.open_folder_requested.connect(self.open_history_folder)
        history.copy_url_requested.connect(self.copy_text)
        history.remove_requested.connect(self.remove_history)
        history.remove_batch_requested.connect(self.remove_history_records)
        history.clear_requested.connect(self.clear_history)
        history.delete_file_requested.connect(self.delete_history_file)
        history.delete_files_batch_requested.connect(
            lambda recs: self.remove_history_records(recs, default_delete_files=True)
        )
        history.details_requested.connect(self.show_job_details)

        sources = self.window.sources_page
        sources.add_requested.connect(self.add_source)
        sources.remove_requested.connect(self.remove_source)
        sources.refresh_requested.connect(self.refresh_source)

        settings = self.window.settings_page
        settings.save_requested.connect(self.save_settings)
        settings.theme_preview_requested.connect(lambda value: apply_theme(self.app, value))
        settings.cookie_import_requested.connect(self.import_cookie_file)
        settings.cookie_remove_requested.connect(self.remove_cookie_file)
        settings.cookie_check_live_requested.connect(self.check_cookie_live)
        settings.authentication_test_requested.connect(self.test_authentication)
        settings.clear_cache_requested.connect(self.clear_thumbnail_cache)
        settings.export_diagnostics_requested.connect(self.export_diagnostics)
        settings.check_ytdlp_update_requested.connect(self.show_ytdlp_version)

        self.window.sites_page.refresh_requested.connect(self.refresh_extractors)
        self.window.about_page.open_logs_requested.connect(
            lambda: open_directory(self.paths.log_dir)
        )
        self.window.about_page.copy_diagnostics_requested.connect(self.copy_diagnostics)
        self.window.about_page.check_app_update_requested.connect(self.check_for_app_updates)
        self.window.about_page.update_engine_requested.connect(self.show_ytdlp_version)
        self.window.closing.connect(self.shutdown)

        self.bridge.analysis_ready.connect(self._analysis_ready)
        self.bridge.analysis_failed.connect(self._analysis_failed)
        self.bridge.thumbnail_ready.connect(self.window.home_page.set_thumbnail_data)
        self.bridge.queue_changed.connect(self.refresh_queue)
        self.bridge.history_changed.connect(self.refresh_history)
        self.bridge.extractors_ready.connect(self.window.sites_page.set_extractors)
        self.bridge.diagnostics_ready.connect(self._diagnostics_ready)
        self.bridge.background_error.connect(self._show_background_error)
        self.bridge.profile_tabs_ready.connect(self._profile_tabs_ready)
        self.bridge.profile_tabs_failed.connect(self._profile_tabs_failed)
        self.bridge.engine_update_finished.connect(self._on_engine_update_finished)
        self.bridge.app_update_check_finished.connect(self._on_app_update_check_finished)
        self.bridge.app_update_install_finished.connect(self._on_app_update_install_finished)
        self.bridge.notification_requested.connect(self.notify)
        self.bridge.post_queue_action_requested.connect(self._execute_post_queue_action)
        self.bridge.cookie_health_changed.connect(self._refresh_cookie_health_badge)

    def _reconcile_terminal_jobs_with_history(self) -> None:
        if not hasattr(self.database, "list_jobs") or not hasattr(self.database, "list_history"):
            return
        try:
            completed_history = self.database.list_history(status="COMPLETED", limit=500)
            completed_by_url: dict[str, dict[str, Any]] = {}
            completed_by_title: dict[str, dict[str, Any]] = {}
            for h in completed_history:
                u = str(h.get("source_url") or "").strip()
                t = str(h.get("title") or "").strip().casefold()
                if u and u not in completed_by_url:
                    completed_by_url[u] = dict(h)
                if t and t not in completed_by_title:
                    completed_by_title[t] = dict(h)

            completed_jobs = self.database.list_jobs(states=("COMPLETED",))
            existing_completed_urls = {
                str(r.get("source_url") or "").strip()
                for r in completed_jobs
                if r.get("source_url")
            }
            failed_rows = self.database.list_jobs(states=("FAILED", "CANCELLED"))
            seen_failed_urls: set[str] = set()
            for row in reversed(failed_rows):
                rid = str(row.get("job_id") or row.get("id") or "")
                if not rid:
                    continue
                req_map = row.get("request") if isinstance(row.get("request"), Mapping) else {}
                r_url = str(
                    row.get("source_url") or row.get("url") or req_map.get("url") or ""
                ).strip()
                r_title = str(
                    row.get("title") or req_map.get("display_title") or ""
                ).strip()
                matched_hist = completed_by_url.get(r_url) or (
                    completed_by_title.get(r_title.casefold()) if r_title else None
                )
                if (
                    matched_hist is None
                    and r_title
                    and len(r_title) >= 8
                    and r_title.lower() not in {"video", "for you", "untitled", "none"}
                ):
                    norm_title = (
                        r_title.replace("|", "_")
                        .replace("｜", "_")
                        .replace("/", "_")
                        .replace(":", "_")
                        .strip()
                        .casefold()
                    )
                    base_dir = Path(
                        str(
                            row.get("destination_path")
                            or getattr(self.settings, "download_directory", "")
                            or ""
                        )
                    )
                    for candidate_dir in (base_dir, base_dir / "Video", base_dir / "Audio"):
                        if not candidate_dir.is_dir():
                            continue
                        for fpath in candidate_dir.iterdir():
                            if not fpath.is_file() or fpath.suffix.lower() not in {
                                ".mp4",
                                ".mkv",
                                ".webm",
                                ".mp3",
                                ".m4a",
                                ".flac",
                                ".wav",
                            }:
                                continue
                            # Skip unmerged video/audio stream fragments like .f136.mp4
                            if ".f" in fpath.stem and fpath.stem.rsplit(".f", 1)[-1].isdigit():
                                continue
                            norm_stem = (
                                fpath.stem.replace("|", "_")
                                .replace("｜", "_")
                                .replace("/", "_")
                                .replace(":", "_")
                                .strip()
                                .casefold()
                            )
                            if norm_stem == norm_title or norm_stem.startswith(norm_title):
                                try:
                                    fsize = fpath.stat().st_size
                                except OSError:
                                    fsize = 0
                                if fsize > 0:
                                    matched_hist = {
                                        "output_path": str(fpath),
                                        "timestamp": row.get("updated_at") or row.get("created_at"),
                                        "size_bytes": fsize,
                                    }
                                    break
                        if matched_hist is not None:
                            break
                if matched_hist is not None:
                    if r_url in existing_completed_urls:
                        self.database.delete_job(rid)
                    else:
                        updated = dict(row)
                        updated["id"] = rid
                        updated["job_id"] = rid
                        updated["state"] = "COMPLETED"
                        updated["progress"] = 100.0
                        out_path = matched_hist.get("output_path")
                        ts = matched_hist.get("timestamp") or updated.get("updated_at")
                        size_b = int(matched_hist.get("size_bytes") or 0)
                        if size_b <= 0 and out_path:
                            with suppress(OSError):
                                size_b = Path(str(out_path)).stat().st_size
                        updated["output_path"] = out_path
                        updated["completed_at"] = ts
                        updated["finished_at"] = ts
                        updated["verified_size_bytes"] = size_b
                        updated["output_verified"] = True
                        updated["latest_progress"] = None
                        updated["error"] = None
                        updated["error_category"] = None
                        updated["error_message"] = None
                        updated["result"] = {
                            "request_id": str(req_map.get("request_id") or rid),
                            "source_url": r_url,
                            "status": "completed",
                            "started_at": str(updated.get("started_at") or updated.get("created_at") or ts),
                            "finished_at": str(ts),
                            "output_files": [str(out_path)] if out_path else [],
                            "bytes_downloaded": size_b,
                            "skipped_count": 0,
                            "error": None,
                            "warnings": [],
                        }
                        self.database.upsert_job(updated)
                        if r_url:
                            existing_completed_urls.add(r_url)
                        if r_url and r_url not in completed_by_url and hasattr(self.database, "add_history"):
                            with suppress(Exception):
                                self.database.add_history(
                                    {
                                        "job_id": rid,
                                        "title": r_title or r_url,
                                        "source_url": r_url,
                                        "platform": str(row.get("platform") or ""),
                                        "output_path": out_path,
                                        "timestamp": ts,
                                        "status": "COMPLETED",
                                        "size_bytes": size_b,
                                    }
                                )
                        if hasattr(self.database, "delete_history"):
                            for fh in self.database.list_history(status="FAILED", limit=200):
                                if (
                                    str(fh.get("job_id") or "") == rid
                                    or (r_url and str(fh.get("source_url") or "").strip() == r_url)
                                ):
                                    with suppress(Exception):
                                        self.database.delete_history(str(fh["id"]))
                    continue
                if r_url:
                    if r_url in seen_failed_urls:
                        self.database.delete_job(rid)
                        continue
                    seen_failed_urls.add(r_url)
        except Exception:
            self.logger.debug("Could not reconcile terminal queue jobs with history", exc_info=True)

    def _restore_queue(self) -> None:
        self._reconcile_terminal_jobs_with_history()
        snapshots = list(self.database.list_recoverable_jobs())
        seen_ids = {str(s.get("job_id") or s.get("id")) for s in snapshots}
        if hasattr(self.database, "list_jobs"):
            try:
                terminal_rows = self.database.list_jobs(
                    states=("COMPLETED", "FAILED", "CANCELLED")
                )
                if isinstance(terminal_rows, list):
                    for row in terminal_rows[-50:]:
                        rid = str(row.get("job_id") or row.get("id"))
                        if rid not in seen_ids:
                            snapshots.append(row)
                            seen_ids.add(rid)
            except Exception:
                self.logger.debug("Could not load terminal queue jobs", exc_info=True)
        normalized: list[dict[str, Any]] = []
        for snapshot in snapshots:
            item = dict(snapshot)
            item["job_id"] = item.get("job_id") or item.get("id")
            item["state"] = str(item.get("state", "queued")).lower()
            try:
                DownloadJob.from_dict(item)
                normalized.append(item)
            except (KeyError, TypeError, ValueError) as exc:
                self.logger.warning("Skipping corrupt queue snapshot %s: %s", item.get("job_id"), exc)
        try:
            restored = self.queue.restore(normalized)
        except (KeyError, TypeError, ValueError) as exc:
            self.logger.exception("Could not restore one or more queued jobs")
            self.bridge.background_error.emit("Queue recovery failed", str(exc))
            return
        if restored:
            unfinished = sum(not j.is_terminal for j in restored)
            if unfinished:
                self.window.set_status(f"Restored {unfinished} unfinished download(s)", 8000)
            else:
                self.window.set_status(f"Restored {len(restored)} download queue item(s)", 5000)

    def _sync_download_workers(self, count: int) -> None:
        target = max(1, int(count))
        self._max_concurrent_downloads = target
        self._worker_threads = [
            (idx, thread) for (idx, thread) in self._worker_threads if thread.is_alive()
        ]
        active_indices = {idx for (idx, _thread) in self._worker_threads}
        for index in range(target):
            if index not in active_indices:
                thread = threading.Thread(
                    target=self._download_worker,
                    args=(index,),
                    name=f"mediaforge-download-{index + 1}",
                    daemon=True,
                )
                self._worker_threads.append((index, thread))
                thread.start()

    def _start_download_workers(self, count: int) -> None:
        self._sync_download_workers(count)

    def _select_download_engine(self, job: DownloadJob) -> Any:
        """Choose the right download backend for a job without misrouting torrents or collections."""
        url = job.request.url
        if is_torrent_candidate(url):
            return self.engine
        if is_direct_file_candidate(url) or (
            job.metadata is not None
            and job.metadata.media_type is MediaType.FILE
            and str(job.metadata.extractor or "").casefold() != "bittorrent"
        ):
            return self.direct_file_engine
        if is_gallery_dl_candidate(url) or (
            job.metadata is not None
            and (
                job.metadata.media_type is MediaType.IMAGE
                or str(job.metadata.extractor or "").casefold().startswith("gallery-dl")
            )
        ):
            return self.gallery_engine
        return self.engine

    def _download_worker(self, worker_index: int = 0) -> None:
        while not self._stop.is_set():
            if worker_index >= self._max_concurrent_downloads:
                return
            job: DownloadJob | None = None
            try:
                job = self.queue.claim_next(timeout=0.4)
                if job is None:
                    continue
                if self._stop.is_set():
                    return
                token = CancellationToken()
                with self._tokens_lock:
                    self._tokens[job.job_id] = token
                engine = self._select_download_engine(job)
                active_request = job.request
                if is_tiktok_short_url(active_request.url):
                    expanded_tt = resolve_tiktok_short_url(active_request.url)
                    if expanded_tt != active_request.url:
                        active_request = DownloadRequest(
                            url=expanded_tt,
                            options=active_request.options,
                            display_title=active_request.display_title,
                            request_id=active_request.request_id,
                            created_at=active_request.created_at,
                        )
                        if "/photo/" in expanded_tt.lower():
                            engine = self.gallery_engine
                result = engine.download(
                    active_request,
                    cancellation_token=token,
                    progress_callback=lambda event, active=job: self._download_progress(active, event),
                )
                if (
                    engine is self.gallery_engine
                    and result.status is ResultStatus.FAILED
                    and not token.is_cancelled
                    and not self._stop.is_set()
                    and any(
                        host in active_request.url.lower()
                        for host in (
                            "x.com/",
                            "twitter.com/",
                            "instagram.com/",
                            "reddit.com/",
                            "facebook.com/",
                            "fb.watch/",
                            "bsky.app/",
                        )
                    )
                ):
                    self.logger.info(
                        "gallery-dl failed for %s; trying yt-dlp fallback",
                        active_request.url,
                    )
                    fallback_result = self.engine.download(
                        active_request,
                        cancellation_token=token,
                        progress_callback=lambda event, active=job: self._download_progress(
                            active, event
                        ),
                    )
                    if fallback_result.status is ResultStatus.COMPLETED or (
                        result.error is None
                        or result.error.category is not ErrorCategory.AUTHENTICATION_REQUIRED
                    ):
                        if fallback_result.status is ResultStatus.COMPLETED:
                            result = fallback_result
                with self._tokens_lock:
                    self._tokens.pop(job.job_id, None)
                self._progress_throttle.discard(job.job_id)
                current = self.queue.get(job.job_id)
                if current is None or current.state is JobState.PAUSED:
                    continue
                if self._stop.is_set() and result.status is not ResultStatus.COMPLETED:
                    # Preserve interrupted active download as QUEUED so it resumes on next launch
                    snap = dict(current.to_dict())
                    snap["state"] = JobState.QUEUED.value
                    self._persist_snapshot(snap)
                    continue
                try:
                    finished = self.queue.finish(job.job_id, result)
                except InvalidStateTransition:
                    self.logger.debug("Ignoring late result for job %s", job.job_id)
                    continue
                if result.status is ResultStatus.FAILED and result.error:
                    self.logger.error(
                        "Download failed for job %s (%s): %s [%s]",
                        job.job_id,
                        job.request.url,
                        result.error.message,
                        result.error.technical_details or "no details",
                    )
                self._record_history(finished)
            except Exception as exc:
                self.logger.exception("Unexpected error in download worker: %s", exc)
                if job is not None:
                    with self._tokens_lock:
                        self._tokens.pop(job.job_id, None)
                    self._progress_throttle.discard(job.job_id)
                    try:
                        now = utc_now()
                        err_result = DownloadResult(
                            request_id=job.request.request_id,
                            source_url=job.request.url,
                            status=ResultStatus.FAILED,
                            started_at=job.started_at or now,
                            finished_at=now,
                            error=ErrorDetails(
                                category=ErrorCategory.UNKNOWN_ERROR,
                                message=f"Unexpected worker error: {exc}",
                                technical_details=str(exc),
                            ),
                        )
                        finished = self.queue.finish(job.job_id, err_result)
                        self._record_history(finished)
                    except Exception:
                        self.logger.exception(
                            "Failed to mark job %s as FAILED after worker crash", job.job_id
                        )

    def _download_progress(self, job: DownloadJob, event: ProgressEvent) -> None:
        try:
            job.apply_progress(event)
            publish_ui, persist = self._progress_throttle.decisions(job.job_id, event)
            if persist:
                self._persist_snapshot(job.to_dict())
            if publish_ui:
                self.bridge.queue_changed.emit()
                if hasattr(self, "browser_bridge") and self.browser_bridge is not None:
                    self.browser_bridge.broadcast_event(
                        "download_progress",
                        {
                            "id": str(job.job_id),
                            "title": _resolve_queue_item_title(job, job.metadata),
                            "percent": round(float(event.percent or 0.0), 1),
                            "downloaded_bytes": event.downloaded_bytes,
                            "total_bytes": event.best_total_bytes,
                            "speed": event.speed_bytes_per_second,
                            "eta": event.eta_seconds,
                            "stage": event.stage.value if event.stage else job.state.value,
                        },
                    )
        except InvalidStateTransition:
            return

    def _queue_event(self, _event: QueueEvent) -> None:
        self.bridge.queue_changed.emit()
        if hasattr(self, "browser_bridge") and self.browser_bridge is not None:
            self.browser_bridge.broadcast_event(
                "queue_updated",
                {"count": len(self.queue)},
            )

    def _persist_snapshot(self, snapshot: Mapping[str, object]) -> None:
        try:
            self.database.upsert_job(snapshot)
        except Exception:
            self.logger.exception("Could not persist queue snapshot")

    def _delete_snapshot(self, job_id: UUID) -> None:
        self.database.delete_job(str(job_id))

    def _record_history(self, job: DownloadJob) -> None:
        result = job.result
        if result is None:
            return
        metadata = result.metadata or job.metadata
        output = str(result.output_files[0]) if result.output_files else None
        record = {
            "job_id": str(job.job_id),
            "title": (metadata.title if metadata else job.request.display_title) or job.request.url,
            "source_url": job.request.url,
            "platform": metadata.extractor if metadata else "",
            "output_path": output,
            "timestamp": result.finished_at,
            "quality": job.request.options.quality.value,
            "format": (
                job.request.options.audio_format.value
                if job.request.options.mode is DownloadMode.AUDIO
                else job.request.options.container.value
            ),
            "status": result.status.value,
            "size_bytes": result.bytes_downloaded,
        }
        try:
            self.database.add_history(record)
            self.bridge.history_changed.emit()
        except Exception:
            self.logger.exception("Could not persist download history")

        # Desktop notification via System Tray & Browser Extension WebSocket broadcast
        if result.status in (ResultStatus.COMPLETED, ResultStatus.SKIPPED):
            completed_url = str(job.request.url or "").strip()
            completed_title = str(record.get("title") or "").strip().casefold()
            for other in list(self.queue.list_jobs()):
                if other.job_id == job.job_id or other.state not in (
                    JobState.FAILED,
                    JobState.CANCELLED,
                ):
                    continue
                other_url = str(other.request.url or "").strip()
                other_title = (
                    str(_resolve_queue_item_title(other, other.metadata) or "").strip().casefold()
                )
                if (completed_url and other_url == completed_url) or (
                    completed_title and other_title == completed_title
                ):
                    with suppress(Exception):
                        self.queue.remove(other.job_id)
            if hasattr(self.database, "list_jobs"):
                with suppress(Exception):
                    for row in self.database.list_jobs(states=("FAILED", "CANCELLED")):
                        rid = str(row.get("job_id") or row.get("id") or "")
                        if not rid or rid == str(job.job_id):
                            continue
                        r_url = str(row.get("source_url") or row.get("url") or "").strip()
                        r_title = str(row.get("title") or "").strip().casefold()
                        if (completed_url and r_url == completed_url) or (
                            completed_title and r_title == completed_title
                        ):
                            self.database.delete_job(rid)
            if hasattr(self.database, "list_history") and hasattr(self.database, "delete_history"):
                with suppress(Exception):
                    for fh in self.database.list_history(status="FAILED", limit=200):
                        fh_url = str(fh.get("source_url") or "").strip()
                        fh_title = str(fh.get("title") or "").strip().casefold()
                        if (completed_url and fh_url == completed_url) or (
                            completed_title and fh_title == completed_title
                        ):
                            self.database.delete_history(str(fh["id"]))
                    self.bridge.history_changed.emit()
        if result.status is ResultStatus.COMPLETED:
            self.network_monitor.clear_job(job.job_id)
            if hasattr(self, "browser_bridge") and self.browser_bridge is not None:
                self.browser_bridge.broadcast_event(
                    "download_completed",
                    {
                        "id": str(job.job_id),
                        "title": record["title"] or "Media download finished.",
                        "output_path": record["output_path"],
                        "bytes_downloaded": record["size_bytes"],
                    },
                )
            if self.settings.notifications_enabled and self.settings.notify_on_complete:
                self.bridge.notification_requested.emit(
                    tr("Download Complete"),
                    record["title"] or "Media download finished.",
                    False,
                )
            # Check if all active queue jobs have finished to trigger post-queue action on main thread
            active_remaining = [
                j
                for j in self.queue.list_jobs()
                if j.state in (JobState.DOWNLOADING, JobState.QUEUED, JobState.POST_PROCESSING)
            ]
            if not active_remaining:
                post_action = getattr(self.settings, "post_queue_action", "none")
                if post_action and post_action != "none":
                    self.bridge.post_queue_action_requested.emit(str(post_action))
        elif result.status is ResultStatus.FAILED:
            err_msg = result.error.message if result.error else "Download failed"
            if (
                result.error
                and result.error.category is ErrorCategory.NETWORK_ERROR
                and getattr(self.settings, "auto_resume_on_reconnect", True)
            ):
                self.network_monitor.record_interrupted_job(job.job_id)
            if hasattr(self, "browser_bridge") and self.browser_bridge is not None:
                self.browser_bridge.broadcast_event(
                    "download_failed",
                    {
                        "id": str(job.job_id),
                        "title": record["title"] or "Media download failed.",
                        "error": err_msg,
                    },
                )
            if self.settings.notifications_enabled and self.settings.notify_on_failure:
                self.bridge.notification_requested.emit(
                    tr("Download Failed"),
                    f"{record['title']}: {err_msg}",
                    True,
                )

        self.bridge.queue_changed.emit()

    @Slot(str)
    def analyze_text(self, text: str) -> None:
        urls = extract_url_candidates(text)
        if not urls:
            self.window.home_page.show_error("Enter at least one valid HTTP or HTTPS media URL.")
            return
        if len(urls) > 1:
            dialog = BatchReviewDialog(urls, self.window)
            if dialog.exec():
                self._queue_urls(dialog.selected_urls)
            return
        self._analyze_url(urls[0])

    def _analyze_url(self, url: str, *, auth_test: bool = False) -> None:
        with self._analysis_lock:
            self._analysis_generation += 1
            generation = self._analysis_generation
        if not auth_test:
            self._profile_generation += 1
            self.window.home_page.show_loading()
            self.window.set_status("Analyzing media…")
            self.window.update_player_status(APP_DISPLAY_NAME, "Connecting to stream metadata…", 45)

        def run() -> None:
            try:
                metadata = self.analyzer.analyze(url, options=self._analysis_options(url))
            except Exception as exc:
                details = categorize_exception(exc)
                if generation == self._analysis_generation:
                    tech = details.technical_details or ""
                    if details.suggestion:
                        tech = f"{tech}\n\n💡 {details.suggestion}" if tech else f"💡 {details.suggestion}"
                    self.bridge.analysis_failed.emit(details.message, tech)
                return
            if generation == self._analysis_generation:
                self.bridge.analysis_ready.emit((metadata, auth_test))

        threading.Thread(target=run, name="mediaforge-analysis", daemon=True).start()

    @Slot(object)
    def _analysis_ready(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        metadata = payload[0]
        auth_test = bool(payload[1])
        if auth_test:
            QMessageBox.information(
                self.window,
                "Access Confirmed",
                "The URL can be analyzed with the current authentication settings.",
            )
            return
        self._profile_tabs_by_url.clear()
        self._profile_entry_sources.clear()
        self.window.home_page.show_metadata(metadata)
        self.window.set_status("Analysis complete", 5000)
        title = str(getattr(metadata, "title", APP_DISPLAY_NAME))
        self.window.update_player_status(title, "Analysis ready · Formats loaded", -1)
        thumbnail_url = getattr(metadata, "best_thumbnail_url", None)
        if thumbnail_url:
            self._load_thumbnail(str(thumbnail_url))

    @Slot(str, str)
    def _analysis_failed(self, message: str, technical: str) -> None:
        self.window.home_page.show_error(message, technical)
        self.window.set_status("Analysis failed", 5000)
        self.window.update_player_status(APP_DISPLAY_NAME, "Analysis failed · Check link", -1)

    def _load_thumbnail(self, url: str) -> None:
        def run() -> None:
            try:
                self.bridge.thumbnail_ready.emit(self.thumbnail_cache.get(url))
            except Exception:
                self.logger.debug("Thumbnail could not be loaded", exc_info=True)

        threading.Thread(target=run, name="mediaforge-thumbnail", daemon=True).start()

    @Slot(str)
    def quick_download(self, text: str) -> None:
        urls = extract_url_candidates(text)
        if not urls:
            self.window.home_page.show_error("Enter at least one valid HTTP or HTTPS media URL.")
            return
        if len(urls) == 1:
            if _is_bare_youtube_profile_url(urls[0]):
                self._analyze_url(urls[0])
                self.window.set_status("Loading YouTube profile tabs…")
                return
            is_ig_profile, _ = _parse_instagram_profile_url(urls[0])
            if is_ig_profile:
                self._analyze_url(urls[0])
                self.window.set_status("Analyzing Instagram profile…")
                return
            is_fb_profile, _ = _parse_facebook_profile_url(urls[0])
            if is_fb_profile:
                self._analyze_url(urls[0])
                self.window.set_status("Analyzing Facebook profile…")
                return
            if _is_tiktok_profile_url(urls[0]):
                self._analyze_url(urls[0])
                self.window.set_status("Analyzing TikTok profile…")
                return
        self._queue_urls(urls)

    @Slot()
    def _leave_collection(self) -> None:
        self._profile_generation += 1
        self.window.show_page("home")

    @Slot(object)
    def handle_home_download(self, payload: object) -> None:
        values = dict(payload) if isinstance(payload, Mapping) else {}
        metadata = values.get("metadata")
        if isinstance(metadata, MediaMetadata) and metadata.entries:
            self._pending_collection_options = values
            profile_tabs = _profile_tabs(metadata)
            if profile_tabs:
                self.window.collection_page.set_collection(
                    metadata,
                    summary_text=(
                        tr(
                            "{count} profile tabs found. Select the tabs to load; "
                            "no media downloads until the next confirmation.",
                            count=f"{len(profile_tabs):,}",
                        )
                    ),
                    action_text=tr("Load Selected Tabs"),
                )
            else:
                self.window.collection_page.set_collection(metadata)
            self.window.show_page("collection")
            return
        self._queue_payload(values)

    @Slot(object)
    def handle_collection_download(self, payload: object) -> None:
        values = dict(self._pending_collection_options or {})
        selected_entries: tuple[MediaEntry, ...] = ()
        if isinstance(payload, Mapping):
            entries = list(payload.get("entries", ()))
            selected_entries = tuple(entry for entry in entries if isinstance(entry, MediaEntry))
            values["collection_entries"] = selected_entries
            values["playlist_items"] = tuple(
                int(entry.index) for entry in entries if getattr(entry, "index", None) is not None
            )
            values["skip_archive"] = bool(payload.get("skip_archive", True))
            if "metadata" in payload and payload["metadata"] is not None:
                values["metadata"] = payload["metadata"]
        metadata = values.get("metadata")
        if isinstance(metadata, MediaMetadata) and _profile_tabs(metadata):
            if not selected_entries:
                QMessageBox.information(
                    self.window, tr("Nothing selected"), tr("Select at least one profile tab.")
                )
                return
            self._load_profile_tabs(metadata, selected_entries)
            return
        if isinstance(metadata, MediaMetadata) and (
            metadata.extractor in ("kisskh", "flickreels")
            or metadata.extractor == "instagram"
            or metadata.extractor.startswith("gallery-dl")
        ):
            if not selected_entries:
                QMessageBox.information(
                    self.window, tr("Nothing selected"), tr("Select at least one item.")
                )
                return
            for entry in selected_entries:
                if not entry.url:
                    continue
                item_values = dict(values)
                item_values["url"] = entry.url
                item_values["allow_playlist"] = False
                item_values["metadata"] = metadata
                if entry.index is not None:
                    item_values["playlist_items"] = (int(entry.index),)

                # Disambiguate title with shortcode/media_id to prevent collisions across identical captions
                shortcode = entry.media_id or ""
                if not shortcode and ("/p/" in entry.url or "/reel/" in entry.url):
                    parts = [p for p in entry.url.strip("/").split("/") if p]
                    if parts:
                        shortcode = parts[-1].split("?")[0]

                raw_title = entry.title or (f"Post {shortcode}" if shortcode else f"Item {entry.index or 1}")
                if shortcode and shortcode not in raw_title:
                    item_title = f"{raw_title} [{shortcode}]"
                else:
                    item_title = raw_title

                # Guarantee output_template has %(id)s for individual collection items
                tmpl = str(item_values.get("output_template") or self.settings.filename_template)
                if "%(id)s" not in tmpl and "%(autonumber)s" not in tmpl and "%(playlist_index)s" not in tmpl:
                    if ".%(ext)s" in tmpl:
                        item_values["output_template"] = tmpl.replace(".%(ext)s", " [%(id)s].%(ext)s")
                    elif "%(ext)s" in tmpl:
                        item_values["output_template"] = tmpl.replace("%(ext)s", "[%(id)s].%(ext)s")
                    else:
                        item_values["output_template"] = f"{tmpl} [%(id)s]"

                request = DownloadRequest(
                    url=entry.url,
                    options=self._download_options(item_values),
                    display_title=item_title,
                )
                job = DownloadJob(request)
                if (
                    metadata.extractor.startswith("gallery-dl")
                    and _is_direct_cdn_media_url(entry.url)
                    and not is_gallery_dl_candidate(entry.url)
                ):
                    # Preserve gallery-dl engine routing for direct CDN carousel/story slides
                    # (e.g. pbs.twimg.com/...?format=jpg or scontent...cdninstagram.com/...mp4)
                    job.attach_metadata(
                        MediaMetadata(
                            media_id=entry.media_id or f"slide_{entry.index or 1}",
                            source_url=entry.url,
                            title=item_title,
                            extractor="gallery-dl:carousel_item",
                            webpage_url=metadata.webpage_url or metadata.source_url,
                            media_type=entry.media_type,
                        )
                    )
                self.queue.add(job)
            self._profile_tabs_by_url.clear()
            self._profile_entry_sources.clear()
            self.window.show_page("queue")
            is_profile = (
                "user" in metadata.extractor
                or "instagram" in metadata.extractor
                or "facebook" in metadata.extractor
            )
            entry_types = {e.media_type for e in selected_entries}
            if is_profile or len(entry_types) > 1:
                count_label = tr("item(s)")
            elif entry_types == {MediaType.VIDEO}:
                count_label = tr("video(s)")
            elif entry_types == {MediaType.IMAGE}:
                count_label = tr("image(s)")
            elif metadata.extractor == "instagram" or metadata.extractor.startswith("gallery-dl"):
                count_label = tr("item(s)")
            else:
                count_label = tr("episode(s)")
            self.window.set_status(f"Added {len(selected_entries)} {count_label} to queue", 5000)
            return
        if self._profile_entry_sources:
            self._queue_profile_selection(values, selected_entries)
            return
        if not values.get("playlist_items"):
            QMessageBox.information(
                self.window, tr("Nothing selected"), tr("Select at least one collection item.")
            )
            return
        self._queue_payload(values)
        self.window.show_page("queue")

    def _load_profile_tabs(
        self, root_metadata: MediaMetadata, selected_tabs: tuple[MediaEntry, ...]
    ) -> None:
        valid_tabs = tuple(entry for entry in selected_tabs if entry.url)
        if not valid_tabs:
            self.window.collection_page.show_error(tr("The selected profile tabs have no URLs."))
            return
        self.window.collection_page.show_loading(
            tr(
                "Loading items from {count} selected profile tabs…",
                count=f"{len(valid_tabs):,}",
            )
        )
        self._profile_generation += 1
        generation = self._profile_generation

        def run() -> None:
            def analyze_tab(entry: MediaEntry) -> MediaMetadata:
                assert entry.url is not None
                tab_options = self._analysis_options(url=entry.url)
                return self.analyzer.analyze(entry.url, options=tab_options)

            results: list[MediaMetadata] = []
            failures: list[str] = []
            # Serialize gallery-dl tab fetches (gallery-dl mutates module-level config)
            worker_count = (
                1
                if root_metadata.extractor.startswith("gallery-dl:")
                else min(3, len(valid_tabs))
            )
            with ThreadPoolExecutor(
                max_workers=worker_count, thread_name_prefix="mediaforge-profile"
            ) as executor:
                futures = [executor.submit(analyze_tab, entry) for entry in valid_tabs]
                for entry, future in zip(valid_tabs, futures, strict=True):
                    try:
                        results.append(future.result())
                    except Exception as exc:
                        failures.append(f"{entry.title}: {categorize_exception(exc).message}")
            if not results:
                self.bridge.profile_tabs_failed.emit(
                    (generation, tr("Profile tabs could not be loaded."), "\n".join(failures))
                )
                return
            self.bridge.profile_tabs_ready.emit(
                (generation, root_metadata, tuple(results), tuple(failures))
            )

        threading.Thread(target=run, name="mediaforge-profile-tabs", daemon=True).start()

    @Slot(object)
    def _profile_tabs_ready(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 4:
            return
        generation, root_metadata, raw_tabs, raw_failures = payload
        if generation != self._profile_generation:
            return
        if not isinstance(root_metadata, MediaMetadata) or not isinstance(raw_tabs, tuple):
            return
        tabs = tuple(item for item in raw_tabs if isinstance(item, MediaMetadata))
        if not tabs:
            return
        combined, entry_sources = _combine_profile_tabs(root_metadata, tabs)
        entries = combined.entries
        self._profile_tabs_by_url = {tab.source_url: tab for tab in tabs}
        self._profile_entry_sources = entry_sources
        values = dict(self._pending_collection_options or {})
        values["metadata"] = combined
        self._pending_collection_options = values
        failures = (
            tuple(str(item) for item in raw_failures) if isinstance(raw_failures, tuple) else ()
        )
        suffix = tr(" {count} tabs could not be loaded.", count=len(failures)) if failures else ""
        self.window.collection_page.set_collection(
            combined,
            summary_text=tr(
                "{videos} videos loaded from {tabs} profile tabs. "
                "Choose individual items, then confirm the download.{suffix}",
                videos=f"{len(entries):,}",
                tabs=f"{len(tabs):,}",
                suffix=suffix,
            ),
        )
        self.window.set_status(f"Loaded {len(entries):,} profile videos", 5000)

    @Slot(object)
    def _profile_tabs_failed(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 3:
            return
        generation, message, technical = payload
        if generation != self._profile_generation:
            return
        self.window.collection_page.show_error(
            str(message) + (f" Details: {technical}" if technical else "")
        )
        self.window.set_status("Profile analysis failed", 5000)

    def _queue_profile_selection(
        self, base_values: Mapping[str, Any], selected_entries: tuple[MediaEntry, ...]
    ) -> None:
        grouped = _group_profile_entries(selected_entries, self._profile_entry_sources)
        if not grouped:
            QMessageBox.information(
                self.window, tr("Nothing selected"), tr("Select at least one profile video.")
            )
            return
        added = 0
        for source_url, entries in grouped.items():
            metadata = self._profile_tabs_by_url.get(source_url)
            if metadata is None:
                continue
            values = dict(base_values)
            values["metadata"] = metadata
            values["collection_entries"] = tuple(entries)
            values["playlist_items"] = tuple(
                entry.index for entry in entries if entry.index is not None
            )
            self._queue_payload(values)
            added += 1
        self._profile_tabs_by_url.clear()
        self._profile_entry_sources.clear()
        if added:
            self.window.show_page("queue")
            self.window.set_status(f"Added {added} profile collection(s) to the queue", 5000)

    def _queue_urls(self, urls: Sequence[str]) -> None:
        added = 0
        for url in urls:
            try:
                request = DownloadRequest(url=url, options=self._download_options({}))
                self.queue.add(request)
                added += 1
            except Exception as exc:
                self.logger.warning("URL could not be queued: %s", exc)
        if added:
            self.window.show_page("queue")
            self.window.set_status(f"Added {added} download(s) to the queue", 5000)

    def _queue_payload(self, payload: Mapping[str, Any]) -> None:
        try:
            metadata = payload.get("metadata")
            url = str(
                payload.get("url")
                or getattr(metadata, "webpage_url", None)
                or getattr(metadata, "source_url", "")
            )
            request = DownloadRequest(
                url=url,
                options=self._download_options(payload),
                display_title=str(getattr(metadata, "title", "") or "") or None,
            )
            job = DownloadJob(request)
            if isinstance(metadata, MediaMetadata):
                job.attach_metadata(metadata)
            collection_entries = payload.get("collection_entries")
            if isinstance(collection_entries, (list, tuple)):
                job.set_collection_items(
                    tuple(entry for entry in collection_entries if isinstance(entry, MediaEntry))
                )
            self.queue.add(job)
            self.window.show_page("queue")
            self.window.set_status("Download added to queue", 5000)
        except Exception as exc:
            details = categorize_exception(exc)
            self.window.home_page.show_error(details.message, details.technical_details or "")

    def _analysis_options(self, url: str | None = None) -> AnalysisOptions:
        raw_limit = int(getattr(self.settings, "profile_item_limit", 300))
        max_entries = raw_limit if raw_limit > 0 else None
        return AnalysisOptions(
            max_playlist_entries=max_entries,
            socket_timeout_seconds=self.settings.network_timeout_seconds,
            retries=self.settings.retries,
            proxy_url=self.settings.proxy_url,
            cookies=self._cookie_config(url),
        )

    def _download_options(self, payload: Mapping[str, Any]) -> DownloadOptions:
        raw_mode = str(payload.get("mode", "video")).lower().strip()
        mode = DownloadMode.AUDIO if raw_mode == "audio" else DownloadMode.VIDEO
        raw_quality = str(payload.get("quality") or self.settings.default_quality).lower().strip()
        raw_container = str(payload.get("container") or self.settings.default_container).lower().strip()
        quality_label = str(payload.get("quality_label", "")).lower().strip()

        is_audio = (
            mode is DownloadMode.AUDIO
            or raw_quality == "audio"
            or "audio" in quality_label
            or raw_container in {"m4a", "mp3", "aac", "opus", "flac", "wav", "ogg"}
        )
        if is_audio:
            mode = DownloadMode.AUDIO
            if raw_quality == "audio":
                raw_quality = "best"
            container = VideoContainer.SOURCE
            preferred_audio = AudioFormat.from_value(
                getattr(self.settings, "preferred_audio_format", "m4a"),
                default=AudioFormat.M4A,
            )
            audio_format = (
                AudioFormat.from_value(raw_container, default=preferred_audio)
                if raw_container in {"m4a", "mp3", "aac", "opus", "flac", "wav", "ogg"}
                else preferred_audio
            )
        else:
            container = VideoContainer.from_value(raw_container, default=VideoContainer.SOURCE)
            audio_format = AudioFormat.SOURCE

        quality = QualityPreset.from_value(raw_quality)
        raw_codec = payload.get("codec_preference")
        if not raw_codec:
            pref_codecs = getattr(self.settings, "preferred_video_codecs", "auto")
            raw_codec = (
                pref_codecs[0]
                if isinstance(pref_codecs, (list, tuple)) and pref_codecs
                else pref_codecs
            )
        codec_pref = CodecPreference.from_value(raw_codec)
        hdr_pref = DynamicRangePreference.from_value(
            str(payload.get("dynamic_range") or getattr(self.settings, "hdr_preference", "auto"))
        )
        download_subtitles = bool(
            payload.get("download_subtitles", self.settings.download_subtitles)
        )
        output_directory = Path(
            str(payload.get("output_directory") or self.settings.download_directory)
        )
        metadata = payload.get("metadata")
        if (
            isinstance(metadata, MediaMetadata)
            and metadata.entries
            and payload.get("playlist_items")
        ):
            output_directory = _collection_output_directory(output_directory, metadata)
        elif (
            "output_directory" not in payload
            and getattr(self.settings, "category_routing_enabled", False)
        ):
            hint_url = str(
                payload.get("url")
                or getattr(metadata, "webpage_url", None)
                or getattr(metadata, "source_url", "")
            )
            hint_name = str(
                payload.get("display_title")
                or payload.get("title")
                or getattr(metadata, "title", "")
            )
            if hint_url or hint_name:
                output_directory = CategoryRouter.resolve_directory(
                    output_directory,
                    hint_name,
                    hint_url,
                    mode=mode.value,
                    enabled=True,
                )
        allow_playlist = (
            bool(payload["allow_playlist"])
            if "allow_playlist" in payload
            else True
        )
        format_id = payload.get("format_id")
        custom_format_selector: str | None = None
        if format_id:
            fid = str(format_id).strip()
            if fid.lower() in ("bestaudio", "audio"):
                custom_format_selector = "bestaudio[acodec^=mp4a]/bestaudio[ext=m4a]/bestaudio/best"
            elif re.fullmatch(r"[A-Za-z0-9._-]+", fid):
                max_h = quality.max_height
                h_filter = f"[height<={max_h}]" if max_h else ""
                # Prefer Windows-native AAC/M4A audio (acodec^=mp4a / ext=m4a) over Opus so merged
                # MP4/MKV videos play with audible sound out-of-the-box on fresh Windows 11 PCs.
                if container is VideoContainer.WEBM:
                    custom_format_selector = (
                        f"{fid}+bestaudio[ext=webm]"
                        f"/{fid}+bestaudio"
                        f"/{fid}"
                        f"/bestvideo*{h_filter}+bestaudio[ext=webm]"
                        f"/bestvideo*{h_filter}+bestaudio"
                        f"/best{h_filter}"
                    )
                else:
                    custom_format_selector = (
                        f"{fid}+bestaudio[acodec^=mp4a]"
                        f"/{fid}+bestaudio[ext=m4a]"
                        f"/{fid}+bestaudio"
                        f"/{fid}"
                        f"/bestvideo*{h_filter}+bestaudio[acodec^=mp4a]"
                        f"/bestvideo*{h_filter}+bestaudio[ext=m4a]"
                        f"/bestvideo*{h_filter}+bestaudio"
                        f"/best{h_filter}"
                    )

        return DownloadOptions(
            output_directory=output_directory,
            mode=mode,
            quality=quality,
            container=container,
            codec_preference=codec_pref,
            dynamic_range=hdr_pref,
            audio_format=audio_format,
            audio_bitrate_kbps=self.settings.audio_bitrate,
            custom_format_selector=custom_format_selector,
            output_template=str(payload.get("output_template") or self.settings.filename_template),
            temporary_directory=Path(self.settings.temp_directory)
            if self.settings.temp_directory
            else None,
            ffmpeg_location=(
                Path(self.settings.ffmpeg_path)
                if self.settings.ffmpeg_path
                else (Path(found_ffmpeg) if (found_ffmpeg := _find_ffmpeg()) else None)
            ),
            allow_playlist=allow_playlist,
            playlist_items=tuple(payload.get("playlist_items", ())),
            skip_previously_downloaded=(
                bool(payload["skip_archive"])
                if "skip_archive" in payload
                else (
                    False
                    if (payload.get("quality") and str(payload.get("quality")).lower() not in ("best", ""))
                    else self.settings.skip_previously_downloaded
                )
            ),
            overwrite_policy=OverwritePolicy(self.settings.overwrite_behavior),
            retries=self.settings.retries,
            fragment_retries=self.settings.retries,
            retry_backoff_seconds=self.settings.retry_delay_seconds,
            socket_timeout_seconds=self.settings.network_timeout_seconds,
            concurrent_fragments=self.settings.fragment_concurrency,
            external_downloader=(_find_aria2c() if self.settings.aria2_enabled else None),
            rate_limit_bytes_per_second=_parse_rate_limit(self.settings.rate_limit),
            proxy_url=self.settings.proxy_url,
            subtitles=SubtitleOptions(
                download=download_subtitles,
                include_automatic=self.settings.download_auto_captions,
                embed=download_subtitles and self.settings.embed_subtitles,
                languages=self.settings.subtitle_languages,
            ),
            metadata=MetadataOptions(
                embed_metadata=bool(payload.get("embed_metadata", self.settings.embed_metadata)),
                embed_thumbnail=bool(payload.get("embed_thumbnail", self.settings.embed_thumbnail)),
            ),
            cookies=self._cookie_config(str(payload.get("url") or payload.get("page_url") or "")),
            extra_ytdlp_args=tuple(getattr(self.settings, "extra_ytdlp_args", ())),
        )

    def _cookie_config(self, url: str | None = None) -> CookieConfig:
        session_candidates: list[Path] = []
        if getattr(self, "_session_cookies_file", None):
            session_candidates.append(Path(self._session_cookies_file))
        session_candidates.append(self.paths.authentication_dir / "browser_session_cookies.txt")

        if self.settings.cookies_file:
            configured_path = Path(self.settings.cookies_file)
            if url and configured_path.is_file() and not cookie_file_has_domain(configured_path, url):
                for session_file in session_candidates:
                    if session_file.is_file() and cookie_file_has_domain(session_file, url):
                        return CookieConfig.from_file(str(session_file))
            return CookieConfig.from_file(self.settings.cookies_file)
        for session_file in session_candidates:
            if session_file.is_file():
                if (
                    not url
                    or not self.settings.browser_cookies
                    or cookie_file_has_domain(session_file, url)
                ):
                    return CookieConfig.from_file(str(session_file))
        if self.settings.browser_cookies:
            return CookieConfig.from_browser(self.settings.browser_cookies)
        for session_file in session_candidates:
            if session_file.is_file():
                return CookieConfig.from_file(str(session_file))
        return CookieConfig.none()

    def _job(self, job_id: str) -> DownloadJob | None:
        try:
            return self.queue.get(UUID(job_id))
        except ValueError:
            return None

    @Slot(str)
    def pause_job(self, job_id: str) -> None:
        job = self._job(job_id)
        if job is None:
            return
        try:
            self.queue.pause(job.job_id)
            with self._tokens_lock:
                token = self._tokens.get(job.job_id)
            if token:
                token.cancel("Paused by user")
        except (InvalidStateTransition, ValueError) as exc:
            self.window.set_status(str(exc), 5000)

    @Slot(str)
    def resume_job(self, job_id: str) -> None:
        job = self._job(job_id)
        if job:
            try:
                self.queue.resume(job.job_id)
            except InvalidStateTransition as exc:
                self.window.set_status(str(exc), 5000)

    @Slot()
    def pause_all(self) -> None:
        """Pause all active and queued downloads."""
        for job in self.queue.list_jobs():
            if job.state in (JobState.DOWNLOADING, JobState.QUEUED, JobState.POST_PROCESSING):
                self.pause_job(str(job.job_id))

    @Slot()
    def resume_all(self) -> None:
        """Resume all paused downloads."""
        for job in self.queue.list_jobs():
            if job.state is JobState.PAUSED:
                self.resume_job(str(job.job_id))

    @Slot()
    def quit_application(self) -> None:
        """Cleanly quit the application from system tray menu."""
        if hasattr(self, "tray_manager") and self.tray_manager:
            self.tray_manager.hide()
        if hasattr(self, "mini_widget") and self.mini_widget is not None:
            with suppress(Exception):
                self.mini_widget.close()
        self.window.force_quit()

    @Slot(str)
    def _execute_post_queue_action(self, action: str) -> None:
        """Run post-queue completion action safely on the Qt GUI thread."""
        QueueScheduler.execute_post_queue_action(
            action,
            Path(self.settings.download_directory),
            quit_callback=self.quit_application,
        )

    @Slot(str, str, bool)
    def notify(self, title: str, message: str, is_error: bool = False) -> None:
        """Send a native Windows notification balloon from system tray."""
        if hasattr(self, "tray_manager") and self.tray_manager:
            self.tray_manager.show_notification(title, message, is_error=is_error)

    @Slot(str)
    def cancel_job(self, job_id: str) -> None:
        job = self._job(job_id)
        if job is None:
            return
        with self._tokens_lock:
            token = self._tokens.get(job.job_id)
        if token:
            token.cancel("Cancelled by user")
        try:
            self.queue.cancel(job.job_id, "Cancelled by user")
        except InvalidStateTransition as exc:
            self.window.set_status(str(exc), 5000)

    @Slot(str)
    def retry_job(self, job_id: str) -> None:
        job = self._job(job_id)
        if job:
            try:
                self.queue.retry(job.job_id)
            except InvalidStateTransition as exc:
                self.window.set_status(str(exc), 5000)

    def _collect_job_disk_files(self, jobs: Sequence[DownloadJob]) -> list[Path]:
        all_jobs: list[DownloadJob] = []
        seen_job_ids: set[UUID] = set()
        for root in jobs:
            for item in (root, *self.queue.children_of(root.job_id)):
                if item.job_id not in seen_job_ids:
                    seen_job_ids.add(item.job_id)
                    all_jobs.append(item)

        paths: list[Path] = []
        seen_paths: set[Path] = set()
        for job in all_jobs:
            candidates: list[Path] = []
            if job.result and job.result.output_files:
                candidates.extend(Path(str(p)) for p in job.result.output_files if p)
            elif job.state is JobState.COMPLETED and job.latest_progress.filename:
                candidate = Path(job.latest_progress.filename)
                if not candidate.is_absolute():
                    candidate = job.request.options.output_directory / candidate
                candidates.append(candidate)
            for candidate in candidates:
                resolved = candidate.resolve(strict=False)
                if resolved in seen_paths:
                    continue
                if candidate.is_file() or candidate.is_dir():
                    seen_paths.add(resolved)
                    paths.append(candidate)
        return paths

    def _delete_disk_files(self, disk_files: Sequence[Path]) -> tuple[int, list[str]]:
        deleted = 0
        failed: list[str] = []
        for path in disk_files:
            try:
                if delete_local_path(path):
                    deleted += 1
            except Exception as exc:
                failed.append(f"{path.name}: {exc}")
        if failed:
            QMessageBox.warning(
                self.window,
                tr("Delete Failed"),
                tr(
                    "Could not delete some files from disk:\n\n{errors}",
                    errors="\n".join(failed[:8]),
                ),
            )
        return deleted, failed

    def _confirm_deletion(
        self,
        *,
        item_count: int,
        single_title: str | None,
        disk_files: Sequence[Path],
        source_label: str,
        default_delete_files: bool = False,
    ) -> tuple[bool, bool]:
        if not default_delete_files and not getattr(self.settings, "confirm_delete", True):
            return (True, False)
        dialog = ConfirmDeleteDialog(
            item_count=item_count,
            single_title=single_title,
            disk_file_count=len(disk_files),
            source_label=source_label,
            default_delete_files=default_delete_files,
            show_dont_ask_again=not default_delete_files,
            parent=self.window,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return (False, False)
        if dialog.dont_show_again:
            try:
                self.settings = self.settings.with_updates(confirm_delete=False)
                self.settings_store.save(self.settings)
                if hasattr(self.window, "settings_page"):
                    self.window.settings_page.load_settings(self.settings.to_dict())
            except Exception:
                self.logger.debug("Could not persist confirm_delete preference", exc_info=True)
        return (True, dialog.delete_files)

    @Slot(str)
    def remove_job(self, job_id: str) -> None:
        self.remove_jobs([job_id])

    @Slot(object)
    def remove_jobs(self, job_ids: object) -> None:
        raw_ids = (
            list(job_ids)
            if isinstance(job_ids, (list, tuple, set))
            else ([job_ids] if job_ids else [])
        )
        target_jobs: list[DownloadJob] = []
        seen_ids: set[UUID] = set()
        for raw_id in raw_ids:
            job = self._job(str(raw_id))
            if job is not None and job.job_id not in seen_ids:
                seen_ids.add(job.job_id)
                target_jobs.append(job)
        if not target_jobs:
            return

        single_title = (
            _resolve_queue_item_title(target_jobs[0], target_jobs[0].metadata)
            if len(target_jobs) == 1
            else None
        )
        disk_files = self._collect_job_disk_files(target_jobs)
        confirmed, delete_files = self._confirm_deletion(
            item_count=len(target_jobs),
            single_title=single_title,
            disk_files=disk_files,
            source_label=tr("MediaForge queue"),
        )
        if not confirmed:
            return

        removed = 0
        for job in target_jobs:
            with self._tokens_lock:
                token = self._tokens.get(job.job_id)
            if token:
                token.cancel("Removed by user")
            try:
                self.queue.remove_tree(job.job_id, allow_active=True)
                removed += 1
            except ValueError as exc:
                self.window.set_status(str(exc), 5000)

        deleted_count = 0
        if delete_files and disk_files:
            deleted_count, _failed = self._delete_disk_files(disk_files)
        self.refresh_queue()
        if removed:
            if deleted_count:
                self.window.set_status(
                    tr(
                        "Removed {removed} download(s) and moved {deleted} file(s) to Recycle Bin",
                        removed=removed,
                        deleted=deleted_count,
                    ),
                    5000,
                )
            else:
                self.window.set_status(tr("Removed {removed} download(s)", removed=removed), 4000)

    @Slot()
    def clear_completed(self) -> None:
        active_filter = (
            self.window.queue_page.current_filter()
            if hasattr(self.window.queue_page, "current_filter")
            else "all"
        )
        if active_filter == "failed":
            for job in list(self.queue.list_jobs(JobState.FAILED, JobState.CANCELLED)):
                with suppress(Exception):
                    self.queue.remove(job.job_id)
            db_states: tuple[str, ...] = ("FAILED", "CANCELLED")
        elif active_filter == "completed":
            self.queue.clear_terminal(include_failed=False)
            db_states = ("COMPLETED", "CANCELLED")
        else:
            self.queue.clear_terminal(include_failed=True)
            db_states = ("COMPLETED", "CANCELLED", "FAILED")
        if hasattr(self.database, "clear_jobs"):
            try:
                self.database.clear_jobs(states=db_states)
            except Exception as exc:
                self.logger.debug("Could not clear terminal jobs from database: %s", exc)
        self.refresh_queue()

    @Slot(object)
    def show_job_details(self, snapshot: object) -> None:
        if isinstance(snapshot, Mapping):
            JobDetailsDialog(snapshot, self.window).exec()

    @Slot(str)
    def open_job_file(self, job_id: str) -> None:
        job = self._job(job_id)
        if not job:
            return
        if job.result and job.result.output_files:
            target = Path(job.result.output_files[0])
            if target.exists():
                open_file(target)
                return
        if job.latest_progress.filename:
            candidate = Path(job.latest_progress.filename)
            if not candidate.is_absolute():
                candidate = job.request.options.output_directory / candidate
            if candidate.exists():
                open_file(candidate)
                return
        self.window.set_status(tr("File is not available on disk yet."), 4000)

    @Slot(str)
    def open_job_folder(self, job_id: str) -> None:
        job = self._job(job_id)
        if not job:
            return
        if job.result and job.result.output_files:
            parent = Path(job.result.output_files[0]).parent
            if parent.exists():
                open_directory(parent)
                return
        target_dir = job.request.options.output_directory
        if target_dir.exists():
            open_directory(target_dir)
        else:
            open_directory(Path(self.settings.download_directory))

    @Slot()
    def refresh_queue(self) -> None:
        snapshots = [_queue_snapshot(job) for job in self.queue.list_jobs()]
        self.window.queue_page.set_jobs(snapshots)
        if hasattr(self, "mini_widget") and self.mini_widget is not None:
            self.mini_widget.update_jobs(snapshots)
        # Update CommandBar Status Display and Navigation Badge dynamically
        active_all = [s for s in snapshots if s.get("state") in ("downloading", "queued", "preparing")]
        if hasattr(self.window, "set_queue_badge"):
            self.window.set_queue_badge(len(active_all))
        active = [s for s in snapshots if s.get("state") == "downloading"]
        if active:
            item = active[0]
            title = item.get("title") or "Downloading media..."
            pct = int(item.get("progress", 0))
            spd = item.get("speed")
            spd_text = f" • {spd / (1024 * 1024):.1f} MB/s" if spd else ""
            self.window.update_player_status(title, f"Downloading ({pct}%{spd_text})", pct)
        elif any(s.get("state") in ("queued", "preparing") for s in snapshots):
            self.window.update_player_status(APP_DISPLAY_NAME, "Downloads waiting in queue…", 0)
        else:
            self.window.update_player_status(APP_DISPLAY_NAME, "Ready · Paste a media link to begin", -1)

    @Slot()
    def refresh_history(self) -> None:
        self.window.history_page.set_records(self.database.list_history())

    @Slot(object)
    def redownload_history(self, record: object) -> None:
        if isinstance(record, Mapping) and record.get("source_url"):
            url = str(record["source_url"])
            title = str(record.get("title") or url)
            try:
                validated = validate_media_url(url)
                options = self._download_options(
                    {
                        "url": validated,
                        "skip_archive": False,
                        "display_title": title,
                    }
                )
                request = DownloadRequest(
                    url=validated,
                    options=options,
                    display_title=title,
                )
                self.queue.add(DownloadJob(request))
                self.window.show_page("queue")
                self.window.set_status(tr("Re-queued download: {title}", title=title), 4000)
            except Exception as exc:
                self._show_background_error("Could not re-download item", str(exc))

    @Slot(object)
    def open_history_file(self, record: object) -> None:
        if isinstance(record, Mapping) and record.get("output_path"):
            p = Path(str(record["output_path"]))
            if p.exists():
                open_file(p)
            else:
                self.window.set_status(tr("File not found on disk: {path}", path=p.name), 5000)

    @Slot(object)
    def open_history_folder(self, record: object) -> None:
        if isinstance(record, Mapping) and record.get("output_path"):
            p = Path(str(record["output_path"]))
            folder = p.parent if p.parent.exists() else Path(self.settings.download_directory)
            open_directory(folder)

    @Slot(object)
    def remove_history(self, record: object) -> None:
        if isinstance(record, Mapping):
            self.remove_history_records([record])

    @Slot(object)
    def delete_history_file(self, record: object) -> None:
        if isinstance(record, Mapping):
            self.remove_history_records([record], default_delete_files=True)

    @Slot(object)
    def remove_history_records(
        self, records: object, *, default_delete_files: bool = False
    ) -> None:
        raw_records = (
            [r for r in records if isinstance(r, Mapping)]
            if isinstance(records, (list, tuple))
            else ([records] if isinstance(records, Mapping) else [])
        )
        if not raw_records:
            return

        disk_files: list[Path] = []
        seen_paths: set[Path] = set()
        for rec in raw_records:
            output_path = rec.get("output_path")
            if not output_path:
                continue
            candidate = Path(str(output_path))
            resolved = candidate.resolve(strict=False)
            if resolved in seen_paths:
                continue
            if candidate.is_file() or candidate.is_dir():
                seen_paths.add(resolved)
                disk_files.append(candidate)

        single_title = (
            str(raw_records[0].get("title") or raw_records[0].get("source_url") or tr("this media file"))
            if len(raw_records) == 1
            else None
        )
        confirmed, delete_files = self._confirm_deletion(
            item_count=len(raw_records),
            single_title=single_title,
            disk_files=disk_files,
            source_label=tr("download history"),
            default_delete_files=default_delete_files,
        )
        if not confirmed:
            return

        deleted_count = 0
        if delete_files and disk_files:
            deleted_count, _failed = self._delete_disk_files(disk_files)

        removed = 0
        for rec in raw_records:
            if rec.get("id"):
                self.database.delete_history(str(rec["id"]))
                removed += 1
        self.refresh_history()
        if removed:
            if deleted_count:
                self.window.set_status(
                    tr(
                        "Removed {removed} history item(s) and moved {deleted} file(s) to Recycle Bin",
                        removed=removed,
                        deleted=deleted_count,
                    ),
                    5000,
                )
            else:
                self.window.set_status(
                    tr("Removed {removed} history item(s)", removed=removed), 4000
                )

    @Slot()
    def clear_history(self) -> None:
        if (
            QMessageBox.question(
                self.window,
                tr("Clear history"),
                tr("Remove all history records? Downloaded files will not be deleted."),
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.database.clear_history()
            self.refresh_history()

    @Slot(str, str)
    def add_source(self, name: str, url: str) -> None:
        try:
            self.database.save_source({"name": name, "source_url": validate_media_url(url)})
            self.refresh_sources()
        except Exception as exc:
            self._show_background_error("Could not save source", str(exc))

    @Slot(object)
    def remove_source(self, record: object) -> None:
        if isinstance(record, Mapping) and record.get("id"):
            self.database.delete_source(str(record["id"]))
            self.refresh_sources()

    @Slot(object)
    def refresh_source(self, record: object) -> None:
        if isinstance(record, Mapping) and record.get("source_url"):
            if record.get("id") and hasattr(self.database, "update_source"):
                try:
                    self.database.update_source(str(record["id"]), last_checked_at=utc_now())
                    self.refresh_sources()
                except Exception as exc:
                    self.logger.debug("Could not update source last_checked_at: %s", exc)
            self.window.show_page("home")
            url = str(record["source_url"])
            self.window.home_page.set_url_text(url)
            self._analyze_url(url)

    def refresh_sources(self) -> None:
        self.window.sources_page.set_sources(self.database.list_sources())

    @Slot(object)
    def save_settings(self, changes: object) -> None:
        if not isinstance(changes, Mapping):
            return
        try:
            self.settings = self.settings.with_updates(**dict(changes))
            self.settings_store.save(self.settings)
            apply_theme(self.app, self.settings.theme)
            self.window.configure_window(self.settings)
            if hasattr(self, "clipboard_monitor"):
                self.clipboard_monitor.enabled = bool(getattr(self.settings, "clipboard_detection", False))
            if hasattr(self, "queue_scheduler"):
                self.queue_scheduler.configure(
                    enabled=getattr(self.settings, "schedule_enabled", False),
                    start_time=getattr(self.settings, "schedule_start_time", None),
                    stop_time=getattr(self.settings, "schedule_stop_time", None),
                )
            self._apply_debug_logging(bool(self.settings.debug_logging))
            self._sync_download_workers(self.settings.concurrent_downloads)
            if hasattr(self, "mini_widget") and self.mini_widget is not None:
                self.mini_widget.set_mode(str(getattr(self.settings, "mini_widget_mode", "auto")))
            try:
                set_autostart_enabled(self.settings.start_with_windows)
            except Exception as exc:
                self.logger.warning("Could not update autostart setting: %s", exc)
            self.window.home_page.set_defaults(
                self.settings.download_directory,
                self.settings.default_quality,
                self.settings.default_container,
                embed_metadata=self.settings.embed_metadata,
                embed_thumbnail=self.settings.embed_thumbnail,
                download_subtitles=self.settings.download_subtitles,
            )
            self.window.settings_page.show_saved(
                tr("Settings saved and applied.")
            )
            self._refresh_cookie_health_badge()
        except Exception as exc:
            self._show_background_error("Settings were not saved", str(exc))

    @Slot(str)
    def import_cookie_file(self, source: str) -> None:
        validation = validate_cookie_file(source)
        if not validation.valid:
            self._show_background_error("Invalid cookies file", "\n".join(validation.errors))
            return
        destination = self.paths.authentication_dir / "cookies.txt"
        try:
            shutil.copy2(source, destination)
            with suppress(OSError):
                restrict_cookie_file_permissions(destination)
            save_protected_cookie_vault(destination)
            self.settings = self.settings.with_updates(
                cookies_file=str(destination), browser_cookies=None
            )
            self.settings_store.save(self.settings)
            self.window.settings_page.load_settings(self.settings.to_dict())
            self._refresh_cookie_health_badge()
        except OSError as exc:
            self._show_background_error("Cookie import failed", str(exc))

    @Slot()
    def remove_cookie_file(self) -> None:
        path = Path(self.settings.cookies_file) if self.settings.cookies_file else None
        if path and path.parent.resolve() == self.paths.authentication_dir.resolve():
            try:
                path.unlink(missing_ok=True)
                path.with_name(path.name + ".dpapi").unlink(missing_ok=True)
            except OSError as exc:
                self._show_background_error("Cookie removal failed", str(exc))
                return
        self.settings = self.settings.with_updates(cookies_file=None)
        self.settings_store.save(self.settings)
        self.window.settings_page.load_settings(self.settings.to_dict())
        self._refresh_cookie_health_badge()

    def _refresh_cookie_health_badge(self) -> CookieHealthReport:
        browser_choice = None
        if hasattr(self.window, "settings_page") and hasattr(
            self.window.settings_page, "browser_cookies"
        ):
            browser_choice = (
                self.window.settings_page.browser_cookies.currentData()
                or self.settings.browser_cookies
            )
        else:
            browser_choice = self.settings.browser_cookies

        candidates: list[str | Path | None] = [
            self.settings.cookies_file,
            getattr(self, "_session_cookies_file", None),
            self.paths.authentication_dir / "browser_session_cookies.txt",
        ]
        report = inspect_cookie_health(candidates, browser_name=str(browser_choice or "") or None)
        if hasattr(self.window, "settings_page"):
            is_live_flag: bool | None = (
                True
                if report.is_live
                else (False if (report.total_cookies > 0 or self.settings.cookies_file) else None)
            )
            self.window.settings_page.set_cookie_status(report.summary, is_live=is_live_flag)
        return report

    @Slot()
    def check_cookie_live(self) -> None:
        report = self._refresh_cookie_health_badge()
        sources_text = (
            ", ".join(report.sources_checked)
            if report.sources_checked
            else tr("None configured")
        )
        platforms_text = (
            ", ".join(report.authenticated_platforms)
            if report.authenticated_platforms
            else tr("No logged-in platform session tokens detected")
        )
        domains_text = (
            ", ".join(report.domains[:10])
            + (f" (+{len(report.domains) - 10} more)" if len(report.domains) > 10 else "")
            if report.domains
            else tr("None")
        )
        lines = [
            f"Status: {report.summary}",
            "",
            f"Sources Checked: {sources_text}",
            f"Live / Unexpired Cookies: {report.live_cookies:,}",
            f"Expired Cookies: {report.expired_cookies:,}",
            f"Total Records: {report.total_cookies:,}",
            f"Authenticated Sessions: {platforms_text}",
            f"Domains: {domains_text}",
        ]

        test_url = ""
        if hasattr(self.window.settings_page, "auth_test_url"):
            test_url = self.window.settings_page.auth_test_url.text().strip()
        if test_url:
            lines.extend(["", f"Also verifying protected URL access for:\n{test_url}"])

        body = "\n".join(lines)
        if report.is_live:
            QMessageBox.information(self.window, tr("Cookie Live Status"), body)
        else:
            QMessageBox.warning(self.window, tr("Cookie Live Status"), body)

        if test_url:
            self.test_authentication(test_url)

    @Slot(str)
    def test_authentication(self, url: str) -> None:
        if url:
            self._analyze_url(url, auth_test=True)

    @Slot()
    def clear_thumbnail_cache(self) -> None:
        removed = self.thumbnail_cache.clear()
        self.window.settings_page.show_saved(f"Removed {removed} cached thumbnail(s)")

    @Slot()
    def refresh_extractors(self) -> None:
        def run() -> None:
            try:
                names = [
                    item.description
                    for item in self.analyzer.list_supported_extractors()
                    if item.working
                ]
                self.bridge.extractors_ready.emit(names)
            except Exception as exc:
                self.bridge.background_error.emit("Extractor list unavailable", str(exc))

        threading.Thread(target=run, name="mediaforge-extractors", daemon=True).start()

    @Slot()
    def refresh_diagnostics(self) -> None:
        def run() -> None:
            try:
                diagnostics = collect_environment_diagnostics(
                    working_directory=self.paths.application_dir,
                    tool_overrides={
                        key: value
                        for key, value in {
                            "yt-dlp": self.settings.ytdlp_path,
                            "ffmpeg": self.settings.ffmpeg_path or _find_ffmpeg(),
                            "aria2c": _find_aria2c(),
                        }.items()
                        if value
                    },
                )
                self.bridge.diagnostics_ready.emit(diagnostics)
            except Exception as exc:
                self.bridge.background_error.emit("Diagnostics unavailable", str(exc))

        threading.Thread(target=run, name="mediaforge-diagnostics", daemon=True).start()

    @Slot(object)
    def _diagnostics_ready(self, diagnostics: object) -> None:
        if not isinstance(diagnostics, EnvironmentDiagnostics):
            return
        self._diagnostics = diagnostics
        self.window.about_page.set_tools(
            {name: tool.to_dict() for name, tool in diagnostics.tools.items()}
        )

    @Slot()
    def copy_diagnostics(self) -> None:
        if self._diagnostics is None:
            self.window.set_status("Diagnostics are still loading", 4000)
            return
        self.copy_text(format_environment_report(self._diagnostics))
        self.window.set_status("Diagnostics copied", 4000)

    @Slot()
    def export_diagnostics(self) -> None:
        destination, _ = QFileDialog.getSaveFileName(
            self.window, "Export diagnostics", "mediaforge-diagnostics.log", "Log files (*.log)"
        )
        if destination:
            try:
                export_sanitized_logs(iter_log_files(self.log_file), destination)
                self.window.settings_page.show_saved(tr("Diagnostics exported"))
            except OSError as exc:
                self._show_background_error("Export failed", str(exc))

    @Slot()
    def show_ytdlp_version(self) -> None:
        """Check for and apply hot-swappable updates to yt-dlp and gallery-dl."""
        if self._has_active_downloads():
            QMessageBox.information(
                self.window,
                tr("Downloads In Progress"),
                tr(
                    "Please pause or wait for active downloads to finish before updating "
                    "the extraction engines."
                ),
            )
            return
        self.window.set_status(
            tr("Checking & updating extraction engines (yt-dlp, gallery-dl)…"), 8000
        )

        def run() -> None:
            try:
                report = self.engine_updater.update_engines()
                self.bridge.engine_update_finished.emit(report)
            except Exception as exc:
                self.bridge.background_error.emit("Engine update failed", str(exc))

        threading.Thread(target=run, name="mediaforge-engine-updater", daemon=True).start()

    @Slot(object)
    def _on_engine_update_finished(self, report: object) -> None:
        if not isinstance(report, EngineUpdateReport):
            return
        self.refresh_extractors()
        self.refresh_diagnostics()
        self.window.set_status(report.message, 6000)
        if report.success:
            self.window.settings_page.show_saved(report.message)
            QMessageBox.information(self.window, tr("Engine Update"), report.message)
        else:
            self._show_background_error("Engine Update Failed", f"{report.message}\n\n{report.details}")

    @Slot()
    def check_for_app_updates(self) -> None:
        """Check GitHub Releases for a newer MediaForge application version."""
        self.window.set_status(tr("Checking for MediaForge application updates…"), 6000)

        def run() -> None:
            try:
                result = self.app_updater.check_for_app_update(
                    repo=getattr(self.settings, "release_repo", None)
                )
                self.bridge.app_update_check_finished.emit(result)
            except Exception as exc:
                self.bridge.background_error.emit("App update check failed", str(exc))

        threading.Thread(target=run, name="mediaforge-app-update-check", daemon=True).start()

    @Slot(object)
    def _on_app_update_check_finished(self, result: object) -> None:
        if not isinstance(result, AppUpdateCheckResult):
            return
        self.window.set_status(result.message, 6000)
        if result.error:
            QMessageBox.warning(
                self.window,
                tr("Application Update"),
                f"{result.message}\n\n{result.error}",
            )
            return

        if not result.update_available or result.release is None:
            QMessageBox.information(self.window, tr("Application Update"), result.message)
            return

        release = result.release
        notes = release.release_notes.strip()
        if len(notes) > 800:
            notes = notes[:800] + "…"
        body_text = (
            f"{result.message}\n\n"
            f"Current version: v{result.current_version}\n"
            f"Latest version: v{release.version}\n"
        )
        if notes:
            body_text += f"\nWhat's New:\n{notes}\n"

        if release.installer_url:
            body_text += "\nWould you like to download and install this update now?"
            answer = QMessageBox.question(
                self.window,
                tr("MediaForge Update Available"),
                body_text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.window.set_status(
                    tr("Downloading MediaForge v{ver} installer…", ver=release.version), 15000
                )

                def download_worker() -> None:
                    try:
                        installer_path = self.app_updater.download_installer(release)
                        self.bridge.app_update_install_finished.emit(installer_path)
                    except Exception as exc:
                        self.bridge.background_error.emit("Update download failed", str(exc))

                threading.Thread(
                    target=download_worker, name="mediaforge-app-update-dl", daemon=True
                ).start()
        else:
            QMessageBox.information(self.window, tr("MediaForge Update Available"), body_text)

    @Slot(object)
    def _on_app_update_install_finished(self, installer_path: object) -> None:
        if not isinstance(installer_path, Path):
            return
        self.window.set_status(tr("Launching MediaForge installer upgrade…"), 6000)
        if self.app_updater.launch_installer_upgrade(installer_path, silent=True):
            self.quit_application()
        else:
            open_file(installer_path)

    @Slot(tuple)
    def _handle_network_restored(self, job_ids: tuple[UUID, ...]) -> None:
        if not getattr(self.settings, "auto_resume_on_reconnect", True):
            return
        resumed = 0
        for jid in job_ids:
            job = self.queue.get(jid)
            if job is None:
                continue
            try:
                if job.state is JobState.PAUSED:
                    self.queue.resume(jid)
                    resumed += 1
                elif job.state is JobState.FAILED:
                    self.queue.retry(jid)
                    resumed += 1
            except Exception:
                continue
        if resumed:
            self.window.set_status(
                tr("Network reconnected — automatically resumed {count} download(s)", count=resumed),
                6000,
            )

    @Slot(str)
    def copy_text(self, text: str) -> None:
        self.app.clipboard().setText(text)

    @Slot()
    def paste_clipboard(self) -> None:
        self.window.home_page.set_url_text(self.app.clipboard().text())

    @Slot(str, str)
    def _show_background_error(self, title: str, detail: str) -> None:
        QMessageBox.warning(self.window, tr(title), tr(detail))

    def _refresh_all_views(self) -> None:
        self.window.settings_page.load_settings(self.settings.to_dict())
        self._refresh_cookie_health_badge()
        self.window.home_page.set_defaults(
            self.settings.download_directory,
            self.settings.default_quality,
            self.settings.default_container,
            embed_metadata=self.settings.embed_metadata,
            embed_thumbnail=self.settings.embed_thumbnail,
            download_subtitles=self.settings.download_subtitles,
        )
        self.refresh_queue()
        self.refresh_history()
        self.refresh_sources()

    @Slot()
    def shutdown(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        with self._tokens_lock:
            tokens = tuple(self._tokens.values())
        for token in tokens:
            token.cancel("Application closing")
        if self.settings.remember_window_position:
            try:
                self.settings = self.settings.with_updates(**self.window.window_state_values())
                self.settings_store.save(self.settings)
            except Exception:
                self.logger.exception("Could not save window state")
        for _idx, thread in self._worker_threads:
            thread.join(timeout=0.6)
        try:
            for job in self.queue.list_jobs():
                snapshot = job.to_dict()
                if snapshot.get("state") in (
                    JobState.DOWNLOADING.value,
                    JobState.ANALYZING.value,
                    JobState.POST_PROCESSING.value,
                ):
                    snapshot["state"] = JobState.QUEUED.value
                self.database.save_job(snapshot)
        except Exception as exc:
            self.logger.debug("Could not persist final queue state on shutdown: %s", exc)
        if hasattr(self, "browser_bridge"):
            self.browser_bridge.stop()
        if hasattr(self, "clipboard_monitor"):
            self.clipboard_monitor.enabled = False
        if hasattr(self, "tray_manager") and self.tray_manager:
            self.tray_manager.hide()
        if hasattr(self, "mini_widget") and self.mini_widget is not None:
            with suppress(Exception):
                self.mini_widget.close()
        if not any(thread.is_alive() for _idx, thread in self._worker_threads):
            self.database.close()

    @Slot(dict)
    def _handle_browser_download(self, payload: dict[str, Any]) -> None:
        """Handle incoming download request from browser extension."""
        from mediaforge.services.browser_bridge import sanitize_bridge_url

        if str(payload.get("action") or "").strip().lower() == "focus":
            if not self.window.isVisible():
                self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
            return

        allow_playlist = bool(payload.get("allow_playlist", False))
        page_url = str(payload.get("page_url") or "").strip()
        url = sanitize_bridge_url(
            str(payload.get("url") or "").strip(),
            page_url,
            allow_playlist=allow_playlist,
        )
        if not url:
            return

        try:
            from mediaforge.downloader.site_headers import register_dynamic_headers

            register_dynamic_headers(
                url,
                payload.get("request_headers") or payload.get("headers"),
                page_url=page_url,
            )
        except Exception as exc:
            self.logger.debug("Could not register dynamic headers: %s", exc)

        netscape_cookies = payload.get("netscape_cookies")
        cookie_sync_done: threading.Event | None = None
        if netscape_cookies and isinstance(netscape_cookies, str) and len(netscape_cookies) > 20:
            session_cookie_file = self.paths.authentication_dir / "browser_session_cookies.txt"
            self._session_cookies_file = str(session_cookie_file)
            cookie_sync_done = threading.Event()
            bridge_obj = getattr(self, "bridge", None)
            logger_obj = getattr(self, "logger", None)

            def _persist_cookies_bg(
                cookie_path: Path = session_cookie_file,
                raw_cookies: str = netscape_cookies,
                done_event: threading.Event = cookie_sync_done,
            ) -> None:
                try:
                    merged = merge_netscape_cookies(cookie_path, raw_cookies)
                    if merged == 0:
                        cookie_path.parent.mkdir(parents=True, exist_ok=True)
                        cookie_path.write_text(raw_cookies, encoding="utf-8")
                        with suppress(OSError):
                            restrict_cookie_file_permissions(cookie_path)
                        save_protected_cookie_vault(cookie_path, raw_cookies)
                    if bridge_obj is not None and hasattr(bridge_obj, "cookie_health_changed"):
                        bridge_obj.cookie_health_changed.emit()
                except Exception as exc:
                    if logger_obj is not None:
                        logger_obj.debug("Could not cache browser session cookies: %s", exc)
                finally:
                    done_event.set()

            threading.Thread(
                target=_persist_cookies_bg,
                name="mediaforge-cookie-sync",
                daemon=True,
            ).start()

        action = str(payload.get("action") or "download")
        auto_start = bool(payload.get("auto_start", False))
        is_hidden = bool(self.window.isHidden())
        is_minimized = bool(getattr(self.window, "isMinimized", lambda: False)())
        is_background = is_hidden or is_minimized
        is_window_active = bool(getattr(self.window, "isActiveWindow", lambda: not is_background)())

        if action == "analyze" or not auto_start:
            if cookie_sync_done is not None:
                cookie_sync_done.wait(timeout=1.5)
            if not self.window.isVisible():
                self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
            self.window.show_page("home")
            self.window.home_page.set_url_text(url)
            self._analyze_url(url)
            title = str(payload.get("title") or payload.get("display_title") or url)
            self.window.set_status(f"Received stream from browser: {title}", 5000)
        else:
            skip_confirm_active = time.monotonic() < getattr(self, "_confirm_bypass_until", 0.0)
            if getattr(self.settings, "confirm_downloads", True) and not skip_confirm_active:
                needs_topmost = is_background or not is_window_active
                if not is_background and is_window_active:
                    self.window.raise_()
                    self.window.activateWindow()

                initial_title = str(payload.get("display_title") or payload.get("title") or "")
                if not initial_title or initial_title == url:
                    try:
                        from urllib.parse import unquote, urlsplit
                        p = unquote(urlsplit(url).path.strip("/"))
                        initial_title = p.split("/")[-1] if p else "download"
                    except Exception:
                        initial_title = "download"

                from mediaforge.ui.dialogs import DownloadConfirmDialog

                dialog = DownloadConfirmDialog(
                    url=url,
                    filename=initial_title,
                    default_directory=Path(self.settings.download_directory),
                    filesize=payload.get("filesize") or payload.get("content_length"),
                    parent=None if needs_topmost else self.window,
                    category_routing_enabled=getattr(self.settings, "category_routing_enabled", True),
                )
                if needs_topmost:
                    dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
                dialog.show()
                dialog.raise_()
                dialog.activateWindow()
                try:
                    import ctypes
                    hwnd = int(dialog.winId())
                    ctypes.windll.user32.BringWindowToTop(hwnd)
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
                except Exception:
                    pass

                dialog.exec()

                if dialog.action == "cancel":
                    if not is_background:
                        self.window.set_status(tr("Download cancelled"), 3000)
                    return

                if cookie_sync_done is not None:
                    cookie_sync_done.wait(timeout=1.5)

                if dialog.action == "start" and dialog.auto_accept_batch_minutes > 0:
                    self._confirm_bypass_until = (
                        time.monotonic() + float(dialog.auto_accept_batch_minutes) * 60.0
                    )

                chosen_title = dialog.file_name or initial_title
                chosen_dir = dialog.target_directory

                payload_copy = dict(payload)
                payload_copy["output_directory"] = str(chosen_dir)
                _apply_clean_browser_output_template(payload_copy, chosen_title)

                options = self._download_options(payload_copy)
                request = DownloadRequest(
                    url=url,
                    options=options,
                    display_title=chosen_title,
                )
                job = DownloadJob(request)
                payload_mime = str(payload.get("mime") or "").strip()
                if payload_mime and is_generic_file(payload_mime, url):
                    job.attach_metadata(
                        MediaMetadata(
                            media_id=url,
                            source_url=url,
                            title=chosen_title or "download",
                            extractor="direct_file",
                            webpage_url=page_url or url,
                            media_type=MediaType.FILE,
                        )
                    )

                should_enqueue = (dialog.action == "start")
                self.queue.add(job, enqueue=should_enqueue)
                if not should_enqueue:
                    try:
                        self.queue.pause(job.job_id)
                    except Exception:
                        pass

                if not is_background:
                    self.window.show_page("queue")
                if should_enqueue:
                    if not is_background:
                        self.window.set_status(f"Started download: {chosen_title}", 5000)
                    else:
                        self.notify(tr("Download Started"), chosen_title, is_error=False)
                else:
                    if not is_background:
                        self.window.set_status(f"Added to queue (paused): {chosen_title}", 5000)
                    else:
                        self.notify(tr("Added to Queue (Paused)"), chosen_title, is_error=False)
                return

            if cookie_sync_done is not None:
                cookie_sync_done.wait(timeout=1.5)
            payload_copy = dict(payload)
            title = str(payload_copy.get("title") or payload_copy.get("display_title") or url)
            if getattr(self.settings, "category_routing_enabled", True) and not payload_copy.get(
                "output_directory"
            ):
                from mediaforge.services.automation import CategoryRouter

                routed_dir = CategoryRouter.resolve_directory(
                    Path(self.settings.download_directory),
                    title,
                    url,
                    enabled=True,
                )
                with suppress(OSError):
                    routed_dir.mkdir(parents=True, exist_ok=True)
                payload_copy["output_directory"] = str(routed_dir)
            _apply_clean_browser_output_template(payload_copy, title)
            options = self._download_options(payload_copy)
            request = DownloadRequest(
                url=url,
                options=options,
                display_title=title,
            )
            job = DownloadJob(request)
            payload_mime = str(payload.get("mime") or "").strip()
            if payload_mime and is_generic_file(payload_mime, url):
                job.attach_metadata(
                    MediaMetadata(
                        media_id=url,
                        source_url=url,
                        title=title or "download",
                        extractor="direct_file",
                        webpage_url=page_url or url,
                        media_type=MediaType.FILE,
                    )
                )
            self.queue.add(job)
            quality_info = f" ({payload.get('quality')}p)" if payload.get("quality") and payload.get("quality") != "best" else ""
            format_info = f" [{payload.get('quality_label')}]" if payload.get("quality_label") else quality_info

            if is_background:
                self.notify(
                    tr("Download Started"),
                    f"{title}{format_info}",
                    is_error=False,
                )
            else:
                self.window.show_page("queue")
                self.window.set_status(f"Added browser download: {title}{format_info}", 5000)

    @Slot()
    def retry_failed_jobs(self) -> None:
        """Retry every failed job currently in the download queue (one-click from Mini Widget)."""
        retried = 0
        for job in list(self.queue.list_jobs()):
            if job.state is JobState.FAILED:
                self.retry_job(str(job.job_id))
                retried += 1
        if retried:
            self.window.set_status(tr("Retrying {count} failed download(s)", count=retried), 4000)

    @Slot(str)
    def _handle_mini_open_file(self, path_str: str) -> None:
        if not path_str:
            return
        target = Path(path_str)
        if target.exists():
            open_file(target)
        else:
            open_directory(
                target.parent if target.parent.exists() else Path(self.settings.download_directory)
            )

    @Slot(str)
    def _handle_mini_open_folder(self, path_str: str) -> None:
        if path_str:
            target = Path(path_str)
            folder = target if target.is_dir() else target.parent
            if folder.exists():
                open_directory(folder)
                return
        open_directory(Path(self.settings.download_directory))

    @Slot()
    def _handle_mini_open_main_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()
        self.window.show_page("queue")

    @Slot(list)
    def _handle_mini_urls_dropped(self, urls: list[str]) -> None:
        """Queue valid URLs dropped directly onto the Mini Floating Progress Widget."""
        added = 0
        for raw_url in urls:
            try:
                cleaned = validate_media_url(str(raw_url))
            except Exception as exc:
                self.logger.debug("Ignoring invalid dropped URL %r: %s", raw_url, exc)
                continue
            payload: dict[str, Any] = {"url": cleaned}
            if getattr(self.settings, "category_routing_enabled", True):
                from mediaforge.services.automation import CategoryRouter

                routed_dir = CategoryRouter.resolve_directory(
                    Path(self.settings.download_directory),
                    "",
                    cleaned,
                    enabled=True,
                )
                with suppress(OSError):
                    routed_dir.mkdir(parents=True, exist_ok=True)
                payload["output_directory"] = str(routed_dir)
            options = self._download_options(payload)
            request = DownloadRequest(url=cleaned, options=options)
            self.queue.add(DownloadJob(request))
            added += 1
        if added:
            self.window.set_status(tr("Queued {count} dropped link(s)", count=added), 4000)

    @Slot(int, int)
    def _handle_mini_position_changed(self, x: int, y: int) -> None:
        """Persist dragged Mini Floating Progress Widget coordinates across restarts."""
        try:
            self.settings = self.settings.with_updates(mini_widget_x=int(x), mini_widget_y=int(y))
            self.settings_store.save(self.settings)
        except Exception as exc:
            self.logger.debug("Could not persist mini widget position: %s", exc)

    @Slot(str)
    def _handle_clipboard_url(self, url: str) -> None:
        """Handle media URL copied to system clipboard."""
        if not self.window.home_page.current_text():
            self.window.home_page.set_url_text(url)
        self.window.set_status(f"Detected media URL in clipboard: {url[:60]}…", 4000)


def _parse_rate_limit(value: str | None) -> int | None:
    if not value:
        return None
    normalized = value.strip().upper().replace("IB", "").replace("B", "")
    multiplier = 1
    if normalized.endswith("K"):
        multiplier, normalized = 1024, normalized[:-1]
    elif normalized.endswith("M"):
        multiplier, normalized = 1024**2, normalized[:-1]
    elif normalized.endswith("G"):
        multiplier, normalized = 1024**3, normalized[:-1]
    try:
        result = int(float(normalized) * multiplier)
    except ValueError as exc:
        raise ValueError("Bandwidth limit must look like 500K, 5M, or 1G") from exc
    if result <= 0:
        raise ValueError("Bandwidth limit must be positive")
    return result


def _find_bundled_tool(exe_name: str, *, include_dev_packaging: bool = True) -> str | None:
    """Locate a bundled tool executable shipped beside MediaForge.exe."""
    candidates = [
        Path(sys.executable).parent / "tools" / exe_name,
        Path(sys.executable).parent / exe_name,
        Path(sys.executable).parent / "_internal" / "tools" / exe_name,
        Path(sys.executable).parent / "_internal" / exe_name,
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend(
            [
                Path(meipass) / "tools" / exe_name,
                Path(meipass) / exe_name,
            ]
        )
    if include_dev_packaging:
        candidates.append(
            Path(__file__).resolve().parent.parent.parent.parent / "packaging" / "tools" / exe_name
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def _find_aria2c(environ: Mapping[str, str] | None = None) -> str | None:
    """Find aria2c: bundled tools first when frozen, else PATH / WinGet / bundled fallback."""

    if (
        environ is None
        and getattr(sys, "frozen", False)
        and (bundled := _find_bundled_tool("aria2c.exe", include_dev_packaging=False))
    ):
        return bundled

    env = os.environ if environ is None else environ
    if resolved := shutil.which("aria2c", path=env.get("PATH")):
        return resolved

    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        local_root = Path(local_app_data)
        link = local_root / "Microsoft" / "WinGet" / "Links" / "aria2c.exe"
        if link.is_file():
            return str(link.resolve())
        packages = local_root / "Microsoft" / "WinGet" / "Packages"
        if packages.is_dir():
            for package in packages.glob("aria2.aria2_*"):
                try:
                    executable = next(package.rglob("aria2c.exe"), None)
                except OSError:
                    continue
                if executable is not None and executable.is_file():
                    return str(executable.resolve())

    return _find_bundled_tool("aria2c.exe", include_dev_packaging=(environ is None))


def _find_ffmpeg(environ: Mapping[str, str] | None = None) -> str | None:
    """Find ffmpeg: bundled tools first when frozen, else PATH / WinGet / bundled fallback."""

    if (
        environ is None
        and getattr(sys, "frozen", False)
        and (bundled := _find_bundled_tool("ffmpeg.exe", include_dev_packaging=False))
    ):
        return bundled

    env = os.environ if environ is None else environ
    if resolved := shutil.which("ffmpeg", path=env.get("PATH")):
        return resolved

    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        local_root = Path(local_app_data)
        link = local_root / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
        if link.is_file():
            return str(link.resolve())
        packages = local_root / "Microsoft" / "WinGet" / "Packages"
        if packages.is_dir():
            for package in packages.glob("*ffmpeg*"):
                try:
                    executable = next(package.rglob("ffmpeg.exe"), None)
                except OSError:
                    continue
                if executable is not None and executable.is_file():
                    return str(executable.resolve())

    return _find_bundled_tool("ffmpeg.exe", include_dev_packaging=(environ is None))


def _youtube_profile_tabs(metadata: MediaMetadata) -> tuple[MediaEntry, ...]:
    """Return media-bearing tabs when a bare YouTube profile resolves recursively."""

    if metadata.extractor.casefold() != "youtubetab" or metadata.media_type not in {
        MediaType.PROFILE,
        MediaType.CHANNEL,
    }:
        return ()
    accepted: list[MediaEntry] = []
    for entry in metadata.entries:
        if not entry.url:
            return ()
        try:
            parts = urlsplit(entry.url)
        except ValueError:
            return ()
        hostname = (parts.hostname or "").casefold()
        tab_name = parts.path.rstrip("/").rsplit("/", 1)[-1].casefold()
        if not (hostname == "youtube.com" or hostname.endswith(".youtube.com")):
            return ()
        if tab_name not in {"videos", "shorts", "streams"}:
            return ()
        accepted.append(entry)
    return tuple(accepted)


def _instagram_profile_tabs(metadata: MediaMetadata) -> tuple[MediaEntry, ...]:
    """Return selectable tabs when an Instagram profile root is analyzed."""
    if metadata.extractor != "gallery-dl:instagram:profile_tabs" or metadata.media_type is not MediaType.PROFILE:
        return ()
    return tuple(entry for entry in metadata.entries if entry.url)


def _facebook_profile_tabs(metadata: MediaMetadata) -> tuple[MediaEntry, ...]:
    """Return selectable tabs when a Facebook profile root is analyzed."""
    if metadata.extractor != "gallery-dl:facebook:profile_tabs" or metadata.media_type is not MediaType.PROFILE:
        return ()
    return tuple(entry for entry in metadata.entries if entry.url)


def _profile_tabs(metadata: MediaMetadata) -> tuple[MediaEntry, ...]:
    """Return selectable profile tabs for supported platforms (YouTube, Instagram, Facebook)."""
    return (
        _youtube_profile_tabs(metadata)
        or _instagram_profile_tabs(metadata)
        or _facebook_profile_tabs(metadata)
    )


def _is_bare_youtube_profile_url(url: str) -> bool:
    """Identify profile roots that require tab selection, including Quick Download."""

    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    hostname = (parts.hostname or "").casefold()
    if not (hostname == "youtube.com" or hostname.endswith(".youtube.com")):
        return False
    segments = tuple(segment for segment in parts.path.split("/") if segment)
    if len(segments) == 1:
        return segments[0].startswith("@")
    return len(segments) == 2 and segments[0].casefold() in {"channel", "c", "user"}


def _is_tiktok_profile_url(url: str) -> bool:
    """Identify TikTok user profiles and collections that should be analyzed before queuing."""

    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    hostname = (parts.hostname or "").casefold()
    if hostname in {"vt.tiktok.com", "vm.tiktok.com"}:
        return False
    if not (hostname == "tiktok.com" or hostname.endswith(".tiktok.com")):
        return False
    segments = tuple(segment for segment in parts.path.split("/") if segment)
    if len(segments) == 1:
        return segments[0].startswith("@")
    return (
        len(segments) >= 2
        and segments[0].startswith("@")
        and segments[1].casefold() in {"collection", "playlist"}
    )


def _combine_profile_tabs(
    root_metadata: MediaMetadata, tabs: tuple[MediaMetadata, ...]
) -> tuple[MediaMetadata, dict[int, str]]:
    entries = tuple(entry for tab in tabs for entry in tab.entries)
    extra_updates: dict[str, Any] = {}
    if root_metadata.extractor == "gallery-dl:instagram:profile_tabs":
        extra_updates["extractor"] = "gallery-dl:instagram:user"
        extra_updates["media_type"] = MediaType.COLLECTION
    elif root_metadata.extractor == "gallery-dl:facebook:profile_tabs":
        extra_updates["extractor"] = "gallery-dl:facebook:user"
        extra_updates["media_type"] = MediaType.COLLECTION
    combined = replace(
        root_metadata,
        title=f"{root_metadata.title} — Profile media",
        entries=entries,
        playlist_count=len(entries),
        **extra_updates,
    )
    sources = {id(entry): tab.source_url for tab in tabs for entry in tab.entries}
    return combined, sources


def _group_profile_entries(
    entries: tuple[MediaEntry, ...], sources: Mapping[int, str]
) -> dict[str, list[MediaEntry]]:
    grouped: dict[str, list[MediaEntry]] = {}
    for entry in entries:
        source_url = sources.get(id(entry))
        if source_url:
            grouped.setdefault(source_url, []).append(entry)
    return grouped


def _collection_output_directory(base_directory: Path, metadata: MediaMetadata) -> Path:
    title = sanitize_filename(
        metadata.title,
        replacement=" ",
        max_length=110,
        fallback="Collection",
    )
    identifier = sanitize_filename(
        metadata.media_id,
        replacement="_",
        max_length=36,
        fallback="collection",
    )
    folder = title
    if identifier.casefold() not in title.casefold():
        folder = sanitize_filename(
            f"{title} [{identifier}]",
            replacement=" ",
            max_length=150,
            fallback="Collection",
        )
    return base_directory.expanduser() / folder


def _collection_child_snapshots(job: DownloadJob) -> list[dict[str, Any]]:
    items, progress_by_id = job.collection_snapshot()
    if not items:
        if not (job.request.options.allow_playlist and len(progress_by_id) > 1):
            return []
    known_ids = {item.media_id for item in items}
    ordered_items: list[tuple[str, str, str | None, int | None]] = [
        (item.media_id, item.title, item.url, item.index) for item in items
    ]
    for item_id, event in progress_by_id.items():
        if item_id not in known_ids:
            ordered_items.append(
                (item_id, event.item_title or item_id, event.item_url, event.item_index)
            )
    order = {item_id: position for position, (item_id, *_rest) in enumerate(ordered_items)}
    started_positions = {order[item_id] for item_id in progress_by_id if item_id in order}
    latest_item_id = job.latest_progress.item_id if job.latest_progress else None
    children: list[dict[str, Any]] = []
    for position, (item_id, original_title, original_url, original_index) in enumerate(
        ordered_items
    ):
        progress = progress_by_id.get(item_id)
        title = (progress.item_title if progress else None) or original_title
        url = (progress.item_url if progress else None) or original_url or job.request.url
        item_index = (
            progress.item_index
            if progress and progress.item_index is not None
            else original_index or position + 1
        )
        later_item_started = any(started > position for started in started_positions)
        message = progress.message if progress else None
        if message == "Already downloaded":
            state, stage, status_text = "skipped", "skipped", tr("Already downloaded")
        elif (progress and progress.stage is DownloadStage.FAILED) or (
            job.state is JobState.FAILED and item_id == latest_item_id
        ):
            state, stage, status_text = "failed", "failed", tr("Failed")
        elif job.state is JobState.CANCELLED and item_id == latest_item_id:
            state, stage, status_text = "cancelled", "cancelled", tr("Cancelled")
        elif job.state is JobState.COMPLETED:
            if progress:
                state, stage, status_text = "completed", "completed", tr("Completed")
            else:
                state, stage, status_text = "not_processed", "not_processed", tr("Not processed")
        elif progress and later_item_started:
            state, stage, status_text = "completed", "completed", tr("Completed")
        elif progress:
            state = "downloading"
            stage = progress.stage.value
            status_text = tr(stage.replace("_", " ").title())
        else:
            state = "queued" if job.state is JobState.QUEUED else "waiting"
            stage = state
            status_text = tr(state.title())
        percent = progress.percent if progress and progress.percent is not None else 0.0
        if state in {"completed", "skipped"}:
            percent = 100.0
        error = job.error if state == "failed" else None
        children.append(
            {
                "id": str(job.job_id),
                "parent_id": str(job.job_id),
                "item_id": item_id,
                "item_index": item_index,
                "title": f"{item_index}. {title}",
                "url": url,
                "state": state,
                "stage": stage,
                "status_text": status_text,
                "result_status": "skipped" if state == "skipped" else None,
                "message": message,
                "progress": percent,
                "downloaded_bytes": progress.downloaded_bytes if progress else 0,
                "total_bytes": progress.best_total_bytes if progress else None,
                "speed": progress.speed_bytes_per_second if progress else None,
                "eta": progress.eta_seconds if progress else None,
                "destination": str(job.request.options.output_directory),
                "output_path": (str(progress.filename) if progress and progress.filename else None),
                "platform": job.metadata.extractor if job.metadata else "",
                "error_category": error.category.value if error else None,
                "error": error.message if error else None,
                "technical_details": error.technical_details if error else None,
                "is_child": True,
            }
        )
    return children


def _resolve_queue_item_title(job: DownloadJob, metadata: Any | None) -> str:
    req_title = job.request.display_title
    meta_title = getattr(metadata, "title", None) if metadata else None
    if req_title:
        clean_meta = str(meta_title or "").strip().casefold()
        if "[" in req_title or not meta_title or clean_meta.startswith(("video by ", "reel by ", "post by ")):
            return req_title
    return meta_title or req_title or job.request.url


def _queue_snapshot(job: DownloadJob) -> dict[str, Any]:
    progress = job.latest_progress
    result = job.result
    metadata = job.metadata or (result.metadata if result else None)
    output = str(result.output_files[0]) if result and result.output_files else None
    error = job.error
    children = _collection_child_snapshots(job)
    if children:
        output = None
    percent = progress.percent if progress and progress.percent is not None else 0.0
    downloaded_bytes = (
        progress.downloaded_bytes if progress else (result.bytes_downloaded if result else 0)
    )
    total_bytes = progress.best_total_bytes if progress else None
    speed = progress.speed_bytes_per_second if progress else None
    eta = progress.eta_seconds if progress else None
    status_text: str | None = None
    if children:
        completed = sum(str(child.get("state")) in {"completed", "skipped"} for child in children)
        active = next(
            (
                child
                for child in children
                if str(child.get("state")) in {"downloading", "post_processing"}
            ),
            None,
        )
        percent = sum(float(child.get("progress", 0.0)) for child in children) / len(children)
        downloaded_bytes = sum(int(child.get("downloaded_bytes", 0)) for child in children)
        known_totals = [
            int(child["total_bytes"]) for child in children if child.get("total_bytes") is not None
        ]
        total_bytes = sum(known_totals) if len(known_totals) == len(children) else None
        speed = active.get("speed") if active else None
        eta = active.get("eta") if active else None
        if job.state in {JobState.DOWNLOADING, JobState.POST_PROCESSING}:
            current = int(active.get("item_index", completed + 1)) if active else completed + 1
            status_text = tr(
                "Downloading {current} of {total}",
                current=min(current, len(children)),
                total=len(children),
            )
        elif job.state is JobState.COMPLETED:
            status_text = tr(
                "Completed {completed} of {total}", completed=completed, total=len(children)
            )
        elif job.state is JobState.FAILED:
            status_text = tr(
                "Failed after {completed} of {total}",
                completed=completed,
                total=len(children),
            )
        else:
            status_text = tr(
                "{state} · {count} items",
                state=tr(job.state.value.replace("_", " ").title()),
                count=len(children),
            )
    elif job.state is JobState.COMPLETED:
        percent = 100.0
        downloaded_bytes = max(
            downloaded_bytes,
            result.bytes_downloaded if result else 0,
            job.verified_size_bytes or 0,
        )
        if downloaded_bytes <= 0 and output:
            with suppress(OSError):
                downloaded_bytes = Path(output).stat().st_size
        total_bytes = downloaded_bytes if downloaded_bytes > 0 else total_bytes
        speed = None
        eta = None
    return {
        "id": str(job.job_id),
        "title": _resolve_queue_item_title(job, metadata),
        "url": job.request.url,
        "state": job.state.value,
        "stage": (
            job.state.value
            if job.is_terminal
            else (progress.stage.value if progress else job.state.value)
        ),
        "status_text": status_text,
        "result_status": result.status.value if result else None,
        "message": progress.message if progress else None,
        "progress": percent,
        "downloaded_bytes": downloaded_bytes,
        "total_bytes": total_bytes,
        "speed": speed,
        "eta": eta,
        "connection_count": (
            int(active.get("connection_count", 1))
            if (children and active)
            else (progress.connection_count if progress else 1)
        ),
        "transfer_engine": progress.transfer_engine if progress else None,
        "transfer_protocol": progress.transfer_protocol if progress else None,
        "destination": str(job.request.options.output_directory),
        "output_path": output
        or (str(progress.filename) if progress and progress.filename else None),
        "mode": job.request.options.mode.value,
        "container": (
            job.request.options.audio_format.value
            if job.request.options.mode is DownloadMode.AUDIO
            else job.request.options.container.value
        ),
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
        "completed_at": job.finished_at.isoformat() if job.finished_at else None,
        "date_download": (job.finished_at or job.updated_at or job.created_at).isoformat(),
        "attempts": job.attempt_count,
        "platform": metadata.extractor if metadata else "",
        "error_category": error.category.value if error else None,
        "error": error.message if error else None,
        "technical_details": error.technical_details if error else None,
        "children": children,
    }


__all__ = ["ApplicationController"]
