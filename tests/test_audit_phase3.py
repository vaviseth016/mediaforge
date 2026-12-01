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

    for shared_file in ("background.js", "content.js", "content.css", "page_sniffer.js", "popup.js"):
        assert (EXT_DIR / shared_file).read_bytes() == (FIREFOX_DIR / shared_file).read_bytes()


def test_p2_extension_js_syntax_valid() -> None:
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    for js_path in (
        EXT_DIR / "background.js",
        EXT_DIR / "content.js",
        EXT_DIR / "page_sniffer.js",
        EXT_DIR / "popup.js",
        FIREFOX_DIR / "background.js",
        FIREFOX_DIR / "content.js",
        FIREFOX_DIR / "popup.js",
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
    # 5. Cross-platform dedicated video page lock & HLS episode switching (v1.2.2 + v1.2.3)
    assert "if (pageVideoId && !previewCard)" in content
    assert "if (isYouTube && getYouTubeVideoIdFromUrl(window.location.href))" in content
    assert "function isDedicatedPlatformVideoPage(url)" in content
    assert "preferPlatformPermalink" in content
    assert "replaceHls" in bg
    assert "getUrlDirectoryPrefix" in bg
    popup = (EXT_DIR / "popup.js").read_text(encoding="utf-8")
    assert "isSupportedPlatformUrl" in popup
    assert "preferPlatformFormats" in popup


def test_p2_cross_platform_video_permalink_and_stream_targeting() -> None:
    """Verify dedicated single-video pages across YouTube, Facebook, TikTok, Instagram, X, and Vimeo
    never hijack URLs from Next/Suggested/Quoted links or preloaded/ad network streams, while feed
    cards still resolve their per-post permalinks cleanly."""
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const domainsMatch = src.match(/const KNOWN_YTDL_DOMAINS = \[[\s\S]*?\];/);
const fnDedicated = src.match(/function isDedicatedPlatformVideoPage\(url\)[\s\S]*?\n  \}/);
const fnId = src.match(/function getDedicatedPlatformVideoId\(url\)[\s\S]*?\n  \}/);
const fnYtId = src.match(/function getYouTubeVideoIdFromUrl\(url\)[\s\S]*?\n  \}/);
const fnResolve = src.match(/function resolveVideoPermalink\(video\)[\s\S]*?\n  \}/);
const fnSendBest = src.match(/function sendBestStreamToApp\(autoStart, allowPlaylist = false\)[\s\S]*?\n  \}/);
if (!domainsMatch || !fnDedicated || !fnId || !fnYtId || !fnResolve || !fnSendBest) {
  throw new Error('Could not extract required functions from content.js');
}

global.window = { location: { hostname: '', href: '' } };
global.document = { body: {} };
let activeVideoElement = null;
let detectedStreams = [];
let detectedFormats = [];
let lastSentUrl = '';
function sendStreamPayload(url) { lastSentUrl = url; }
function showToast() {}

eval([
  domainsMatch[0].replace(/^const\s+/, 'var '),
  fnYtId[0],
  fnDedicated[0],
  fnId[0],
  fnResolve[0],
  fnSendBest[0],
].join('\n'));

function setUrl(u) {
  const parsed = new URL(u);
  global.window.location = { hostname: parsed.hostname, href: u };
}

function assertEq(label, actual, expected) {
  if (actual !== expected) {
    throw new Error(`[${label}] Expected "${expected}", got "${actual}"`);
  }
}

// 1. YouTube /watch?v=A with .ytp-next-button pointing to B -> MUST keep A
setUrl('https://www.youtube.com/watch?v=CURRENT_VIDEO_A&list=RD123');
const ytPlayer = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ href: 'https://www.youtube.com/watch?v=WRONG_NEXT_VIDEO_B' }),
};
const ytVideo = {
  isConnected: true,
  currentSrc: 'blob:https://www.youtube.com/uuid-1234',
  src: '',
  parentElement: ytPlayer,
  closest: () => null,
  querySelector: () => null,
};
assertEq('YT watch', resolveVideoPermalink(ytVideo), 'https://www.youtube.com/watch?v=CURRENT_VIDEO_A&list=RD123');

// 2. YouTube Home feed preview card -> MUST resolve card video C
setUrl('https://www.youtube.com/');
const ytCard = {
  querySelector: () => ({ href: 'https://www.youtube.com/watch?v=FEED_CARD_VIDEO_C' }),
};
const ytFeedVideo = {
  isConnected: true,
  currentSrc: 'blob:https://www.youtube.com/uuid-5678',
  src: '',
  parentElement: ytCard,
  closest: () => ytCard,
  querySelector: () => null,
};
assertEq('YT home card', resolveVideoPermalink(ytFeedVideo), 'https://www.youtube.com/watch?v=FEED_CARD_VIDEO_C');

// 3. Facebook /reel/111 (theater layout, no <article>) with Next Reel link -> MUST keep 111
setUrl('https://www.facebook.com/reel/111111111111');
const fbReelWrap = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ getAttribute: () => '/reel/999999999999', href: 'https://www.facebook.com/reel/999999999999' }),
};
const fbReelVideo = {
  isConnected: true,
  currentSrc: 'https://video.xx.fbcdn.net/v/video-only-chunk.mp4?efg=1',
  src: '',
  parentElement: fbReelWrap,
  closest: () => null,
  querySelector: () => null,
};
assertEq('FB reel dedicated', resolveVideoPermalink(fbReelVideo), 'https://www.facebook.com/reel/111111111111');

// 3b. sendBestStreamToApp on FB /reel/111 with preloaded/ad detectedStreams -> MUST send page URL, not ad!
activeVideoElement = fbReelVideo;
detectedStreams = [{ url: 'https://video.xx.fbcdn.net/v/preloaded_next_reel.mp4', type: 'video' }];
detectedFormats = [];
sendBestStreamToApp(true, false);
assertEq('FB reel sendBestStreamToApp', lastSentUrl, 'https://www.facebook.com/reel/111111111111');

// 4. Facebook Watch /watch/?v=222 without <article> -> MUST keep 222
setUrl('https://www.facebook.com/watch/?v=222222222222');
assertEq('FB watch dedicated', resolveVideoPermalink(fbReelVideo), 'https://www.facebook.com/watch/?v=222222222222');

// 5. Facebook Home Feed inside [role="article"] -> MUST resolve that post's reel link
setUrl('https://www.facebook.com/');
const fbPostCard = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ getAttribute: () => '/reel/333333333333?s=feed', href: 'https://www.facebook.com/reel/333333333333?s=feed' }),
};
const fbFeedVideo = {
  isConnected: true,
  currentSrc: 'blob:https://www.facebook.com/feed-1',
  src: '',
  parentElement: fbPostCard,
  closest: () => fbPostCard,
  querySelector: () => null,
};
assertEq('FB feed post', resolveVideoPermalink(fbFeedVideo), 'https://www.facebook.com/reel/333333333333');

// 6. TikTok dedicated /@alice/video/777 without <article> + suggested link -> MUST keep 777
setUrl('https://www.tiktok.com/@alice/video/7777777777777777777');
const ttWrap = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ href: 'https://www.tiktok.com/@bob/video/8888888888888888888' }),
};
const ttVideo = {
  isConnected: true,
  currentSrc: 'https://v16-webapp.tiktok.com/video.mp4?a=1',
  src: '',
  parentElement: ttWrap,
  closest: () => null,
  querySelector: () => null,
};
assertEq('TikTok dedicated', resolveVideoPermalink(ttVideo), 'https://www.tiktok.com/@alice/video/7777777777777777777');

// 7. TikTok For You feed (/) -> MUST resolve feed item link
setUrl('https://www.tiktok.com/foryou');
const ttFeedCard = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ href: 'https://www.tiktok.com/@charlie/video/9999999999999999999' }),
};
const ttFeedVideo = {
  isConnected: true,
  currentSrc: 'blob:https://www.tiktok.com/feed-2',
  src: '',
  parentElement: ttFeedCard,
  closest: () => ttFeedCard,
  querySelector: () => null,
};
assertEq('TikTok For You', resolveVideoPermalink(ttFeedVideo), 'https://www.tiktok.com/@charlie/video/9999999999999999999');

// 8. Instagram dedicated /reel/ABC123/ without <article> -> MUST keep ABC123
setUrl('https://www.instagram.com/reel/ABC123/');
const igWrap = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: () => ({ href: 'https://www.instagram.com/reel/OTHER999/' }),
};
const igVideo = {
  isConnected: true,
  currentSrc: 'blob:https://www.instagram.com/ig-1',
  src: '',
  parentElement: igWrap,
  closest: () => null,
  querySelector: () => null,
};
assertEq('Instagram dedicated', resolveVideoPermalink(igVideo), 'https://www.instagram.com/reel/ABC123/');

// 9. X/Twitter dedicated /alice/status/111 with quoted tweet /bob/status/999 inside SAME <article>
setUrl('https://x.com/alice/status/111');
const xArticle = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelectorAll: () => [
    { getAttribute: () => '/bob/status/999', href: 'https://x.com/bob/status/999' },
    { getAttribute: () => '/alice/status/111', href: 'https://x.com/alice/status/111' },
  ],
  querySelector: (sel) => {
    if (sel === 'a[href*="/status/"]') return { href: 'https://x.com/bob/status/999' };
    return null;
  },
};
const xVideo = {
  isConnected: true,
  currentSrc: 'blob:https://x.com/x-1',
  src: '',
  parentElement: xArticle,
  closest: () => xArticle,
  querySelector: () => null,
};
assertEq('X dedicated w/ quoted tweet', resolveVideoPermalink(xVideo), 'https://x.com/alice/status/111');

// 10. X/Twitter Home feed (/home) with quoted tweet -> prefers <time> parent permalink over quoted tweet!
setUrl('https://x.com/home');
const outerStatusLink = { href: 'https://x.com/outer_user/status/555' };
const xHomeArticle = {
  parentElement: document.body,
  getAttribute: () => '',
  querySelector: (sel) => {
    if (sel === 'a[href*="/status/"] time') return { closest: () => outerStatusLink };
    if (sel === 'a[href*="/status/"]') return { href: 'https://x.com/quoted_user/status/999' };
    return null;
  },
};
const xHomeVideo = {
  isConnected: true,
  currentSrc: 'blob:https://x.com/x-2',
  src: '',
  parentElement: xHomeArticle,
  closest: () => xHomeArticle,
  querySelector: () => null,
};
assertEq('X home feed outer tweet', resolveVideoPermalink(xHomeVideo), 'https://x.com/outer_user/status/555');

