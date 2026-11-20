"""Targeted regression tests for Phase 3 audit hardening (Extensions, Bridge focus, HistoryFilter)."""

from __future__ import annotations

import json
import subprocess
import urllib.request
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = ROOT / "browser_extension"
FIREFOX_DIR = EXT_DIR / "firefox"


def test_p2_extension_manifests_and_firefox_sync() -> None:
    chrome_manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    ff_manifest = json.loads((FIREFOX_DIR / "manifest.json").read_text(encoding="utf-8"))

    assert chrome_manifest["version"] == ff_manifest["version"]
    assert "alarms" in chrome_manifest["permissions"]
    assert "alarms" in ff_manifest["permissions"]
    assert "storage" in chrome_manifest["permissions"]
    assert "downloads" in ff_manifest["permissions"]

    for shared_file in ("background.js", "content.js", "content.css", "page_sniffer.js"):
        assert (EXT_DIR / shared_file).read_bytes() == (FIREFOX_DIR / shared_file).read_bytes()


def test_p2_extension_js_syntax_valid() -> None:
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    for js_path in (
        EXT_DIR / "background.js",
        EXT_DIR / "content.js",
        EXT_DIR / "page_sniffer.js",
        FIREFOX_DIR / "background.js",
        FIREFOX_DIR / "content.js",
    ):
        completed = subprocess.run(
            [str(node_exe), "--check", str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, f"Syntax error in {js_path}: {completed.stderr}"


def test_p2_extension_hardening_features_present() -> None:
    bg = (EXT_DIR / "background.js").read_text(encoding="utf-8")
    content = (EXT_DIR / "content.js").read_text(encoding="utf-8")

    # MV3 Service Worker persistence & alarms reconnect
    assert "chrome.storage.session" in bg
    assert "ensureSessionHydrated" in bg
    assert "chrome.alarms.create" in bg
    assert "chrome.alarms.onAlarm" in bg

    # Shared bounded outgoing header capture (no leaked fallback listener)
    assert "function handleOutgoingRequestHeaders" in bg
    assert bg.count("handleOutgoingRequestHeaders") >= 3

    # POST /api/formats with request headers and port scan retry
    assert "/api/formats" in bg
    assert 'method: "POST"' in bg
    assert "request_headers: reqHeaders" in bg

    # Firefox downloads.onCreated takeover fallback
    assert "chrome.downloads.onDeterminingFilename" in bg
    assert "chrome.downloads.onCreated" in bg

    # Toolbar icon guard avoids bogus analyze on non-media pages
    assert 'action: "focus"' in bg
    assert "isLikelyMediaOrSupportedUrl" in bg

    # Multi-video panel scroll refresh key includes pageVideosKey
    assert "pageVideosKey" in content
    assert "appendMultiVideoSection(list, pageVideos)" in content

    # Browser performance optimizations (v1.2.1):
    # 1. Native webRequest resource-type filter skips images/CSS/JS/fonts/pings
    assert "WEB_REQUEST_TYPES" in bg
    assert 'types: WEB_REQUEST_TYPES' in bg
    # 2. Fast parallel localhost port discovery with single-flight coalescing
    assert "Promise.all" in bg
    assert "_activeHealthCheckPromise" in bg
    # 3. content.js does not inject page_sniffer.js onto non-YouTube sites, defers yt-dlp probes
    #    until user opens dropdown, and lazily attaches scroll listeners only when media exists
    assert 'chrome.runtime.getURL("page_sniffer.js")' not in content
    assert "allowBackendProbe" in content
    assert "ensureScrollListenersAttached" in content
    # 4. page_sniffer.js slims YouTube payloads, skips non-YouTube hosts, and rejects stale videoId
    sniffer = (EXT_DIR / "page_sniffer.js").read_text(encoding="utf-8")
    assert "slimPlayerPayload" in sniffer
    assert 'host.includes("youtube.com")' in sniffer
    assert "CustomEvent" not in sniffer
    assert "getCurrentUrlVideoId" in sniffer
    assert "matchesCurrentUrl" in sniffer
    # 5. YouTube watch page never hijacks URL from #movie_player .ytp-next-button / endscreen links
    assert "if (pageVideoId && !previewCard)" in content
    assert "if (isYouTube && getYouTubeVideoIdFromUrl(window.location.href))" in content


def test_p2_youtube_watch_page_never_resolves_next_button_video() -> None:
    """Verify resolveVideoPermalink returns current YouTube video, never .ytp-next-button."""
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    # Extract getYouTubeVideoIdFromUrl and resolveVideoPermalink directly from content.js and run in Node
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const fn1Match = src.match(/function getYouTubeVideoIdFromUrl\(url\)[\s\S]*?\n  \}/);
const fn2Match = src.match(/function resolveVideoPermalink\(video\)[\s\S]*?\n  \}/);
if (!fn1Match || !fn2Match) throw new Error('Could not extract functions');

