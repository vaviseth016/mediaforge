"""Local HTTP bridge server connecting the MediaForge Browser Extension to the desktop app.

Inspired by IDM's local communication channels (ws://127.0.0.1:1001 and IDMMsgHost).
Enables the MediaForge Chrome/Edge extension and floating video download panel to
transmit detected video streams, page cookies, and headers directly to the desktop app.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from PySide6.QtCore import QCoreApplication, QObject, Signal, Qt, Slot
from PySide6.QtNetwork import QHostAddress
from PySide6.QtWebSockets import QWebSocket, QWebSocketServer

from mediaforge import APP_DISPLAY_NAME, __version__
from mediaforge.core.paths import AppPaths

logger = logging.getLogger(__name__)

DEFAULT_BRIDGE_PORT = 8765
DEFAULT_WS_PORT = 8766
PORT_SCAN_RANGE = 10
MAX_BRIDGE_PAYLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB Zero-Trust payload limit

_ALLOWED_EXTENSION_SCHEMES: frozenset[str] = frozenset(
    {
        "chrome-extension",
        "brave-extension",
        "edge-extension",
        "opera-extension",
        "vivaldi-extension",
        "moz-extension",
        "safari-web-extension",
        "extension",
    }
)
_ALLOWED_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def is_allowed_bridge_origin(origin: str | None) -> bool:
    """Validate that a local bridge request originates from a browser extension or localhost.

    Prevents malicious third-party websites (including sandboxed ``Origin: null`` iframes
    and lookalike hostnames such as ``localhost.evil.com``) from accessing the local bridge,
    while allowing browser extensions and direct local non-browser clients (no Origin header).
    """
    if origin is None:
        return True
    cleaned = origin.strip().casefold()
    if not cleaned:
        return True
    if cleaned == "null":
        return False
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return False
    scheme = parts.scheme.casefold()
    if scheme in _ALLOWED_EXTENSION_SCHEMES:
        return bool(parts.netloc)
    if scheme in ("http", "https"):
        return (parts.hostname or "").casefold() in _ALLOWED_LOCAL_HOSTS
    return False

_UUID_PATH_PATTERN = re.compile(
    r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def sanitize_bridge_url(
    url: str, page_url: str | None = None, *, allow_playlist: bool = False
) -> str:
    """Sanitize incoming stream URL from browser extension.

    Resolves browser-local blob references (e.g. blob:https://www.youtube.com/<uuid>)
    or MSE paths back to the actual webpage URL (e.g. https://www.youtube.com/watch?v=...).
    Also strips auto-generated radio/mix playlists (RD..., UL...) from YouTube watch URLs
    so single video downloads do not unexpectedly trigger massive 50-video playlist downloads.
    """
    cleaned = url.strip()
    if cleaned.startswith("blob:"):
        cleaned = cleaned.removeprefix("blob:").strip()

    # Never overwrite direct streaming manifests (.m3u8, .mpd), media files, magnet links, or generic files
    if cleaned.casefold().startswith("magnet:?"):
        return cleaned
    is_direct_stream = (
        ".m3u8" in cleaned
        or ".mpd" in cleaned
        or bool(
            re.search(
                r"\.(mp4|ts|mkv|webm|m4v|m4a|mp3|flv|iso|img|bin|dmg|pdf|epub|zip|rar|7z|tar|gz|bz2|xz|exe|msi|apk|deb|rpm|torrent)(\?|$)",
                cleaned,
                re.IGNORECASE,
            )
        )
    )
    if is_direct_stream:
        return cleaned

    # Check for MSE blob UUID patterns (like https://www.youtube.com/<uuid>)
    if _UUID_PATH_PATTERN.search(cleaned):
        if page_url and not _UUID_PATH_PATTERN.search(page_url):
            cleaned = page_url.strip()

    if not cleaned.startswith(("http://", "https://")) and page_url:
        cleaned = page_url.strip()

    # Normalize YouTube watch URLs
    try:
        parts = urlsplit(cleaned)
        hostname = (parts.hostname or "").casefold()
        if (hostname == "youtube.com" or hostname.endswith(".youtube.com")) and parts.path == "/watch":
            qs = parse_qs(parts.query, keep_blank_values=True)
            v = qs.get("v")
            list_id = qs.get("list", [None])[0]
            # Algorithmic radio mixes (RD..., UL...) should never be downloaded as playlists
            is_radio_mix = bool(list_id and (list_id.startswith("RD") or list_id.startswith("UL")))
            if v and (not allow_playlist or is_radio_mix):
                clean_query = urlencode({"v": v[0]})
                cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, clean_query, ""))
        elif hostname == "youtu.be" and parts.path.strip("/"):
            video_id = parts.path.strip("/").split("?")[0]
            if video_id:
                cleaned = f"https://www.youtube.com/watch?v={video_id}"
    except Exception:
        pass

    # Ignore non-media auth, analytics, ad, and cookie rotation endpoints
    if not is_extractable_media_url(cleaned):
        return ""

    return cleaned


def is_extractable_media_url(url: str) -> bool:
    """Return False for known non-media URLs such as authentication, telemetry, ads, or cookie rotation."""
    if not url:
        return False
    lower = url.casefold()
    if (
        "accounts.youtube.com" in lower
        or "accounts.google.com" in lower
        or "rotatecookiespage" in lower
        or "consent.youtube.com" in lower
        or "doubleclick.net" in lower
        or "googlesyndication" in lower
        or "googleadservices" in lower
        or "/pagead/" in lower
        or "/service_worker" in lower
        or "/sw.js" in lower
        or "favicon.ico" in lower
    ):
        return False
    return True


_FORMAT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_FORMAT_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SECONDS = 1800.0  # 30 minutes
_MAX_FORMAT_CACHE_ENTRIES = 256


def _cache_format_result(key: str, timestamp: float, value: dict[str, Any]) -> None:
    """Store format probe result with bounded LRU-style eviction and TTL pruning."""
    now = time.time()
    with _FORMAT_CACHE_LOCK:
        expired = [k for k, (ts, _data) in _FORMAT_CACHE.items() if now - ts >= _CACHE_TTL_SECONDS]
        for k in expired:
            _FORMAT_CACHE.pop(k, None)
        while len(_FORMAT_CACHE) >= _MAX_FORMAT_CACHE_ENTRIES:
            oldest = next(iter(_FORMAT_CACHE))
            _FORMAT_CACHE.pop(oldest, None)
        _FORMAT_CACHE[key] = (timestamp, value)


def _normalize_resolution_tier(height: int) -> int:
    """Normalize non-standard or ultrawide aspect ratio heights to standard nominal tiers.

    e.g. 1012 (1920x1012 cinemascope) -> 1080
         676 (1280x676 cinemascope) -> 720
         450 (854x450 cinemascope) -> 480
    """
    if height >= 2000:
        return 2160
    if height >= 1300:
        return 1440
    if height >= 900:
        return 1080
    if height >= 600:
        return 720
    if height >= 400:
        return 480
    if height >= 300:
        return 360
    if height >= 200:
        return 240
    return 144


def extract_media_formats(url: str, page_url: str | None = None) -> dict[str, Any]:
    """Extract downloadable video qualities and audio streams for a media URL.

    Matches IDM's floating video panel format ladder (e.g. 1080p 60fps, 720p 60fps, 480p, 360p, 240p, 144p).
    Results are cached in-memory by cleaned URL to provide instantaneous responses for the browser extension.
    """
    clean_url = sanitize_bridge_url(url, page_url, allow_playlist=False)
    if not clean_url or not is_extractable_media_url(clean_url):
        return {"success": False, "error": "Invalid or non-media URL", "count": 0, "formats": []}

    now = time.time()
    with _FORMAT_CACHE_LOCK:
        if clean_url in _FORMAT_CACHE:
            cached_time, cached_data = _FORMAT_CACHE[clean_url]
            if now - cached_time < _CACHE_TTL_SECONDS:
                return cached_data

    try:
        import yt_dlp
        from mediaforge.downloader.options import _add_javascript_runtime
        from mediaforge.downloader.site_headers import apply_site_headers

        class _ProberLogger:
            def debug(self, msg: str) -> None:
                pass
            def info(self, msg: str) -> None:
                pass
            def warning(self, msg: str) -> None:
                pass
            def error(self, msg: str) -> None:
                logger.debug("yt-dlp format probe notice: %s", msg)

        ydl_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": False,
            "noplaylist": True,
            "socket_timeout": 15,
            "logger": _ProberLogger(),
        }
        _add_javascript_runtime(ydl_opts)
        try:
            from mediaforge.downloader.cookies import cookie_file_has_domain

            session_cookie_file = AppPaths.discover().authentication_dir / "browser_session_cookies.txt"
            if session_cookie_file.is_file() and cookie_file_has_domain(session_cookie_file, clean_url):
                ydl_opts["cookiefile"] = str(session_cookie_file)
        except Exception:
            pass
        # Apply per-site headers (Referer/Origin/UA) so CDN-protected streams
        # like SabayFlix can be probed without being blocked.
        apply_site_headers(ydl_opts, clean_url, page_url=page_url)
        if page_url and not ydl_opts.get("http_headers"):
            apply_site_headers(ydl_opts, page_url)

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(clean_url, download=False)
            if not info:
                return {"success": False, "error": "No media info returned", "count": 0, "formats": []}

            title = str(info.get("title") or "Video")
            raw_formats = info.get("formats", [])

            quality_map: dict[int, dict[str, Any]] = {}
            has_audio = False
            for f in raw_formats:
                h = f.get("height")
                vcodec = f.get("vcodec") or "none"
                acodec = f.get("acodec") or "none"
                if acodec != "none" and (vcodec == "none" or not h):
                    has_audio = True

                if not h or vcodec == "none":
                    continue

                tier = _normalize_resolution_tier(h)
                fps = f.get("fps") or 30
                filesize = f.get("filesize") or f.get("filesize_approx") or 0
                ext = str(f.get("ext") or "mp4")

                existing = quality_map.get(tier)
                should_replace = False
                if existing is None:
                    should_replace = True
                else:
                    if fps > existing["fps"]:
                        should_replace = True
                    elif fps == existing["fps"] and ext == "mp4" and existing["ext"] != "mp4":
                        should_replace = True

                if should_replace:
                    quality_map[tier] = {
                        "tier": tier,
                        "raw_height": h,
                        "fps": int(round(fps)),
                        "format_id": str(f.get("format_id") or ""),
                        "ext": ext,
                        "filesize": filesize,
                    }

            ladder: list[dict[str, Any]] = []
            for idx, tier in enumerate(sorted(quality_map.keys(), reverse=True), start=1):
                q = quality_map[tier]
                fps_text = f" {q['fps']} fps" if q["fps"] > 30 else ""
                hd_text = " HD" if tier >= 720 else ""
                size_mb = f" (~{q['filesize'] / 1048576:.1f} MB)" if q["filesize"] > 0 else ""
                label = f"{q['ext'].upper()} file, quality {tier}p{hd_text}{fps_text}{size_mb}"
                ladder.append({
                    "index": idx,
                    "quality": str(tier),
                    "height": tier,
                    "raw_height": q["raw_height"],
                    "fps": q["fps"],
                    "ext": q["ext"],
                    "label": label,
                    "format_id": q["format_id"],
                    "filesize": q["filesize"],
                })

            if has_audio:
                ladder.append({
                    "index": len(ladder) + 1,
                    "quality": "audio",
                    "height": None,
                    "raw_height": None,
                    "fps": None,
                    "ext": "m4a",
                    "label": "Audio Only (MP3 / M4A highest quality)",
                    "format_id": "bestaudio",
                    "filesize": 0,
                })

            result = {
                "success": True,
                "title": title,
                "url": clean_url,
                "count": len(ladder),
                "formats": ladder,
            }

            _cache_format_result(clean_url, now, result)

            return result

    except Exception as exc:
        logger.warning("Failed to extract media formats for %s: %s", clean_url, exc)
        error_result = {
            "success": False,
            "error": str(exc),
            "url": clean_url,
            "count": 0,
            "formats": [],
        }
        # PERFORMANCE FIX: Cache negative result for 60 seconds to prevent
        # the extension from spamming the backend with repeated extraction
        # attempts on unsupported URLs (like SPA root pages).
        _cache_format_result(clean_url, time.time() - _CACHE_TTL_SECONDS + 60, error_result)
        return error_result


class _ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Threaded HTTP server that processes each client request concurrently."""

    daemon_threads = True
    allow_reuse_address = True


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the browser extension bridge."""

    server: _ThreadedHTTPServer  # type: ignore[assignment]

    def handle(self):
        """Handle request and suppress noisy client-disconnect errors."""
        try:
            super().handle()
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass  # Client disconnected early, perfectly normal

    def _set_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin and is_allowed_bridge_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization, X-Requested-With, X-MediaForge-Client",
            )
            self.send_header("Access-Control-Max-Age", "86400")

    def _reject_untrusted_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not is_allowed_bridge_origin(origin):
            logger.warning("Rejected bridge %s from untrusted origin: %s", self.command, origin)
            err_body = json.dumps({"success": False, "error": "Forbidden origin"}).encode("utf-8")
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
            return True
        return False

    def do_OPTIONS(self) -> None:
        """Handle CORS pre-flight requests from browser extension."""
        if self._reject_untrusted_origin():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._set_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        """Handle health check, format ladder inspection, and status queries."""
        if self._reject_untrusted_origin():
            return
        path = self.path.split("?")[0].rstrip("/")
        if path in ("", "/health", "/api/status"):
            bridge = getattr(self.server, "_bridge_service", None)
            ws_port = getattr(bridge, "ws_port", None) if bridge else None
            ws_clients_count = len(getattr(bridge, "ws_clients", ())) if bridge else 0
            payload = {
                "status": "ok",
                "app": APP_DISPLAY_NAME,
                "version": __version__,
                "port": self.server.server_address[1],
                "ws_port": ws_port,
                "ws_clients": ws_clients_count,
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._set_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/formats":
            query = parse_qs(urlsplit(self.path).query)
            url_param = query.get("url", [""])[0]
            page_url_param = query.get("page_url", [""])[0]
            result = extract_media_formats(url_param, page_url_param)
            body = json.dumps(result).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._set_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(HTTPStatus.NOT_FOUND)
        self._set_cors_headers()
        self.end_headers()

    def do_POST(self) -> None:
        """Handle download requests, format queries, and batch captures from extension."""
        origin = self.headers.get("Origin")
        if not is_allowed_bridge_origin(origin):
            logger.warning("Rejected bridge POST from untrusted origin: %s", origin)
            err_body = json.dumps({"success": False, "error": "Forbidden origin"}).encode("utf-8")
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
            return

        path = self.path.split("?")[0].rstrip("/")
        if path not in ("/api/download", "/api/analyze", "/api/batch", "/api/formats", "/api/focus"):
            self.send_response(HTTPStatus.NOT_FOUND)
            self._set_cors_headers()
            self.end_headers()
            return

        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            content_length = -1

        if content_length < 0 or content_length > MAX_BRIDGE_PAYLOAD_BYTES:
            logger.warning("Rejected bridge POST with excessive Content-Length: %s", content_length)
            err_body = json.dumps(
                {"success": False, "error": "Payload exceeds maximum allowed size"}
            ).encode("utf-8")
            self.send_response(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            self._set_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
            return

        try:
            raw_body = self.rfile.read(content_length) if content_length > 0 else b""
            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            logger.warning("Failed to decode JSON from browser extension: %s", exc)
            self.send_response(HTTPStatus.BAD_REQUEST)
            self._set_cors_headers()
            self.end_headers()
            return

        if path == "/api/formats":
            from mediaforge.downloader.site_headers import register_dynamic_headers

            raw_url = str(data.get("url") or "")
            page_url = str(data.get("page_url") or "")
            register_dynamic_headers(
                raw_url,
                data.get("request_headers") or data.get("headers"),
                page_url=page_url,
            )
            result = extract_media_formats(raw_url, page_url)
            body = json.dumps(result).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._set_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        bridge: BrowserBridgeServer | None = getattr(self.server, "_bridge_service", None)
        if bridge is not None:
            from mediaforge.downloader.site_headers import register_dynamic_headers

            requested_action = str(data.get("action") or "").strip().lower()
            if path == "/api/focus" or requested_action == "focus":
                data["action"] = "focus"
                bridge.download_requested.emit(data)
            else:
                action = (
                    "analyze"
                    if path == "/api/analyze"
                    else ("batch" if path == "/api/batch" else "download")
                )
                data["action"] = action
                raw_url = str(data.get("url") or "")
                page_url = str(data.get("page_url") or "")
                allow_playlist = bool(data.get("allow_playlist", False))
                cleaned_url = sanitize_bridge_url(raw_url, page_url, allow_playlist=allow_playlist)
                data["url"] = cleaned_url
                register_dynamic_headers(
                    cleaned_url or raw_url,
                    data.get("request_headers") or data.get("headers"),
                    page_url=page_url,
                )
                bridge.download_requested.emit(data)

        response_payload = {
            "success": True,
            "message": "Sent to MediaForge Downloader",
            "action": path,
        }
        body = json.dumps(response_payload).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self._set_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Mute standard BaseHTTPRequestHandler stderr logging in production."""
        logger.debug("BrowserBridge: " + format, *args)


class BrowserBridgeServer(QObject):
    """Manages the background HTTP and WebSocket servers that talk to browser extensions.

    Provides a dual-channel bridge:
    1. HTTP REST Server (port 8765): Serves CORS-enabled /health, /api/download, /api/formats.
    2. WebSocket Server (port 8766): Full-duplex real-time events for live progress, speed,
       completions, and instant frame transmission matching IDM architecture.
    """

    # Emitted when the extension sends a download or analyze request
    download_requested = Signal(dict)
    # Emitted when the HTTP server successfully binds and starts
    server_started = Signal(int)
    # Emitted when the WebSocket server successfully binds and starts
    ws_server_started = Signal(int)
    # Emitted when the server stops
    server_stopped = Signal()
    # Emitted when a WebSocket client connects/disconnects
    ws_client_connected = Signal(str)
    ws_client_disconnected = Signal(str)
    # Private internal signals for thread-safe cross-thread WebSocket sends
    _broadcast_signal = Signal(str, dict)
    _ws_reply_signal = Signal(object, str)

    def __init__(
        self,
        parent: QObject | None = None,
        start_port: int = DEFAULT_BRIDGE_PORT,
        start_ws_port: int = DEFAULT_WS_PORT,
    ) -> None:
        super().__init__(parent)
        self._start_port = start_port
        self._start_ws_port = start_ws_port
        self._server: _ThreadedHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running_port: int | None = None
        self._is_running = False

        # Connect internal signals to slots across threads
        self._broadcast_signal.connect(self._do_broadcast_event, Qt.QueuedConnection)
        self._ws_reply_signal.connect(self._do_ws_reply, Qt.QueuedConnection)

        # WebSocket components
        self._ws_server: QWebSocketServer | None = None
        self._ws_port: int | None = None
        self._ws_clients: list[QWebSocket] = []

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def port(self) -> int | None:
        return self._running_port

    @property
    def ws_port(self) -> int | None:
        return self._ws_port

    @property
    def ws_clients(self) -> tuple[QWebSocket, ...]:
        return tuple(self._ws_clients)

    def start(self) -> bool:
        """Find open localhost ports and start both HTTP and WebSocket bridge servers."""
        if self._is_running:
            return True

        # Scan for an available port starting at DEFAULT_BRIDGE_PORT
        server = None
        bound_port = None
        for port in range(self._start_port, self._start_port + PORT_SCAN_RANGE):
            try:
                server = _ThreadedHTTPServer(("127.0.0.1", port), _BridgeRequestHandler)
                bound_port = port
                break
            except OSError as exc:
                logger.debug("Port %d busy: %s", port, exc)
                continue

        if server is None or bound_port is None:
            logger.error(
                "Failed to bind BrowserBridge on any port in range %d-%d",
                self._start_port,
                self._start_port + PORT_SCAN_RANGE,
            )
            return False

        server._bridge_service = self  # type: ignore[attr-defined]
        self._server = server
        self._running_port = bound_port
        self._is_running = True

        self._thread = threading.Thread(
            target=self._run_server,
            name=f"mediaforge-bridge-{bound_port}",
            daemon=True,
        )
        self._thread.start()
        logger.info("MediaForge Browser Bridge HTTP active at http://127.0.0.1:%d", bound_port)
        self.server_started.emit(bound_port)

        # Initialize WebSocket server if Qt event loop is active
        if QCoreApplication.instance() is not None:
            self._start_websocket_server()

        return True

    def _start_websocket_server(self) -> bool:
        """Bind and start the QWebSocketServer on localhost."""
        if self._ws_server is not None:
            return True

        ws_server = QWebSocketServer(
            "MediaForgeBridge",
            QWebSocketServer.NonSecureMode,
            parent=self,
        )

        # Attempt to bind to requested WS port or sequential port
        base_ws = (
            self._start_ws_port
            if self._start_ws_port != DEFAULT_WS_PORT
            else ((self._running_port + 1) if self._running_port else DEFAULT_WS_PORT)
        )
        bound_ws_port = None
        for port in range(base_ws, base_ws + PORT_SCAN_RANGE):
            if ws_server.listen(QHostAddress.LocalHost, port):
                bound_ws_port = port
                break

        if bound_ws_port is None:
            logger.warning(
                "Could not bind WebSocket server in range %d-%d",
                base_ws,
                base_ws + PORT_SCAN_RANGE,
            )
            ws_server.deleteLater()
            return False

        ws_server.newConnection.connect(self._on_ws_new_connection)
        self._ws_server = ws_server
        self._ws_port = bound_ws_port
        logger.info("MediaForge Browser Bridge WebSocket active at ws://127.0.0.1:%d", bound_ws_port)
        self.ws_server_started.emit(bound_ws_port)
        return True

    def _on_ws_new_connection(self) -> None:
        """Handle incoming WebSocket connection from browser extension."""
        if self._ws_server is None:
            return
        while self._ws_server.hasPendingConnections():
            client = self._ws_server.nextPendingConnection()
            if client is None:
                break
            ws_origin = str(client.origin() or "").strip()
            if ws_origin and not is_allowed_bridge_origin(ws_origin):
                logger.warning("Rejected WebSocket connection from untrusted origin: %s", ws_origin)
                try:
                    client.close()
                except Exception:
                    pass
                client.deleteLater()
                continue
            self._ws_clients.append(client)
            client.textMessageReceived.connect(
                lambda msg, s=client: self._on_ws_text_message(s, msg)
            )
            client.disconnected.connect(
                lambda s=client: self._on_ws_client_disconnected(s)
            )

            welcome = {
                "event": "welcome",
                "app": APP_DISPLAY_NAME,
                "version": __version__,
                "http_port": self._running_port,
                "ws_port": self._ws_port,
            }
            try:
                client.sendTextMessage(json.dumps(welcome))
            except Exception:
                pass

            peer = f"{client.peerAddress().toString()}:{client.peerPort()}"
            logger.debug("WebSocket client connected from %s", peer)
            self.ws_client_connected.emit(peer)

    def _on_ws_text_message(self, client: QWebSocket, message: str) -> None:
        """Process command message sent by browser extension over WebSocket."""
        try:
            data = json.loads(message) if message else {}
        except Exception as exc:
            logger.debug("Malformed JSON from WebSocket client: %s", exc)
            return

        action = str(data.get("action") or data.get("event") or "").strip().lower()
        if not action and data.get("url"):
            action = "download"
        if action in ("download", "analyze", "batch"):
            from mediaforge.downloader.site_headers import register_dynamic_headers

            raw_url = str(data.get("url") or "")
            page_url = str(data.get("page_url") or "")
            allow_playlist = bool(data.get("allow_playlist", False))
            data["action"] = action
            cleaned_url = sanitize_bridge_url(raw_url, page_url, allow_playlist=allow_playlist)
            data["url"] = cleaned_url
            register_dynamic_headers(
                cleaned_url or raw_url,
                data.get("request_headers") or data.get("headers"),
                page_url=page_url,
            )
            self.download_requested.emit(data)
            ack = {
                "event": "ack",
                "action": action,
                "success": True,
                "url": data["url"],
                "title": data.get("title", ""),
            }
            client.sendTextMessage(json.dumps(ack))
        elif action == "focus":
            self.download_requested.emit({"action": "focus"})
            client.sendTextMessage(json.dumps({"event": "ack", "action": "focus", "success": True}))
        elif action == "ping":
            client.sendTextMessage(json.dumps({"event": "pong", "time": time.time()}))
        elif action == "get_formats":
            url = str(data.get("url") or "")
            page_url = str(data.get("page_url") or "")

            def _probe_formats_async() -> None:
                formats = extract_media_formats(url, page_url)
                reply_json = json.dumps({"event": "formats", "url": url, "result": formats})
                self._ws_reply_signal.emit(client, reply_json)

            threading.Thread(
                target=_probe_formats_async,
                name="mediaforge-ws-formats",
                daemon=True,
            ).start()
        elif action == "get_status":
            client.sendTextMessage(
                json.dumps({
                    "event": "status",
                    "app": APP_DISPLAY_NAME,
                    "version": __version__,
                    "http_port": self._running_port,
                    "ws_port": self._ws_port,
                    "active_clients": len(self._ws_clients),
                })
            )

    def _on_ws_client_disconnected(self, client: QWebSocket) -> None:
        """Clean up disconnected WebSocket client."""
        if client in self._ws_clients:
            self._ws_clients.remove(client)
        client.deleteLater()
        self.ws_client_disconnected.emit("client disconnected")

    def broadcast_event(self, event_name: str, payload: dict[str, Any]) -> None:
        """Thread-safe entry point to broadcast real-time event to WebSocket browser clients.

        Can be called safely from any worker thread or the main GUI thread.
        """
        if not self._ws_clients:
            return
        self._broadcast_signal.emit(event_name, payload)

    @Slot(object, str)
    def _do_ws_reply(self, client: object, message: str) -> None:
        """Send a deferred WebSocket reply safely on the Qt GUI thread."""
        if not isinstance(client, QWebSocket):
            return
        if client in self._ws_clients and client.isValid():
            try:
                client.sendTextMessage(message)
            except Exception as exc:
                logger.debug("Failed to send deferred WebSocket reply: %s", exc)

    @Slot(str, dict)
    def _do_broadcast_event(self, event_name: str, payload: dict[str, Any]) -> None:
        """Actual broadcast running on the main Qt thread that owns the QWebSocket instances."""
        if not self._ws_clients:
            return
        packet = json.dumps({
            "event": event_name,
            "data": payload,
            "timestamp": time.time(),
        })
        for client in list(self._ws_clients):
            if client.isValid():
                try:
                    client.sendTextMessage(packet)
                except Exception as exc:
                    logger.debug("Failed to send WebSocket event to client: %s", exc)

    def _run_server(self) -> None:
        if self._server:
            try:
                self._server.serve_forever(poll_interval=0.5)
            except Exception as exc:
                if self._is_running:
                    logger.error("BrowserBridge server encountered an error: %s", exc)

    def stop(self) -> None:
        """Gracefully shut down both WebSocket and HTTP bridge servers."""
        if not self._is_running:
            return

        self._is_running = False
        logger.info("Stopping MediaForge Browser Bridge...")

        # Close all active WebSocket client connections
        for client in list(self._ws_clients):
            try:
                client.close()
                client.deleteLater()
            except Exception:
                pass
        self._ws_clients.clear()

        # Close WebSocket server
        if self._ws_server is not None:
            try:
                self._ws_server.close()
                self._ws_server.deleteLater()
            except Exception:
                pass
            self._ws_server = None
            self._ws_port = None

        # Close HTTP server
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception as exc:
                logger.debug("Error while closing bridge server: %s", exc)
            finally:
                self._server = None
                self._running_port = None

        self.server_stopped.emit()


__all__ = [
    "BrowserBridgeServer",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_WS_PORT",
    "MAX_BRIDGE_PAYLOAD_BYTES",
    "extract_media_formats",
    "is_allowed_bridge_origin",
    "sanitize_bridge_url",
]


