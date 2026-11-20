"""Tests for KissKH integration in MediaForge Downloader."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from mediaforge.downloader.analyzer import YtdlpAnalyzer
from mediaforge.downloader.kisskh import (
    KissKHResolver,
    is_kisskh_url,
    parse_kisskh_url,
)
from mediaforge.downloader.models import MediaType


def test_is_kisskh_url() -> None:
    assert is_kisskh_url("https://kisskh.co/Drama/Against-The-Current?id=10903")
    assert is_kisskh_url("https://kisskh.do/Drama/Against-The-Current?id=10903")
    assert is_kisskh_url("https://kisskh.is/Drama/Against-The-Current/Episode-1?id=10903&ep=223821")
    assert is_kisskh_url("https://kisskh.me/Drama/Test?id=123")
    assert is_kisskh_url("https://www.kisskh.nl/Drama/Test?id=456")

    assert not is_kisskh_url("https://youtube.com/watch?v=12345")
    assert not is_kisskh_url("https://javleak.com/test")
    assert not is_kisskh_url("https://example.com/kisskh/fake")


def test_parse_kisskh_url() -> None:
    domain, drama_id, ep_id, slug, ep_num = parse_kisskh_url(
        "https://kisskh.do/Drama/Against-The-Current?id=10903"
    )
    assert domain == "kisskh.do"
    assert drama_id == 10903
    assert ep_id is None
    assert slug == "Against-The-Current"
    assert ep_num is None

    domain, drama_id, ep_id, slug, ep_num = parse_kisskh_url(
        "https://kisskh.co/Drama/Against-The-Current/Episode-5?id=10903&ep=223825"
    )
    assert domain == "kisskh.co"
    assert drama_id == 10903
    assert ep_id == 223825
    assert slug == "Against-The-Current"
    assert ep_num == 5


def test_kisskh_signer_keys_generation() -> None:
    # Test our bundled JS signer generates valid streamKey and subKey
    keys = KissKHResolver.generate_kkeys(episode_id=223821)
    assert "streamKey" in keys
    assert "subKey" in keys
    assert len(keys["streamKey"]) > 20
    assert len(keys["subKey"]) > 20


def test_kisskh_get_drama_metadata_mocked() -> None:
    mock_payload = {
        "id": 10903,
        "title": "Against The Current",
        "description": "A thrilling series",
        "thumbnail": "https://img.kisskh.co/poster.jpg",
        "episodes": [
            {"id": 101, "number": 1.0, "sub": 5},
            {"id": 102, "number": 2.0, "sub": 5},
            {"id": 103, "number": 3.0, "sub": 5},
        ],
    }

    with patch.object(KissKHResolver, "_make_api_request", return_value=mock_payload):
        meta = KissKHResolver.get_drama_metadata(
            drama_id=10903, domain="kisskh.co", original_url="https://kisskh.co/Drama/Against-The-Current?id=10903"
        )
        assert meta.title == "Against The Current"
        assert meta.media_type is MediaType.PLAYLIST
        assert meta.extractor == "kisskh"
        assert len(meta.entries) == 3
        assert meta.entries[0].title == "Against The Current - Episode 1"
        assert meta.entries[0].media_id == "101"
        assert "ep=101" in meta.entries[0].url
        assert meta.best_thumbnail_url == "https://img.kisskh.co/poster.jpg"


def test_ytdlp_analyzer_routes_kisskh_series() -> None:
    mock_payload = {
        "id": 9999,
        "title": "Sample Drama",
        "description": "Drama synopsis",
        "thumbnail": "https://img.kisskh.co/sample.jpg",
        "episodes": [
            {"id": 201, "number": 1.0},
            {"id": 202, "number": 2.0},
        ],
    }

    with patch.object(KissKHResolver, "_make_api_request", return_value=mock_payload):
        analyzer = YtdlpAnalyzer()
        meta = analyzer.analyze("https://kisskh.co/Drama/Sample-Drama?id=9999")
        assert meta.title == "Sample Drama"
        assert meta.extractor == "kisskh"
        assert len(meta.entries) == 2
        assert meta.entries[1].title == "Sample Drama - Episode 2"
