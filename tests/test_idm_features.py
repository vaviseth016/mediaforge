"""Unit tests for IDM-inspired features in MediaForge:
- Site header registry (CDN header passthrough)
- Content-Type detection & mapping
- Browser cookie auto-detection
- FlickReels custom resolver
"""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from mediaforge.downloader import (
    CHROME_USER_AGENT,
    CONTENT_TYPE_MAP,
    CookieConfig,
    CookieMode,
    DownloaderError,
    FLICKREELS_SALT,
    FlickreelsResolver,
    MediaType,
    apply_site_headers,
    detect_default_browser,
    detect_installed_browsers,
    extension_for_content_type,
    get_matching_profile,
    get_site_headers,
    is_direct_media,
    is_flickreels_url,
    is_streaming_manifest,
    parse_flickreels_url,
    probe_url_content_type,
)
from mediaforge.downloader.options import YtdlpOptionBuilder


# ─── 1. Site Header Registry Tests ──────────────────────────────────────────


def test_site_headers_flickreels() -> None:
    url = "https://www.flickreels.net/playlist/test/123/episode-1"
    headers = get_site_headers(url)
    assert headers["Referer"] == "https://www.flickreels.net/"
    assert headers["Origin"] == "https://www.flickreels.net"
    assert headers["Web-System"] == "pc"
    assert headers["User-Agent"] == CHROME_USER_AGENT


def test_site_headers_kisskh() -> None:
    url = "https://kisskh.co/Drama/Test/Episode-1?id=100&ep=200"
    headers = get_site_headers(url)
    assert headers["Referer"] == "https://kisskh.co/"
    assert "User-Agent" in headers


def test_site_headers_unknown_site() -> None:
    # Plain unknown web page gets no forced headers
    assert get_site_headers("https://example.com/article") == {}

    # Direct media stream on an unknown host gets universal browser User-Agent + origin Referer
    direct_headers = get_site_headers("https://example.com/video.mp4")
    assert direct_headers["Referer"] == "https://example.com/"
    assert "User-Agent" in direct_headers


def test_apply_site_headers_preserves_existing() -> None:
    opts: dict[str, object] = {"http_headers": {"User-Agent": "CustomUA"}}
    apply_site_headers(opts, "https://www.flickreels.net/playlist/123")
    hdrs = opts["http_headers"]
    assert isinstance(hdrs, dict)
    assert hdrs["User-Agent"] == "CustomUA"  # preserved
    assert hdrs["Referer"] == "https://www.flickreels.net/"  # injected


def test_option_builder_for_analysis_injects_site_headers() -> None:
    url = "https://www.flickreels.net/playlist/123"
    opts = YtdlpOptionBuilder.for_analysis(url=url)
    assert "http_headers" in opts
    assert opts["http_headers"]["Referer"] == "https://www.flickreels.net/"


# ─── 2. Content-Type Mapping & Detection Tests ───────────────────────────────


def test_extension_for_content_type() -> None:
    assert extension_for_content_type("video/mp4") == "mp4"
    assert extension_for_content_type("video/mp4; codecs=\"avc1.42E01E\"") == "mp4"
    assert extension_for_content_type("application/vnd.apple.mpegurl") == "m3u8"
    assert extension_for_content_type("application/x-mpegURL") == "m3u8"
    assert extension_for_content_type("application/dash+xml") == "mpd"
    assert extension_for_content_type("audio/mpeg") == "mp3"
    assert extension_for_content_type("unknown/binary") is None


def test_streaming_manifest_detection() -> None:
    assert is_streaming_manifest("application/vnd.apple.mpegurl") is True
    assert is_streaming_manifest("application/dash+xml") is True
    assert is_streaming_manifest("text/html", "https://cdn.example.com/master.m3u8") is True
    assert is_streaming_manifest("video/mp4", "https://example.com/video.mp4") is False


def test_direct_media_detection() -> None:
    assert is_direct_media("video/mp4") is True
    assert is_direct_media("audio/mpeg") is True
    assert is_direct_media("application/octet-stream", "https://cdn.example.com/clip.mp4") is True
    assert is_direct_media("text/html", "https://example.com/page.html") is False


def test_probe_url_content_type_success() -> None:
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.headers = {
        "Content-Type": "video/mp4",
        "Content-Length": "1048576",
    }
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        res = probe_url_content_type("https://example.com/stream")
        assert res.status_code == 200
        assert res.content_type == "video/mp4"
        assert res.extension == "mp4"
        assert res.content_length == 1048576
        assert res.is_direct_media is True
        assert res.is_streaming is False


# ─── 3. Browser Cookie Auto-Detection Tests ──────────────────────────────────


def test_cookie_mode_auto() -> None:
    cfg = CookieConfig.auto()
    assert cfg.mode is CookieMode.AUTO
    assert cfg.file_path is None


def test_cookie_mode_auto_with_browser() -> None:
    cfg = CookieConfig.auto("chrome")
    assert cfg.mode is CookieMode.AUTO
    assert cfg.browser.value == "chrome"


def test_cookie_mode_auto_rejects_file_path() -> None:
    with pytest.raises(ValueError, match="Auto cookies cannot be combined with a cookie file"):
        CookieConfig(mode=CookieMode.AUTO, file_path="cookies.txt")


def test_detect_installed_browsers_returns_list() -> None:
    browsers = detect_installed_browsers()
    assert isinstance(browsers, list)
    # On this machine we know Chrome, Edge, and/or Brave are installed
    if browsers:
        default = detect_default_browser()
        assert default is not None
        assert default in browsers


def test_auto_cookie_as_yt_dlp_options() -> None:
    cfg = CookieConfig.auto("edge")
    opts = cfg.as_yt_dlp_options()
    assert "cookiesfrombrowser" in opts
    assert opts["cookiesfrombrowser"][0] == "edge"


# ─── 4. FlickReels Custom Resolver Tests ─────────────────────────────────────


def test_is_flickreels_url() -> None:
    assert is_flickreels_url("https://www.flickreels.net/playlist/mancinis-forbidden-bride/2863") is True
    assert is_flickreels_url("https://flickreels.net/playlist/2863/episode-1") is True
    assert is_flickreels_url("https://youtube.com/watch?v=123") is False


def test_parse_flickreels_url() -> None:
    url1 = "https://www.flickreels.net/playlist/mancinis-forbidden-bride/2863/episode-5"
    domain, pid, ep_num, slug = parse_flickreels_url(url1)
    assert domain == "flickreels.net"
    assert pid == "2863"
    assert ep_num == 5
    assert slug == "mancinis-forbidden-bride"

    url2 = "https://www.flickreels.net/playlist/2863"
    _, pid2, ep_num2, _ = parse_flickreels_url(url2)
    assert pid2 == "2863"
    assert ep_num2 is None


def test_flickreels_signature_generation() -> None:
    data = {"b": 2, "a": 1, "c": None}
    sig = FlickreelsResolver.generate_signature(data)
    # Sorted: a=1&b=2&signSalt=nW8GqjbdSYRI
    expected = hashlib.md5(f"a=1&b=2&signSalt={FLICKREELS_SALT}".encode()).hexdigest().lower()
    assert sig == expected


def test_flickreels_get_series_metadata_mock() -> None:
    mock_api_data = {
        "status_code": 1,
        "data": {
            "title": "Mock Series",
            "introduce": "A dramatic story",
            "cover": "https://cdn.example.com/cover.webp",
            "list": [
                {
                    "chapter_id": "1001",
                    "chapter_num": 1,
                    "chapter_title": "Mock Series-EP.1",
                    "duration": "120",
                    "is_lock": 0,
                },
                {
                    "chapter_id": "1002",
                    "chapter_num": 2,
                    "chapter_title": "Mock Series-EP.2",
                    "duration": "115",
                    "is_lock": 0,
                },
            ],
        },
    }

    with patch.object(FlickreelsResolver, "_make_api_request", return_value=mock_api_data):
        meta = FlickreelsResolver.get_series_metadata("999")
        assert meta.title == "Mock Series"
        assert meta.media_type is MediaType.PLAYLIST
        assert len(meta.entries) == 2
        assert meta.entries[0].title == "Mock Series-EP.1"
        assert meta.entries[1].title == "Mock Series-EP.2"
        assert "episode-1" in meta.entries[0].url
        assert "episode-2" in meta.entries[1].url


def test_flickreels_resolve_episode_mock() -> None:
    mock_play_data = {
        "status_code": 1,
        "data": {
            "chapter_id": "1001",
            "chapter_title": "Episode 1",
            "hls_url": "https://cdn.example.com/stream.m3u8?verify=token",
            "total_duration": 120,
            "chapter_cover": "https://cdn.example.com/thumb.webp",
        },
    }

    with patch.object(FlickreelsResolver, "_make_api_request", return_value=mock_play_data):
        url, extra = FlickreelsResolver.resolve_episode("999", "1001")
        assert url == "https://cdn.example.com/stream.m3u8?verify=token"
        assert extra["duration"] == 120
        assert extra["chapter_id"] == "1001"


def test_flickreels_resolve_locked_episode_raises() -> None:
    mock_locked_data = {
        "status_code": 1,
        "data": {
            "chapter_id": "1010",
            "is_pay_chapter": 1,
            "hls_url": None,
        },
    }

    with patch.object(FlickreelsResolver, "_make_api_request", return_value=mock_locked_data):
        with pytest.raises(DownloaderError, match="paid/locked episode"):
            FlickreelsResolver.resolve_episode("999", "1010")


# ─── 5. Clipboard Monitor Tests ──────────────────────────────────────────────


def test_clipboard_monitor_detects_url() -> None:
    from mediaforge.services.clipboard_monitor import ClipboardMonitor

    monitor = ClipboardMonitor(enabled=True)
    mock_clipboard = MagicMock()
    mock_clipboard.text.return_value = "Check this out https://www.flickreels.net/playlist/2863"
    monitor._clipboard = mock_clipboard

    detected: list[str] = []
    monitor.url_detected.connect(detected.append)

    monitor._on_clipboard_changed()

    assert len(detected) == 1
    assert detected[0] == "https://www.flickreels.net/playlist/2863"

    # Repeated identical clipboard does not trigger again
    monitor._on_clipboard_changed()
    assert len(detected) == 1


def test_clipboard_monitor_disabled_ignores() -> None:
    from mediaforge.services.clipboard_monitor import ClipboardMonitor

    monitor = ClipboardMonitor(enabled=False)
    mock_clipboard = MagicMock()
    mock_clipboard.text.return_value = "https://youtube.com/watch?v=12345"
    monitor._clipboard = mock_clipboard

    detected: list[str] = []
    monitor.url_detected.connect(detected.append)

    monitor._on_clipboard_changed()
    assert len(detected) == 0


# ─── 6. Browser Bridge Server Tests ──────────────────────────────────────────


def test_browser_bridge_server_lifecycle_and_api() -> None:
    import json
    import urllib.request
    from mediaforge.services.browser_bridge import BrowserBridgeServer

    # Pick a test port range that won't conflict with any existing service
    bridge = BrowserBridgeServer(start_port=18765)
    started = bridge.start()
    assert started is True
    assert bridge.is_running is True
    port = bridge.port
    assert port is not None

    received_requests: list[dict] = []
    bridge.download_requested.connect(received_requests.append)

    try:
        # Test GET /health
        health_req = urllib.request.Request(f"http://127.0.0.1:{port}/health")
        with urllib.request.urlopen(health_req, timeout=3) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode())
            assert data["status"] == "ok"
            assert "MediaForge" in data["app"]

        # Test POST /api/download
        dl_payload = {
            "url": "https://www.flickreels.net/playlist/2863/episode-1",
            "title": "Mancini Ep 1",
            "auto_start": True,
        }
        post_data = json.dumps(dl_payload).encode()
        post_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/download",
            data=post_data,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(post_req, timeout=3) as resp:
            assert resp.status == 200
            resp_data = json.loads(resp.read().decode())
            assert resp_data["success"] is True

        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(["mediaforge-tests"])
        app.processEvents()

        assert len(received_requests) == 1
        assert received_requests[0]["url"] == "https://www.flickreels.net/playlist/2863/episode-1"
        assert received_requests[0]["action"] == "download"
        assert received_requests[0]["auto_start"] is True

    finally:
        bridge.stop()
        assert bridge.is_running is False


