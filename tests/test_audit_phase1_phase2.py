"""Regression tests covering Phase 1 (P0) and Phase 2 (P1) software audit fixes."""

from __future__ import annotations

import hashlib
import http.server
import io
import socketserver
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mediaforge.downloader.direct_downloader import DirectFileDownloader
from mediaforge.downloader.engine import YtdlpDownloadEngine
from mediaforge.downloader.errors import ErrorCategory
from mediaforge.downloader.jobs import DownloadJob
from mediaforge.downloader.models import (
    CodecPreference,
    DownloadOptions,
    DownloadRequest,
    JobState,
    MediaMetadata,
    MediaType,
    OverwritePolicy,
    ResultStatus,
)
from mediaforge.downloader.options import YtdlpOptionBuilder, detect_javascript_runtime
from mediaforge.services.app_updater import AppReleaseInfo, AppUpdateService
from mediaforge.services.browser_bridge import (
    BrowserBridgeServer,
    _FORMAT_CACHE,
    _MAX_FORMAT_CACHE_ENTRIES,
    _cache_format_result,
    is_allowed_bridge_origin,
)
from mediaforge.services.engine_updater import EngineUpdateService


# ── P0-1: Local Bridge Zero-Trust Security ──────────────────────────────────


def test_p0_bridge_origin_rejects_null_and_lookalike_hosts() -> None:
    assert is_allowed_bridge_origin(None) is True
    assert is_allowed_bridge_origin("") is True
    assert is_allowed_bridge_origin("chrome-extension://abcdefghijklmnop") is True
    assert is_allowed_bridge_origin("moz-extension://12345678-90ab-cdef") is True
    assert is_allowed_bridge_origin("http://127.0.0.1:8765") is True
    assert is_allowed_bridge_origin("http://localhost:3000") is True

    # Exploitable bypasses must be rejected
    assert is_allowed_bridge_origin("null") is False
    assert is_allowed_bridge_origin("NULL") is False
    assert is_allowed_bridge_origin("http://localhost.evil.com") is False
    assert is_allowed_bridge_origin("http://127.0.0.1.evil.com") is False
    assert is_allowed_bridge_origin("https://evil.example.com") is False
    assert is_allowed_bridge_origin("chrome-extension://") is False