// 11. Vimeo dedicated page ignores ad stream in detectedStreams
setUrl('https://vimeo.com/123456789');
activeVideoElement = {
  isConnected: true,
  currentSrc: 'blob:https://vimeo.com/v1',
  src: '',
  parentElement: document.body,
  closest: () => null,
  querySelector: () => null,
};
detectedStreams = [{ url: 'https://ads.example.com/preroll.m3u8', type: 'hls' }];
sendBestStreamToApp(true, false);
assertEq('Vimeo dedicated', lastSentUrl, 'https://vimeo.com/123456789');

// 12. Generic HLS movie site (SabayFlix) uses newest HLS stream at index 0
setUrl('https://sabayflix.com/watch/drama-1');
activeVideoElement = {
  isConnected: true,
  currentSrc: 'blob:https://sabayflix.com/ep2',
  src: '',
  parentElement: document.body,
  closest: () => null,
  querySelector: () => null,
};
detectedStreams = [
  { url: 'https://cdn.sabayflix.com/ep2/master.m3u8', type: 'hls' },
  { url: 'https://cdn.sabayflix.com/ep1/master.m3u8', type: 'hls' },
];
sendBestStreamToApp(true, false);
assertEq('SabayFlix newest episode', lastSentUrl, 'https://cdn.sabayflix.com/ep2/master.m3u8');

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


def test_p2_background_hls_episode_switch_and_newest_mp4_priority() -> None:
    """Verify background.js addMediaForTab replaces Episode 1 master.m3u8 with Episode 2 on same-URL
    SPA switches (SabayFlix/KissKH/DramaBox/FlickReels), skips sub-renditions, and puts newest MP4 first."""
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const fnBase = src.match(/function getUrlBaseWithoutQuery\(rawUrl\)[\s\S]*?\n\}/);
const fnDir = src.match(/function getUrlDirectoryPrefix\(rawUrl\)[\s\S]*?\n\}/);
const fnAdd = src.match(/function addMediaForTab\(tabId, mediaItem\)[\s\S]*?\n\}/);
if (!fnBase || !fnDir || !fnAdd) {
  throw new Error('Could not extract addMediaForTab helpers from background.js');
}

const tabMediaStore = new Map();
const MAX_PERSISTED_ITEMS_PER_TAB = 30;
const notifications = [];
function schedulePersistTabMedia() {}
function updateBadge() {}
function safeSendTabMessage(_tabId, msg) { notifications.push(msg); }
global.chrome = {
  runtime: { lastError: null },
  tabs: { get: (id, cb) => cb({ id, title: 'Drama', url: 'https://sabayflix.com/watch/drama' }) },
};

eval(fnBase[0]);
eval(fnDir[0]);
eval(fnAdd[0]);

function assertEq(label, actual, expected) {
  if (actual !== expected) {
    throw new Error(`[${label}] Expected "${expected}", got "${actual}"`);
  }
}