global.window = {
  location: {
    hostname: 'www.youtube.com',
    href: 'https://www.youtube.com/watch?v=CURRENT_VIDEO_A&list=RD123'
  }
};
global.document = { body: {} };
let activeVideoElement = null;

eval(fn1Match[0]);
eval(fn2Match[0]);

// Simulate YouTube #movie_player with .ytp-next-button pointing to a DIFFERENT video!
const moviePlayer = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: (sel) => ({ href: 'https://www.youtube.com/watch?v=WRONG_NEXT_VIDEO_B' }),
};
const videoEl = {
  isConnected: true,
  currentSrc: 'blob:https://www.youtube.com/uuid-1234',
  src: '',
  parentElement: moviePlayer,
  closest: () => null,
  querySelector: () => null,
};

const resolved = resolveVideoPermalink(videoEl);
if (resolved !== 'https://www.youtube.com/watch?v=CURRENT_VIDEO_A&list=RD123') {
  throw new Error('Expected CURRENT_VIDEO_A, got: ' + resolved);
}

// Simulate YouTube Home feed preview card -> MUST resolve the preview card's video!
global.window.location.href = 'https://www.youtube.com/';
const cardEl = {
  querySelector: () => ({ href: 'https://www.youtube.com/watch?v=FEED_CARD_VIDEO_C' }),
};
const feedVideoEl = {
  isConnected: true,
  currentSrc: 'blob:https://www.youtube.com/uuid-5678',
  src: '',
  parentElement: cardEl,
  closest: () => cardEl,
  querySelector: () => null,
};
const feedResolved = resolveVideoPermalink(feedVideoEl);
if (feedResolved !== 'https://www.youtube.com/watch?v=FEED_CARD_VIDEO_C') {
  throw new Error('Expected FEED_CARD_VIDEO_C, got: ' + feedResolved);
}
console.log('OK');
"""
    completed = subprocess.run(
        [str(node_exe), "-e", script, str(EXT_DIR / "content.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, f"Node test failed: {completed.stderr}\n{completed.stdout}"
    assert "OK" in completed.stdout


def test_p2_bridge_http_focus_endpoint_emits_focus_action() -> None:
    import socket

    from PySide6.QtWidgets import QApplication
    from mediaforge.services.browser_bridge import BrowserBridgeServer

    _app = QApplication.instance() or QApplication(["mediaforge-tests"])
    received: list[dict[str, object]] = []

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        http_port = s.getsockname()[1]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        ws_port = s.getsockname()[1]

    server = BrowserBridgeServer(start_port=http_port, start_ws_port=ws_port)
    server.download_requested.connect(received.append)
    assert server.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/api/focus",
            data=b'{"action":"focus"}',
            headers={
                "Content-Type": "application/json",
                "Origin": "chrome-extension://abcdefghijklmnop",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["success"] is True

        _app.processEvents()
        assert received
        assert received[-1]["action"] == "focus"
    finally:
        server.stop()


def test_p2_controller_focus_action_does_not_analyze_url() -> None:
    from mediaforge.ui.controller import ApplicationController

    dummy = SimpleNamespace(
        window=MagicMock(isVisible=MagicMock(return_value=False)),
        _analyze_url=MagicMock(),
    )
    ApplicationController._handle_browser_download(dummy, {"action": "focus"})  # type: ignore[arg-type]

    dummy.window.showNormal.assert_called_once()
    dummy.window.raise_.assert_called_once()
    dummy.window.activateWindow.assert_called_once()
    dummy._analyze_url.assert_not_called()


def test_p2_history_filter_emits_no_deprecation_warnings() -> None:
    from PySide6.QtWidgets import QApplication
    from mediaforge.ui.pages.history import HistoryFilter, HistoryModel

    _app = QApplication.instance() or QApplication(["mediaforge-tests"])
    model = HistoryModel()
    model.set_records(
        [
            {"title": "Alpha Clip", "platform": "YouTube", "format": "mp4"},
            {"title": "Beta Song", "platform": "SoundCloud", "format": "mp3"},
        ]
    )
    proxy = HistoryFilter()
    proxy.setSourceModel(model)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        proxy.set_query("alpha")
        proxy.set_type_filter(["MP4 Video"])
        proxy.set_query("")
        proxy.set_type_filter([])

    dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert dep_warnings == [], f"Unexpected DeprecationWarnings: {[str(w.message) for w in dep_warnings]}"
    assert proxy.rowCount() == 2