def test_p0_bridge_http_rejects_untrusted_get_options_and_never_wildcard_cors() -> None:
    bridge = BrowserBridgeServer(start_port=18910, start_ws_port=18920)
    assert bridge.start() is True
    try:
        base = f"http://127.0.0.1:{bridge.port}"

        # GET /health with untrusted origin -> 403 and NO wildcard CORS header
        for bad_origin in ("https://evil.example.com", "null", "http://localhost.evil.com"):
            req = urllib.request.Request(f"{base}/health", headers={"Origin": bad_origin})
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req, timeout=3)
            assert exc.value.code == 403
            assert exc.value.headers.get("Access-Control-Allow-Origin") != "*"

        # GET /api/formats with untrusted origin -> 403
        fmt_req = urllib.request.Request(
            f"{base}/api/formats?url=https://example.com/v.mp4",
            headers={"Origin": "https://evil.example.com"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(fmt_req, timeout=3)
        assert exc.value.code == 403

        # Allowed extension origin -> 200 with exact Origin echo (not *)
        ok_origin = "chrome-extension://mediaforgeabcdef"
        ok_req = urllib.request.Request(f"{base}/health", headers={"Origin": ok_origin})
        with urllib.request.urlopen(ok_req, timeout=3) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == ok_origin
            assert resp.headers.get("Vary") == "Origin"
    finally:
        bridge.stop()


def test_p0_format_cache_is_bounded() -> None:
    _FORMAT_CACHE.clear()
    import time

    now = time.time()
    for i in range(_MAX_FORMAT_CACHE_ENTRIES + 40):
        _cache_format_result(f"https://example.com/v/{i}", now, {"success": True, "count": 0})
    assert len(_FORMAT_CACHE) <= _MAX_FORMAT_CACHE_ENTRIES
    _FORMAT_CACHE.clear()


# ── P0-3 & P0-4: Engine Routing & Worker Crash Recovery ─────────────────────


def test_p0_engine_routing_handles_torrents_titles_and_collections(tmp_path: Path) -> None:
    from mediaforge.ui.controller import ApplicationController

    fake_ctrl = SimpleNamespace(
        engine="ytdlp_engine",
        direct_file_engine="direct_engine",
        gallery_engine="gallery_engine",
    )

    # 1. Analyzed magnet link with MediaType.FILE must route to ytdlp_engine (which invokes TorrentDownloader)
    magnet_req = DownloadRequest(
        url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Ubuntu",
        options=DownloadOptions(output_directory=tmp_path),
    )
    magnet_job = DownloadJob(magnet_req)
    magnet_job.attach_metadata(
        MediaMetadata(
            media_id="hash",
            source_url=magnet_req.url,
            title="Ubuntu",
            extractor="bittorrent",
            media_type=MediaType.FILE,
        )
    )
    assert ApplicationController._select_download_engine(fake_ctrl, magnet_job) == "ytdlp_engine"

    # 2. Video whose display_title ends with .pdf must NOT route to direct_file_engine
    yt_req = DownloadRequest(
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        options=DownloadOptions(output_directory=tmp_path),
        display_title="How to open a file.pdf",
    )
    yt_job = DownloadJob(yt_req)
    assert ApplicationController._select_download_engine(fake_ctrl, yt_job) == "ytdlp_engine"

    # 3. Video collection from yt-dlp must NOT route to gallery_engine
    coll_req = DownloadRequest(
        url="https://www.youtube.com/playlist?list=PL12345",
        options=DownloadOptions(output_directory=tmp_path),
    )
    coll_job = DownloadJob(coll_req)
    coll_job.attach_metadata(
        MediaMetadata(
            media_id="PL12345",
            source_url=coll_req.url,
            title="My Collection",
            extractor="YoutubeTab",
            media_type=MediaType.COLLECTION,
        )
    )
    assert ApplicationController._select_download_engine(fake_ctrl, coll_job) == "ytdlp_engine"

    # 4. Real gallery-dl image metadata routes to gallery_engine
    img_req = DownloadRequest(
        url="https://example.com/artwork/123",
        options=DownloadOptions(output_directory=tmp_path),
    )
    img_job = DownloadJob(img_req)
    img_job.attach_metadata(
        MediaMetadata(
            media_id="123",
            source_url=img_req.url,
            title="Art",
            extractor="gallery-dl:pixiv",
            media_type=MediaType.IMAGE,
        )
    )
    assert ApplicationController._select_download_engine(fake_ctrl, img_job) == "gallery_engine"

    # 5. Direct .zip URL routes to direct_file_engine
    zip_req = DownloadRequest(
        url="https://example.com/archive.zip",
        options=DownloadOptions(output_directory=tmp_path),
    )
    zip_job = DownloadJob(zip_req)
    assert ApplicationController._select_download_engine(fake_ctrl, zip_job) == "direct_engine"


def test_p0_worker_crash_recovery_transitions_job_to_failed(tmp_path: Path) -> None:
    from mediaforge.downloader.queue import DownloadQueue
    from mediaforge.ui.controller import ApplicationController, _ProgressPublicationThrottle

    queue = DownloadQueue()
    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=crash123456",
        options=DownloadOptions(output_directory=tmp_path),
    )
    job = queue.add(req)

    stop_event = threading.Event()
    recorded: list[DownloadJob] = []

    class _CrashingEngine:
        def download(self, *args, **kwargs):
            stop_event.set()
            raise RuntimeError("simulated catastrophic engine failure")

    fake_ctrl = SimpleNamespace(
        _stop=stop_event,
        _max_concurrent_downloads=1,
        queue=queue,
        _tokens={},
        _tokens_lock=threading.Lock(),
        _progress_throttle=_ProgressPublicationThrottle(),
        engine=_CrashingEngine(),
        direct_file_engine=_CrashingEngine(),
        gallery_engine=_CrashingEngine(),
        logger=MagicMock(),
        _select_download_engine=lambda j: fake_ctrl.engine,
        _download_progress=lambda *a, **kw: None,
        _persist_snapshot=lambda *a, **kw: None,
        _record_history=lambda finished: recorded.append(finished),
    )

    ApplicationController._download_worker(fake_ctrl, worker_index=0)

    updated = queue.get(job.job_id)
    assert updated is not None
    assert updated.state is JobState.FAILED
    assert updated.error is not None
    assert updated.error.category is ErrorCategory.UNKNOWN_ERROR
    assert "simulated catastrophic engine failure" in updated.error.message
    assert len(recorded) == 1


# ── P0-6: Bundled node.exe Detection on Fresh PCs ───────────────────────────


def test_p0_detect_javascript_runtime_finds_bundled_node(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_exe = tmp_path / "MediaForge.exe"
    fake_exe.write_bytes(b"")
    bundled_node = tmp_path / "tools" / "node.exe"
    bundled_node.parent.mkdir(parents=True, exist_ok=True)
    bundled_node.write_bytes(b"MZ")

    monkeypatch.setattr("mediaforge.downloader.options.shutil.which", lambda _name: None)
    monkeypatch.setattr("mediaforge.downloader.options.sys.executable", str(fake_exe))
    monkeypatch.setattr("mediaforge.downloader.options.sys.frozen", True, raising=False)
    monkeypatch.delattr("mediaforge.downloader.options.sys._MEIPASS", raising=False)

    detected = detect_javascript_runtime()
    assert detected is not None
    runtime, path = detected
    assert runtime == "node"
    assert Path(path).resolve() == bundled_node.resolve()


# ── P1-2: Filename % Escape, glob.escape & DirectDownloader HTTP 206 ────────


def test_p1_engine_escapes_percent_and_brackets_in_display_title(tmp_path: Path) -> None:
    captured_params: dict = {}

    class _FakeYdl:
        def __init__(self, params: dict) -> None:
            captured_params.update(params)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, url: str, download: bool = True):
            out = tmp_path / "100% Free [Guide].mp4"
            out.write_bytes(b"0" * 1024)
            return {"id": "abc", "title": "100% Free [Guide]", "filepath": str(out)}

    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=abc12345678",
        options=DownloadOptions(
            output_directory=tmp_path,
            allow_playlist=False,
            overwrite_policy=OverwritePolicy.RENAME,
        ),
        display_title="100% Free [Guide]...",
    )
    engine = YtdlpDownloadEngine(ydl_factory=_FakeYdl)
    res = engine.download(req)
    assert res.status is ResultStatus.COMPLETED
    outtmpl = captured_params["outtmpl"]["default"]
    assert "100%% Free [Guide]" in outtmpl
    assert outtmpl.endswith(".%(ext)s")
    assert not outtmpl.startswith("100% ")  # unescaped % would break yt-dlp