def test_browser_bridge_websocket_realtime() -> None:
    import json
    import time
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebSockets import QWebSocket
    from mediaforge.services.browser_bridge import BrowserBridgeServer

    app = QApplication.instance() or QApplication(["mediaforge-tests"])

    bridge = BrowserBridgeServer(start_port=18865, start_ws_port=18866)
    started = bridge.start()
    assert started is True
    assert bridge.ws_port is not None
    ws_port = bridge.ws_port

    received_requests: list[dict] = []
    bridge.download_requested.connect(received_requests.append)

    ws_client = QWebSocket()
    messages_received: list[dict] = []
    connected_flag = [False]

    def on_connected() -> None:
        connected_flag[0] = True

    def on_text(text: str) -> None:
        try:
            messages_received.append(json.loads(text))
        except Exception:
            pass

    ws_client.connected.connect(on_connected)
    ws_client.textMessageReceived.connect(on_text)

    try:
        ws_client.open(f"ws://127.0.0.1:{ws_port}")

        # Wait for handshake
        for _ in range(50):
            app.processEvents()
            if connected_flag[0] and len(messages_received) >= 1:
                break
            time.sleep(0.02)

        assert connected_flag[0] is True
        # First message from server should be the "welcome" packet
        assert len(messages_received) >= 1
        assert messages_received[0]["event"] == "welcome"
        assert messages_received[0]["ws_port"] == ws_port

        # 1. Test sending a download request over WebSocket
        dl_payload = {
            "action": "download",
            "url": "https://www.flickreels.net/playlist/2863/episode-2",
            "title": "Mancini Ep 2",
            "auto_start": True,
        }
        ws_client.sendTextMessage(json.dumps(dl_payload))

        for _ in range(50):
            app.processEvents()
            if len(received_requests) >= 1:
                break
            time.sleep(0.02)

        assert len(received_requests) == 1
        assert received_requests[0]["action"] == "download"
        assert received_requests[0]["url"] == "https://www.flickreels.net/playlist/2863/episode-2"

        # 2. Test server broadcast to WebSocket clients (live progress)
        bridge.broadcast_event(
            "download_progress",
            {"id": "test-job-123", "percent": 58.5, "speed": 5242880},
        )

        for _ in range(50):
            app.processEvents()
            if any(m.get("event") == "download_progress" for m in messages_received):
                break
            time.sleep(0.02)

        progress_msg = next((m for m in messages_received if m.get("event") == "download_progress"), None)
        assert progress_msg is not None
        assert progress_msg["data"]["percent"] == 58.5
        assert progress_msg["data"]["speed"] == 5242880

    finally:
        ws_client.close()
        bridge.stop()
        app.processEvents()


# ─── 7. Browser Extension Package & UI Integration Tests ───────────────────────


