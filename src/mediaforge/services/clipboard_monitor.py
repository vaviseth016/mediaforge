"""Background clipboard watcher for media URLs.

Inspired by Internet Download Manager (IDM)'s clipboard monitoring feature (MonitorUrlClipboard).
When active, automatically catches copied media URLs (YouTube, FlickReels, KissKH, TikTok, etc.)
and triggers a notification or pre-fills the URL intake bar.
"""

from __future__ import annotations

import logging
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QClipboard, QGuiApplication

from mediaforge.downloader.urls import extract_url_candidates, normalize_url_for_dedup

logger = logging.getLogger(__name__)


class ClipboardMonitor(QObject):
    """Monitors system clipboard for downloadable media URLs using native Qt signals."""

    # Emits the detected valid media URL
    url_detected = Signal(str)

    def __init__(self, parent: QObject | None = None, enabled: bool = True) -> None:
        super().__init__(parent)
        self._enabled = enabled
        self._last_seen_key: str | None = None
        self._clipboard: QClipboard | None = None
        self._setup_connection()

    def _setup_connection(self) -> None:
        app = QGuiApplication.instance()
        if app:
            self._clipboard = app.clipboard()
            if self._clipboard:
                self._clipboard.dataChanged.connect(self._on_clipboard_changed)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    def _on_clipboard_changed(self) -> None:
        if not self._enabled or not self._clipboard:
            return

        try:
            text = self._clipboard.text().strip()
        except Exception:
            return

        if not text:
            return

        urls = extract_url_candidates(text, limit=1)
        if not urls:
            return

        url = urls[0]
        # Ignore localhost/loopback bridge URLs (e.g. http://127.0.0.1:8765)
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            if host in ("127.0.0.1", "localhost", "0.0.0.0", "::1"):
                return
        except Exception:
            pass
        try:
            key = normalize_url_for_dedup(url)
        except Exception:
            key = url

        if key == self._last_seen_key:
            return

        self._last_seen_key = key
        logger.info("Clipboard monitor detected URL: %s", url)
        self.url_detected.emit(url)


__all__ = ["ClipboardMonitor"]