// Episode 1 master playlist arrives
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep1/master.m3u8?token=1', type: 'hls', timestamp: 100 });
assertEq('Ep1 master stored', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep1/master.m3u8?token=1');

// Episode 1 sub-rendition (720p) arrives -> MUST be discarded
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep1/720p/index.m3u8', type: 'hls', timestamp: 110 });
assertEq('Ep1 720p ignored', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep1/master.m3u8?token=1');

// Episode 1 same-folder variant playlist arrives -> MUST be discarded
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep1/prog_index.m3u8', type: 'hls', timestamp: 120 });
assertEq('Ep1 variant ignored', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep1/master.m3u8?token=1');

// User switches to Episode 2 on same SPA URL -> Episode 2 master MUST replace Episode 1!
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep2/master.m3u8?token=2', type: 'hls', timestamp: 200 });
assertEq('Ep2 replaces Ep1', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep2/master.m3u8?token=2');
assertEq('Ep2 replaceHls flag', notifications[notifications.length - 1].replaceHls, true);

// User switches to Episode 3 using non-master filename in different folder -> MUST replace Episode 2!
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep3/playlist.m3u8?token=3', type: 'hls', timestamp: 300 });
assertEq('Ep3 replaces Ep2', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep3/playlist.m3u8?token=3');

// User goes back to Episode 1 -> MUST replace Episode 3!
addMediaForTab(1, { url: 'https://cdn.sabay.com/ep1/master.m3u8?token=4', type: 'hls', timestamp: 400 });
assertEq('Back to Ep1', tabMediaStore.get(1)[0].url, 'https://cdn.sabay.com/ep1/master.m3u8?token=4');

// Direct MP4: Pre-roll ad arrives first, then Main Movie arrives -> Main Movie MUST be at index 0!
addMediaForTab(2, { url: 'https://cdn.site.com/ads/preroll.mp4', type: 'video', timestamp: 100 });
addMediaForTab(2, { url: 'https://cdn.site.com/movies/main_movie.mp4', type: 'video', timestamp: 200 });
assertEq('Main movie newest-first', tabMediaStore.get(2)[0].url, 'https://cdn.site.com/movies/main_movie.mp4');

console.log('OK');
"""
    completed = subprocess.run(
        [str(node_exe), "-e", script, str(EXT_DIR / "background.js")],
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


def test_p2_bundled_tools_preferred_over_path_when_frozen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mediaforge.core import diagnostics
    from mediaforge.downloader import options as opt_mod
    from mediaforge.ui import controller as ctrl_mod

    install_dir = tmp_path / "MediaForge"
    tools_dir = install_dir / "tools"
    tools_dir.mkdir(parents=True)
    fake_exe = install_dir / "MediaForge.exe"
    fake_exe.write_bytes(b"")

    bundled_ffmpeg = tools_dir / "ffmpeg.exe"
    bundled_aria2c = tools_dir / "aria2c.exe"
    bundled_node = tools_dir / "node.exe"
    for p in (bundled_ffmpeg, bundled_aria2c, bundled_node):
        p.write_bytes(b"MZ")

    external_dir = tmp_path / "external_old_ffmpeg"
    external_dir.mkdir()
    ext_ffmpeg = external_dir / "ffmpeg.exe"
    ext_node = external_dir / "node.exe"
    ext_ffmpeg.write_bytes(b"OLD")
    ext_node.write_bytes(b"OLD")

    # Even when PATH has older external ffmpeg/node, frozen build must prefer its bundled tools/
    monkeypatch.setattr(diagnostics.sys, "executable", str(fake_exe))
    monkeypatch.setattr(diagnostics.sys, "frozen", True, raising=False)
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name, path=None: str(ext_ffmpeg))
    monkeypatch.setattr(
        diagnostics,
        "_run_version_command",
        lambda name, command, timeout_seconds=5.0: diagnostics.ToolDiagnostic(
            name=name, available=True, path=command[0], version="9.0.1", command=tuple(command)
        ),
    )

    diag_ffmpeg = diagnostics.detect_tool("ffmpeg", ("ffmpeg", "ffmpeg.exe"), ("-version",))
    assert diag_ffmpeg.available
    assert Path(str(diag_ffmpeg.path)).resolve() == bundled_ffmpeg.resolve()

    # Explicit user override in Settings must still win over bundled tools
    diag_override = diagnostics.detect_tool(
        "ffmpeg", ("ffmpeg", "ffmpeg.exe"), ("-version",), override=str(ext_ffmpeg)
    )
    assert Path(str(diag_override.path)).resolve() == ext_ffmpeg.resolve()

    monkeypatch.setattr(ctrl_mod.sys, "executable", str(fake_exe))
    monkeypatch.setattr(ctrl_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ctrl_mod.shutil, "which", lambda name, path=None: str(ext_ffmpeg))
    assert Path(str(ctrl_mod._find_ffmpeg())).resolve() == bundled_ffmpeg.resolve()
    assert Path(str(ctrl_mod._find_aria2c())).resolve() == bundled_aria2c.resolve()

    monkeypatch.setattr(opt_mod.sys, "executable", str(fake_exe))
    monkeypatch.setattr(opt_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(opt_mod.shutil, "which", lambda name: str(ext_node))
    detected_js = opt_mod.detect_javascript_runtime()
    assert detected_js is not None
    assert detected_js[0] == "node"
    assert Path(detected_js[1]).resolve() == bundled_node.resolve()


def test_p2_format_selector_prefers_windows_native_aac_audio(tmp_path: Path) -> None:
    from mediaforge.core.config import Settings
    from mediaforge.downloader.cookies import CookieConfig
    from mediaforge.downloader.formats import build_format_selector
    from mediaforge.downloader.models import DownloadOptions, VideoContainer
    from mediaforge.ui.controller import ApplicationController

    # Default fresh-PC settings must not lock to AV1
    fresh = Settings(download_directory=str(tmp_path))
    assert fresh.preferred_video_codecs == ("best",)

    # MP4, MKV, and SOURCE containers must prefer Windows-native AAC (acodec^=mp4a / ext=m4a) before Opus
    for container in (VideoContainer.MP4, VideoContainer.MKV, VideoContainer.SOURCE):
        selector = build_format_selector(
            DownloadOptions(output_directory=tmp_path, container=container)
        )
        assert "bestaudio[acodec^=mp4a]" in selector
        assert selector.index("bestaudio[acodec^=mp4a]") < selector.index("+bestaudio/")

    # Explicit WEBM keeps webm audio priority
    webm_sel = build_format_selector(
        DownloadOptions(output_directory=tmp_path, container=VideoContainer.WEBM)
    )
    assert "bestaudio[ext=webm]" in webm_sel

    # Browser extension numeric & alphanumeric format_ids must pair with AAC audio first
    dummy = SimpleNamespace(
        settings=fresh,
        _cookie_config=lambda _url=None: CookieConfig.none(),
    )
    opts_137 = ApplicationController._download_options(
        dummy,  # type: ignore[arg-type]
        {"url": "https://www.youtube.com/watch?v=abc", "format_id": "137", "quality": "1080", "container": "mp4"},
    )
    assert opts_137.custom_format_selector is not None
    assert opts_137.custom_format_selector.startswith(
        "137+bestaudio[acodec^=mp4a]/137+bestaudio[ext=m4a]/137+bestaudio/137/"
    )

    opts_drc = ApplicationController._download_options(
        dummy,  # type: ignore[arg-type]
        {"url": "https://www.youtube.com/watch?v=abc", "format_id": "399-drc", "quality": "1080", "container": "mp4"},
    )
    assert opts_drc.custom_format_selector is not None
    assert opts_drc.custom_format_selector.startswith("399-drc+bestaudio[acodec^=mp4a]/")


def test_p2_ensure_windows_compatible_audio_converts_opus_mp4_to_aac_live(tmp_path: Path) -> None:
    from mediaforge.downloader.verification import ensure_windows_compatible_audio

    tools_dir = ROOT / "packaging" / "tools"
    ffmpeg_exe = tools_dir / "ffmpeg.exe"
    ffprobe_exe = tools_dir / "ffprobe.exe"
    if not ffmpeg_exe.is_file() or not ffprobe_exe.is_file():
        pytest.skip("Bundled ffmpeg/ffprobe not present in packaging/tools")

    sample_mp4 = tmp_path / "youtube_opus_sample.mp4"
    gen = subprocess.run(
        [
            str(ffmpeg_exe),
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x90:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "libopus",
            "-strict",
            "-2",
            str(sample_mp4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen.returncode == 0, f"Failed to synthesize Opus MP4 sample: {gen.stderr}"

    def probe_codecs(path: Path) -> dict[str, str]:
        p = subprocess.run(
            [
                str(ffprobe_exe),
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        streams = json.loads(p.stdout)["streams"]
        return {str(s["codec_type"]): str(s["codec_name"]) for s in streams}

    before = probe_codecs(sample_mp4)
    assert before["video"] == "h264"
    assert before["audio"] == "opus"

    # First pass converts Opus -> AAC while keeping H.264 video lossless
    converted = ensure_windows_compatible_audio(sample_mp4, ffmpeg_location=tools_dir)
    assert converted is True
    after = probe_codecs(sample_mp4)
    assert after["video"] == "h264"
    assert after["audio"] == "aac"

    # Second pass sees AAC already present and returns False (zero re-encoding)
    converted_again = ensure_windows_compatible_audio(sample_mp4, ffmpeg_location=tools_dir)
    assert converted_again is False


def test_p2_direct_downloader_pdf_head_404_and_httponly_cookie_succeeds(tmp_path: Path) -> None:
    """Verify DirectFileDownloader handles dynamic PDF servers that return 404 on HEAD,
    require #HttpOnly_ Netscape cookies, serve PDFs from non-.pdf paths like /download,
    and preserves .pdf extension even when display_title contains version dots."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from mediaforge.downloader.cookies import CookieConfig
    from mediaforge.downloader.direct_downloader import (
        DirectFileDownloader,
        has_generic_file_extension,
    )
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest, ResultStatus

    pdf_bytes = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"

    class _PdfHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_HEAD(self) -> None:
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            cookie_hdr = self.headers.get("Cookie", "")
            if "session_auth=secret_token_123" not in cookie_hdr:
                self.send_response(403)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="Annual Report 2026.pdf"')
            self.send_header("Content-Length", str(len(pdf_bytes)))
            self.end_headers()
            self.wfile.write(pdf_bytes)

    server = HTTPServer(("127.0.0.1", 0), _PdfHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cookie_file = tmp_path / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            "#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tsession_auth\tsecret_token_123\n",
            encoding="utf-8",
        )
        out_dir = tmp_path / "downloads"
        req = DownloadRequest(
            url=f"http://127.0.0.1:{port}/detail/1830/download",
            options=DownloadOptions(
                output_directory=out_dir,
                cookies=CookieConfig.from_file(str(cookie_file)),
            ),
        )
        result = DirectFileDownloader().download(req)
        assert result.status is ResultStatus.COMPLETED, f"Expected COMPLETED, got {result.error}"
        assert len(result.output_files) == 1
        saved = result.output_files[0]
        assert saved.name == "Annual Report 2026.pdf"
        assert saved.read_bytes() == pdf_bytes

        # Title containing dots (e.g. "MediaForge v0.1.0 Guide") must still receive .pdf extension
        req_dotted = DownloadRequest(
            url=f"http://127.0.0.1:{port}/detail/1830/download",
            options=DownloadOptions(
                output_directory=out_dir,
                cookies=CookieConfig.from_file(str(cookie_file)),
            ),
            display_title="MediaForge v0.1.0 Guide",
        )
        res_dotted = DirectFileDownloader().download(req_dotted)
        assert res_dotted.status is ResultStatus.COMPLETED
        assert res_dotted.output_files[0].name == "MediaForge v0.1.0 Guide.pdf"
        assert has_generic_file_extension("Report.pdf") is True
        assert has_generic_file_extension("Video.mp4") is False
    finally:
        server.shutdown()
        server.server_close()


def test_p2_direct_downloader_rejects_html_login_page_disguised_as_pdf(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from mediaforge.downloader.direct_downloader import DirectFileDownloader
    from mediaforge.downloader.errors import ErrorCategory
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest, ResultStatus

    html_body = b"<!DOCTYPE html><html><body>Please sign in</body></html>"

    class _LoginHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_HEAD(self) -> None:
            self.send_response(405)
            self.end_headers()

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_body)))
            self.end_headers()
            self.wfile.write(html_body)

    server = HTTPServer(("127.0.0.1", 0), _LoginHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out_dir = tmp_path / "downloads"
        req = DownloadRequest(
            url=f"http://127.0.0.1:{port}/protected/report.pdf",
            options=DownloadOptions(output_directory=out_dir),
            display_title="report.pdf",
        )
        result = DirectFileDownloader().download(req)
        assert result.status is ResultStatus.FAILED
        assert result.error is not None
        assert result.error.category is ErrorCategory.AUTHENTICATION_REQUIRED
        assert not (out_dir / "report.pdf").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_p2_extension_bypasses_wopi_office_single_use_pdf_takeover() -> None:
    node_exe = ROOT / "packaging" / "tools" / "node.exe"
    if not node_exe.is_file():
        pytest.skip("Bundled node.exe not present in packaging/tools")

    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const fnMatch = src.match(/function shouldBypassBrowserTakeover\(downloadItem, finalUrl, initialUrl\)[\s\S]*?\n\}/);
if (!fnMatch) throw new Error('Could not extract shouldBypassBrowserTakeover');
eval(fnMatch[0]);

function assertEq(label, actual, expected) {
  if (actual !== expected) throw new Error(`[${label}] Expected ${expected}, got ${actual}`);
}

assertEq(
  'Word Online WOPI PDF',
  shouldBypassBrowserTakeover({}, 'https://word-edit.officeapps.live.com/we/WordViewer/request.pdf?WOPIsrc=abc&type=downloadpdfwithoutcomments&rndm=123', ''),
  true
);
assertEq(
  'Google Docs PDF export',
  shouldBypassBrowserTakeover({}, 'https://docs.google.com/document/d/abc123/export?format=pdf', ''),
  true
);
assertEq(
  'Gmail attachment',
  shouldBypassBrowserTakeover({}, 'https://mail-attachment.googleusercontent.com/attachment/u/0/?view=att', ''),
  true
);
assertEq(
  'Normal direct PDF',
  shouldBypassBrowserTakeover({}, 'https://example.org/docs/manual.pdf', ''),
  false
);
assertEq(
  'Library PDF download',
  shouldBypassBrowserTakeover({}, 'https://library.ncdd.gov.kh/detail/1830/download', ''),
  false
);
console.log('OK');
"""
    completed = subprocess.run(
        [str(node_exe), "-e", script, str(EXT_DIR / "background.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, f"Node test failed: {completed.stderr}\n{completed.stdout}"
    assert "OK" in completed.stdout


def test_p2_merge_netscape_cookies_skips_redundant_writes_when_unchanged(tmp_path: Path) -> None:
    from unittest.mock import patch
    from mediaforge.downloader import cookies as cookies_mod

    cookie_file = tmp_path / "browser_session_cookies.txt"
    sample = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tVISITOR_INFO1_LIVE\tabc123\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t2000000000\tHSID\txyz789\n"
    )
    assert cookies_mod.merge_netscape_cookies(cookie_file, sample) == 2

    with (
        patch.object(cookies_mod, "restrict_cookie_file_permissions") as mock_acl,
        patch.object(cookies_mod, "save_protected_cookie_vault") as mock_vault,
    ):
        assert cookies_mod.merge_netscape_cookies(cookie_file, sample) == 2
        mock_acl.assert_not_called()
        mock_vault.assert_not_called()


@pytest.mark.ui
def test_p2_confirm_dialog_skips_http_size_probe_for_youtube_html_pages(
    qt_app: object, tmp_path: Path
) -> None:
    from unittest.mock import patch
    from mediaforge.ui.dialogs import DownloadConfirmDialog

    with patch("mediaforge.downloader.content_types.probe_url_content_type") as mock_probe:
        dlg = DownloadConfirmDialog(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            filename="Sample Video",
            default_directory=tmp_path,
            filesize=None,
            category_routing_enabled=False,
        )
        dlg.close()
        mock_probe.assert_not_called()


@pytest.mark.ui
def test_p2_browser_download_opens_confirm_dialog_without_blocking_on_cookie_merge(
    qt_app: object, tmp_path: Path
) -> None:
    import threading
    import time
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch
    from mediaforge.core.config import Settings
    from mediaforge.ui.controller import ApplicationController

    release_cookie_merge = threading.Event()
    dialog_opened_at: list[float] = []

    def slow_merge(*_args: object, **_kwargs: object) -> int:
        release_cookie_merge.wait(timeout=2.0)
        return 2

    class _InstantCancelDialog:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.kwargs = kwargs
            self.flags = 0
            self.action = "cancel"
            self.file_name = "Video"
            self.target_directory = tmp_path
            self.auto_accept_batch_minutes = 0
            dialog_opened_at.append(time.perf_counter())

        def windowFlags(self) -> int:
            return self.flags

        def setWindowFlags(self, flags: int) -> None:
            self.flags = flags

        def show(self) -> None:
            pass

        def raise_(self) -> None:
            pass

        def activateWindow(self) -> None:
            pass

        def winId(self) -> int:
            return 0

        def exec(self) -> int:
            return 0

    dummy = SimpleNamespace(
        settings=Settings(download_directory=str(tmp_path), confirm_downloads=True),
        paths=SimpleNamespace(authentication_dir=tmp_path),
        window=MagicMock(
            isHidden=MagicMock(return_value=False),
            isMinimized=MagicMock(return_value=False),
            isActiveWindow=MagicMock(return_value=False),
        ),
        queue=MagicMock(),
        notify=MagicMock(),
        logger=MagicMock(),
        _confirm_bypass_until=0.0,
    )

    sample_cookies = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tVISITOR_INFO1_LIVE\tabc123\n"
    )
    t0 = time.perf_counter()
    try:
        with (
            patch("mediaforge.ui.controller.merge_netscape_cookies", side_effect=slow_merge),
            patch("mediaforge.ui.dialogs.DownloadConfirmDialog", _InstantCancelDialog),
        ):
            ApplicationController._handle_browser_download(
                dummy,  # type: ignore[arg-type]
                {
                    "action": "download",
                    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "title": "Fast Confirm Test",
                    "auto_start": True,
                    "netscape_cookies": sample_cookies,
                },
            )
    finally:
        release_cookie_merge.set()

    assert len(dialog_opened_at) == 1
    assert (dialog_opened_at[0] - t0) < 0.5, "Confirm dialog blocked on background cookie merge!"


def test_p2_extension_v125_passes_filesize_and_uses_instant_popup_formats() -> None:
    content_js = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    popup_js = (EXT_DIR / "popup.js").read_text(encoding="utf-8")
    bg_js = (EXT_DIR / "background.js").read_text(encoding="utf-8")

    assert "formats: detectedFormats" in content_js
    assert "filesize: filesize > 0 ? filesize : null" in content_js
    assert "preferPlatformFormats && pageFormats.length > 0" in popup_js
    assert "filesize: item.filesize > 0 ? item.filesize : null" in popup_js
    assert "new AbortController()" in bg_js
    assert "initWebSocketBridge(currentWsPort)" in bg_js
    assert (EXT_DIR / "content.js").read_text(encoding="utf-8") == (
        EXT_DIR / "firefox" / "content.js"
    ).read_text(encoding="utf-8")
    assert (EXT_DIR / "popup.js").read_text(encoding="utf-8") == (
        EXT_DIR / "firefox" / "popup.js"
    ).read_text(encoding="utf-8")
    assert (EXT_DIR / "background.js").read_text(encoding="utf-8") == (
        EXT_DIR / "firefox" / "background.js"
    ).read_text(encoding="utf-8")


def test_p2_engine_updater_handles_large_pypi_json_calver_and_offline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io
    import json
    import sys
    import types
    from mediaforge.services import engine_updater as eu

    # 1. Zero-padded CalVer vs PEP 440 equality (prevents infinite false updates Jan-Sep)
    assert eu.is_newer_version("2026.03.17", "2026.3.17") is False
    assert eu.is_newer_version("2026.03.17", "2026.3.18") is True
    assert eu.is_newer_version("2026.10.26", "2026.10.26") is False

    # 2. Large >512 KB PyPI JSON response (yt-dlp is ~1.24 MB) must NOT be truncated
    big_payload = json.dumps(
        {
            "info": {"version": "2026.11.21"},
            "releases": {f"2020.01.{i:02d}": [{"comment": "x" * 2048}] for i in range(400)},
            "urls": [],
        }
    ).encode("utf-8")
    assert len(big_payload) > 800_000

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_exc: object) -> None:
            self.close()

    monkeypatch.setattr(eu, "urlopen", lambda *_a, **_kw: _FakeResp(big_payload))
    meta = eu.EngineUpdateService.fetch_pypi_release_metadata("yt-dlp")
    assert meta is not None
    assert meta["info"]["version"] == "2026.11.21"

    # 3. Offline check returns clean failure report instead of running pip/wheel install
    svc = eu.EngineUpdateService(engine_packages_dir=tmp_path / "engines")
    monkeypatch.setattr(eu.EngineUpdateService, "fetch_latest_pypi_version", classmethod(lambda cls, pkg, **kw: None))
    report = svc.update_engines(("yt-dlp",))
    assert report.success is False
    assert "internet connection" in report.message.lower()

    # 4. _reload_engine_modules evicts submodules cleanly
    sys.modules["fake_engine_pkg"] = types.ModuleType("fake_engine_pkg")
    sys.modules["fake_engine_pkg.sub"] = types.ModuleType("fake_engine_pkg.sub")
    try:
        eu.EngineUpdateService._reload_engine_modules(("fake-engine-pkg",))
        assert "fake_engine_pkg.sub" not in sys.modules
    finally:
        sys.modules.pop("fake_engine_pkg", None)
        sys.modules.pop("fake_engine_pkg.sub", None)


def test_p2_app_updater_uses_shellexecute_on_windows_and_guides_repo_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import ctypes
    from unittest.mock import MagicMock
    from urllib.error import HTTPError
    from mediaforge.services import app_updater as au

    # 1. Default placeholder repo 404 gives actionable Settings guidance
    def _raise_404(*_a: object, **_kw: object) -> object:
        raise HTTPError("https://api.github.com/...", 404, "Not Found", {}, None)

    monkeypatch.setattr(au, "urlopen", _raise_404)
    svc = au.AppUpdateService(updates_dir=tmp_path)
    res = svc.check_for_app_update()
    assert res.update_available is False
    assert res.error is None
    assert "Settings" in res.message

    # 2. Windows launch_installer_upgrade prefers ShellExecuteW for UAC safety
    fake_exe = tmp_path / "MediaForge-0.2.0-Setup.exe"
    fake_exe.write_bytes(b"MZ")
    mock_shell = MagicMock(return_value=42)
    if hasattr(ctypes, "windll"):
        monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", mock_shell)
        assert svc.launch_installer_upgrade(fake_exe, silent=True) is True
        mock_shell.assert_called_once()
        args = mock_shell.call_args.args
        assert args[1] == "open"
        assert str(fake_exe.resolve()) == args[2]
        assert "/SILENT" in str(args[3])


def test_p2_gallery_dl_cookies_use_extractor_path_and_list_and_survive_none_stdout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys
    from gallery_dl import config as gd_config
    from mediaforge.downloader.cookies import BrowserName, CookieConfig
    from mediaforge.downloader.gallery_dl_backend import (
        GalleryDlDownloadEngine,
        _apply_gallery_dl_cookies,
    )
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest, ResultStatus
    from mediaforge.downloader.errors import ErrorCategory

    # 1. Browser cookies must be stored as `list` (not `tuple`) under ("extractor",)
    gd_config.clear()
    _apply_gallery_dl_cookies(CookieConfig.from_browser(BrowserName.CHROME, profile="Default"))
    val = gd_config.get(("extractor",), "cookies")
    assert type(val) is list
    assert val == ["chrome", "Default"]

    # 2. Netscape cookie file must be stored under ("extractor",)
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    gd_config.clear()
    _apply_gallery_dl_cookies(CookieConfig.from_file(cookie_file))
    assert gd_config.get(("extractor",), "cookies") == str(cookie_file.resolve())

    # 3. _run_gallery_dl sets output.mode='null', survives sys.stdout=None, and classifies 'Unavailable'
    import gallery_dl.job as gd_job
    import logging

    class _FakeDownloadJob:
        def __init__(self, url: str) -> None:
            self.url = url
            self.pathfmt = None

        def run(self) -> int:
            assert sys.stdout is not None
            assert gd_config.get(("output",), "mode") == "null"
            logging.getLogger("twitter").error("'Unavailable'")
            return 4

    monkeypatch.setattr(gd_job, "DownloadJob", _FakeDownloadJob)
    orig_out, orig_err = sys.stdout, sys.stderr
    sys.stdout = None
    sys.stderr = None
    try:
        res = GalleryDlDownloadEngine().download(
            DownloadRequest(
                url="https://x.com/user/status/1234567890",
                options=DownloadOptions(output_directory=tmp_path),
            )
        )
    finally:
        sys.stdout, sys.stderr = orig_out, orig_err

    assert res.status is ResultStatus.FAILED
    assert res.error is not None
    assert res.error.category is ErrorCategory.AUTHENTICATION_REQUIRED
    assert "X (Twitter)" in res.error.message
    assert "Unavailable" in (res.error.technical_details or "")


def test_p2_mixed_carousel_fixes_tiktok_short_ig_multislide_and_cdn_slides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.models import (
        DownloadOptions,
        DownloadRequest,
        MediaType,
        ResultStatus,
    )

    # 1. TikTok short URL detection + redirect expansion to /photo/
    assert gdl.is_tiktok_short_url("https://vt.tiktok.com/ZSabc123/") is True
    assert gdl.is_tiktok_short_url("https://vm.tiktok.com/ZMxyz987/") is True
    assert gdl.is_tiktok_short_url("https://www.tiktok.com/t/ZT12345/") is True
    assert gdl.is_tiktok_short_url("https://www.tiktok.com/@user/video/12345") is False

    class _FakeRedirectResp:
        def __enter__(self) -> _FakeRedirectResp:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def geturl(self) -> str:
            return "https://www.tiktok.com/@creator/photo/7412345678901234567"

    gdl._TIKTOK_SHORT_URL_CACHE.clear()
    monkeypatch.setattr(gdl.urllib.request, "urlopen", lambda *_a, **_kw: _FakeRedirectResp())
    expanded = gdl.resolve_tiktok_short_url("https://vt.tiktok.com/ZSphototest/")
    assert expanded == "https://www.tiktok.com/@creator/photo/7412345678901234567"
    assert gdl.is_gallery_dl_candidate(expanded) is True

    # 2. Mixed carousel slide classification (Video vs Photo vs Audio)
    assert gdl._classify_gallery_item(
        "https://video.twimg.com/ext_tw_video/123/vid/720x1280/clip.mp4?tag=12",
        {"type": "video", "extension": "mp4"},
    ) == (MediaType.VIDEO, "mp4", "Video")
    assert gdl._classify_gallery_item(
        "https://pbs.twimg.com/media/AbCdEf?format=jpg&name=orig",
        {},
    ) == (MediaType.IMAGE, "jpg", "Photo")
    assert gdl._classify_gallery_item(
        "https://sf16-ies-music.tiktokcdn.com/obj/sound.mp3",
        {"extension": "mp3"},
    ) == (MediaType.AUDIO, "mp3", "Audio")

    # 3. Instagram Analyze runs gallery-dl DataJob FIRST (all mixed slides, not just Slide #1!)
    import gallery_dl.job as gd_job

    ig_called_scraper = {"called": False}

    def _fail_if_scraper_called(*_a: object, **_kw: object) -> tuple[list[str], list[dict[str, object]]]:
        ig_called_scraper["called"] = True
        return (["https://scontent.cdninstagram.com/only_slide_1.jpg"], [{"filename": "only1", "extension": "jpg"}])

    class _FakeMixedCarouselDataJob:
        def __init__(self, url: str, file: object = None, resolve: bool = True) -> None:
            self.data_urls = [
                "https://scontent.cdninstagram.com/v/slide1.jpg",
                "https://scontent.cdninstagram.com/v/slide2.mp4",
                "https://scontent.cdninstagram.com/v/slide3.webp",
            ]
            self.data_meta = [
                {"filename": "slide1", "extension": "jpg", "type": "image", "username": "demo", "description": "Mixed Post"},
                {"filename": "slide2", "extension": "mp4", "type": "video", "duration": 18.5, "username": "demo"},
                {"filename": "slide3", "extension": "webp", "type": "image", "username": "demo"},
            ]

        def run(self) -> int:
            return 0

    monkeypatch.setattr(gdl, "_extract_instagram_post", _fail_if_scraper_called)
    monkeypatch.setattr(gd_job, "DataJob", _FakeMixedCarouselDataJob)
    meta = gdl.GalleryDlAnalyzer().analyze("https://www.instagram.com/p/MixedCarousel123/")
    assert ig_called_scraper["called"] is False
    assert meta.media_type is MediaType.COLLECTION
    assert len(meta.entries) == 3
    assert [e.media_type for e in meta.entries] == [MediaType.IMAGE, MediaType.VIDEO, MediaType.IMAGE]
    assert meta.entries[0].title.startswith("[Photo]")
    assert meta.entries[1].title.startswith("[Video]")
    assert meta.entries[1].duration_seconds == 18.5

    # 4. Direct CDN carousel slide download works for BOTH .mp4 video and ?format=jpg photo slides!
    monkeypatch.undo()  # restore real urllib.request.urlopen for local HTTP test
    mp4_bytes = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128

    class _CdnHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(mp4_bytes)))
            self.end_headers()
            self.wfile.write(mp4_bytes)

    srv = HTTPServer(("127.0.0.1", 0), _CdnHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        slide_url = f"http://127.0.0.1:{port}/amplify_video/slide_clip.mp4?tag=29"
        res = gdl.GalleryDlDownloadEngine().download(
            DownloadRequest(
                url=slide_url,
                options=DownloadOptions(output_directory=tmp_path / "out"),
            )
        )
        assert res.status is ResultStatus.COMPLETED
        assert len(res.output_files) == 1
        assert res.output_files[0].name == "slide_clip.mp4"
        assert res.output_files[0].read_bytes() == mp4_bytes
    finally:
        srv.shutdown()
        srv.server_close()


def test_p2_clean_cdn_filenames_and_extension_parity(tmp_path: Path) -> None:
    """Verify clean human-readable filenames across gallery-dl, options, controller, and extension v1.2.6."""
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest
    from mediaforge.downloader.options import YtdlpOptionBuilder
    from mediaforge.ui.controller import _apply_clean_browser_output_template

    # 1. gallery-dl single item uses meaningful display_title (stripping [Video] badge & .mp4)
    raw1 = tmp_path / "cyt0_ndXqyAF2RCd.mp4"
    raw1.write_bytes(b"mp4data")
    out1 = gdl._rename_gallery_outputs([(raw1, {})], tmp_path, "[Video] My Travel Vlog.mp4")
    assert len(out1) == 1
    assert out1[0].name == "My Travel Vlog.mp4"
    assert out1[0].exists()

    # 2. gallery-dl multi-slide outputs add (1), (2) numbering
    s1 = tmp_path / "abc111.jpg"
    s2 = tmp_path / "def222.mp4"
    s1.write_bytes(b"img")
    s2.write_bytes(b"vid")
    out_multi = gdl._rename_gallery_outputs([(s1, {}), (s2, {})], tmp_path, "Summer Trip")
    assert [p.name for p in out_multi] == ["Summer Trip (1).jpg", "Summer Trip (2).mp4"]

    # 3. Generic display_title falls back to gallery-dl metadata (author - caption, t.co stripped)
    raw3 = tmp_path / "opaque_hash_99.mp4"
    raw3.write_bytes(b"vid3")
    out3 = gdl._rename_gallery_outputs(
        [(raw3, {"author": {"name": "Alice"}, "content": "Sunset clip https://t.co/abc123"})],
        tmp_path,
        "Third-Party Download Services",
    )
    assert out3[0].name == "Alice - Sunset clip.mp4"

    # 4. Extension v1.2.6 Chromium & Firefox parity + junk-title guard
    chrome_manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    ff_manifest = json.loads((FIREFOX_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert chrome_manifest["version"] == "1.2.6"
    assert ff_manifest["version"] == "1.2.6"
    chrome_js = (EXT_DIR / "content.js").read_bytes()
    ff_js = (FIREFOX_DIR / "content.js").read_bytes()
    assert chrome_js == ff_js
    chrome_js_text = chrome_js.decode("utf-8")
    assert "function isJunkTitle" in chrome_js_text
    assert "third-party download services" in chrome_js_text.lower()

    # 5. YtdlpOptionBuilder falls back to uploader/id when title is empty
    opts = YtdlpOptionBuilder.for_download(
        DownloadRequest(
            url="https://example.com/watch?v=123",
            options=DownloadOptions(output_directory=tmp_path),
        )
    )
    assert "%(title,uploader,id)s" in opts["outtmpl"]["default"]

    # 6. Controller _apply_clean_browser_output_template handles valid vs junk/URL titles
    payload_ok: dict[str, object] = {}
    _apply_clean_browser_output_template(payload_ok, "Episode 05 - 100% HD.mp4")
    assert payload_ok["output_template"] == "Episode 05 - 100%% HD.%(ext)s"

    for junk in ("playlist", "video", "Third-Party Download Services", "https://cdn.example.com/master.m3u8"):
        payload_junk: dict[str, object] = {}
        _apply_clean_browser_output_template(payload_junk, junk)
        assert "output_template" not in payload_junk


def test_p2_hot_swap_reload_keeps_retired_globals_and_repatches_aria2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify _reload_engine_modules preserves retired module globals and resets aria2 hook state."""
    import sys
    import types
    from mediaforge.downloader import engine
    from mediaforge.services import engine_updater as eu

    pkg_root = types.ModuleType("fake_hotswap_pkg")
    pkg_sub = types.ModuleType("fake_hotswap_pkg.sub")
    pkg_sub.__dict__["_helper_fn"] = lambda: "ok"
    pkg_sub.__dict__["call_helper"] = lambda: pkg_sub.__dict__["_helper_fn"]()
    live_fn = pkg_sub.call_helper

    sys.modules["fake_hotswap_pkg"] = pkg_root
    sys.modules["fake_hotswap_pkg.sub"] = pkg_sub
    try:
        eu.EngineUpdateService._reload_engine_modules(("fake-hotswap-pkg",))
        assert "fake_hotswap_pkg" not in sys.modules
        assert "fake_hotswap_pkg.sub" not in sys.modules
        assert live_fn() == "ok"
    finally:
        sys.modules.pop("fake_hotswap_pkg", None)
        sys.modules.pop("fake_hotswap_pkg.sub", None)

    # _ensure_aria2_hook_installed re-patches when Aria2cFD class identity changes after hot-swap
    class _FakeAria2A:
        @staticmethod
        def _call_process(_cmd: list[str], _info: object) -> tuple[str, str, int]:
            return "", "", 0

    class _FakeAria2B:
        @staticmethod
        def _call_process(_cmd: list[str], _info: object) -> tuple[str, str, int]:
            return "", "", 0

    fake_ext_mod = types.ModuleType("yt_dlp.downloader.external")
    fake_ext_mod.Aria2cFD = _FakeAria2A  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "yt_dlp.downloader.external", fake_ext_mod)
    engine._reset_aria2_hook()
    try:
        engine._ensure_aria2_hook_installed()
        assert _FakeAria2A._call_process.__name__ == "_hooked_call_process"

        fake_ext_mod.Aria2cFD = _FakeAria2B  # type: ignore[attr-defined]
        engine._ensure_aria2_hook_installed()
        assert _FakeAria2B._call_process.__name__ == "_hooked_call_process"
    finally:
        engine._reset_aria2_hook()


def test_p2_about_page_fluent_pro_developer_and_clean_components(tmp_path: Path) -> None:
    """Verify Fluent Pro AboutPage displays BongSeth branding and clean component badges."""
    from PySide6.QtWidgets import QApplication, QWidget
    import mediaforge
    from mediaforge.ui.pages.explore import AboutPage, _format_component_version

    assert _format_component_version(
        "ffmpeg version 9.0.1-full_build-www.gyan.dev Copyright (c) 2000-2026 the FFmpeg developers"
    ) == "v9.0.1"
    assert _format_component_version("aria2 version 1.37.0") == "v1.37.0"
    assert _format_component_version("2026.10.26") == "v2026.10.26"
    assert _format_component_version("v24.20.0") == "v24.20.0"

    assert mediaforge.APP_DEVELOPER == "BongSeth"
    assert "Developed in Cambodia" in mediaforge.APP_DEVELOPER_ORIGIN

    _app = QApplication.instance() or QApplication([])
    icon_file = tmp_path / "missing.png"
    page = AboutPage(icon_file)
    try:
        assert "BongSeth" in page.developer_hero_label.text()
        assert "Developed in Cambodia" in page.developer_hero_label.text()
        assert "BongSeth" in page.developer_value_label.text()
        assert "Developed in Cambodia" in page.origin_value_label.text()
        assert page.check_app_update_btn.property("role") == "primary"
        scroll_container = page.findChild(QWidget, "AboutScrollContainer")
        assert scroll_container is not None
        assert scroll_container.styleSheet().startswith("#AboutScrollContainer")

        page.set_tools(
            {
                "yt-dlp": {"available": True, "version": "2026.10.26", "path": "D:\\venv\\yt-dlp.exe"},
                "gallery-dl": {"available": True, "version": "1.32.20", "path": "D:\\venv\\gallery-dl.exe"},
                "ffmpeg": {
                    "available": True,
                    "version": "ffmpeg version 9.0.1-full_build-www.gyan.dev Copyright (c) 2000-2026",
                    "path": "C:\\Program Files\\ffmpeg\\bin\\ffmpeg.exe",
                },
                "ffprobe": {
                    "available": True,
                    "version": "ffprobe version 9.0.1-full_build",
                    "path": "C:\\Program Files\\ffmpeg\\bin\\ffprobe.exe",
                },
                "aria2c": {"available": True, "version": "aria2 version 1.37.0", "path": "C:\\aria2c.exe"},
                "playwright": {"available": True, "version": "1.63.0", "path": "D:\\venv\\pythonw.exe"},
                "node": {"available": True, "version": "v24.20.0", "path": "C:\\Program Files\\nodejs\\node.exe"},
            }
        )
        assert page.tool_labels["ffmpeg"].text() == "v9.0.1"
        assert page.tool_labels["aria2c"].text() == "v1.37.0"
        assert page.tool_labels["yt-dlp"].text() == "v2026.10.26"
        assert "C:\\Program Files\\ffmpeg\\bin\\ffmpeg.exe" in page.tool_labels["ffmpeg"].toolTip()
        assert page.components_summary_badge.text() == "7 / 7 Ready"
    finally:
        page.deleteLater()


def test_p2_theme_system_auto_and_legacy_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify 3-mode themes (System Auto, Light, Dark) and legacy windows_* migration."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from mediaforge.core import config as cfg
    from mediaforge.ui import theme as th
    from mediaforge.ui.pages.settings import SettingsPage

    assert cfg.Settings().theme == "system"
    assert cfg._THEMES == frozenset({"system", "light", "dark"})

    assert cfg._migrate_document({"schema_version": cfg.SETTINGS_SCHEMA_VERSION, "theme": "windows_light"})["theme"] == "light"
    assert cfg._migrate_document({"schema_version": cfg.SETTINGS_SCHEMA_VERSION, "theme": "windows_dark"})["theme"] == "dark"
    assert cfg._migrate_document({"schema_version": cfg.SETTINGS_SCHEMA_VERSION, "theme": "auto"})["theme"] == "system"

    app = QApplication.instance() or QApplication([])
    hints = app.styleHints()

    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Dark)
    assert th.resolve_theme("system", app) == ("dark", th.DARK)

    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Light)
    assert th.resolve_theme("system", app) == ("light", th.LIGHT)

    assert th.resolve_theme("windows_dark", app) == ("dark", th.DARK)
    assert th.resolve_theme("windows_light", app) == ("light", th.LIGHT)

    sp = SettingsPage()
    try:
        items = [(sp.theme.itemText(i), sp.theme.itemData(i)) for i in range(sp.theme.count())]
        assert items == [
            ("System (Auto)", "system"),
            ("Light", "light"),
            ("Dark", "dark"),
        ]
    finally:
        sp.deleteLater()