def test_p1_direct_downloader_falls_back_when_server_ignores_range(tmp_path: Path) -> None:
    # Serve 1.5 MB payload advertising Accept-Ranges: bytes on HEAD,
    # but maliciously/brokenly returning HTTP 200 OK (full body) to GET Range requests.
    payload = bytes((i % 251) for i in range(1_500_000))

    class _BrokenRangeHandler(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/zip")
            self.end_headers()

        def do_GET(self):
            # Ignore Range header and always return 200 OK
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/zip")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    class _ThreadedTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _ThreadedTCPServer(("127.0.0.1", 0), _BrokenRangeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        req = DownloadRequest(
            url=f"http://127.0.0.1:{port}/test_payload.zip",
            options=DownloadOptions(output_directory=tmp_path, concurrent_fragments=4),
        )
        res = DirectFileDownloader().download(req)
        assert res.status is ResultStatus.COMPLETED
        assert len(res.output_files) == 1
        # Must match byte-for-byte with ZERO corruption!
        assert res.output_files[0].read_bytes() == payload
    finally:
        server.shutdown()
        server.server_close()


# ── P1-3: Video Codec Tuple & Extra yt-dlp Args ─────────────────────────────


def test_p1_codec_preference_accepts_tuple_and_extra_ytdlp_args(tmp_path: Path) -> None:
    assert CodecPreference.from_value(("h264",)) is CodecPreference.H264
    assert CodecPreference.from_value(["av1", "vp9"]) is CodecPreference.AV1

    # Safe extra args are parsed and merged
    req_ok = DownloadRequest(
        url="https://www.youtube.com/watch?v=abc12345678",
        options=DownloadOptions(
            output_directory=tmp_path,
            extra_ytdlp_args=("--sleep-interval 3", "--force-ipv4", "--add-header X-Audit:ok"),
        ),
    )
    opts = YtdlpOptionBuilder.for_download(req_ok)
    assert opts.get("sleep_interval") == 3.0
    assert opts.get("source_address") == "0.0.0.0"
    assert opts.get("http_headers", {}).get("x-audit") == "ok" or opts.get("http_headers", {}).get("X-Audit") == "ok"

    # Dangerous --exec flag is rejected cleanly
    req_bad = DownloadRequest(
        url="https://www.youtube.com/watch?v=abc12345678",
        options=DownloadOptions(
            output_directory=tmp_path,
            extra_ytdlp_args=("--exec calc.exe", "--sleep-interval 9"),
        ),
    )
    opts_bad = YtdlpOptionBuilder.for_download(req_bad)
    assert "sleep_interval" not in opts_bad


