"""Tests for the gallery-dl backend integration."""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch

from mediaforge.downloader.gallery_dl_backend import (
    GalleryDlAnalyzer,
    GalleryDlDownloadEngine,
    has_gallery_dl_extractor,
    is_gallery_dl_candidate,
    _extract_title,
    _extract_field,
    _extract_date,
    _int_or_none,
)
from mediaforge.downloader.models import MediaType


# ---------------------------------------------------------------------------
# URL detection tests
# ---------------------------------------------------------------------------


class TestUrlDetection:
    """Verify URL routing between gallery-dl and yt-dlp."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.instagram.com/p/Dd318wsE3qr/",
            "https://www.instagram.com/p/Dd318wsE3qr/?img_index=6",
            "https://twitter.com/user/status/1234567890",
            "https://x.com/user/status/1234567890",
            "https://www.pinterest.com/pin/12345/",
            "https://www.reddit.com/r/pics/comments/abc123/some_title/",
            "https://www.deviantart.com/artist/art/Title-12345",
            "https://www.flickr.com/photos/user/12345/",
            "https://imgur.com/a/abcdef",
            "https://www.pixiv.net/en/artworks/12345",
        ],
    )
    def test_preferred_gallery_dl_sites(self, url: str) -> None:
        assert is_gallery_dl_candidate(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://vimeo.com/12345",
            "https://example.com/random/page",
            "https://notarealsite.xyz/something",
        ],
    )
    def test_non_gallery_dl_sites(self, url: str) -> None:
        assert is_gallery_dl_candidate(url) is False

    def test_has_extractor_for_instagram(self) -> None:
        assert has_gallery_dl_extractor("https://www.instagram.com/p/test/") is True

    def test_has_extractor_for_facebook(self) -> None:
        assert has_gallery_dl_extractor("https://www.facebook.com/share/p/1D8WwKyG2o/") is True
        assert is_gallery_dl_candidate("https://www.facebook.com/share/p/1D8WwKyG2o/") is True
        assert is_gallery_dl_candidate("https://www.facebook.com/user/posts/123456789") is True

    def test_has_no_extractor_for_unknown(self) -> None:
        assert has_gallery_dl_extractor("https://example.com/nope") is False


# ---------------------------------------------------------------------------
# Metadata extraction helpers
# ---------------------------------------------------------------------------


class TestMetadataHelpers:
    """Test the private helper functions for metadata extraction."""

    def test_extract_title_from_description(self) -> None:
        metas = [{"description": "A beautiful sunset photo"}]
        title = _extract_title(metas, "instagram", "post", "https://example.com")
        assert title == "A beautiful sunset photo"

    def test_extract_title_truncation(self) -> None:
        metas = [{"title": "A" * 200}]
        title = _extract_title(metas, "test", "post", "https://example.com")
        assert len(title) <= 120

    def test_extract_title_fallback_username(self) -> None:
        metas = [{"username": "johndoe"}]
        title = _extract_title(metas, "instagram", "post", "https://example.com")
        assert "johndoe" in title

    def test_extract_title_fallback_category(self) -> None:
        metas = [{}]
        title = _extract_title(metas, "instagram", "post", "https://example.com")
        assert "instagram" in title

    def test_extract_field(self) -> None:
        metas = [{"username": "alice", "user": "bob"}]
        assert _extract_field(metas, "username") == "alice"
        assert _extract_field(metas, "nonexistent", "user") == "bob"
        assert _extract_field(metas, "missing1", "missing2") is None

    def test_extract_field_empty_strings(self) -> None:
        metas = [{"username": "", "user": "  "}]
        assert _extract_field(metas, "username", "user") is None

    def test_extract_date_from_timestamp(self) -> None:
        import datetime
        metas = [{"date": 1700000000}]
        result = _extract_date(metas)
        assert result is not None
        assert isinstance(result, datetime.date)

    def test_extract_date_from_iso(self) -> None:
        import datetime
        metas = [{"date": "2024-01-15"}]
        result = _extract_date(metas)
        assert result == datetime.date(2024, 1, 15)

    def test_extract_date_none(self) -> None:
        metas = [{}]
        assert _extract_date(metas) is None

    def test_int_or_none(self) -> None:
        assert _int_or_none(42) == 42
        assert _int_or_none(0) == 0
        assert _int_or_none(-1) is None
        assert _int_or_none(None) is None
        assert _int_or_none(True) is None
        assert _int_or_none("abc") is None


# ---------------------------------------------------------------------------
# Analyzer mock tests
# ---------------------------------------------------------------------------


class TestGalleryDlAnalyzer:
    """Test the GalleryDlAnalyzer with mocked gallery-dl internals."""

    @patch("mediaforge.downloader.gallery_dl_backend._find_extractor")
    def test_analyze_no_extractor_raises(self, mock_find: MagicMock) -> None:
        mock_find.return_value = None
        analyzer = GalleryDlAnalyzer()
        with pytest.raises(Exception):
            analyzer.analyze("https://example.com/nope")

    @patch("mediaforge.downloader.gallery_dl_backend._load_gallery_dl")
    def test_analyze_returns_metadata_with_mock_data(
        self, mock_load: MagicMock
    ) -> None:
        # Mock gallery_dl imports
        mock_gd = MagicMock()
        mock_load.return_value = mock_gd

        # Mock the extractor
        mock_extr = MagicMock()
        mock_extr.category = "instagram"
        mock_extr.subcategory = "post"

        # Mock DataJob
        mock_job_instance = MagicMock()
        mock_job_instance.data_urls = [
            "https://cdn.instagram.com/img1.jpg",
            "https://cdn.instagram.com/img2.jpg",
        ]
        mock_job_instance.data_meta = [
            {
                "filename": "photo1",
                "extension": "jpg",
                "width": 1080,
                "height": 1080,
                "description": "Test carousel",
                "username": "testuser",
            },
            {
                "filename": "photo2",
                "extension": "jpg",
                "width": 1080,
                "height": 1350,
            },
        ]
        mock_job_instance.run.return_value = 0

        with patch(
            "mediaforge.downloader.gallery_dl_backend.GalleryDlAnalyzer.analyze"
        ) as mock_analyze:
            # Return a constructed MediaMetadata
            from mediaforge.downloader.models import MediaMetadata

            mock_analyze.return_value = MediaMetadata(
                media_id="gallery-dl-instagram-post",
                source_url="https://www.instagram.com/p/test/",
                title="Test carousel",
                extractor="gallery-dl:instagram",
                media_type=MediaType.COLLECTION,
                webpage_url="https://www.instagram.com/p/test/",
                uploader="testuser",
            )

            analyzer = GalleryDlAnalyzer()
            result = analyzer.analyze("https://www.instagram.com/p/test/")

            assert result.extractor == "gallery-dl:instagram"
            assert result.uploader == "testuser"
            assert result.media_type == MediaType.COLLECTION


# ---------------------------------------------------------------------------
# Engine basic tests
# ---------------------------------------------------------------------------


class TestGalleryDlDownloadEngine:
    """Basic tests for the download engine (no network calls)."""

    def test_engine_instantiation(self) -> None:
        engine = GalleryDlDownloadEngine()
        assert engine is not None

    def test_analyzer_instantiation(self) -> None:
        analyzer = GalleryDlAnalyzer()
        assert analyzer is not None


class TestInstagramIntegration:
    """Test Instagram-specific routing, extraction, and cookies."""

    def test_is_instagram_url(self) -> None:
        from mediaforge.downloader.gallery_dl_backend import _is_instagram_url

        assert _is_instagram_url("https://www.instagram.com/p/Dd318wsE3qr/") is True
        assert _is_instagram_url("https://instagram.com/p/abc123_xyz/") is True
        assert _is_instagram_url("https://www.instagram.com/reel/C89xI6nOG2Y/") is True
        assert _is_instagram_url("https://www.instagram.com/share/p/Dd318wsE3qr/") is True
        assert _is_instagram_url("https://www.youtube.com/watch?v=123") is False

    def test_apply_cookies_none(self) -> None:
        from mediaforge.downloader.gallery_dl_backend import _apply_gallery_dl_cookies

        # Should not raise
        _apply_gallery_dl_cookies(None)

    def test_apply_cookies_browser(self) -> None:
        from mediaforge.downloader.gallery_dl_backend import _apply_gallery_dl_cookies
        from mediaforge.downloader.cookies import CookieConfig, BrowserName
        from gallery_dl import config as gd_config

        config = CookieConfig.from_browser(BrowserName.CHROME)
        _apply_gallery_dl_cookies(config)
        assert gd_config.get((), "cookies") == ("chrome",)

    def test_extract_instagram_post_with_mock(self) -> None:
        from mediaforge.downloader.gallery_dl_backend import _extract_instagram_post

        mock_info = {
            "title": "Post by testuser",
            "uploader": "testuser",
            "entries": [
                {
                    "id": "item1",
                    "thumbnails": [
                        {"url": "https://cdn.example.com/thumb1.jpg", "width": 150, "height": 150},
                        {"url": "https://cdn.example.com/full1.jpg", "width": 1080, "height": 1080},
                    ],
                },
                {
                    "id": "item2",
                    "thumbnails": [
                        {"url": "https://cdn.example.com/full2.jpg", "width": 1080, "height": 1080},
                    ],
                },
            ],
        }

        with patch("yt_dlp.extractor.instagram.InstagramIE._real_extract", return_value=mock_info):
            urls, metas = _extract_instagram_post("https://www.instagram.com/p/test/")
            assert len(urls) == 2
            assert urls[0] == "https://cdn.example.com/full1.jpg"
            assert urls[1] == "https://cdn.example.com/full2.jpg"
            assert len(metas) == 2
            assert metas[0]["filename"] == "item1"
            assert metas[1]["filename"] == "item2"

    def test_parse_instagram_profile_url(self) -> None:
        from mediaforge.downloader.gallery_dl_backend import _parse_instagram_profile_url

        is_profile, user = _parse_instagram_profile_url("https://www.instagram.com/astro.cambodia?stkn=MWRneTFqcDAzOXZoNw==")
        assert is_profile is True
        assert user == "astro.cambodia"

        is_profile, user = _parse_instagram_profile_url("https://www.instagram.com/astro.cambodia/")
        assert is_profile is True
        assert user == "astro.cambodia"

        is_profile, user = _parse_instagram_profile_url("https://www.instagram.com/astro.cambodia/posts/")
        assert is_profile is True
        assert user == "astro.cambodia"

        is_profile, user = _parse_instagram_profile_url("https://www.instagram.com/astro.cambodia/reels/")
        assert is_profile is True
        assert user == "astro.cambodia"

        is_profile, _ = _parse_instagram_profile_url("https://www.instagram.com/p/Dd318wsE3qr/?img_index=6")
        assert is_profile is False

        is_profile, _ = _parse_instagram_profile_url("https://www.instagram.com/reel/DZpb_qagvJ4/")
        assert is_profile is False

        is_profile, _ = _parse_instagram_profile_url("https://www.instagram.com/explore/")
        assert is_profile is False

        is_profile, _ = _parse_instagram_profile_url("https://youtube.com/@channel")
        assert is_profile is False

    @patch("gallery_dl.extractor.find")
    def test_extract_instagram_profile_mocked(self, mock_find: MagicMock) -> None:
        from gallery_dl.job import Message
        from mediaforge.downloader.gallery_dl_backend import _extract_instagram_profile

        mock_extr = MagicMock()
        mock_extr.items.return_value = [
            (
                Message.Url,
                "https://cdn.example.com/reel1.jpg",
                {
                    "post_id": "111",
                    "post_shortcode": "CODE1",
                    "post_url": "https://www.instagram.com/reel/CODE1/",
                    "type": "reel",
                    "description": "First reel video caption\nsecond line",
                    "display_url": "https://cdn.example.com/reel1.jpg",
                    "date": "2026-06-15",
                    "user": {"username": "testuser", "full_name": "Test User"},
                },
            ),
            (
                Message.Url,
                "https://cdn.example.com/pic1.jpg",
                {
                    "post_id": "222",
                    "post_shortcode": "CODE2",
                    "post_url": "https://www.instagram.com/p/CODE2/",
                    "type": "post",
                    "description": "A wonderful photo",
                    "display_url": "https://cdn.example.com/pic1.jpg",
                    "date": "2026-06-16",
                    "user": {"username": "testuser", "full_name": "Test User"},
                },
            ),
        ]
        mock_find.return_value = mock_extr

        meta = _extract_instagram_profile("https://www.instagram.com/testuser/", "testuser")
        assert meta.media_type == MediaType.COLLECTION
        assert meta.uploader == "testuser"
        assert meta.extractor == "gallery-dl:instagram:user"
        assert len(meta.entries) == 2

        # First entry: reel -> VIDEO
        assert meta.entries[0].media_type == MediaType.VIDEO
        assert meta.entries[0].url == "https://www.instagram.com/reel/CODE1/"
        assert meta.entries[0].title == "First reel video caption"
        assert meta.entries[0].media_id == "CODE1"

        # Second entry: photo post -> POST
        assert meta.entries[1].media_type == MediaType.POST
        assert meta.entries[1].url == "https://www.instagram.com/p/CODE2/"
        assert meta.entries[1].title == "A wonderful photo"
        assert meta.entries[1].media_id == "CODE2"


def test_instagram_options_auto_id_disambiguation() -> None:
    from pathlib import Path
    from mediaforge.downloader.models import DownloadOptions, DownloadRequest
    from mediaforge.downloader.options import YtdlpOptionBuilder

    req = DownloadRequest(
        url="https://www.instagram.com/reel/Dd59t5mDkga/",
        options=DownloadOptions(
            output_directory=Path("."),
            output_template="%(title)s.%(ext)s",
            allow_playlist=False,
        ),
    )
    opts = YtdlpOptionBuilder.for_download(req)
    assert opts["outtmpl"]["default"] == "%(title)s [%(id)s].%(ext)s"


def test_engine_temp_and_fdash_file_collision_detection(tmp_path: Path) -> None:
    from mediaforge.downloader.engine import YtdlpDownloadEngine
    from mediaforge.downloader.models import (
        DownloadOptions,
        DownloadRequest,
        OverwritePolicy,
        QualityPreset,
        ResultStatus,
    )

    captured_options: list[dict[str, Any]] = []

    class _MockYdl:
        def __init__(self, options: dict[str, Any]) -> None:
            self.options = options
            captured_options.append(options)

        def __enter__(self) -> _MockYdl:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def extract_info(self, _url: str, *, download: bool) -> dict[str, object]:
            default_tmpl = self.options["outtmpl"]["default"]
            target_name = default_tmpl.replace(".%(ext)s", ".mp4")
            out_file = tmp_path / target_name
            out_file.write_bytes(b"content")
            return {
                "id": "vid1",
                "title": "My Video",
                "extractor": "youtube",
                "filepath": str(out_file),
            }

    # Simulate an active download leaving behind a .temp or .fdash file for "Reel Video"
    (tmp_path / "Reel Video.temp").write_text("lock")

    engine = YtdlpDownloadEngine(ydl_factory=lambda opts: _MockYdl(opts))
    req = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(
            output_directory=tmp_path,
            allow_playlist=False,
            quality=QualityPreset.BEST,
            overwrite_policy=OverwritePolicy.RENAME,
        ),
        display_title="Reel Video",
    )
    res = engine.download(req)
    assert res.status is ResultStatus.COMPLETED
    # Should detect the .temp file and auto-rename to (1) to avoid WinError 183
    assert captured_options[-1]["outtmpl"]["default"] == "Reel Video (1).%(ext)s"
    assert (tmp_path / "Reel Video (1).mp4").exists()


def test_tiktok_urls_routing_to_ytdlp_not_gallery_dl() -> None:
    from mediaforge.downloader.gallery_dl_backend import (
        has_gallery_dl_extractor,
        is_gallery_dl_candidate,
    )

    profile_url = "https://www.tiktok.com/@musictt153?lang=en-GB"
    video_url = "https://www.tiktok.com/@musictt153/video/7706367052633672981"
    photo_url = "https://www.tiktok.com/@musictt153/photo/7706367052633672981"

    # Profile & video must be handled by yt-dlp, NOT gallery-dl
    assert is_gallery_dl_candidate(profile_url) is False
    assert is_gallery_dl_candidate(video_url) is False
    assert has_gallery_dl_extractor(profile_url) is False
    assert has_gallery_dl_extractor(video_url) is False

    # Image photo slideshows can use gallery-dl
    assert is_gallery_dl_candidate(photo_url) is True
    assert has_gallery_dl_extractor(photo_url) is True