def test_p2_instagram_profile_tabs_and_mixed_carousel_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Instagram profile tab selector, Stories/Highlights, and Carousel vs Reel routing."""
    from gallery_dl import extractor as gd_extractor
    from gallery_dl.job import Message
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.models import MediaType
    from mediaforge.ui import controller as ctrl

    # 1. URL parsing across profile root, tabs, and single story
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/chhing4488/") == ("chhing4488", None)
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/chhing4488/posts/") == ("chhing4488", "posts")
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/chhing4488/reels/") == ("chhing4488", "reels")
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/stories/chhing4488/") == ("chhing4488", "stories")
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/stories/chhing4488/123456/") == (None, None)
    assert gdl._parse_instagram_profile_tab("https://www.instagram.com/chhing4488/highlights/") == ("chhing4488", "highlights")

    # 2. Bare profile analyze returns 4 selectable tabs (zero network) + controller tab detection
    root_meta = gdl.GalleryDlAnalyzer().analyze("https://www.instagram.com/chhing4488/")
    assert root_meta.media_type is MediaType.PROFILE
    assert root_meta.extractor == "gallery-dl:instagram:profile_tabs"
    assert [e.url for e in root_meta.entries] == [
        "https://www.instagram.com/chhing4488/posts/",
        "https://www.instagram.com/chhing4488/reels/",
        "https://www.instagram.com/stories/chhing4488/",
        "https://www.instagram.com/chhing4488/highlights/",
    ]
    assert len(ctrl._profile_tabs(root_meta)) == 4

    # 3. _extract_instagram_profile keeps mixed Carousel on /p/ (not /reel/), Reels on /reel/, Photos on /p/
    #    and tolerates standard logging.Logger lacking .traceback()
    import logging

    class _FakeExtractor:
        def __init__(self, items_list: list[tuple[int, str, dict[str, object]]]) -> None:
            self._items = items_list
            self.log = logging.getLogger("test.fake_ig")

        def initialize(self) -> None:
            pass

        def items(self):  # type: ignore[no-untyped-def]
            self.log.traceback(RuntimeError("simulated non-fatal warning"))  # type: ignore[attr-defined]
            return iter(self._items)

    posts_items = [
        (
            Message.Url,
            "https://scontent.cdninstagram.com/slide1.mp4",
            {
                "post_shortcode": "CAROUSEL1",
                "count": 3,
                "video_url": "https://scontent.cdninstagram.com/slide1.mp4",
                "description": "Mixed holiday album",
                "user": {"username": "chhing4488", "full_name": "Chhing"},
            },
        ),
        (
            Message.Url,
            "https://scontent.cdninstagram.com/reel1.mp4",
            {
                "post_shortcode": "REEL1",
                "count": 1,
                "type": "reel",
                "video_url": "https://scontent.cdninstagram.com/reel1.mp4",
                "description": "Dance reel",
            },
        ),
        (
            Message.Url,
            "https://scontent.cdninstagram.com/photo1.jpg",
            {
                "post_shortcode": "PHOTO1",
                "count": 1,
                "display_url": "https://scontent.cdninstagram.com/photo1.jpg",
                "description": "Portrait shot",
            },
        ),
    ]
    monkeypatch.setattr(gd_extractor, "find", lambda _u: _FakeExtractor(posts_items))
    posts_meta = gdl._extract_instagram_profile("https://www.instagram.com/chhing4488/posts/", "chhing4488", tab="posts")
    assert [e.url for e in posts_meta.entries] == [
        "https://www.instagram.com/p/CAROUSEL1/",
        "https://www.instagram.com/reel/REEL1/",
        "https://www.instagram.com/p/PHOTO1/",
    ]
    assert [e.media_type for e in posts_meta.entries] == [MediaType.COLLECTION, MediaType.VIDEO, MediaType.IMAGE]
    assert posts_meta.entries[0].title.startswith("[Carousel]")
    assert posts_meta.entries[1].title.startswith("[Reel]")
    assert posts_meta.entries[2].title.startswith("[Photo]")

    # 4. Stories & Highlights deduplicate by media_id and produce Story/Highlight badges
    story_items = [
        (
            Message.Url,
            "https://scontent.cdninstagram.com/story_vid.mp4",
            {"media_id": "st_1", "extension": "mp4", "video_duration": 12},
        ),
        (
            Message.Url,
            "https://scontent.cdninstagram.com/story_vid.mp4",
            {"media_id": "st_1", "extension": "mp4", "video_duration": 12},
        ),
    ]
    monkeypatch.setattr(gd_extractor, "find", lambda _u: _FakeExtractor(story_items))
    story_meta = gdl._extract_instagram_profile("https://www.instagram.com/stories/chhing4488/", "chhing4488", tab="stories")
    assert len(story_meta.entries) == 1
    assert story_meta.entries[0].media_type is MediaType.VIDEO
    assert story_meta.entries[0].title.startswith("[Story Video]")

    hl_items = [
        (
            Message.Url,
            "https://scontent.cdninstagram.com/hl_photo.jpg",
            {"media_id": "hl_1", "extension": "jpg", "highlight_title": "Trips 2026"},
        ),
    ]
    monkeypatch.setattr(gd_extractor, "find", lambda _u: _FakeExtractor(hl_items))
    hl_meta = gdl._extract_instagram_profile("https://www.instagram.com/chhing4488/highlights/", "chhing4488", tab="highlights")
    assert len(hl_meta.entries) == 1
    assert hl_meta.entries[0].media_type is MediaType.IMAGE
    assert hl_meta.entries[0].title == "[Highlight Photo] Trips 2026"

    # 5. _combine_profile_tabs turns Instagram tabs into downloadable COLLECTION (no recursive tabs)
    combined, _sources = ctrl._combine_profile_tabs(root_meta, (posts_meta, story_meta, hl_meta))
    assert combined.extractor == "gallery-dl:instagram:user"
    assert combined.media_type is MediaType.COLLECTION
    assert len(combined.entries) == 5
    assert ctrl._profile_tabs(combined) == ()

    # 6. YtdlpAnalyzer routes Instagram profile roots/tabs directly to GalleryDlAnalyzer (never calls yt-dlp)
    from mediaforge.downloader.analyzer import YtdlpAnalyzer
    from mediaforge.ui.pages.collection import _is_image_entry, _is_profile_tab_entry

    def _fail_ydl(_opts: object) -> object:
        raise AssertionError("yt-dlp must not be called for Instagram profile URLs")

    yt_analyzer = YtdlpAnalyzer(ydl_factory=_fail_ydl)
    routed_root = yt_analyzer.analyze("https://www.instagram.com/chhing4488/")
    assert routed_root.extractor == "gallery-dl:instagram:profile_tabs"
    for tab_entry in routed_root.entries:
        assert _is_profile_tab_entry(tab_entry) is True
        assert _is_image_entry(tab_entry) is False


def test_p2_urllib3_percent_re_double_wrap_healed_on_reload() -> None:
    """Verify reloading yt_dlp in-process never leaves urllib3._PERCENT_RE double-wrapped."""
    import urllib3.util.url as uu
    import yt_dlp
    from yt_dlp.networking import _requests as yreq
    from mediaforge.services.engine_updater import (
        EngineUpdateService,
        ensure_urllib3_percent_re_safe,
    )

    assert yt_dlp is not None
    orig_percent_re = uu._PERCENT_RE
    try:
        # Simulate nested double wrap
        raw = orig_percent_re
        while hasattr(raw, "re"):
            raw = raw.re
        uu._PERCENT_RE = yreq.Urllib3PercentREOverride(yreq.Urllib3PercentREOverride(raw))
        with pytest.raises(AttributeError):
            uu.parse_url("https://www.instagram.com/api/v1/?q=%20")

        ensure_urllib3_percent_re_safe()
        parsed = uu.parse_url("https://www.instagram.com/api/v1/?q=%20")
        assert parsed.host == "www.instagram.com"

        # Now reload yt_dlp via _reload_engine_modules and re-import _requests
        EngineUpdateService._reload_engine_modules(("yt-dlp",))
        import importlib
        importlib.import_module("yt_dlp.networking._requests")
        parsed2 = uu.parse_url("https://www.instagram.com/api/v1/?q=%20")
        assert parsed2.host == "www.instagram.com"
    finally:
        ensure_urllib3_percent_re_safe(unwrap_all=True)


def test_p2_logging_separates_errors_log_and_includes_pid(tmp_path: Path) -> None:
    """Verify mediaforge_errors.log captures WARNING/ERROR only with pid, traceback, and redaction."""
    import logging
    from mediaforge.core.constants import ERROR_LOG_FILENAME, LOG_FILENAME
    from mediaforge.core.logging import configure_logging

    root_logger = logging.getLogger("mediaforge")
    old_level = root_logger.level
    configure_logging(tmp_path, level=logging.INFO, console=False)
    try:
        test_logger = logging.getLogger("mediaforge.test_logging")
        test_logger.info("routine info event")
        test_logger.warning("recoverable warning Authorization: Bearer secret123456")
        try:
            raise ValueError("boom failure")
        except ValueError:
            test_logger.error("fatal operation failed", exc_info=True)

        for h in list(root_logger.handlers):
            h.flush()

        main_lines = [
            json.loads(line)
            for line in (tmp_path / LOG_FILENAME).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        err_lines = [
            json.loads(line)
            for line in (tmp_path / ERROR_LOG_FILENAME).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

        assert len(main_lines) == 3
        assert all(isinstance(entry.get("pid"), int) and entry["pid"] > 0 for entry in main_lines)

        assert [entry["level"] for entry in err_lines] == ["WARNING", "ERROR"]
        assert "routine info event" not in (tmp_path / ERROR_LOG_FILENAME).read_text(encoding="utf-8")
        assert "secret123456" not in (tmp_path / ERROR_LOG_FILENAME).read_text(encoding="utf-8")
        assert "[REDACTED]" in err_lines[0]["message"]
        assert "ValueError: boom failure" in err_lines[1].get("exception", "")
    finally:
        root_logger.setLevel(old_level)
        for h in list(root_logger.handlers):
            if getattr(h, "_mediaforge_managed", False):
                root_logger.removeHandler(h)
                h.close()


def test_p2_facebook_profile_tabs_and_routing() -> None:
    """Verify Facebook profile root/tab parsing, 4-tab builder, duration parser, and controller merge."""
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.analyzer import YtdlpAnalyzer
    from mediaforge.downloader.models import MediaEntry, MediaMetadata, MediaType
    from mediaforge.ui import controller as ctrl
    from mediaforge.ui.pages.collection import _is_image_entry, _is_profile_tab_entry

    # 1. URL parsing across username profiles, numeric profiles, and direct media URLs
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025") == ("vibol.sreynith.2025", None, False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025/photos") == ("vibol.sreynith.2025", "photos", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/sievmey1212/reels/") == ("sievmey1212", "reels", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/sievmey1212/photos") == ("sievmey1212", "photos", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/photo/?fbid=122118498459325614") == (None, None, False)
    assert gdl.is_gallery_dl_candidate("https://www.facebook.com/photo/?fbid=122118498459325614") is True
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025/photos_albums") == ("vibol.sreynith.2025", "photos_albums", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025/reels") == ("vibol.sreynith.2025", "reels", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025/videos") == ("vibol.sreynith.2025", "videos", False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/profile.php?id=100073742752702") == ("100073742752702", None, True)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/profile.php?id=100073742752702&sk=videos") == ("100073742752702", "videos", True)
    # Direct post/reel/video URLs must NOT be classified as profile tabs
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/reel/1059725670061407/") == (None, None, False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/watch/?v=123456") == (None, None, False)
    assert gdl._parse_facebook_profile_tab("https://www.facebook.com/vibol.sreynith.2025/videos/595634582945706/") == (None, None, False)

    # 2. YtdlpAnalyzer routes bare Facebook profile directly without calling yt-dlp
    def _fail_ydl(_opts: object) -> object:
        raise AssertionError("yt-dlp must not be called for Facebook profile roots")

    root_meta = YtdlpAnalyzer(ydl_factory=_fail_ydl).analyze("https://www.facebook.com/vibol.sreynith.2025")
    assert root_meta.media_type is MediaType.PROFILE
    assert root_meta.extractor == "gallery-dl:facebook:profile_tabs"
    assert [e.url for e in root_meta.entries] == [
        "https://www.facebook.com/vibol.sreynith.2025/photos",
        "https://www.facebook.com/vibol.sreynith.2025/photos_albums",
        "https://www.facebook.com/vibol.sreynith.2025/reels",
        "https://www.facebook.com/vibol.sreynith.2025/videos",
    ]
    assert len(ctrl._profile_tabs(root_meta)) == 4
    for tab_entry in root_meta.entries:
        assert _is_profile_tab_entry(tab_entry) is True
        assert _is_image_entry(tab_entry) is False

    # 3. Clock duration parsing & _combine_profile_tabs produces downloadable COLLECTION
    assert gdl._parse_clock_duration("1:00") == 60
    assert gdl._parse_clock_duration("5:23") == 323
    assert gdl._parse_clock_duration("1:02:05") == 3725

    fake_vid_tab = MediaMetadata(
        media_id="facebook_videos_vibol",
        source_url="https://www.facebook.com/vibol.sreynith.2025/videos",
        title="Vibol — Videos",
        extractor="gallery-dl:facebook:videos",
        media_type=MediaType.COLLECTION,
        webpage_url="https://www.facebook.com/vibol.sreynith.2025/videos",
        entries=(
            MediaEntry(
                media_id="595634582945706",
                title="[Video] Match Highlight",
                url="https://www.facebook.com/vibol.sreynith.2025/videos/595634582945706/",
                index=1,
                duration_seconds=323,
                media_type=MediaType.VIDEO,
            ),
        ),
    )
    combined, _ = ctrl._combine_profile_tabs(root_meta, (fake_vid_tab,))
    assert combined.extractor == "gallery-dl:facebook:user"
    assert combined.media_type is MediaType.COLLECTION
    assert ctrl._profile_tabs(combined) == ()


def test_p2_facebook_netscape_cookie_loader_for_playwright(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify _load_netscape_cookies_for_playwright and high-cap FB infinite scroll collection."""
    import inspect
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.cookies import CookieConfig
    from mediaforge.downloader.gallery_dl_backend import _load_netscape_cookies_for_playwright

    cf = tmp_path / "cookies.txt"
    cf.write_text(
        "# Netscape HTTP Cookie File\n"
        ".facebook.com\tTRUE\t/\tTRUE\t0\tc_user\t12345\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n",
        encoding="utf-8",
    )
    loaded = _load_netscape_cookies_for_playwright(CookieConfig.from_file(str(cf)), "facebook.com")
    assert loaded == [
        {"name": "c_user", "value": "12345", "domain": ".facebook.com", "path": "/", "secure": True}
    ]

    assert inspect.signature(gdl._extract_facebook_profile_photos_fast).parameters["max_entries"].default >= 200
    assert inspect.signature(gdl._extract_facebook_profile_videos).parameters["max_entries"].default >= 200
    assert gdl._clean_facebook_owner_title("(1) សៀវ មុី | Facebook", "sievmey1212") == "សៀវ មុី"

    synthetic_reels = [
        {"href": f"https://www.facebook.com/reel/{100000 + i}/", "aria": "Reel tile preview", "text": "5.1K", "img": ""}
        for i in range(80)
    ]
    monkeypatch.setattr(gdl, "_facebook_playwright_collect", lambda *_a, **_kw: ("(3) Siev Mey | Facebook", synthetic_reels))
    reels_meta = gdl._extract_facebook_profile_videos("https://www.facebook.com/sievmey1212/reels/", "sievmey1212", tab="reels")
    assert len(reels_meta.entries) == 80
    assert reels_meta.uploader == "Siev Mey"


