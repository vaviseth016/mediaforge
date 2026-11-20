from __future__ import annotations

from pathlib import Path

import pytest

from mediaforge.downloader.errors import DownloaderError
from mediaforge.downloader.paths import (
    safe_output_path,
    sanitize_filename,
    sanitize_relative_path,
    unique_path,
    validate_output_template,
)
from mediaforge.downloader.urls import (
    deduplicate_urls,
    extract_url_candidates,
    normalize_url_for_dedup,
    validate_media_url,
)


def test_extracts_deduplicated_urls_from_surrounding_text() -> None:
    text = "First https://Example.com/watch?v=1, then https://example.com/watch?v=1."
    assert extract_url_candidates(text) == ("https://example.com/watch?v=1",)


def test_url_validation_rejects_credentials_and_non_http_schemes() -> None:
    with pytest.raises(DownloaderError):
        validate_media_url("https://user:secret@example.com/video")
    with pytest.raises(DownloaderError):
        validate_media_url("file:///tmp/video")


def test_url_normalization_removes_default_port() -> None:
    assert normalize_url_for_dedup("HTTPS://Example.COM:443") == "https://example.com/"
    assert deduplicate_urls(["https://example.com", "https://EXAMPLE.com/"]) == (
        "https://example.com",
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('bad<>:"/\\|?*name.mp4', "bad_name.mp4"),
        ("CON.txt", "_CON.txt"),
        ("   ", "untitled"),
    ],
)
def test_sanitize_filename_is_portable(source: str, expected: str) -> None:
    assert sanitize_filename(source) == expected


def test_sanitize_relative_path_preserves_safe_hierarchy() -> None:
    assert sanitize_relative_path("Creator/Video: title.mp4") == Path("Creator", "Video_ title.mp4")


@pytest.mark.parametrize("value", ["../escape.mp4", "/absolute.mp4", "C:/absolute.mp4"])
def test_output_paths_reject_escape_attempts(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError):
        safe_output_path(tmp_path, value)


def test_output_template_rejects_traversal() -> None:
    assert validate_output_template("%(uploader)s/%(title)s.%(ext)s")
    with pytest.raises(ValueError):
        validate_output_template("../%(title)s.%(ext)s")


def test_unique_path_uses_deterministic_suffix(tmp_path: Path) -> None:
    original = tmp_path / "video.mp4"
    original.touch()
    (tmp_path / "video (1).mp4").touch()
    assert unique_path(original) == tmp_path / "video (2).mp4"