# ── P1-4: Auto-Updater & Wheel Updater Integrity / Zip-Slip ─────────────────


def test_p1_app_updater_requires_https_and_sha256(tmp_path: Path) -> None:
    svc = AppUpdateService(updates_dir=tmp_path)

    http_release = AppReleaseInfo(
        version="0.2.0",
        tag_name="v0.2.0",
        release_notes="",
        installer_url="http://insecure.example.com/setup.exe",
        expected_sha256="a" * 64,
    )
    with pytest.raises(ValueError, match="HTTPS"):
        svc.download_installer(http_release)

    no_hash_release = AppReleaseInfo(
        version="0.2.0",
        tag_name="v0.2.0",
        release_notes="",
        installer_url="https://github.com/org/repo/releases/download/v0.2.0/setup.exe",
        expected_sha256=None,
    )
    with pytest.raises(ValueError, match="SHA-256"):
        svc.download_installer(no_hash_release)


def test_p1_engine_updater_blocks_zip_slip_and_missing_sha256(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    svc = EngineUpdateService(engine_packages_dir=tmp_path / "engines")

    # 1. Missing SHA-256 must fail
    monkeypatch.setattr(
        EngineUpdateService,
        "fetch_pypi_release_metadata",
        staticmethod(
            lambda pkg, timeout=10.0: {
                "info": {"version": "9.9.9"},
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "evil-9.9.9-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/evil-9.9.9-py3-none-any.whl",
                        "digests": {},
                    }
                ],
            }
        ),
    )
    with pytest.raises(RuntimeError, match="SHA-256"):
        svc.install_wheel_from_pypi("evil")

    # 2. Zip-Slip traversal inside wheel must fail before extraction
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escaped.py", "print('pwned')")
    bad_wheel = buf.getvalue()
    bad_sha = hashlib.sha256(bad_wheel).hexdigest()

    monkeypatch.setattr(
        EngineUpdateService,
        "fetch_pypi_release_metadata",
        staticmethod(
            lambda pkg, timeout=10.0: {
                "info": {"version": "9.9.9"},
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "evil-9.9.9-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/evil-9.9.9-py3-none-any.whl",
                        "digests": {"sha256": bad_sha},
                    }
                ],
            }
        ),
    )

    class _Resp:
        def read(self):
            return bad_wheel

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    monkeypatch.setattr("mediaforge.services.engine_updater.urlopen", lambda req, timeout=60.0: _Resp())
    with pytest.raises(RuntimeError, match="unsafe wheel archive"):
        svc.install_wheel_from_pypi("evil")
    assert not (tmp_path / "escaped.py").exists()