def test_p2_profile_item_limit_and_cross_platform_pacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify configurable profile_item_limit & pacing across YouTube, TikTok, Instagram, and Facebook."""
    import inspect
    from gallery_dl import extractor as gd_extractor
    from gallery_dl.job import Message
    from mediaforge.core.config import Settings
    from mediaforge.core.errors import SettingsError
    from mediaforge.downloader import gallery_dl_backend as gdl
    from mediaforge.downloader.models import AnalysisOptions, DownloadOptions, DownloadRequest
    from mediaforge.downloader.options import YtdlpOptionBuilder
    from mediaforge.ui.controller import _is_tiktok_profile_url

    # 1. Settings validation & legacy persistence fallback
    default_settings = Settings()
    assert default_settings.profile_item_limit == 300
    assert Settings(profile_item_limit=0).profile_item_limit == 0
    assert Settings(profile_item_limit=1000).profile_item_limit == 1000
    assert Settings.from_dict({}).profile_item_limit == 300
    rt = Settings.from_dict(Settings(profile_item_limit=0).to_dict())
    assert rt.profile_item_limit == 0
    with pytest.raises(SettingsError):
        Settings(profile_item_limit=-1)
    with pytest.raises(SettingsError):
        Settings(profile_item_limit=100_001)

    # 2. YouTube & TikTok analysis limits and polite pacing (>300 TikTok, >500 YouTube feeds only)
    yt_feed_300 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=300),
        url="https://www.youtube.com/@creator/videos",
    )
    assert yt_feed_300["playlistend"] == 300
    assert "sleep_interval_requests" not in yt_feed_300

    tt_profile_300 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=300),
        url="https://www.tiktok.com/@creator",
    )
    assert tt_profile_300["playlistend"] == 300
    assert "sleep_interval_requests" not in tt_profile_300

    tt_profile_1000 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=1000),
        url="https://www.tiktok.com/@creator",
    )
    assert tt_profile_1000["playlistend"] == 1000
    assert tt_profile_1000["sleep_interval_requests"] == 0.75

    yt_playlist_1000 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=1000),
        url="https://www.youtube.com/playlist?list=PL123456",
    )
    assert yt_playlist_1000["playlistend"] == 1000
    assert yt_playlist_1000["sleep_interval_requests"] == 0.4

    yt_single_1000 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=1000),
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    )
    assert "sleep_interval_requests" not in yt_single_1000

    tt_single_1000 = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=1000),
        url="https://www.tiktok.com/@creator/video/7400000000000",
    )
    assert "sleep_interval_requests" not in tt_single_1000

    yt_feed_unlim = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=None),
        url="https://www.youtube.com/@creator/videos",
    )
    assert "playlistend" not in yt_feed_unlim
    assert yt_feed_unlim["sleep_interval_requests"] == 0.4

    tt_profile_unlim = YtdlpOptionBuilder.for_analysis(
        AnalysisOptions(max_playlist_entries=None),
        url="https://www.tiktok.com/@creator",
    )
    assert "playlistend" not in tt_profile_unlim
    assert tt_profile_unlim["sleep_interval_requests"] == 0.75

    # 3. Compact playlist_items range serialization for 1,000+ selections
    req_1000 = DownloadRequest(
        "https://www.youtube.com/playlist?list=PL123",
        DownloadOptions(output_directory=tmp_path, playlist_items=tuple(range(1, 1001))),
    )
    assert YtdlpOptionBuilder.for_download(req_1000)["playlist_items"] == "1-1000"

    req_mixed = DownloadRequest(
        "https://www.youtube.com/playlist?list=PL123",
        DownloadOptions(output_directory=tmp_path, playlist_items=(1, 2, 3, 5, 7, 8, 9)),
    )
    assert YtdlpOptionBuilder.for_download(req_mixed)["playlist_items"] == "1-3,5,7-9"

    # 4. TikTok profile URL helper matches profiles/collections and rejects videos/photos/short links
    assert _is_tiktok_profile_url("https://www.tiktok.com/@creator") is True
    assert _is_tiktok_profile_url("https://www.tiktok.com/@creator/") is True
    assert _is_tiktok_profile_url("https://www.tiktok.com/@creator/collection/Favs-123") is True
    assert _is_tiktok_profile_url("https://www.tiktok.com/@creator/video/7400000") is False
    assert _is_tiktok_profile_url("https://www.tiktok.com/@creator/photo/7400000") is False
    assert _is_tiktok_profile_url("https://vt.tiktok.com/ZSabc123/") is False

    # 5. Facebook scroll budget & Instagram default 300 + pacing above 60 items
    assert gdl._resolve_profile_item_limit(None) == 300
    assert gdl._resolve_profile_item_limit(AnalysisOptions(max_playlist_entries=1000)) == 1000
    assert gdl._resolve_profile_item_limit(AnalysisOptions(max_playlist_entries=None)) is None
    assert gdl._facebook_scroll_budget(100) == (100, 45)
    assert gdl._facebook_scroll_budget(300) == (300, 90)
    assert gdl._facebook_scroll_budget(1000) == (1000, 265)
    assert gdl._facebook_scroll_budget(None) == (10_000, 400)

    assert inspect.signature(gdl._extract_instagram_profile).parameters["max_entries"].default == 300

    class _FakeIgExtractor:
        log = None

        def __init__(self, items: list[tuple[int, str, dict[str, object]]]) -> None:
            self._items = items

        def initialize(self) -> None:
            return None

        def items(self):
            return iter(self._items)

    ig_items_75 = [
        (
            Message.Url,
            f"https://scontent.cdninstagram.com/p_{i}.jpg",
            {"post_shortcode": f"CODE{i}", "type": "image", "user": {"username": "creator"}},
        )
        for i in range(1, 76)
    ]
    monkeypatch.setattr(gd_extractor, "find", lambda _u: _FakeIgExtractor(ig_items_75))
    sleep_calls: list[float] = []
    monkeypatch.setattr(gdl, "_cancellable_sleep", lambda sec, _tok=None: sleep_calls.append(sec))

    ig_meta = gdl._extract_instagram_profile(
        "https://www.instagram.com/creator/posts/",
        "creator",
        tab="posts",
    )
    assert len(ig_meta.entries) == 75
    assert sleep_calls == [0.8]

    sleep_calls.clear()
    ig_meta_unlim = gdl._extract_instagram_profile(
        "https://www.instagram.com/creator/posts/",
        "creator",
        tab="posts",
        max_entries=None,
    )
    assert len(ig_meta_unlim.entries) == 75
    assert sleep_calls == [0.8]


@pytest.mark.ui
def test_p2_settings_page_profile_item_limit_roundtrip(qt_app: object) -> None:
    """Verify SettingsPage loads and persists preset, Unlimited (0), and custom profile_item_limit."""
    del qt_app
    from mediaforge.core.config import Settings
    from mediaforge.ui.pages.settings import SettingsPage

    page = SettingsPage()
    for expected in (100, 300, 1000, 0, 750):
        page.load_settings(Settings(profile_item_limit=expected).to_dict())
        assert page.values()["profile_item_limit"] == expected


def test_p2_delete_local_path_recycle_bin_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify confirm_delete setting validation and Recycle Bin deletion helper."""
    import sys
    from mediaforge.core.config import Settings
    from mediaforge.core.errors import SettingsError
    from mediaforge.services import system as sys_svc

    # 1. Settings validation & serialization
    assert Settings().confirm_delete is True
    assert Settings.from_dict({}).confirm_delete is True
    assert Settings.from_dict(Settings(confirm_delete=False).to_dict()).confirm_delete is False
    with pytest.raises(SettingsError):
        Settings(confirm_delete="yes")  # type: ignore[arg-type]

    # 2. Recycle Bin preferred when permanent=False on win32 (mocked so OS Recycle Bin stays clean)
    f1 = tmp_path / "video.mp4"
    f1.write_bytes(b"abc")
    rb_calls: list[Path] = []

    def _fake_rb_ok(path: Path) -> bool:
        rb_calls.append(path)
        path.unlink(missing_ok=True)
        return True

    monkeypatch.setattr(sys_svc.sys, "platform", "win32")
    monkeypatch.setattr(sys_svc, "_move_to_windows_recycle_bin", _fake_rb_ok)
    assert sys_svc.delete_local_path(f1) is True
    assert rb_calls == [f1]
    assert not f1.exists()

    # 3. Fallback when Recycle Bin helper returns False
    f2 = tmp_path / "fallback.mp4"
    f2.write_bytes(b"xyz")
    monkeypatch.setattr(sys_svc, "_move_to_windows_recycle_bin", lambda _p: False)
    assert sys_svc.delete_local_path(f2) is True
    assert not f2.exists()

    # 4. Permanent delete skips Recycle Bin for both file and directory
    f3 = tmp_path / "perm.mp4"
    f3.write_bytes(b"123")
    d1 = tmp_path / "perm_dir"
    d1.mkdir()
    (d1 / "inner.jpg").write_bytes(b"img")
    called_unexpected: list[Path] = []
    monkeypatch.setattr(
        sys_svc,
        "_move_to_windows_recycle_bin",
        lambda p: called_unexpected.append(p) or False,
    )
    assert sys_svc.delete_local_path(f3, permanent=True) is True
    assert sys_svc.delete_local_path(d1, permanent=True) is True
    assert called_unexpected == []
    assert not f3.exists() and not d1.exists()
    del sys


