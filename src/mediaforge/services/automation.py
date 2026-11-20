"""Enterprise Download Automation Services (Phase 4 & Phase 5).

Provides modular domain coordinators for:
1. :class:`CategoryRouter` — IDM-style automatic subfolder routing by media/file category
   (``Video``, ``Audio``, ``Programs``, ``Compressed``, ``Disk Images``, ``Documents``).
2. :class:`NetworkConnectivityMonitor` — Zero-intervention network drop detection and
   automatic queue resume/retry upon reconnection.
3. :class:`QueueScheduler` — Time-window queue start/stop scheduling and post-queue
   completion actions (open folder, exit application, system sleep).
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time as dt_time
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QMetaObject, QObject, Qt, QThread, QTimer, Signal, Slot

from mediaforge.services.system import open_directory

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CategoryDescriptor:
    """Metadata describing an IDM-style download category."""

    key: str
    folder_name: str
    display_name: str
    icon_name: str


CATEGORY_VIDEO = CategoryDescriptor("video", "Video", "Video Streams", "video")
CATEGORY_AUDIO = CategoryDescriptor("audio", "Audio", "Audio Files", "music")
CATEGORY_PROGRAMS = CategoryDescriptor("programs", "Programs", "Programs & Applications", "settings")
CATEGORY_COMPRESSED = CategoryDescriptor("compressed", "Compressed", "Compressed Archives", "file")
CATEGORY_DISK_IMAGES = CategoryDescriptor("disk_images", "Disk Images", "Disk Images", "folder")
CATEGORY_DOCUMENTS = CategoryDescriptor("documents", "Documents", "Documents", "file")
CATEGORY_GENERAL = CategoryDescriptor("general", "", "General Files", "intake")

_ALL_CATEGORY_FOLDERS: frozenset[str] = frozenset(
    {
        c.folder_name.casefold()
        for c in (
            CATEGORY_VIDEO,
            CATEGORY_AUDIO,
            CATEGORY_PROGRAMS,
            CATEGORY_COMPRESSED,
            CATEGORY_DISK_IMAGES,
            CATEGORY_DOCUMENTS,
        )
        if c.folder_name
    }
)

_VIDEO_HOSTS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "tiktok.com",
    "facebook.com",
    "fb.watch",
    "twitch.tv",
    "bilibili.com",
    "b23.tv",
    "dailymotion.com",
    "dai.ly",
    "instagram.com",
    "twitter.com",
    "x.com",
    "kisskh",
    "sabayflix",
    "flickreels",
    "rumble.com",
    "odysee.com",
    "streamable.com",
    "vevo.com",
    "vk.com",
    "reddit.com",
    "xiaohongshu.com",
    "xhslink.com",
    "threads.net",
    "threads.com",
    "t.me",
)

_AUDIO_HOSTS: tuple[str, ...] = (
    "soundcloud.com",
    "spotify.com",
    "bandcamp.com",
    "mixcloud.com",
    "audiomack.com",
    "deezer.com",
    "tidal.com",
)

_PROGRAM_EXTS: frozenset[str] = frozenset(
    {"exe", "msi", "msu", "apk", "appx", "msix", "deb", "rpm", "pkg", "jar"}
)
_COMPRESSED_EXTS: frozenset[str] = frozenset(
    {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "zst", "cab", "lzma", "arc"}
)
_DISK_IMAGE_EXTS: frozenset[str] = frozenset(
    {"iso", "img", "bin", "dmg", "vhd", "vhdx", "qcow2", "vdi"}
)
_DOCUMENT_EXTS: frozenset[str] = frozenset(
    {"pdf", "epub", "mobi", "azw3", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "csv"}
)
_VIDEO_EXTS: frozenset[str] = frozenset(
    {"mp4", "mkv", "webm", "avi", "mov", "wmv", "flv", "m4v", "m3u8", "ts", "mpd"}
)
_AUDIO_EXTS: frozenset[str] = frozenset(
    {"mp3", "flac", "wav", "m4a", "aac", "ogg", "opus", "wma"}
)


class CategoryRouter:
    """Routes downloads into organized category subdirectories (IDM Pro style)."""

    @staticmethod
    def classify(
        filename: str = "",
        url: str = "",
        *,
        mode: str = "video",
    ) -> CategoryDescriptor:
        """Classify a download into one of the standard IDM categories."""
        if str(mode).strip().lower() == "audio":
            return CATEGORY_AUDIO

        for candidate in (filename, url):
            if not candidate:
                continue
            clean = candidate.lower().split("?")[0].split("#")[0]
            if "." in clean:
                ext = clean.rsplit(".", 1)[-1].strip()
                if ext in _PROGRAM_EXTS:
                    return CATEGORY_PROGRAMS
                if ext in _COMPRESSED_EXTS:
                    return CATEGORY_COMPRESSED
                if ext in _DISK_IMAGE_EXTS:
                    return CATEGORY_DISK_IMAGES
                if ext in _DOCUMENT_EXTS:
                    return CATEGORY_DOCUMENTS
                if ext in _AUDIO_EXTS:
                    return CATEGORY_AUDIO
                if ext in _VIDEO_EXTS:
                    return CATEGORY_VIDEO

        url_lower = (url or "").lower()
        if any(host in url_lower for host in _AUDIO_HOSTS):
            return CATEGORY_AUDIO
        if any(host in url_lower for host in _VIDEO_HOSTS):
            return CATEGORY_VIDEO

        return CATEGORY_GENERAL

    @classmethod
    def resolve_directory(
        cls,
        base_directory: Path,
        filename: str = "",
        url: str = "",
        *,
        mode: str = "video",
        enabled: bool = True,
    ) -> Path:
        """Return target directory, appending the category subfolder when enabled."""
        base = base_directory.expanduser()
        if not enabled:
            return base
        # Avoid double-nesting if base_directory is already a category subfolder
        if base.name.casefold() in _ALL_CATEGORY_FOLDERS:
            return base
        descriptor = cls.classify(filename, url, mode=mode)
        if not descriptor.folder_name:
            return base
        return base / descriptor.folder_name

    @classmethod
    def is_auto_category_subpath(cls, current_path: Path, base_directory: Path) -> bool:
        """Return True if *current_path* is *base_directory* or one of its standard category subfolders."""
        base = base_directory.expanduser().resolve(strict=False)
        curr = current_path.expanduser().resolve(strict=False)
        if curr == base:
            return True
        if curr.parent == base and curr.name.casefold() in _ALL_CATEGORY_FOLDERS:
            return True
        return False


class NetworkConnectivityMonitor(QObject):
    """Monitors internet connectivity and triggers auto-resume when network recovers."""

    connectivity_changed = Signal(bool)
    connectivity_restored = Signal(tuple)
    _probe_finished = Signal(bool)

    _PROBE_TARGETS: tuple[tuple[str, int], ...] = (
        ("1.1.1.1", 53),
        ("8.8.8.8", 53),
        ("1.0.0.1", 443),
    )

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        poll_interval_ms: int = 6000,
    ) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._is_online: bool = True
        self._interrupted_jobs: set[UUID] = set()
        self._probe_in_flight: bool = False
        self._probe_finished.connect(
            self._apply_connectivity_result, Qt.ConnectionType.QueuedConnection
        )
        self._timer = QTimer(self)
        self._timer.setInterval(max(1000, poll_interval_ms))
        self._timer.timeout.connect(self._poll_connectivity_async)

    @property
    def is_online(self) -> bool:
        with self._lock:
            return self._is_online

    @property
    def interrupted_jobs(self) -> tuple[UUID, ...]:
        with self._lock:
            return tuple(self._interrupted_jobs)

    @classmethod
    def check_online(cls, *, timeout: float = 2.0) -> bool:
        """Perform a fast non-HTTP TCP socket handshake check against public DNS anycast IPs."""
        for host, port in cls._PROBE_TARGETS:
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    return True
            except OSError:
                continue
        return False

    def record_interrupted_job(self, job_id: UUID) -> None:
        """Register a job that failed/paused due to a transient network outage."""
        changed = False
        with self._lock:
            self._interrupted_jobs.add(job_id)
            if self._is_online:
                self._is_online = False
                changed = True
        if changed:
            self.connectivity_changed.emit(False)
        self._safe_start_timer()

    def clear_job(self, job_id: UUID) -> None:
        should_stop = False
        with self._lock:
            self._interrupted_jobs.discard(job_id)
            should_stop = not self._interrupted_jobs and self._is_online
        if should_stop:
            self._safe_stop_timer()

    def _safe_start_timer(self) -> None:
        if self._timer.thread() == QThread.currentThread():
            if not self._timer.isActive():
                self._timer.start()
        else:
            QMetaObject.invokeMethod(self._timer, "start", Qt.ConnectionType.QueuedConnection)

    def _safe_stop_timer(self) -> None:
        if self._timer.thread() == QThread.currentThread():
            if self._timer.isActive():
                self._timer.stop()
        else:
            QMetaObject.invokeMethod(self._timer, "stop", Qt.ConnectionType.QueuedConnection)

    def _poll_connectivity_async(self) -> None:
        """Run network reachability probe off the Qt GUI thread so the UI never freezes."""
        with self._lock:
            if self._probe_in_flight:
                return
            self._probe_in_flight = True

        def _worker() -> None:
            try:
                online = self.check_online(timeout=1.8)
            except Exception:
                online = False
            finally:
                with self._lock:
                    self._probe_in_flight = False
            self._probe_finished.emit(online)

        threading.Thread(
            target=_worker, name="mediaforge-net-probe", daemon=True
        ).start()

    def _poll_connectivity(self) -> None:
        online = self.check_online(timeout=1.8)
        self._apply_connectivity_result(online)

    @Slot(bool)
    def _apply_connectivity_result(self, online: bool) -> None:
        recovered: tuple[UUID, ...] = ()
        became_online = False
        became_offline = False
        with self._lock:
            if online and not self._is_online:
                self._is_online = True
                became_online = True
                recovered = tuple(self._interrupted_jobs)
                self._interrupted_jobs.clear()
            elif not online and self._is_online:
                self._is_online = False
                became_offline = True

        if became_online:
            self.connectivity_changed.emit(True)
            self._safe_stop_timer()
            if recovered:
                logger.info(
                    "Network connectivity restored; auto-resuming %d interrupted download(s)",
                    len(recovered),
                )
                self.connectivity_restored.emit(recovered)
        elif became_offline:
            self.connectivity_changed.emit(False)


def parse_hhmm(value: str | None) -> dt_time | None:
    """Parse 'HH:MM' 24-hour clock string into a datetime.time object, or None."""
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parts = cleaned.split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return dt_time(hour=h, minute=m)
    except ValueError:
        return None
    return None


class QueueScheduler(QObject):
    """Time-of-day scheduler for automatic queue start/stop and post-queue actions."""

    scheduled_start_triggered = Signal()
    scheduled_stop_triggered = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._enabled = False
        self._start_time: dt_time | None = None
        self._stop_time: dt_time | None = None
        self._last_start_date: object = None
        self._last_stop_date: object = None
        self._timer = QTimer(self)
        self._timer.setInterval(30_000)  # Check every 30 seconds
        self._timer.timeout.connect(self._evaluate_schedule)

    def configure(
        self,
        *,
        enabled: bool,
        start_time: str | None = None,
        stop_time: str | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._start_time = parse_hhmm(start_time)
        self._stop_time = parse_hhmm(stop_time)
        if self._enabled and (self._start_time or self._stop_time):
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def check_now(self, now: datetime | None = None) -> str | None:
        """Evaluate whether a scheduled start or stop should fire at *now*."""
        if not self._enabled:
            return None
        current_dt = now or datetime.now()
        today = current_dt.date()
        current_hm = (current_dt.hour, current_dt.minute)

        if (
            self._start_time is not None
            and (self._start_time.hour, self._start_time.minute) == current_hm
            and self._last_start_date != today
        ):
            self._last_start_date = today
            self.scheduled_start_triggered.emit()
            return "start"

        if (
            self._stop_time is not None
            and (self._stop_time.hour, self._stop_time.minute) == current_hm
            and self._last_stop_date != today
        ):
            self._last_stop_date = today
            self.scheduled_stop_triggered.emit()
            return "stop"

        return None

    def _evaluate_schedule(self) -> None:
        self.check_now()

    @staticmethod
    def execute_post_queue_action(
        action: str,
        download_directory: Path,
        *,
        quit_callback: Callable[[], None] | None = None,
    ) -> bool:
        """Execute configured post-queue completion action."""
        normalized = (action or "none").strip().lower()
        if normalized in ("", "none"):
            return False
        if normalized == "open_folder":
            open_directory(download_directory)
            return True
        if normalized == "exit_app":
            if quit_callback is not None:
                quit_callback()
                return True
            return False
        if normalized == "sleep" and os.name == "nt":
            try:
                subprocess.Popen(
                    ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                     close_fds=True,
                )
                return True
            except Exception as exc:
                logger.warning("Could not trigger system sleep: %s", exc)
        return False


__all__ = [
    "CATEGORY_AUDIO",
    "CATEGORY_COMPRESSED",
    "CATEGORY_DISK_IMAGES",
    "CATEGORY_DOCUMENTS",
    "CATEGORY_GENERAL",
    "CATEGORY_PROGRAMS",
    "CATEGORY_VIDEO",
    "CategoryDescriptor",
    "CategoryRouter",
    "NetworkConnectivityMonitor",
    "QueueScheduler",
    "parse_hhmm",
]
