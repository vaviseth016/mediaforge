"""Unit tests for the embedded video auto-unwrapper."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest

from mediaforge.downloader.analyzer import metadata_from_info
from mediaforge.downloader.errors import DownloaderError, ErrorCategory
from mediaforge.downloader.models import MediaType
from mediaforge.downloader.progress import CancellationToken
from mediaforge.downloader.unwrapper import (
    EmbeddedCandidate,
    extract_embedded_candidates,
    is_candidate_webpage_for_unwrapping,
    unwrap_embedded_media,
)


def test_is_candidate_webpage_for_unwrapping() -> None:
    assert is_candidate_webpage_for_unwrapping("https://javleak.com/some-movie/")
    assert is_candidate_webpage_for_unwrapping("http://myblog.org/post/123")
    assert not is_candidate_webpage_for_unwrapping("ftp://files.example.com")
    assert not is_candidate_webpage_for_unwrapping("not-a-url")
    assert not is_candidate_webpage_for_unwrapping("")


def test_extract_embedded_candidates_various_tags() -> None:
    html = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Movie Stream Hub</title>
        <meta property="og:video" content="https://cdn.example.com/promo.mp4">
    </head>
    <body>
        <iframe src="https://streamtape.com/e/abc123xyz/video.mp4"></iframe>
        <iframe data-src="https://dood.to/e/def456"></iframe>
        <video src="https://videos.example.org/stream.m3u8"></video>
        <iframe src="https://www.google-analytics.com/analytics.js"></iframe>
        <iframe src="https://doubleclick.net/ad"></iframe>
    </body>
    </html>
    """
    candidates = extract_embedded_candidates(html, "https://movies.test/watch/1")
    urls = [c.url for c in candidates]

    # Verify video streams and embeds are extracted
    assert "https://videos.example.org/stream.m3u8" in urls
    assert "https://cdn.example.com/promo.mp4" in urls
    assert "https://streamtape.com/e/abc123xyz/video.mp4" in urls
    assert "https://dood.to/e/def456" in urls

    # Verify ads are ignored
    assert not any("google-analytics" in u for u in urls)
    assert not any("doubleclick" in u for u in urls)

    # Check host recognition
    streamtape_cand = next(c for c in candidates if "streamtape" in c.url)
    assert streamtape_cand.host_name == "Streamtape"

    dood_cand = next(c for c in candidates if "dood" in c.url)
    assert dood_cand.host_name == "Doodstream"


def test_unwrap_embedded_media_success(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_html = """
    <html>
    <head><title>Exclusive Interview · High Quality</title></head>
    <body>
        <iframe src="https://streamtape.com/e/active123/stream.mp4"></iframe>
    </body>
    </html>
    """

    # Mock fetch_webpage_html
    monkeypatch.setattr(
        "mediaforge.downloader.unwrapper.fetch_webpage_html",
        lambda url, **kwargs: (mock_html, "Exclusive Interview · High Quality"),
    )

    # Mock ydl_factory that succeeds on streamtape
    @contextmanager
    def mock_ydl_factory(params: dict[str, Any]):
        mock_ydl = MagicMock()
        mock_ydl.extract_info.return_value = {
            "id": "vid123",
            "title": "stream.mp4",
            "formats": [
                {
                    "format_id": "1080p",
                    "url": "https://streamtape.com/get_video?id=123",
                    "width": 1920,
                    "height": 1080,
                    "ext": "mp4",
                }
            ],
            "extractor": "streamtape",
        }
        yield mock_ydl

    metadata = unwrap_embedded_media(
        "https://blog.test/post/watch",
        ydl_factory=mock_ydl_factory,
        parameters={},
        cancellation_token=CancellationToken(),
        metadata_converter=metadata_from_info,
    )

    assert metadata.source_url == "https://streamtape.com/e/active123/stream.mp4"
    assert metadata.webpage_url == "https://blog.test/post/watch"
    assert metadata.title == "Exclusive Interview · High Quality"
    assert metadata.media_type == MediaType.VIDEO
    assert len(metadata.formats) == 1


def test_unwrap_embedded_media_all_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_html = """
    <html>
    <head><title>Deleted Video Page</title></head>
    <body>
        <iframe src="https://streamtape.com/e/dead404/video.mp4"></iframe>
        <iframe src="https://abyssplayer.com/encrypted"></iframe>
    </body>
    </html>
    """

    monkeypatch.setattr(
        "mediaforge.downloader.unwrapper.fetch_webpage_html",
        lambda url, **kwargs: (mock_html, "Deleted Video Page"),
    )

    @contextmanager
    def mock_failing_ydl(params: dict[str, Any]):
        mock_ydl = MagicMock()

        def fail(url: str, **kwargs):
            if "streamtape" in url:
                raise Exception("HTTP Error 404: Not Found")
            raise Exception("Unsupported URL: " + url)

        mock_ydl.extract_info.side_effect = fail
        yield mock_ydl

    with pytest.raises(DownloaderError) as exc_info:
        unwrap_embedded_media(
            "https://blog.test/post/dead",
            ydl_factory=mock_failing_ydl,
            parameters={},
            cancellation_token=CancellationToken(),
            metadata_converter=metadata_from_info,
        )

    err = exc_info.value
    assert err.category == ErrorCategory.CONTENT_UNAVAILABLE
    assert "Detected 2 embedded player(s)" in err.details.message
    assert "Streamtape: File deleted or expired (HTTP 404)" in err.details.technical_details
    assert "AbyssPlayer: Proprietary encrypted player" in err.details.technical_details
    assert err.details.suggestion is not None