def test_browser_extension_files_integrity() -> None:
    from pathlib import Path
    import json

    ext_dir = Path(__file__).resolve().parents[1] / "browser_extension"
    assert ext_dir.is_dir()

    manifest_file = ext_dir / "manifest.json"
    assert manifest_file.is_file()

    with open(manifest_file, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    assert manifest["manifest_version"] == 3
    assert "webRequest" in manifest["permissions"]
    assert "storage" in manifest["permissions"]
    assert manifest["background"]["service_worker"] == "background.js"
    assert (ext_dir / "background.js").is_file()
    assert (ext_dir / "content.js").is_file()
    assert (ext_dir / "content.css").is_file()
    assert (ext_dir / "popup.html").is_file()
    assert (ext_dir / "popup.css").is_file()
    assert (ext_dir / "popup.js").is_file()
    assert (ext_dir / "INSTALL.md").is_file()

    for size in (16, 32, 48, 128):
        icon = ext_dir / "icons" / f"icon{size}.png"
        assert icon.is_file()
        assert icon.stat().st_size > 0


def test_settings_page_browser_extension_controls() -> None:
    from PySide6.QtWidgets import QApplication
    from mediaforge.ui.pages.settings import SettingsPage

    app = QApplication.instance() or QApplication(["mediaforge-tests"])
    page = SettingsPage()
    assert hasattr(page, "ext_status_badge")
    assert "8765" in page.ext_status_badge.text()

    page.set_bridge_status("● Offline", running=False)
    assert page.ext_status_badge.text() == "● Offline"

    page.set_bridge_status("● Active (Port 8765)", running=True)
    assert "Active" in page.ext_status_badge.text()

    # Verify buttons trigger without error (mock open_directory and QMessageBox.information)
    with patch("mediaforge.ui.pages.settings.open_directory") as mock_dir:
        page._open_extension_folder()
        assert mock_dir.called

    with patch("mediaforge.ui.pages.settings.QMessageBox.information") as mock_info:
        page._open_extension_guide()
        assert mock_info.called
        guide_text = str(mock_info.call_args.args[2])
        assert "brave://extensions" in guide_text
        assert "about:debugging" in guide_text

    page.close()


def test_exponential_backoff_accepts_n_keyword_argument() -> None:
    from mediaforge.downloader.options import ExponentialBackoff

    backoff = ExponentialBackoff(base_seconds=2.0, maximum_seconds=30.0)

    # yt-dlp RetryManager passes n=0, 1, 2...
    assert backoff(n=0) == 2.0
    assert backoff(n=1) == 4.0
    assert backoff(n=2) == 8.0
    assert backoff(n=3) == 16.0
    assert backoff(n=4) == 30.0  # capped at maximum_seconds

    # Direct callers pass positional attempt=1, 2, 3...
    assert backoff(1) == 2.0
    assert backoff(2) == 4.0
    assert backoff(3) == 8.0

    # Also accepts unexpected kwargs safely
    assert backoff(n=0, extra="value") == 2.0


def test_sanitize_bridge_url_resolves_blob_and_uuid_to_page_url() -> None:
    from mediaforge.services.browser_bridge import sanitize_bridge_url

    page = "https://www.youtube.com/watch?v=1yhRviwg0UY"

    # Raw blob URL from Chrome/Edge
    blob_url = "blob:https://www.youtube.com/808f891d-fd4f-44ca-ba53-0d5c58a730c7"
    assert sanitize_bridge_url(blob_url, page) == page

    # Blob stripped of blob: prefix
    uuid_path = "https://www.youtube.com/808f891d-fd4f-44ca-ba53-0d5c58a730c7"
    assert sanitize_bridge_url(uuid_path, page) == page

    # Direct valid video / stream URL passes through unchanged
    mp4_url = "https://cdn.example.com/media/video.mp4"
    assert sanitize_bridge_url(mp4_url, page) == mp4_url

    hls_url = "https://www.flickreels.net/stream/playlist.m3u8"
    assert sanitize_bridge_url(hls_url, "https://www.flickreels.net/play/1") == hls_url

    # Algorithmic YouTube Radio Mix (RD...) is always stripped to single video
    radio_mix = "https://www.youtube.com/watch?v=QtpuWg_JcOA&list=RDQtpuWg_JcOA&start_radio=1"
    assert (
        sanitize_bridge_url(radio_mix, radio_mix, allow_playlist=False)
        == "https://www.youtube.com/watch?v=QtpuWg_JcOA"
    )
    assert (
        sanitize_bridge_url(radio_mix, radio_mix, allow_playlist=True)
        == "https://www.youtube.com/watch?v=QtpuWg_JcOA"
    )

    # Standard playlist (PL...) strips list when allow_playlist=False (default for single video popup)
    user_playlist = "https://www.youtube.com/watch?v=QtpuWg_JcOA&list=PL123456789&index=3"
    assert (
        sanitize_bridge_url(user_playlist, user_playlist, allow_playlist=False)
        == "https://www.youtube.com/watch?v=QtpuWg_JcOA"
    )
    assert (
        "list=PL123456789"
        in sanitize_bridge_url(user_playlist, user_playlist, allow_playlist=True)
    )

    # youtu.be short URL
    short_url = "https://youtu.be/QtpuWg_JcOA?list=RD123"
    assert (
        sanitize_bridge_url(short_url, short_url)
        == "https://www.youtube.com/watch?v=QtpuWg_JcOA"
    )


def test_quality_preset_supports_240p_and_144p() -> None:
    from mediaforge.downloader.models import QualityPreset

    p240 = QualityPreset("240p")
    assert p240 is QualityPreset.VERY_LOW_240P
    assert p240.max_height == 240

    p144 = QualityPreset("144p")
    assert p144 is QualityPreset.MIN_144P
    assert p144.max_height == 144


def test_extract_media_formats_builds_idm_ladder() -> None:
    from mediaforge.services.browser_bridge import extract_media_formats

    fake_formats = [
        {"height": 1080, "fps": 60, "ext": "mp4", "vcodec": "avc1", "format_id": "137", "filesize": 85000000},
        {"height": 720, "fps": 60, "ext": "mp4", "vcodec": "avc1", "format_id": "136", "filesize": 42000000},
        {"height": 480, "fps": 30, "ext": "mp4", "vcodec": "avc1", "format_id": "135", "filesize": 20000000},
        {"height": 360, "fps": 30, "ext": "mp4", "vcodec": "avc1", "format_id": "134", "filesize": 12000000},
        {"height": 240, "fps": 30, "ext": "mp4", "vcodec": "avc1", "format_id": "133", "filesize": 7000000},
        {"height": 144, "fps": 30, "ext": "mp4", "vcodec": "avc1", "format_id": "160", "filesize": 3500000},
        {"height": None, "fps": None, "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "format_id": "140", "filesize": 3000000},
    ]

    mock_info = {
        "title": "Test Music Video",
        "formats": fake_formats,
    }

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        instance = MagicMock()
        instance.extract_info.return_value = mock_info
        mock_ydl_cls.return_value.__enter__.return_value = instance

        result = extract_media_formats("https://www.youtube.com/watch?v=mock_video_id_for_ladder")

        assert result["success"] is True
        assert result["title"] == "Test Music Video"
        formats = result["formats"]
        assert len(formats) == 7

        assert formats[0]["quality"] == "1080"
        assert "1080p HD 60 fps" in formats[0]["label"]

        assert formats[1]["quality"] == "720"
        assert "720p HD 60 fps" in formats[1]["label"]

        assert formats[2]["quality"] == "480"
        assert "480p" in formats[2]["label"]

        assert formats[3]["quality"] == "360"
        assert "360p" in formats[3]["label"]

        assert formats[4]["quality"] == "240"
        assert "240p" in formats[4]["label"]

        assert formats[5]["quality"] == "144"
        assert "144p" in formats[5]["label"]

        assert formats[6]["quality"] == "audio"
        assert "Audio Only" in formats[6]["label"]


def test_browser_bridge_api_formats_get_and_post() -> None:
    import json
    import urllib.request
    from mediaforge.services.browser_bridge import BrowserBridgeServer

    bridge = BrowserBridgeServer(start_port=8920)
    assert bridge.start() is True
    port = bridge.port
    assert port is not None

    try:
        with patch("mediaforge.services.browser_bridge.extract_media_formats") as mock_extract:
            mock_extract.return_value = {
                "success": True,
                "title": "Mock Video",
                "count": 2,
                "formats": [
                    {"index": 1, "quality": "1080", "label": "MP4 file, quality 1080p HD 60 fps"},
                    {"index": 2, "quality": "720", "label": "MP4 file, quality 720p HD 60 fps"},
                ],
            }

            # Test GET /api/formats
            get_url = f"http://127.0.0.1:{port}/api/formats?url=https://www.youtube.com/watch?v=test"
            with urllib.request.urlopen(get_url) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["success"] is True
                assert len(data["formats"]) == 2
                assert data["formats"][0]["quality"] == "1080"

            # Test POST /api/formats
            post_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/formats",
                data=json.dumps({"url": "https://www.youtube.com/watch?v=test"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(post_req) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["success"] is True
                assert len(data["formats"]) == 2
    finally:
        bridge.stop()


def test_quality_preset_from_value_handles_ultrawide_resolutions() -> None:
    from mediaforge.downloader.models import QualityPreset

    # Exact non-standard/ultrawide aspect ratios reported by YouTube
    assert QualityPreset.from_value("1012p") is QualityPreset.FULL_HD_1080P
    assert QualityPreset.from_value("1012") is QualityPreset.FULL_HD_1080P
    assert QualityPreset.from_value("676p") is QualityPreset.HD_720P
    assert QualityPreset.from_value("676") is QualityPreset.HD_720P
    assert QualityPreset.from_value("450p") is QualityPreset.SD_480P
    assert QualityPreset.from_value("338p") is QualityPreset.LOW_360P

    # Standard presets
    assert QualityPreset.from_value("1080p") is QualityPreset.FULL_HD_1080P
    assert QualityPreset.from_value("720p") is QualityPreset.HD_720P
    assert QualityPreset.from_value("240p") is QualityPreset.VERY_LOW_240P
    assert QualityPreset.from_value("144p") is QualityPreset.MIN_144P
    assert QualityPreset.from_value("audio") is QualityPreset.BEST
    assert QualityPreset.from_value("best") is QualityPreset.BEST
    assert QualityPreset.from_value(None) is QualityPreset.BEST
    assert QualityPreset.from_value("invalid_unknown") is QualityPreset.BEST


def test_site_headers_sabayflix() -> None:
    from mediaforge.downloader import get_site_headers

    url = "https://www.sabayflix.net/movie/5rW35nAm5Gmt"
    headers = get_site_headers(url)
    assert headers["Referer"] == "https://www.sabayflix.net/"
    assert headers["Origin"] == "https://www.sabayflix.net"
    assert "User-Agent" in headers

    # Also matches sf-api.net CDN domain
    cdn_url = "https://api.sf-api.net/api/v1/media/master.m3u8"
    cdn_headers = get_site_headers(cdn_url)
    assert cdn_headers["Referer"] == "https://www.sabayflix.net/"
    assert cdn_headers["Origin"] == "https://www.sabayflix.net"


def test_video_container_parsing_in_controller(tmp_path: Path) -> None:
    from unittest.mock import MagicMock
    from mediaforge.core.config import Settings
    from mediaforge.downloader.cookies import CookieConfig
    from mediaforge.downloader.models import QualityPreset, VideoContainer
    from mediaforge.ui.controller import ApplicationController

    controller = MagicMock(spec=ApplicationController)
    controller.settings = Settings(download_directory=str(tmp_path))
    controller._cookie_config.return_value = CookieConfig.none()

    # TS / source container for HLS direct downloads
    opts_ts = ApplicationController._download_options(controller, {"container": "ts"})
    assert opts_ts.container is VideoContainer.SOURCE

    opts_source = ApplicationController._download_options(controller, {"container": "source"})
    assert opts_source.container is VideoContainer.SOURCE

    # MP4 remux container
    opts_mp4 = ApplicationController._download_options(controller, {"container": "mp4"})
    assert opts_mp4.container is VideoContainer.MP4

    # Browser extension download with explicit quality and allow_playlist=False
    opts_browser = ApplicationController._download_options(
        controller, {"allow_playlist": False, "quality": "720"}
    )
    assert opts_browser.allow_playlist is False
    assert opts_browser.quality == QualityPreset.HD_720P

    # Default options preserve allow_playlist=True
    opts_default = ApplicationController._download_options(controller, {})
    assert opts_default.allow_playlist is True


def test_display_title_sanitization_outtmpl() -> None:
    import re
    from pathlib import Path
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest

    title = "កំពូលឃាតករស្រី"
    req = DownloadRequest(
        url="https://sf-api.net/master.m3u8",
        options=DownloadOptions(output_directory=Path(".")),
        display_title=title,
    )
    clean_title = re.sub(r'[\0/\\:*?"<>|]', "_", req.display_title).strip()
    assert clean_title == "កំពូលឃាតករស្រី"
    outtmpl = {"default": f"{clean_title}.%(ext)s"}
    assert outtmpl["default"] == "កំពូលឃាតករស្រី.%(ext)s"


def test_sanitize_bridge_url_preserves_m3u8_and_media_files() -> None:
    from mediaforge.services.browser_bridge import sanitize_bridge_url

    m3u8_url = "https://api.sf-api.net/api/v1/media/master.m3u8?token=xyz"
    page_url = "https://www.sabayflix.net/movie/5rW35nAm5Gmt"

    cleaned = sanitize_bridge_url(m3u8_url, page_url)
    assert cleaned == m3u8_url, f"Expected {m3u8_url}, got {cleaned}"

    mp4_url = "https://cdn.example.com/videos/episode1.mp4"
    cleaned_mp4 = sanitize_bridge_url(mp4_url, page_url)
    assert cleaned_mp4 == mp4_url


def test_engine_download_with_display_title_no_name_error(tmp_path: Path) -> None:
    from mediaforge.downloader.engine import YtdlpDownloadEngine
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest, ResultStatus
    from yt_dlp.utils import DownloadError

    class DummyYdl:
        def __init__(self, params: dict):
            self.params = params

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, url: str, download: bool = True):
            raise DownloadError("Simulated download failure")

    req = DownloadRequest(
        url="https://example.com/nonexistent_test_video",
        options=DownloadOptions(output_directory=tmp_path),
        display_title="កំពូលឃាតករស្រី",
    )
    engine = YtdlpDownloadEngine(ydl_factory=DummyYdl)
    result = engine.download(req)
    # Result fails due to simulated download error, but NOT due to NameError: name 'options' is not defined
    assert result.status is ResultStatus.FAILED
    assert result.error is not None
    assert "name 'options' is not defined" not in (result.error.technical_details or "")


def test_downloader_error_defensive_string_instantiation() -> None:
    from mediaforge.downloader.errors import DownloaderError, ErrorCategory

    # Case 1: Direct string message as first argument (no category enum)
    err = DownloaderError("Something failed directly without enum")
    assert err.category == ErrorCategory.EXTRACTOR_ERROR
    assert "Something failed directly without enum" in str(err)
    assert err.details.message == "Something failed directly without enum"

    # Case 2: String matching ErrorCategory value
    err2 = DownloaderError("network_error")
    assert err2.category == ErrorCategory.NETWORK_ERROR
    assert err2.details.message != ""

    # Case 3: Standard enum instantiation
    err3 = DownloaderError(ErrorCategory.INVALID_URL, "Custom invalid url")
    assert err3.category == ErrorCategory.INVALID_URL
    assert err3.details.message == "Custom invalid url"


def test_content_types_probe_content_range_extraction(monkeypatch) -> None:
    from io import BytesIO
    from urllib.error import HTTPError
    from mediaforge.downloader.content_types import probe_url_content_type

    class DummyHeadResponse:
        status = 403
        headers = {}
        def __enter__(self):
            raise HTTPError("https://example.com/stream.mp4", 403, "Forbidden", {}, None)
        def __exit__(self, *args):
            pass

    class DummyRangeResponse:
        status = 206
        headers = {
            "Content-Type": "video/mp4",
            "Content-Range": "bytes 0-1024/987654321",
            "Content-Length": "1025",
        }
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    def dummy_urlopen(req, timeout=10):
        if req.get_method() == "HEAD":
            raise HTTPError(req.full_url, 403, "Forbidden", {}, None)
        return DummyRangeResponse()

    monkeypatch.setattr("urllib.request.urlopen", dummy_urlopen)
    res = probe_url_content_type("https://example.com/stream.mp4")
    assert res.content_type == "video/mp4"
    assert res.extension == "mp4"
    assert res.content_length == 987654321


# ─── 7. Download Confirmation Dialog Tests ─────────────────────────────────


def test_settings_confirm_downloads_field() -> None:
    from mediaforge.core.config import Settings
    s = Settings()
    assert s.confirm_downloads is True
    s2 = s.with_updates(confirm_downloads=False)
    assert s2.confirm_downloads is False
    d = s.to_dict()
    assert d["confirm_downloads"] is True
    s3 = Settings.from_dict(d)
    assert s3.confirm_downloads is True


def test_download_confirm_dialog_categories_and_actions(qt_app) -> None:
    from pathlib import Path
    from mediaforge.ui.dialogs import DownloadConfirmDialog

    dialog = DownloadConfirmDialog(
        url="https://desktop.githubusercontent.com/releases/GitHubDesktopSetup-x64.exe",
        filename="GitHubDesktopSetup-x64.exe",
        default_directory=Path("C:/Users/Test/Downloads"),
        filesize=237329344,
    )
    assert dialog.file_name == "GitHubDesktopSetup-x64.exe"
    assert dialog.target_directory == Path("C:/Users/Test/Downloads")
    assert "226.33 MB" in dialog.size_label.text()

    cat_name, icon = dialog._detect_category("file.exe", "http://example.com/file.exe")
    assert "Programs" in cat_name
    cat_zip, _ = dialog._detect_category("archive.zip", "http://example.com/archive.zip")
    assert "Compressed" in cat_zip
    cat_iso, _ = dialog._detect_category("system.iso", "http://example.com/system.iso")
    assert "Disk Images" in cat_iso
    cat_pdf, _ = dialog._detect_category("book.pdf", "http://example.com/book.pdf")
    assert "Documents" in cat_pdf
    cat_yt, icon_yt = dialog._detect_category("ផាត់ជាយបណ្តូលចិត្ត", "https://www.youtube.com/watch?v=XmkEppXe6ug")
    assert "Video" in cat_yt
    assert icon_yt == "video"
    cat_sc, icon_sc = dialog._detect_category("song", "https://soundcloud.com/artist/track")
    assert "Audio" in cat_sc
    assert icon_sc == "music"

    # Action testing
    dialog._on_start()
    assert dialog.action == "start"

    dialog._on_later()
    assert dialog.action == "later"

    dialog._on_cancel()
    assert dialog.action == "cancel"


def test_aria2c_multiconnection_and_analysis_options() -> None:
    from pathlib import Path
    from mediaforge.downloader.models import DownloadMode, DownloadOptions, DownloadRequest
    from mediaforge.downloader.options import YtdlpOptionBuilder

    # Check analysis options: no restricted youtube player_client
    analysis_opts = YtdlpOptionBuilder.for_analysis(url="https://www.youtube.com/watch?v=test")
    extractor_args = analysis_opts.get("extractor_args", {})
    assert "youtube" not in extractor_args or "player_client" not in extractor_args.get("youtube", {})

    # Check download options: aria2c multi-connection options
    opts = DownloadOptions(
        mode=DownloadMode.VIDEO,
        output_directory=Path("C:/Downloads"),
        external_downloader="aria2c",
    )
    req = DownloadRequest(url="https://www.youtube.com/watch?v=test", options=opts)
    ydl_opts = YtdlpOptionBuilder.for_download(req)
    aria_args = ydl_opts.get("external_downloader_args", {}).get("aria2c", [])
    assert any("--max-connection-per-server=16" in arg for arg in aria_args)
    assert any("--split=16" in arg for arg in aria_args)
    assert any("--min-split-size=1M" in arg for arg in aria_args)


def test_clipboard_monitor_ignores_loopback_bridge(qt_app) -> None:
    from mediaforge.services.clipboard_monitor import ClipboardMonitor

    monitor = ClipboardMonitor(enabled=True)
    mock_clipboard = MagicMock()
    monitor._clipboard = mock_clipboard
    detected = []
    monitor.url_detected.connect(detected.append)

    # Setting localhost URL
    mock_clipboard.text.return_value = "http://127.0.0.1:8765"
    monitor._on_clipboard_changed()
    assert len(detected) == 0

    # Setting valid internet media URL
    mock_clipboard.text.return_value = "https://www.youtube.com/watch?v=XmkEppXe6ug"
    monitor._on_clipboard_changed()
    assert len(detected) == 1
    assert "youtube.com" in detected[0]
    monitor.enabled = False


def test_merge_netscape_cookies_and_domain_matching(tmp_path: Path) -> None:
    from mediaforge.downloader.cookies import (
        cookie_file_has_domain,
        merge_netscape_cookies,
        validate_cookie_file,
    )

    cookie_file = tmp_path / "browser_session_cookies.txt"
    fb_cookies = (
        "# Netscape HTTP Cookie File\n"
        ".facebook.com\tTRUE\t/\tTRUE\t1999999999\tc_user\t10001\n"
        "#HttpOnly_.facebook.com\tTRUE\t/\tTRUE\t1999999999\txs\tabcdef\n"
    )
    yt_cookies = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\txyz987\n"
    )

    count1 = merge_netscape_cookies(cookie_file, fb_cookies)
    assert count1 == 2
    assert cookie_file_has_domain(cookie_file, "https://www.facebook.com/reel/123")
    assert not cookie_file_has_domain(cookie_file, "https://www.youtube.com/watch?v=abc")

    # Merging YouTube cookies must keep Facebook cookies intact
    count2 = merge_netscape_cookies(cookie_file, yt_cookies)
    assert count2 == 3
    assert cookie_file_has_domain(cookie_file, "https://www.facebook.com/reel/123")
    assert cookie_file_has_domain(cookie_file, "https://www.youtube.com/watch?v=abc")
    assert not cookie_file_has_domain(cookie_file, "https://vimeo.com/12345")
    assert validate_cookie_file(cookie_file).valid


def test_direct_downloader_multi_segment_resume(tmp_path: Path) -> None:
    import json
    from mediaforge.downloader.direct_downloader import DirectFileDownloader
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest
    from mediaforge.downloader.progress import CancellationToken

    # Create a 512 KB payload
    total_size = 512 * 1024
    full_data = bytes((i % 251 for i in range(total_size)))

    part_path = tmp_path / "test.bin.mediaforge_part"
    state_path = tmp_path / "test.bin.mediaforge_state"

    # Simulate 50% already downloaded in each of 2 segments
    half = total_size // 2
    seg0_done = half // 2
    seg1_done = half + (half // 2)

    pre_data = bytearray(total_size)
    pre_data[0:seg0_done] = full_data[0:seg0_done]
    pre_data[half:seg1_done] = full_data[half:seg1_done]
    part_path.write_bytes(bytes(pre_data))

    state_path.write_text(
        json.dumps(
            {
                "total_size": total_size,
                "num_connections": 2,
                "positions": {"0": seg0_done, "1": seg1_done},
            }
        ),
        encoding="utf-8",
    )

    requested_ranges: list[str] = []

    class _FakeResp:
        def __init__(self, slice_bytes: bytes) -> None:
            self._buf = slice_bytes
            self._pos = 0

        def read(self, n: int = -1) -> bytes:
            if self._pos >= len(self._buf):
                return b""
            end = len(self._buf) if n < 0 else min(len(self._buf), self._pos + n)
            chunk = self._buf[self._pos : end]
            self._pos = end
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class _FakeOpener:
        def open(self, req, timeout=None):
            rng = req.headers.get("Range") or req.headers.get("range")
            requested_ranges.append(rng)
            spec = rng.split("=")[1]
            s_str, e_str = spec.split("-")
            s, e = int(s_str), int(e_str)
            return _FakeResp(full_data[s : e + 1])

    downloader = DirectFileDownloader()
    req = DownloadRequest(
        url="https://example.com/test.bin",
        options=DownloadOptions(output_directory=tmp_path, continue_partial=True),
    )
    downloader._download_multi_connection(
        opener=_FakeOpener(),  # type: ignore[arg-type]
        url="https://example.com/test.bin",
        base_headers={},
        part_path=part_path,
        state_path=state_path,
        total_size=total_size,
        num_connections=2,
        request=req,
        token=CancellationToken(),
        emit=lambda _ev: None,
    )

    # Verify it only requested the remaining 2nd half of each segment, not from 0
    assert f"bytes={seg0_done}-{half - 1}" in requested_ranges
    assert f"bytes={seg1_done}-{total_size - 1}" in requested_ranges
    assert part_path.read_bytes() == full_data


def test_phase1_dynamic_headers_and_short_url_expander(monkeypatch: pytest.MonkeyPatch) -> None:
    from mediaforge.downloader.site_headers import (
        apply_site_headers,
        get_site_headers,
        register_dynamic_headers,
    )
    from mediaforge.downloader.urls import expand_short_url, is_short_redirect_url

    # 1. Dynamic browser request header passthrough
    cdn_stream = "https://cdn-edge-99.customstream.net/hls/master.m3u8?token=abc"
    register_dynamic_headers(
        cdn_stream,
        {
            "Referer": "https://watch.customstream.net/movie/123",
            "Origin": "https://watch.customstream.net",
            "Authorization": "Bearer secret-jwt",
            "Host": "should-be-filtered.net",
        },
    )
    headers = get_site_headers(cdn_stream)
    assert headers["Referer"] == "https://watch.customstream.net/movie/123"
    assert headers["Origin"] == "https://watch.customstream.net"
    assert headers["Authorization"] == "Bearer secret-jwt"
    assert "Host" not in headers

    opts: dict[str, object] = {}
    apply_site_headers(opts, "https://other-cdn.example.org/video.mp4", page_url="https://portal.example.org/watch/5")
    http_hdrs = opts.get("http_headers")
    assert isinstance(http_hdrs, dict)
    assert http_hdrs["Referer"] == "https://portal.example.org/watch/5"
    assert http_hdrs["Origin"] == "https://portal.example.org"

    # 2. Short URL detection & expansion
    assert is_short_redirect_url("https://vt.tiktok.com/ZS8abc123/")
    assert is_short_redirect_url("https://fb.watch/xyz987/")
    assert is_short_redirect_url("https://www.facebook.com/share/r/19AbCdEfG/")
    assert is_short_redirect_url("https://xhslink.com/a/123456")
    assert is_short_redirect_url("https://b23.tv/BV1xx411c7mD")
    assert not is_short_redirect_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    class _FakeRedirectResp:
        def geturl(self) -> str:
            return "https://www.tiktok.com/@creator/video/7123456789012345678"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(
        "mediaforge.downloader.urls.urlopen",
        lambda req, timeout=8.0: _FakeRedirectResp(),
    )
    expanded = expand_short_url("https://vt.tiktok.com/ZS8abc123/")
    assert expanded == "https://www.tiktok.com/@creator/video/7123456789012345678"


def test_phase2_cloud_storage_resolvers(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    from mediaforge.downloader.cloud_resolvers import CloudStorageResolver, is_cloud_file_url

    # 1. Dropbox direct rewrite
    dropbox_url = "https://www.dropbox.com/scl/fi/abc123xyz/Project_Assets.zip?rlkey=999&dl=0"
    assert is_cloud_file_url(dropbox_url)
    res_db = CloudStorageResolver.resolve(dropbox_url)
    assert res_db is not None
    assert res_db.provider == "Dropbox"
    assert "dl=1" in res_db.direct_url
    assert res_db.filename == "Project_Assets.zip"

    # 2. GitHub Blob binary rewrite
    gh_url = "https://github.com/org/repo/blob/main/releases/installer-v2.exe"
    assert is_cloud_file_url(gh_url)
    res_gh = CloudStorageResolver.resolve(gh_url)
    assert res_gh is not None
    assert res_gh.provider == "GitHubRaw"
    assert res_gh.direct_url == "https://raw.githubusercontent.com/org/repo/main/releases/installer-v2.exe"
    assert res_gh.filename == "installer-v2.exe"

    # 3. Google Drive large file (>100MB) virus-scan confirmation form bypass
    gdrive_url = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view?usp=sharing"
    assert is_cloud_file_url(gdrive_url)

    fake_gdrive_html = b"""
    <html><body>
    <span class="uc-name-size"><a href="/open?id=1AbCdEfGhIjKlMnOpQrStUvWxYz012345">Studio_Master_4K.mkv</a> (1.5G)</span>
    <form id="download-form" action="https://drive.usercontent.google.com/download" method="get">
      <input type="hidden" name="id" value="1AbCdEfGhIjKlMnOpQrStUvWxYz012345">
      <input type="hidden" name="export" value="download">
      <input type="hidden" name="confirm" value="t">
      <input type="hidden" name="uuid" value="99887766-5544-3322-1100-aabbccddeeff">
    </form>
    </body></html>
    """

    class _FakeGDriveResp:
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def geturl(self) -> str:
            return gdrive_url

        def read(self, n: int = -1) -> bytes:
            return fake_gdrive_html

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class _FakeOpener:
        def open(self, req, timeout=15.0):
            return _FakeGDriveResp()

    monkeypatch.setattr(
        "mediaforge.downloader.cloud_resolvers.build_opener",
        lambda *args: _FakeOpener(),
    )
    res_gd = CloudStorageResolver.resolve(gdrive_url)
    assert res_gd is not None
    assert res_gd.provider == "GoogleDrive"
    assert res_gd.filename == "Studio_Master_4K.mkv"
    assert res_gd.filesize == int(1.5 * (1024**3))
    assert "drive.usercontent.google.com/download" in res_gd.direct_url
    assert "uuid=99887766-5544-3322-1100-aabbccddeeff" in res_gd.direct_url
    assert "confirm=t" in res_gd.direct_url

    # 4. MediaFire scrambled download button extraction
    mf_url = "https://www.mediafire.com/file/xyz987654/Custom_ROM_v4.zip/file"
    assert is_cloud_file_url(mf_url)
    scrambled = base64.b64encode(b"https://download2280.mediafire.com/token123/xyz987654/Custom_ROM_v4.zip").decode()
    fake_mf_html = f"""
    <html><body>
      <div class="dl-btn-label" title="Custom_ROM_v4.zip">Custom_ROM_v4.zip</div>
      <a id="downloadButton" data-scrambled-url="{scrambled}" href="#">Download</a>
    </body></html>
    """.encode("utf-8")

    class _FakeMFResp:
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def geturl(self) -> str:
            return mf_url

        def read(self, n: int = -1) -> bytes:
            return fake_mf_html

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(
        "mediaforge.downloader.cloud_resolvers.urlopen",
        lambda req, timeout=15.0: _FakeMFResp(),
    )
    res_mf = CloudStorageResolver.resolve(mf_url)
    assert res_mf is not None
    assert res_mf.provider == "MediaFire"
    assert res_mf.filename == "Custom_ROM_v4.zip"
    assert res_mf.direct_url == "https://download2280.mediafire.com/token123/xyz987654/Custom_ROM_v4.zip"


def test_phase3_nextgen_social_unwrapper() -> None:
    from mediaforge.downloader.unwrapper import extract_embedded_candidates

    # 1. Xiaohongshu (RED) SSR JSON state extraction
    xhs_html = r"""
    <html><head><title>Xiaohongshu Post</title></head>
    <body>
    <script>window.__INITIAL_STATE__ = {"note":{"video":{"masterUrl":"https:\u002F\u002Fsns-video-bd.xhscdn.com\u002Fstream\u002F110\u002F258\u002F01e5a9b.mp4"}}};</script>
    </body></html>
    """
    xhs_candidates = extract_embedded_candidates(
        xhs_html, "https://www.xiaohongshu.com/explore/66112233445566"
    )
    assert any(
        c.host_name == "Xiaohongshu"
        and c.url == "https://sns-video-bd.xhscdn.com/stream/110/258/01e5a9b.mp4"
        for c in xhs_candidates
    )

    # 2. Threads.net video_versions extraction
    threads_html = r"""
    <html><body>
    <script type="application/json">
    {"video_versions":[{"type":101,"url":"https:\/\/scontent.cdninstagram.com\/v\/t50.2886-16\/threads_clip.mp4?efg=123\u0026ccb=7-5"}]}
    </script>
    </body></html>
    """
    threads_candidates = extract_embedded_candidates(
        threads_html, "https://www.threads.net/@user/post/C9abcDEF"
    )
    assert any(
        c.host_name == "Threads"
        and "https://scontent.cdninstagram.com/v/t50.2886-16/threads_clip.mp4?efg=123&ccb=7-5" in c.url
        for c in threads_candidates
    )

    # 3. Telegram public post video extraction
    tg_html = """
    <html><body>
    <video src="https://cdn4.telesco.pe/file/telegram_channel_video_99.mp4" controls></video>
    </body></html>
    """
    tg_candidates = extract_embedded_candidates(tg_html, "https://t.me/durov/250")
    assert any(
        "https://cdn4.telesco.pe/file/telegram_channel_video_99.mp4" == c.url
        for c in tg_candidates
    )


def test_phase4_engine_updater_service(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from mediaforge.services.engine_updater import EngineUpdateService, is_newer_version

    assert is_newer_version("2025.01.01", "2026.03.15") is True
    assert is_newer_version("2026.03.15", "2026.03.15") is False
    assert is_newer_version("2026.05.01", "2026.03.15") is False
    assert is_newer_version(None, "1.28.0") is True

    updater = EngineUpdateService()
    yt_ver = updater.get_installed_version("yt-dlp")
    assert yt_ver is not None

    monkeypatch.setattr(
        EngineUpdateService,
        "get_installed_version",
        staticmethod(lambda pkg: "2025.01.01" if pkg == "yt-dlp" else "1.27.0"),
    )
    monkeypatch.setattr(
        EngineUpdateService,
        "fetch_latest_pypi_version",
        staticmethod(lambda pkg, timeout=8.0: "2026.11.10" if pkg == "yt-dlp" else "1.27.0"),
    )

    checks = updater.check_for_updates(("yt-dlp", "gallery-dl"))
    assert len(checks) == 2
    assert checks[0].package == "yt-dlp"
    assert checks[0].update_available is True
    assert checks[1].package == "gallery-dl"
    assert checks[1].update_available is False

    # Simulate pip upgrade completing and updating version
    installed_map = {"yt-dlp": "2025.01.01", "gallery-dl": "1.27.0"}
    monkeypatch.setattr(
        EngineUpdateService,
        "get_installed_version",
        staticmethod(lambda pkg: installed_map[pkg]),
    )

    def _fake_run(cmd, **kwargs):
        installed_map["yt-dlp"] = "2026.11.10"
        return subprocess.CompletedProcess(cmd, 0, stdout="Successfully installed yt-dlp-2026.11.10", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    report = updater.update_engines(("yt-dlp", "gallery-dl"))
    assert report.success is True
    assert any("yt-dlp" in item for item in report.updated_packages)
    assert "2026.11.10" in report.message


def test_phase5_category_router_and_confirm_dialog(qt_app, tmp_path: Path) -> None:
    from mediaforge.services.automation import CategoryRouter
    from mediaforge.ui.dialogs import DownloadConfirmDialog

    assert CategoryRouter.resolve_directory(tmp_path, "setup.exe", "") == tmp_path / "Programs"
    assert CategoryRouter.resolve_directory(tmp_path, "archive.7z", "") == tmp_path / "Compressed"
    assert CategoryRouter.resolve_directory(tmp_path, "ubuntu.iso", "") == tmp_path / "Disk Images"
    assert CategoryRouter.resolve_directory(tmp_path, "manual.pdf", "") == tmp_path / "Documents"
    assert CategoryRouter.resolve_directory(tmp_path, "track.flac", "") == tmp_path / "Audio"
    assert (
        CategoryRouter.resolve_directory(tmp_path, "", "https://www.youtube.com/watch?v=123")
        == tmp_path / "Video"
    )
    # Prevent double-nesting if base directory is already a category subfolder
    video_sub = tmp_path / "Video"
    assert (
        CategoryRouter.resolve_directory(video_sub, "clip.mp4", "https://www.youtube.com/watch?v=123")
        == video_sub
    )

    dialog = DownloadConfirmDialog(
        url="https://example.com/releases/Installer.exe",
        filename="Installer.exe",
        default_directory=tmp_path,
        filesize=1048576,
        category_routing_enabled=True,
    )
    assert dialog.target_directory == tmp_path / "Programs"

    # Dynamically updates category subfolder when user changes extension
    dialog.filename_edit.setText("Installer_Package.zip")
    assert dialog.target_directory == tmp_path / "Compressed"


def test_phase5_network_monitor_scheduler_and_checksums(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from datetime import datetime
    from uuid import uuid4
    from mediaforge.downloader.verification import (
        compute_file_checksum,
        verify_file_checksum,
        verify_output_files,
    )
    from mediaforge.services.automation import NetworkConnectivityMonitor, QueueScheduler

    # 1. File integrity checksums (SHA-256 & MD5)
    sample = tmp_path / "payload.bin"
    sample.write_bytes(b"MediaForge-Enterprise-Verification-Payload")
    sha256_hex = compute_file_checksum(sample, "sha256")
    md5_hex = compute_file_checksum(sample, "md5")
    assert len(sha256_hex) == 64
    assert len(md5_hex) == 32
    assert verify_file_checksum(sample, sha256_hex) is True
    assert verify_file_checksum(sample, f"sha256:{sha256_hex}") is True
    assert verify_file_checksum(sample, md5_hex) is True
    assert verify_file_checksum(sample, "0" * 64) is False

    ver_res = verify_output_files(
        [sample],
        output_directory=tmp_path,
        use_ffprobe=False,
        expected_checksum=sha256_hex,
    )
    assert ver_res.checksums[sample.resolve()] == sha256_hex

    # 2. Network Connectivity Monitor auto-resume signal
    monitor = NetworkConnectivityMonitor(poll_interval_ms=60000)
    job_id = uuid4()
    monitor.record_interrupted_job(job_id)
    assert monitor.is_online is False
    assert job_id in monitor.interrupted_jobs

    restored_batches: list[tuple] = []
    monitor.connectivity_restored.connect(restored_batches.append)
    monkeypatch.setattr(NetworkConnectivityMonitor, "check_online", classmethod(lambda cls, timeout=2.0: True))
    monitor._poll_connectivity()
    assert monitor.is_online is True
    assert len(restored_batches) == 1
    assert restored_batches[0] == (job_id,)

    # 3. Queue Scheduler start/stop triggers
    scheduler = QueueScheduler()
    scheduler.configure(enabled=True, start_time="02:30", stop_time="06:00")
    events: list[str] = []
    scheduler.scheduled_start_triggered.connect(lambda: events.append("start"))
    scheduler.scheduled_stop_triggered.connect(lambda: events.append("stop"))

    assert scheduler.check_now(datetime(2026, 11, 10, 2, 30, 5)) == "start"
    # Does not fire twice on the same day
    assert scheduler.check_now(datetime(2026, 11, 10, 2, 30, 45)) is None
    assert scheduler.check_now(datetime(2026, 11, 10, 6, 0, 0)) == "stop"
    assert events == ["start", "stop"]


def test_phase6_torrent_and_magnet_protocol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mediaforge.downloader.analyzer import YtdlpAnalyzer
    from mediaforge.downloader.engine import YtdlpDownloadEngine
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest, MediaType, ResultStatus
    from mediaforge.downloader.torrent_downloader import (
        is_torrent_candidate,
        parse_magnet_info,
    )
    from mediaforge.downloader.urls import (
        extract_url_candidates,
        is_magnet_or_torrent_url,
        normalize_url_for_dedup,
        validate_media_url,
    )

    magnet_uri = (
        "magnet:?xt=urn:btih:0123456789ABCDEF0123456789ABCDEF01234567"
        "&dn=Ubuntu+24.04+LTS+Desktop+ISO&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337"
    )
    torrent_url = "https://releases.ubuntu.com/24.04/ubuntu-24.04-desktop-amd64.iso.torrent"

    assert is_magnet_or_torrent_url(magnet_uri)
    assert is_magnet_or_torrent_url(torrent_url)
    assert is_torrent_candidate(magnet_uri)
    assert is_torrent_candidate(torrent_url)
    assert validate_media_url(magnet_uri).startswith("magnet:?xt=urn:btih:")
    assert extract_url_candidates(f"Download via {magnet_uri} now!") == (magnet_uri,)
    assert normalize_url_for_dedup(magnet_uri) == (
        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    )

    title, info_hash = parse_magnet_info(magnet_uri)
    assert title == "Ubuntu 24.04 LTS Desktop ISO"
    assert info_hash == "0123456789abcdef0123456789abcdef01234567"

    # Analyzer routes Magnet URIs to TorrentAnalyzer
    meta = YtdlpAnalyzer().analyze(magnet_uri)
    assert meta.extractor == "bittorrent"
    assert meta.media_type is MediaType.FILE
    assert meta.title == "Ubuntu 24.04 LTS Desktop ISO"

    # Engine routes Magnet URIs to TorrentDownloader with aria2c telemetry
    out_file = tmp_path / "Ubuntu-24.04.iso"
    out_file.write_bytes(b"ISO-BINARY-CONTENT" * 100)

    class _FakeAria2Proc:
        def __init__(self) -> None:
            self.stdout = iter(
                [
                    "[#1a2b3c 50MiB/100MiB(50%) CN:14 SD:5 DL:12.5MiB ETA:4s]\n",
                    f"Download complete: {out_file}\n",
                ]
            )

        def wait(self, timeout=None) -> int:
            return 0

        def poll(self) -> int:
            return 0

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

    monkeypatch.setattr(
        "mediaforge.downloader.torrent_downloader.find_aria2c_binary",
        lambda configured=None: "aria2c.exe",
    )
    monkeypatch.setattr(
        "mediaforge.downloader.torrent_downloader.subprocess.Popen",
        lambda *args, **kwargs: _FakeAria2Proc(),
    )

    events = []
    req = DownloadRequest(
        url=magnet_uri,
        options=DownloadOptions(output_directory=tmp_path, rate_limit_bytes_per_second=5_000_000),
    )
    res = YtdlpDownloadEngine().download(req, progress_callback=events.append)
    assert res.status is ResultStatus.COMPLETED
    assert out_file in res.output_files
    assert any(
        ev.connection_count == 14 and ev.transfer_engine == "aria2c (BitTorrent)"
        for ev in events
    )


def test_phase7_zero_trust_bridge_dpapi_and_ua_rotation(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request
    from mediaforge.downloader.cookies import (
        load_protected_cookie_vault,
        merge_netscape_cookies,
        protect_cookie_bytes,
        unprotect_cookie_bytes,
    )
    from mediaforge.downloader.site_headers import (
        USER_AGENT_POOL,
        get_site_headers,
        rotate_user_agent,
    )
    from mediaforge.services.browser_bridge import (
        BrowserBridgeServer,
        is_allowed_bridge_origin,
    )

    # 1. Zero-Trust Origin validation & Payload size limit
    assert is_allowed_bridge_origin(None) is True
    assert is_allowed_bridge_origin("chrome-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("moz-extension://1234-5678") is True
    assert is_allowed_bridge_origin("http://127.0.0.1:8765") is True
    assert is_allowed_bridge_origin("https://malicious-site.example.com") is False

    bridge = BrowserBridgeServer(start_port=18865, start_ws_port=18866)
    assert bridge.start() is True
    try:
        url = f"http://127.0.0.1:{bridge.port}/api/download"
        # Disallowed origin -> 403 Forbidden
        bad_origin_req = urllib.request.Request(
            url,
            data=b'{"url":"https://www.youtube.com/watch?v=123"}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil-attacker.example.com",
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_origin_req, timeout=5)
        assert exc_info.value.code == 403
    finally:
        bridge.stop()

    # 2. Windows DPAPI Cookie Vault encryption/decryption roundtrip
    secret_cookie = (
        b"# Netscape HTTP Cookie File\n"
        b".youtube.com\tTRUE\t/\tTRUE\t1999999999\tLOGIN_INFO\tsuper_secret_token_999\n"
    )
    encrypted_blob = protect_cookie_bytes(secret_cookie)
    assert encrypted_blob != secret_cookie
    assert b"super_secret_token_999" not in encrypted_blob
    decrypted_blob = unprotect_cookie_bytes(encrypted_blob)
    assert decrypted_blob == secret_cookie

    cookie_file = tmp_path / "session_cookies.txt"
    merge_netscape_cookies(cookie_file, secret_cookie.decode("utf-8"))
    vault_file = tmp_path / "session_cookies.txt.dpapi"
    assert vault_file.is_file()
    restored = load_protected_cookie_vault(cookie_file)
    assert restored is not None
    assert "super_secret_token_999" in restored

    # 3. Anti-Throttle User-Agent Pool Rotation
    target_url = "https://throttled-cdn.example.net/file.zip"
    ua1 = rotate_user_agent(target_url)
    ua2 = rotate_user_agent(target_url)
    assert ua1 in USER_AGENT_POOL
    assert ua2 in USER_AGENT_POOL
    assert ua1 != ua2
    assert get_site_headers(target_url)["User-Agent"] == ua2


def test_phase8_segment_visualizer_and_diagnostics(qt_app, tmp_path: Path) -> None:
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QStyleOptionViewItem
    from mediaforge.core.diagnostics import (
        collect_environment_diagnostics,
        format_environment_report,
    )
    from mediaforge.downloader.jobs import DownloadJob
    from mediaforge.downloader.models import (
        DownloadOptions,
        DownloadRequest,
        DownloadStage,
        JobState,
    )
    from mediaforge.downloader.progress import ProgressEvent
    from mediaforge.ui.controller import _queue_snapshot
    from mediaforge.ui.pages.queue import ProgressDelegate, QueueTableModel

    # 1. Queue snapshot includes connection_count, transfer_engine, and transfer_protocol
    req = DownloadRequest(
        url="https://example.com/large_archive.zip",
        options=DownloadOptions(output_directory=tmp_path),
    )
    job = DownloadJob(request=req, state=JobState.DOWNLOADING)
    job.latest_progress = ProgressEvent(
        request_id=req.request_id,
        stage=DownloadStage.DOWNLOADING,
        downloaded_bytes=50 * 1024 * 1024,
        total_bytes=100 * 1024 * 1024,
        speed_bytes_per_second=12 * 1024 * 1024,
        eta_seconds=4.0,
        percent=50.0,
        connection_count=8,
        transfer_engine="MediaForge Multi-Segment (IDM-style)",
        transfer_protocol="HTTP/Range",
    )
    snap = _queue_snapshot(job)
    assert snap["connection_count"] == 8
    assert snap["transfer_engine"] == "MediaForge Multi-Segment (IDM-style)"
    assert snap["transfer_protocol"] == "HTTP/Range"

    model = QueueTableModel()
    model.set_jobs([snap])
    prog_idx = model.index(0, 2)
    tooltip = model.data(prog_idx, Qt.ItemDataRole.ToolTipRole)
    assert "8 active segments" in str(tooltip)
    assert "MediaForge Multi-Segment" in str(tooltip)

    # Render ProgressDelegate with 8 segment dividers onto an offscreen image
    delegate = ProgressDelegate()
    img = QImage(220, 38, QImage.Format.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, 220, 38)
    delegate.paint(painter, opt, prog_idx)
    painter.end()

    # 2. Enterprise System Health & Diagnostics includes gallery-dl and playwright
    diag = collect_environment_diagnostics(working_directory=tmp_path)
    assert "yt-dlp" in diag.tools
    assert "gallery-dl" in diag.tools
    assert "playwright" in diag.tools
    assert "aria2c" in diag.tools
    assert "ffmpeg" in diag.tools
    report = format_environment_report(diag)
    assert "gallery-dl:" in report
    assert "playwright:" in report


def test_closed_source_app_updater_github_releases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import hashlib
    import io
    import json
    from mediaforge.services.app_updater import AppUpdateService

    installer_bytes = b"MZ-FAKE-MEDIAFORGE-SETUP-INSTALLER-BINARY-V0.2.0"
    installer_sha256 = hashlib.sha256(installer_bytes).hexdigest()

    release_json = {
        "tag_name": "v0.2.0",
        "name": "MediaForge Downloader v0.2.0",
        "body": f"### What's New\n- Added BitTorrent support\nSHA256: {installer_sha256}",
        "html_url": "https://github.com/mediaforge-org/mediaforge-releases/releases/tag/v0.2.0",
        "assets": [
            {
                "name": "MediaForge-Setup-0.2.0.exe",
                "size": len(installer_bytes),
                "browser_download_url": "https://github.com/mediaforge-org/mediaforge-releases/releases/download/v0.2.0/MediaForge-Setup-0.2.0.exe",
            }
        ],
    }

    class _FakeHttpResp:
        def __init__(self, data: bytes) -> None:
            self._stream = io.BytesIO(data)

        def read(self, n: int = -1) -> bytes:
            return self._stream.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def _fake_urlopen(req, timeout=10.0):
        url = req.full_url
        if "api.github.com/repos/" in url:
            return _FakeHttpResp(json.dumps(release_json).encode("utf-8"))
        return _FakeHttpResp(installer_bytes)

    monkeypatch.setattr("mediaforge.services.app_updater.urlopen", _fake_urlopen)

    service = AppUpdateService(
        release_repo="mediaforge-org/mediaforge-releases",
        updates_dir=tmp_path / "updates",
    )
    check = service.check_for_app_update(current_version="0.1.0")
    assert check.update_available is True
    assert check.latest_version == "0.2.0"
    assert check.release is not None
    assert check.release.installer_name == "MediaForge-Setup-0.2.0.exe"
    assert check.release.expected_sha256 == installer_sha256

    downloaded_path = service.download_installer(check.release)
    assert downloaded_path.is_file()
    assert downloaded_path.read_bytes() == installer_bytes


def test_frozen_wheel_hotswap_engine_updater(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import hashlib
    import io
    import json
    import sys
    import zipfile
    from mediaforge.services.engine_updater import (
        EngineUpdateService,
        activate_hot_swapped_engines,
    )

    # Build a synthetic pure-Python wheel in memory
    wheel_buf = io.BytesIO()
    with zipfile.ZipFile(wheel_buf, "w") as zf:
        zf.writestr("dummy_engine_pkg/__init__.py", '__version__ = "2026.12.01"\n')
    wheel_bytes = wheel_buf.getvalue()
    wheel_sha256 = hashlib.sha256(wheel_bytes).hexdigest()

    pypi_payload = {
        "info": {"version": "2026.12.01"},
        "urls": [
            {
                "packagetype": "bdist_wheel",
                "filename": "dummy_engine_pkg-2026.12.01-py3-none-any.whl",
                "url": "https://files.pythonhosted.org/packages/dummy_engine_pkg-2026.12.01-py3-none-any.whl",
                "digests": {"sha256": wheel_sha256},
            }
        ],
    }

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self, n: int = -1) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def _fake_urlopen(req, timeout=10.0):
        if req.full_url.endswith("/json"):
            return _FakeResp(json.dumps(pypi_payload).encode("utf-8"))
        return _FakeResp(wheel_bytes)

    monkeypatch.setattr("mediaforge.services.engine_updater.urlopen", _fake_urlopen)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    engine_dir = tmp_path / "engine_packages"
    updater = EngineUpdateService(engine_packages_dir=engine_dir)
    report = updater.update_engines(("dummy-engine-pkg",))
    assert report.success is True
    assert (engine_dir / "dummy_engine_pkg" / "__init__.py").is_file()
    assert activate_hot_swapped_engines(engine_dir) == engine_dir
    assert sys.path[0] == str(engine_dir)
    assert updater.get_installed_version("dummy-engine-pkg") == "2026.12.01"


def test_multi_browser_extension_origins_and_cookie_detection() -> None:
    from mediaforge.downloader.cookies import BrowserName, detect_installed_browsers
    from mediaforge.services.browser_bridge import is_allowed_bridge_origin

    # All popular browser extension URI schemes must be permitted by Zero-Trust bridge
    assert is_allowed_bridge_origin("brave-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("chrome-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("moz-extension://12345678-90ab-cdef") is True
    assert is_allowed_bridge_origin("opera-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("vivaldi-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("extension://abcdefghijklmnop") is True

    # Ensure BrowserName enum supports all major browsers and detect_installed_browsers runs cleanly
    assert BrowserName("brave") is BrowserName.BRAVE
    assert BrowserName("chrome") is BrowserName.CHROME
    assert BrowserName("edge") is BrowserName.EDGE
    assert BrowserName("firefox") is BrowserName.FIREFOX
    assert BrowserName("opera") is BrowserName.OPERA
    assert BrowserName("vivaldi") is BrowserName.VIVALDI
    assert BrowserName("chromium") is BrowserName.CHROMIUM
    assert BrowserName("whale") is BrowserName.WHALE
    detected = detect_installed_browsers()
    assert isinstance(detected, list)


def test_queue_persistence_across_shutdown_and_restart_and_options_sync(
    qt_app, tmp_path: Path
) -> None:
    from mediaforge.core.config import Settings
    from mediaforge.downloader.jobs import DownloadJob
    from mediaforge.downloader.models import (
        DownloadOptions,
        DownloadRequest,
        DownloadResult,
        JobState,
        MediaMetadata,
        MediaType,
        ResultStatus,
        utc_now,
    )
    from mediaforge.downloader.queue import DownloadQueue
    from mediaforge.database.database import Database
    from mediaforge.ui.pages.home import HomePage
    from mediaforge.ui.pages.queue import QueuePage

    # 1. Verify DownloadJob.from_dict restores metadata summary & display_title across restart
    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        options=DownloadOptions(output_directory=tmp_path),
        display_title="Rick Astley - Never Gonna Give You Up",
    )
    job_active = DownloadJob(req)
    job_active.attach_metadata(
        MediaMetadata(
            source_url=req.url,
            webpage_url=req.url,
            media_id="dQw4w9WgXcQ",
            title="Rick Astley - Never Gonna Give You Up",
            extractor="youtube",
            media_type=MediaType.VIDEO,
            uploader="Rick Astley",
        )
    )
    job_active.transition(JobState.QUEUED)
    job_active.transition(JobState.DOWNLOADING)

    snap_active = job_active.to_dict()
    restored_active = DownloadJob.from_dict(snap_active)
    assert restored_active.state is JobState.QUEUED
    assert restored_active.request.display_title == "Rick Astley - Never Gonna Give You Up"
    assert restored_active.metadata is not None
    assert restored_active.metadata.title == "Rick Astley - Never Gonna Give You Up"
    assert restored_active.metadata.extractor == "youtube"

    # 2. Verify SQLite database + DownloadQueue persistence of active, paused, and completed jobs
    db = Database(tmp_path / "queue_test.sqlite3")
    q1 = DownloadQueue(
        snapshot_callback=db.save_job,
        delete_snapshot_callback=lambda jid: db.delete_job(str(jid)),
    )
    j_paused = q1.add(
        DownloadRequest(
            url="https://example.com/archive.zip",
            options=DownloadOptions(output_directory=tmp_path),
            display_title="archive.zip",
        ),
        enqueue=False,
    )
    q1.pause(j_paused.job_id)

    j_done = q1.add(
        DownloadRequest(
            url="https://example.com/song.mp3",
            options=DownloadOptions(output_directory=tmp_path),
            display_title="song.mp3",
        )
    )
    claimed = q1.claim_next(timeout=0.1)
    assert claimed is not None and claimed.job_id == j_done.job_id
    out_file = tmp_path / "song.mp3"
    out_file.write_bytes(b"mp3data")
    q1.finish(
        j_done.job_id,
        DownloadResult(
            request_id=j_done.request.request_id,
            source_url=j_done.request.url,
            status=ResultStatus.COMPLETED,
            started_at=utc_now(),
            finished_at=utc_now(),
            output_files=(out_file,),
            bytes_downloaded=7,
        ),
    )

    # Save active interrupted job as well
    db.save_job(snap_active)

    # Simulate app restart: restore recoverable + recent terminal jobs
    recoverable = list(db.list_recoverable_jobs())
    terminal = db.list_jobs(states=("COMPLETED", "FAILED", "CANCELLED"))
    combined = recoverable + [r for r in terminal if r["id"] not in {x["id"] for x in recoverable}]
    normalized = []
    for row in combined:
        item = dict(row)
        item["job_id"] = item.get("job_id") or item.get("id")
        item["state"] = str(item.get("state", "queued")).lower()
        normalized.append(item)

    q2 = DownloadQueue()
    restored_jobs = q2.restore(normalized)
    assert len(restored_jobs) == 3
    states_by_title = {j.request.display_title: j.state for j in restored_jobs}
    assert states_by_title["Rick Astley - Never Gonna Give You Up"] is JobState.QUEUED
    assert states_by_title["archive.zip"] is JobState.PAUSED
    assert states_by_title["song.mp3"] is JobState.COMPLETED
    db.close()

    # 3. Verify Settings allows audio containers in default_container without validation error
    s = Settings(
        download_directory=str(tmp_path),
        temp_directory=str(tmp_path / "temp"),
        default_container="mp3",
    )
    s.validate()
    assert s.default_container == "mp3"

    # 4. Verify HomePage.set_defaults syncs checkboxes and audio container
    home = HomePage()
    home.set_defaults(
        str(tmp_path),
        "1080p",
        "mp3",
        embed_metadata=True,
        embed_thumbnail=True,
        download_subtitles=True,
    )
    assert home.metadata_check.isChecked() is True
    assert home.thumbnail_check.isChecked() is True
    assert home.subtitles_check.isChecked() is True
    assert home.mode_combo.currentData() == "audio"
    assert home.container_combo.currentData() == "mp3"

    # 5. Verify QueuePage filters including 'failed'
    qp = QueuePage()
    qp.set_jobs(
        [
            {"id": "1", "title": "A", "state": "downloading", "progress": 50},
            {"id": "2", "title": "B", "state": "completed", "progress": 100},
            {"id": "3", "title": "C", "state": "failed", "progress": 0, "error": "Network error"},
        ]
    )
    qp.set_filter("failed")
    assert qp.model.rowCount() == 1
    qp.set_filter("completed")
    assert qp.model.rowCount() == 1
    qp.set_filter("active")
    assert qp.model.rowCount() == 1
    qp.set_filter("all")
    assert qp.model.rowCount() == 3


def test_tapecontent_stream_and_enum_from_value_regression(tmp_path: Path) -> None:
    """Verify tapecontent.net stream URLs and Enum.from_value defaults never crash claim_next or stall."""
    from pathlib import Path
    from mediaforge.downloader import DownloadQueue, JobState
    from mediaforge.downloader.models import (
        AudioFormat,
        CodecPreference,
        DownloadMode,
        DownloadOptions,
        DownloadRequest,
        DynamicRangePreference,
        OverwritePolicy,
        VideoContainer,
    )
    from mediaforge.downloader.options import YtdlpOptionBuilder

    # 1. Verify all Enum.from_value methods return actual Enum instances on "auto" / unknown strings
    assert isinstance(CodecPreference.from_value("auto"), CodecPreference)
    assert CodecPreference.from_value("auto") is CodecPreference.BEST
    assert CodecPreference.from_value("h264") is CodecPreference.H264
    assert isinstance(DynamicRangePreference.from_value("auto"), DynamicRangePreference)
    assert DynamicRangePreference.from_value("auto") is DynamicRangePreference.ANY
    assert DynamicRangePreference.from_value("sdr") is DynamicRangePreference.PREFER_SDR
    assert DynamicRangePreference.from_value("hdr") is DynamicRangePreference.PREFER_HDR
    assert isinstance(DownloadMode.from_value("unknown_mode"), DownloadMode)
    assert isinstance(VideoContainer.from_value("unknown_container"), VideoContainer)
    assert isinstance(AudioFormat.from_value("unknown_audio"), AudioFormat)
    assert isinstance(OverwritePolicy.from_value("unknown_policy"), OverwritePolicy)

    # 2. Verify DownloadQueue.claim_next() with default "auto" settings transitions to DOWNLOADING
    #    and publishes job.to_dict() without AttributeError
    tapecontent_url = (
        "https://2475163186.tapecontent.net/radosgw/LMYm4jb84gHeg8/"
        "nOuDL73HJmDPt4nZKhgNOGg0XnBy_O88ZJZKcPJMoZJtxYhidw7Lhz0zIOdhaiXfvP82jR6SAIXo_"
        "FJJLbDr7UmfwuezB_tfBH9NUfnASsqTxC9g1SUJkH4i0GOSq5_5hr_ik147OsSRd_KwrYJfJ4w7dGtB32khNwREy9RGnMJkzoKvfKCW96yOXZBQP-"
        "F91AIKtuFdWXsoKne7ZgDuvzYoIsdggEHy1pI0IOSvsF4oKlRtDBIrJw2libBV9g-"
        "TVB4ujGnjZ6kr8lJpZ1sjTZ8in3CB3QMBDGSYOelLLvsiGWzkdtGfGLby4RI/"
        "JUY-638-MOSAIC-SEXTB.NET-05112026-SV1.mp4?stream=1"
    )
    opts = DownloadOptions(
        output_directory=tmp_path,
        codec_preference=CodecPreference.from_value("auto"),
        dynamic_range=DynamicRangePreference.from_value("auto"),
    )
    req = DownloadRequest(
        url=tapecontent_url,
        options=opts,
        display_title="JUY-638-MOSAIC-SEXTB.NET-05112026-SV1.mp4",
    )
    published_snapshots: list[dict] = []
    q = DownloadQueue(snapshot_callback=lambda snap: published_snapshots.append(dict(snap)))
    q.add(req)
    claimed = q.claim_next(timeout=0.2)
    assert claimed is not None
    assert claimed.state is JobState.DOWNLOADING
    assert len(published_snapshots) >= 2
    assert published_snapshots[-1]["state"] == "downloading"

    # 3. Verify YtdlpOptionBuilder.for_download injects Streamtape Referer/UA and bypasses 16-conn aria2c for ?stream=1
    ydl_params = YtdlpOptionBuilder.for_download(req)
    headers = ydl_params.get("http_headers") or {}
    assert headers.get("Referer") == "https://streamtape.com/"
    assert "Mozilla/5.0" in headers.get("User-Agent", "")
    assert "external_downloader" not in ydl_params

    # 4. Verify ANY unknown future website/CDN with direct/tokenized video streams is also handled automatically
    unknown_cdn_url = "https://brand-new-cdn-2026.xyz/storage/v1/movie_1080p.mp4?token=xyz987&expires=1799999999"
    unknown_req = DownloadRequest(
        url=unknown_cdn_url,
        options=opts,
        display_title="movie_1080p.mp4",
    )
    unknown_params = YtdlpOptionBuilder.for_download(unknown_req)
    unknown_headers = unknown_params.get("http_headers") or {}
    assert "Mozilla/5.0" in unknown_headers.get("User-Agent", "")
    assert unknown_headers.get("Referer") == "https://brand-new-cdn-2026.xyz/"
    assert "external_downloader" not in unknown_params


def test_queue_date_download_column_and_history_reconciliation(qt_app, tmp_path: Path) -> None:
    """Verify Date Download column on QueueTableModel, filter tabs, aria2c tuple order, and history reconciliation."""
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from mediaforge.database.database import Database
    from mediaforge.downloader.jobs import DownloadJob
    from mediaforge.downloader.models import (
        DownloadOptions,
        DownloadRequest,
        JobState,
    )
    from mediaforge.ui.controller import ApplicationController, _queue_snapshot
    from mediaforge.ui.pages.queue import QueuePage, QueueTableModel

    # 1. Verify QueueTableModel has 9 columns including "Type" at index 6, "Date Download" at index 7, and "Destination" at index 8
    assert QueueTableModel.HEADERS == (
        "Title",
        "Status",
        "Progress",
        "Transferred",
        "Speed",
        "ETA",
        "Type",
        "Date Download",
        "Destination",
    )
    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=mrWHxCfCYhI",
        options=DownloadOptions(output_directory=tmp_path),
        display_title="អប្សរលើដី _ THOL SOPHITI",
    )
    job = DownloadJob(request=req, state=JobState.COMPLETED)
    snap = _queue_snapshot(job)
    assert "date_download" in snap
    assert snap["date_download"]

    model = QueueTableModel()
    model.set_jobs([snap])
    assert model.columnCount() == 9
    type_display = model.data(model.index(0, 6), Qt.ItemDataRole.DisplayRole)
    date_display = model.data(model.index(0, 7), Qt.ItemDataRole.DisplayRole)
    dest_display = model.data(model.index(0, 8), Qt.ItemDataRole.DisplayRole)
    assert type_display == "MP4 Video File"
    assert isinstance(date_display, str) and date_display != "—"
    assert str(tmp_path) in str(dest_display)

    # 2. Verify QueuePage & HistoryPage multi-row ExtendedSelection and Clear Selected (N)
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QAbstractItemView
    from mediaforge.ui.pages.history import HistoryPage

    page = QueuePage()
    hist_page = HistoryPage()
    assert page.table.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    assert hist_page.table.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    assert "&&" in page._filter_buttons["active"].text()
    page.set_filter("failed")
    assert page.current_filter() == "failed"
    assert "Failed" in page.clear_btn.text()
    page.set_filter("all")
    assert page.current_filter() == "all"
    assert "Completed" in page.clear_btn.text()

    page.set_jobs(
        [
            {"id": "j1", "title": "Row 1", "state": "completed", "progress": 100},
            {"id": "j2", "title": "Row 2", "state": "completed", "progress": 100},
            {"id": "j3", "title": "Row 3", "state": "completed", "progress": 100},
        ]
    )
    sel_model = page.table.selectionModel()
    sel_Flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    sel_model.select(page.model.index(0, 0), sel_Flags)
    sel_model.select(page.model.index(2, 0), sel_Flags)
    assert "Clear Selected (2)" in page.clear_btn.text()
    removed_ids: list[str] = []
    page.remove_requested.connect(removed_ids.append)
    page.clear_btn.click()
    assert removed_ids == ["j1", "j3"]
    hist_page.close()

    # 3. Verify _reconcile_terminal_jobs_with_history promotes FAILED queue jobs that succeeded in History
    #    and clears stale latest_progress.stage="failed" so Status column shows "Completed"
    from mediaforge.downloader.models import DownloadStage
    from mediaforge.downloader.progress import ProgressEvent

    db = Database(tmp_path / "reconcile.sqlite3")
    db.initialize()
    failed_req = DownloadRequest(
        url="https://www.instagram.com/reel/Dd59t5mDkga/",
        options=DownloadOptions(output_directory=tmp_path),
        display_title="Baby I need a girl",
    )
    failed_job = DownloadJob(
        request=failed_req,
        state=JobState.FAILED,
        latest_progress=ProgressEvent(
            request_id=failed_req.request_id,
            stage=DownloadStage.FAILED,
            downloaded_bytes=0,
        ),
    )
    db.upsert_job(failed_job.to_dict())
    out_mp4 = tmp_path / "Baby I need a girl.mp4"
    out_mp4.write_bytes(b"video-bytes")
    db.add_history(
        {
            "job_id": str(failed_job.job_id),
            "title": "Baby I need a girl",
            "source_url": "https://www.instagram.com/reel/Dd59t5mDkga/",
            "platform": "instagram",
            "output_path": str(out_mp4),
            "status": "COMPLETED",
            "size_bytes": 11,
        }
    )
    dummy_ctrl = SimpleNamespace(
        database=db,
        settings=SimpleNamespace(download_directory=str(tmp_path)),
        logger=SimpleNamespace(debug=lambda *a, **k: None),
    )
    ApplicationController._reconcile_terminal_jobs_with_history(dummy_ctrl)
    assert len(db.list_jobs(states=("FAILED",))) == 0
    completed_rows = db.list_jobs(states=("COMPLETED",))
    assert len(completed_rows) == 1
    assert completed_rows[0]["progress"] == 100.0
    assert completed_rows[0]["output_path"] == str(out_mp4)
    restored_completed = DownloadJob.from_dict(completed_rows[0])
    reconciled_snap = _queue_snapshot(restored_completed)
    assert reconciled_snap["stage"] == "completed"
    assert reconciled_snap["downloaded_bytes"] == 11
    model.set_jobs([reconciled_snap])
    assert model.data(model.index(0, 1), Qt.ItemDataRole.DisplayRole) == "Completed"
    db.close()


def test_check_cookie_live_button_and_health_inspector(tmp_path: Path, qt_app) -> None:
    import time
    from mediaforge.downloader.cookies import inspect_cookie_health
    from mediaforge.ui.pages.settings import SettingsPage

    cookie_file = tmp_path / "cookies.txt"
    future_exp = int(time.time()) + 86400
    past_exp = 1000
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        f".youtube.com\tTRUE\t/\tTRUE\t{future_exp}\tSAPISID\tsecret123\n"
        f".instagram.com\tTRUE\t/\tTRUE\t{future_exp}\tsessionid\tig_secret\n"
        f".example.com\tTRUE\t/\tFALSE\t{past_exp}\told_token\texpired_val\n",
        encoding="utf-8",
    )

    report = inspect_cookie_health([cookie_file], browser_name=None)
    assert report.is_live is True
    assert report.total_cookies == 3
    assert report.live_cookies == 2
    assert report.expired_cookies == 1
    assert "YouTube / Google" in report.authenticated_platforms
    assert "Instagram" in report.authenticated_platforms
    assert "Live" in report.summary

    page = SettingsPage()
    triggered: list[bool] = []
    page.cookie_check_live_requested.connect(lambda: triggered.append(True))
    page.check_cookie_live_btn.click()
    assert triggered == [True]
    page.set_cookie_status(report.summary, is_live=report.is_live)
    assert page.cookie_status.property("role") == "status-success"
    page.close()


def test_queue_and_history_default_sort_by_date_newest_to_oldest(qt_app) -> None:
    from PySide6.QtCore import Qt
    from mediaforge.ui.pages.history import HistoryModel, HistoryPage
    from mediaforge.ui.pages.queue import QueuePage, QueueTableModel

    qpage = QueuePage()
    assert qpage.table.header().sortIndicatorSection() == QueueTableModel.DATE_COLUMN
    assert qpage.table.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    qpage.set_jobs(
        [
            {"id": "old", "title": "Old Video", "state": "completed", "date_download": "2026-11-10T08:00:00+00:00"},
            {"id": "new", "title": "Newest Video", "state": "completed", "date_download": "2026-11-11T16:59:00+00:00"},
            {"id": "mid", "title": "Middle Video", "state": "completed", "date_download": "2026-11-11T12:00:00+00:00"},
        ]
    )
    assert qpage.model.data(qpage.model.index(0, 0), Qt.ItemDataRole.DisplayRole) == "Newest Video"
    assert qpage.model.data(qpage.model.index(1, 0), Qt.ItemDataRole.DisplayRole) == "Middle Video"
    assert qpage.model.data(qpage.model.index(2, 0), Qt.ItemDataRole.DisplayRole) == "Old Video"
    qpage.close()

    hpage = HistoryPage()
    assert hpage.table.horizontalHeader().sortIndicatorSection() == HistoryModel.DATE_COLUMN
    assert hpage.table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    hpage.set_records(
        [
            {"id": "h-old", "title": "Old History", "timestamp": "2026-11-09T10:00:00+00:00"},
            {"id": "h-new", "title": "Newest History", "timestamp": "2026-11-11T17:00:00+00:00"},
            {"id": "h-mid", "title": "Mid History", "timestamp": "2026-11-10T15:00:00+00:00"},
        ]
    )
    assert hpage.proxy.data(hpage.proxy.index(0, 0), Qt.ItemDataRole.DisplayRole) == "Newest History"
    assert hpage.proxy.data(hpage.proxy.index(1, 0), Qt.ItemDataRole.DisplayRole) == "Mid History"
    assert hpage.proxy.data(hpage.proxy.index(2, 0), Qt.ItemDataRole.DisplayRole) == "Old History"
    hpage.close()


def test_type_column_and_header_checkbox_filter(qt_app) -> None:
    from PySide6.QtCore import Qt
    from mediaforge.ui.pages.history import HistoryModel, HistoryPage
    from mediaforge.ui.pages.queue import QueuePage, QueueTableModel

    qpage = QueuePage()
    qpage.set_jobs(
        [
            {"id": "1", "title": "Song.mp3", "output_path": "C:/dl/Song.mp3", "state": "completed"},
            {"id": "2", "title": "Movie.mp4", "output_path": "C:/dl/Movie.mp4", "state": "completed"},
            {"id": "3", "title": "Clip.webm", "output_path": "C:/dl/Clip.webm", "state": "completed"},
        ]
    )
    assert qpage.model.rowCount() == 3
    assert qpage.model.data(qpage.model.index(0, QueueTableModel.TYPE_COLUMN), Qt.ItemDataRole.DisplayRole) == "MP3 File"
    qpage.set_type_filter(["MP3 File", "WEBM Video File"])
    assert qpage.current_type_filter() == {"MP3 File", "WEBM Video File"}
    assert qpage.model.rowCount() == 2
    # Also filter by column 1 (Status) or column 0 (Title) simultaneously
    qpage.set_column_filter(0, ["Song.mp3"])
    assert qpage.model.rowCount() == 1
    qpage.set_column_filter(0, [])
    qpage.set_type_filter([])
    assert qpage.model.rowCount() == 3
    qpage.close()

    hpage = HistoryPage()
    hpage.set_records(
        [
            {"id": "h1", "title": "Track", "platform": "youtube", "quality": "1080p", "output_path": "C:/dl/Track.mp3", "format": "mp3"},
            {"id": "h2", "title": "Film", "platform": "instagram", "quality": "720p", "output_path": "C:/dl/Film.mp4", "format": "mp4"},
            {"id": "h3", "title": "Archive", "platform": "youtube", "quality": "1080p", "output_path": "C:/dl/Archive.zip", "format": "zip"},
        ]
    )
    assert hpage.proxy.rowCount() == 3
    assert hpage.proxy.data(hpage.proxy.index(0, HistoryModel.TYPE_COLUMN), Qt.ItemDataRole.DisplayRole) == "MP3 File"
    hpage.set_type_filter(["MP4 Video File"])
    assert hpage.current_type_filter() == {"MP4 Video File"}
    assert hpage.proxy.rowCount() == 1
    assert hpage.proxy.data(hpage.proxy.index(0, 0), Qt.ItemDataRole.DisplayRole) == "Film"
    hpage.set_type_filter([])
    # Filter by Platform (column 1)
    hpage.set_column_filter(1, ["youtube"])
    assert hpage.proxy.rowCount() == 2
    hpage.set_column_filter(1, [])
    assert hpage.proxy.rowCount() == 3

    # Verify Windows 11 Size rank buckets on History and Queue
    from mediaforge.ui.widgets.common import (
        classify_progress_bucket,
        classify_size_bucket,
        classify_title_bucket,
    )

    assert classify_size_bucket(8 * 1024) == "Tiny (0 - 16 KB)"
    assert classify_size_bucket(371 * 1024) == "Small (16 KB - 1 MB)"
    assert classify_size_bucket(15 * 1024 * 1024) == "Medium (1 - 128 MB)"
    assert classify_size_bucket(500 * 1024 * 1024) == "Large (128 MB - 1 GB)"
    assert classify_size_bucket(2 * (1024**3)) == "Huge (1-4 GB)"
    assert classify_size_bucket(0) == "Unspecified"
    assert classify_title_bucket("អប្សរលើដី") == "Khmer & Unicode (ក - អ)"
    assert classify_title_bucket("Baby I need a girl") == "A - H"
    assert classify_progress_bucket(100) == "Completed (100%)"

    hpage.set_records(
        [
            {"id": "s1", "title": "Small Clip", "size_bytes": 371 * 1024},
            {"id": "s2", "title": "Medium Movie", "size_bytes": 25 * 1024 * 1024},
            {"id": "s3", "title": "Unknown Size", "size_bytes": 0},
        ]
    )
    hpage.set_column_filter(HistoryModel.SIZE_COLUMN, ["Small (16 KB - 1 MB)"])
    assert hpage.proxy.rowCount() == 1
    assert hpage.proxy.data(hpage.proxy.index(0, 0), Qt.ItemDataRole.DisplayRole) == "Small Clip"
    hpage.set_column_filter(HistoryModel.SIZE_COLUMN, [])
    hpage.close()