@pytest.mark.ui
def test_p2_idm_confirm_delete_dialog_batch_and_controller(
    qt_app: object, tmp_path: Path
) -> None:
    """Verify IDM-style ConfirmDeleteDialog, Queue/History batch signals, and Settings toggle."""
    del qt_app
    from PySide6.QtCore import QItemSelectionModel
    from mediaforge.core.config import Settings
    from mediaforge.ui.controller import ApplicationController
    from mediaforge.ui.dialogs import ConfirmDeleteDialog
    from mediaforge.ui.pages.history import HistoryPage
    from mediaforge.ui.pages.queue import QueuePage
    from mediaforge.ui.pages.settings import SettingsPage

    # 1. SettingsPage confirm_delete roundtrip
    spage = SettingsPage()
    spage.load_settings(Settings(confirm_delete=False).to_dict())
    assert spage.values()["confirm_delete"] is False
    spage.load_settings(Settings(confirm_delete=True).to_dict())
    assert spage.values()["confirm_delete"] is True

    # 2. ConfirmDeleteDialog single vs batch + safety interlocks
    single_no_disk = ConfirmDeleteDialog(
        item_count=1,
        single_title="My Video",
        disk_file_count=0,
        source_label="MediaForge queue",
    )
    assert '"My Video"' in single_no_disk.subtitle_label.text()
    assert single_no_disk.delete_files_checkbox.isEnabled() is False
    assert single_no_disk.delete_files is False

    batch_dlg = ConfirmDeleteDialog(
        item_count=3,
        disk_file_count=2,
        source_label="MediaForge queue",
    )
    assert "3 selected downloads" in batch_dlg.subtitle_label.text()
    assert batch_dlg.delete_files_checkbox.isEnabled() is True
    assert batch_dlg.yes_button.property("role") == "primary"

    batch_dlg.dont_ask_checkbox.setChecked(True)
    assert batch_dlg.dont_show_again is True
    batch_dlg.delete_files_checkbox.setChecked(True)
    assert batch_dlg.delete_files is True
    assert batch_dlg.dont_ask_checkbox.isEnabled() is False
    assert batch_dlg.dont_show_again is False
    assert batch_dlg.yes_button.property("role") == "danger"
    assert batch_dlg.yes_button.text() == "Delete Files"

    batch_dlg.delete_files_checkbox.setChecked(False)
    assert batch_dlg.dont_ask_checkbox.isEnabled() is True
    assert batch_dlg.yes_button.property("role") == "primary"
    assert batch_dlg.yes_button.text() == "Yes"

    disk_dlg = ConfirmDeleteDialog(
        item_count=2,
        disk_file_count=2,
        default_delete_files=True,
        show_dont_ask_again=False,
    )
    assert disk_dlg.delete_files is True
    assert disk_dlg.dont_ask_checkbox.isHidden() is True
    assert disk_dlg.yes_button.property("role") == "danger"

    # 3. QueuePage emits ONE batch signal for multi-row selection
    qpage = QueuePage()
    qpage.set_jobs(
        [
            {"id": "job-1", "title": "First", "state": "completed"},
            {"id": "job-2", "title": "Second", "state": "completed"},
        ]
    )
    sel_q = qpage.table.selectionModel()
    assert sel_q is not None
    sel_q.select(
        qpage.model.index(0, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    sel_q.select(
        qpage.model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    q_batches: list[list[str]] = []
    q_singles: list[str] = []
    qpage.remove_batch_requested.connect(q_batches.append)
    qpage.remove_requested.connect(q_singles.append)
    qpage.remove_btn.click()
    assert len(q_batches) == 1
    assert set(q_batches[0]) == {"job-1", "job-2"}
    assert q_singles == []

    # 4. HistoryPage emits ONE batch signal for multi-row selection
    hpage = HistoryPage()
    hpage.set_records(
        [
            {"id": "h1", "title": "Hist 1", "output_path": str(tmp_path / "a.mp4")},
            {"id": "h2", "title": "Hist 2", "output_path": str(tmp_path / "b.mp4")},
        ]
    )
    sel_h = hpage.table.selectionModel()
    assert sel_h is not None
    sel_h.select(
        hpage.proxy.index(0, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    sel_h.select(
        hpage.proxy.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    h_batches: list[list[object]] = []
    h_disk_batches: list[list[object]] = []
    hpage.remove_batch_requested.connect(h_batches.append)
    hpage.delete_files_batch_requested.connect(h_disk_batches.append)
    hpage.remove_btn.click()
    assert len(h_batches) == 1 and len(h_batches[0]) == 2
    hpage._emit_delete_files_selected()
    assert len(h_disk_batches) == 1 and len(h_disk_batches[0]) == 2

    # 5. Controller never deletes disk files silently when confirm_delete=False
    fake_ctrl = SimpleNamespace(settings=Settings(confirm_delete=False))
    confirmed, delete_files = ApplicationController._confirm_deletion(
        fake_ctrl,  # type: ignore[arg-type]
        item_count=2,
        single_title=None,
        disk_files=[tmp_path / "x.mp4"],
        source_label="MediaForge queue",
        default_delete_files=False,
    )
    assert (confirmed, delete_files) == (True, False)
