"""Tests for the IDM-style Generic Multi-Connection File Downloader."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import socket
import threading
import time

import pytest

from mediaforge.downloader import (
    CancellationToken,
    DirectFileAnalyzer,
    DirectFileDownloader,
    DownloadOptions,
    DownloadRequest,
    DownloadStage,
    MediaType,
    ResultStatus,
    YtdlpAnalyzer,
    is_direct_file_candidate,
)
from mediaforge.downloader.direct_downloader import parse_content_disposition


TEST_PAYLOAD = (b"MediaForge IDM-Style High Performance File Downloader Payload. " * 10000)  # ~630 KB


class MockRangeServer(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass  # quiet test logging

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(TEST_PAYLOAD)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/x-iso9660-image")
        self.send_header("Content-Disposition", 'attachment; filename="archlinux-2026.iso"')
        self.end_headers()

    def do_GET(self) -> None:
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            parts = range_header.removeprefix("bytes=").split("-")
            start = int(parts[0])
            end = int(parts[1]) if parts[1] else len(TEST_PAYLOAD) - 1
            chunk = TEST_PAYLOAD[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(TEST_PAYLOAD)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Type", "application/x-iso9660-image")
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(TEST_PAYLOAD)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/x-iso9660-image")
            self.send_header("Content-Disposition", 'attachment; filename="archlinux-2026.iso"')
            self.end_headers()
            self.wfile.write(TEST_PAYLOAD)


@pytest.fixture
def range_server() -> tuple[HTTPServer, str]:
    server = HTTPServer(("127.0.0.1", 0), MockRangeServer)
    port = server.server_port
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    url = f"http://127.0.0.1:{port}/downloads/archlinux-2026.iso"
    yield server, url
    server.shutdown()
    server.server_close()


def test_is_direct_file_candidate() -> None:
    # Supported generic extensions
    assert is_direct_file_candidate("https://archive.org/ubuntu.iso") is True
    assert is_direct_file_candidate("https://example.com/docs/annual_report.pdf") is True
    assert is_direct_file_candidate("https://github.com/app/archive.tar.gz") is True
    assert is_direct_file_candidate("https://cdn.example.com/installer.exe") is True
    assert is_direct_file_candidate("https://speedtest.net/100mb.bin") is True
    assert is_direct_file_candidate("https://example.com/download?file=data.zip") is True

    # Standard video/audio sites should NOT be flagged as generic direct files
    assert is_direct_file_candidate("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is False
    assert is_direct_file_candidate("https://www.tiktok.com/@user/video/123456") is False
    assert is_direct_file_candidate("https://kisskh.co/Drama/Test-Series") is False


def test_parse_content_disposition() -> None:
    # Standard quoted filename
    cd1 = 'attachment; filename="ubuntu-24.04-desktop-amd64.iso"'
    assert parse_content_disposition(cd1) == "ubuntu-24.04-desktop-amd64.iso"

    # RFC 5987 UTF-8 encoded filename
    cd2 = "attachment; filename*=UTF-8''Khmer%20Report%202026.pdf"
    assert parse_content_disposition(cd2) == "Khmer Report 2026.pdf"

    # Unquoted filename
    cd3 = "inline; filename=data.zip; size=12345"
    assert parse_content_disposition(cd3) == "data.zip"

    # None on empty
    assert parse_content_disposition("") is None


def test_direct_file_analyzer_probe(range_server: tuple[HTTPServer, str]) -> None:
    _, server_url = range_server
    analyzer = DirectFileAnalyzer()
    meta = analyzer.analyze(server_url)

    assert meta.media_type is MediaType.FILE
    assert meta.title == "archlinux-2026"
    assert len(meta.formats) == 1
    assert meta.formats[0].extension == "iso"
    assert meta.formats[0].filesize == len(TEST_PAYLOAD)


def test_direct_file_downloader_multi_connection(
    range_server: tuple[HTTPServer, str], tmp_path: Path
) -> None:
    _, server_url = range_server

    events = []
    def progress_cb(evt):
        events.append(evt)

    req = DownloadRequest(
        url=server_url,
        options=DownloadOptions(
            output_directory=tmp_path,
            concurrent_fragments=4,  # Request 4 connections
        ),
    )

    downloader = DirectFileDownloader()
    result = downloader.download(req, progress_callback=progress_cb)

    assert result.status is ResultStatus.COMPLETED
    assert len(result.output_files) == 1
    downloaded_file = result.output_files[0]
    assert downloaded_file.exists()
    assert downloaded_file.name == "archlinux-2026.iso"
    assert downloaded_file.read_bytes() == TEST_PAYLOAD

    # Verify progress events showed multi-connection transfers
    assert any(e.stage is DownloadStage.DOWNLOADING for e in events)
    assert any(e.connection_count and e.connection_count > 1 for e in events)
    assert any("Multi-Segment" in (e.transfer_engine or "") for e in events)


def test_direct_file_downloader_cancellation(
    range_server: tuple[HTTPServer, str], tmp_path: Path
) -> None:
    _, server_url = range_server

    token = CancellationToken()
    # Cancel right away
    token.cancel("Cancelled by user test")

    req = DownloadRequest(
        url=server_url,
        options=DownloadOptions(
            output_directory=tmp_path,
            continue_partial=False,
        ),
    )

    downloader = DirectFileDownloader()
    result = downloader.download(req, cancellation_token=token)

    assert result.status is ResultStatus.CANCELLED
    # Ensure temporary file is removed
    assert not list(tmp_path.glob("*.mediaforge_part"))


def test_ytdlp_analyzer_routes_generic_file(range_server: tuple[HTTPServer, str]) -> None:
    _, server_url = range_server
    analyzer = YtdlpAnalyzer()
    meta = analyzer.analyze(server_url)

    # Should be routed directly without falling back or erroring
    assert meta.media_type is MediaType.FILE
    assert meta.title == "archlinux-2026"
    assert meta.formats[0].extension == "iso"
    assert meta.formats[0].filesize == len(TEST_PAYLOAD)
