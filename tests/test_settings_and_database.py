from __future__ import annotations

from pathlib import Path

import pytest

from mediaforge.core.config import Settings, SettingsStore
from mediaforge.core.errors import SettingsError
from mediaforge.database.database import Database
from mediaforge.downloader.jobs import DownloadJob
from mediaforge.downloader.models import DownloadOptions, DownloadRequest
from mediaforge.downloader.queue import DownloadQueue


def test_settings_store_round_trip_and_unknown_field_preservation(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "config" / "settings.json")
    settings = Settings.from_dict(
        {
            "theme": "dark",
            "download_directory": str(tmp_path),
            "future_option": {"enabled": True},
        }
    )
    store.save(settings)
    loaded = store.load()
    assert loaded.theme == "dark"
    assert loaded.to_dict()["future_option"] == {"enabled": True}


def test_settings_reject_invalid_choices(tmp_path: Path) -> None:
    with pytest.raises(SettingsError):
        Settings(theme="neon", download_directory=str(tmp_path))


def test_legacy_desktop_settings_are_migrated_without_data_loss(tmp_path: Path) -> None:
    settings = Settings.from_dict(
        {
            "theme": "system",
            "download_dir": str(tmp_path / "MediaForge"),
            "quality_preset": "best",
            "container": "mp4",
            "max_retries": 3,
            "retry_delay": 5.0,
            "show_notifications": True,
            "first_run_completed": False,
            "filename_template": "Title",
            "overwrite_existing": False,
            "skip_downloaded": True,
            "preferred_video_codec": "",
            "prefer_hdr": False,
            "audio_format": "mp3",
            "audio_bitrate": "192",
            "subtitle_languages": "en, km",
            "auto_captions": False,
            "proxy": "",
            "http_timeout": 30,
            "use_aria2": False,
            "cookies_browser": "",
            "cookies_file_path": "",
            "custom_ytdlp_args": "--no-mtime\n--write-info-json",
            "temp_dir": "",
            "debug_mode": False,
        }
    )

    assert settings.download_directory == str(tmp_path / "MediaForge")
    assert settings.default_container == "mp4"
    assert settings.subtitle_languages == ("en", "km")
    assert settings.extra_ytdlp_args == ("--no-mtime", "--write-info-json")
    assert settings.audio_bitrate == 192
    assert settings.filename_template == "%(title)s.%(ext)s"
    assert settings.proxy_url is None
    # Legacy "system" theme must be migrated to a valid concrete theme
    assert settings.theme == "light"


def test_database_persists_domain_job_snapshot_for_recovery(tmp_path: Path) -> None:
    database = Database(tmp_path / "mediaforge.sqlite3")
    assert database.initialize() > 0
    request = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(output_directory=tmp_path / "downloads"),
        display_title="Example",
    )
    queue = DownloadQueue()
    job = queue.add(request)
    stored = database.upsert_job(job.to_dict())

    assert stored["state"] == "queued"
    assert stored["destination_path"] == str(tmp_path / "downloads")
    restored = DownloadJob.from_dict(stored)
    assert restored.job_id == job.job_id
    assert restored.request.url == request.url
    assert database.list_recoverable_jobs()[0]["job_id"] == str(job.job_id)
    database.close()


def test_history_record_deletion_never_deletes_media(tmp_path: Path) -> None:
    media = tmp_path / "downloaded.mp4"
    media.write_bytes(b"media")
    database = Database(tmp_path / "history.sqlite3")
    database.initialize()
    record = database.add_history(
        {
            "title": "Downloaded item",
            "source_url": "https://example.com/video",
            "output_path": str(media),
            "status": "completed",
            "size_bytes": media.stat().st_size,
        }
    )
    assert database.delete_history(record["id"])
    assert media.read_bytes() == b"media"
    database.close()


def test_archive_and_saved_sources_round_trip(tmp_path: Path) -> None:
    database = Database(tmp_path / "records.sqlite3")
    database.initialize()
    assert database.add("example", "video-1", source_url="https://example.com/1")
    assert not database.add("example", "video-1")
    assert database.contains("EXAMPLE", "video-1")

    source = database.save_source({"name": "Creator", "source_url": "https://example.com/channel"})
    assert database.get_source(source["id"])["name"] == "Creator"  # type: ignore[index]
    assert database.list_sources()[0]["source_url"] == "https://example.com/channel"
    database.close()
