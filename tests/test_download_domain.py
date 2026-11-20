from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from mediaforge.downloader.analyzer import metadata_from_info
from mediaforge.downloader.jobs import DownloadJob, InvalidStateTransition
from mediaforge.downloader.models import (
    DownloadOptions,
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    JobState,
    MediaEntry,
    MediaType,
    ResultStatus,
    utc_now,
)
from mediaforge.downloader.options import (
    ExponentialBackoff,
    YtdlpOptionBuilder,
    detect_javascript_runtime,
    validate_proxy_url,
)
from mediaforge.downloader.progress import ProgressEvent, event_from_progress_hook
from mediaforge.downloader.queue import DownloadQueue


def _request(tmp_path: Path) -> DownloadRequest:
    return DownloadRequest(
        "https://example.com/video",
        DownloadOptions(output_directory=tmp_path),
    )


def test_queue_claim_progress_and_completion(tmp_path: Path) -> None:
    queue = DownloadQueue()
    job = queue.add(_request(tmp_path))
    assert job.state is JobState.QUEUED
    assert queue.claim_next(timeout=0) is job
    event = ProgressEvent(
        request_id=job.request.request_id,
        stage=DownloadStage.DOWNLOADING_VIDEO,
        downloaded_bytes=50,
        total_bytes=100,
        percent=50,
    )
    job.apply_progress(event)
    started = utc_now()
    result = DownloadResult(
        request_id=job.request.request_id,
        source_url=job.request.url,
        status=ResultStatus.COMPLETED,
        started_at=started,
        finished_at=started + timedelta(seconds=1),
        bytes_downloaded=100,
    )
    queue.finish(job.job_id, result)
    assert job.state is JobState.COMPLETED
    assert job.latest_progress is event


def test_analyzed_metadata_is_attached_before_queue_publish(tmp_path: Path) -> None:
    snapshots: list[dict[str, object]] = []
    queue = DownloadQueue(snapshot_callback=lambda snapshot: snapshots.append(dict(snapshot)))
    metadata = metadata_from_info(
        {
            "id": "video-1",
            "title": "Analyzed video",
            "extractor": "Example",
            "webpage_url": "https://example.com/video",
        },
        "https://example.com/video",
    )
    job = DownloadJob(_request(tmp_path))

    job.attach_metadata(metadata)
    queue.add(job)

    assert queue.claim_next(timeout=0) is job
    assert job.metadata is metadata
    assert snapshots[0]["metadata_summary"] == {
        "media_id": "video-1",
        "title": "Analyzed video",
        "extractor": "Example",
        "media_type": "video",
        "uploader": None,
    }
    with pytest.raises(InvalidStateTransition):
        job.attach_metadata(metadata)


def test_queue_pause_resume_and_cancel(tmp_path: Path) -> None:
    queue = DownloadQueue()
    job = queue.add(_request(tmp_path))
    queue.pause(job.job_id)
    assert job.state is JobState.PAUSED
    queue.resume(job.job_id)
    assert job.state is JobState.QUEUED
    queue.cancel(job.job_id)
    assert job.state is JobState.CANCELLED
    with pytest.raises(InvalidStateTransition):
        queue.pause(job.job_id)


def test_collection_items_and_item_progress_survive_snapshot(tmp_path: Path) -> None:
    request = _request(tmp_path)
    entries = (
        MediaEntry("one", "First", "https://example.com/one", index=1),
        MediaEntry("two", "Second", "https://example.com/two", index=2),
    )
    job = DownloadJob(request)
    job.set_collection_items(entries)
    queue = DownloadQueue()
    queue.add(job)
    assert queue.claim_next(timeout=0) is job
    progress = ProgressEvent(
        request_id=request.request_id,
        stage=DownloadStage.DOWNLOADING_VIDEO,
        downloaded_bytes=50,
        total_bytes=100,
        percent=50,
        item_id="one",
        item_title="First",
        item_url="https://example.com/one",
        item_index=1,
        item_count=2,
    )
    job.apply_progress(progress)

    restored = DownloadJob.from_dict(job.to_dict())

    assert [item.media_id for item in restored.collection_items] == ["one", "two"]
    assert restored.item_progress["one"].percent == 50
    assert restored.item_progress["one"].item_count == 2


def test_progress_hook_captures_collection_item_identity() -> None:
    request = DownloadRequest(
        "https://example.com/collection",
        DownloadOptions(output_directory=Path("downloads")),
    )
    event = event_from_progress_hook(
        request.request_id,
        {
            "status": "downloading",
            "downloaded_bytes": 25,
            "total_bytes": 100,
            "info_dict": {
                "id": "item-7",
                "title": "Seventh item",
                "webpage_url": "https://example.com/7",
                "playlist_index": 7,
                "playlist_count": 100,
            },
        },
        request.options.mode,
    )

    assert event.item_id == "item-7"
    assert event.item_title == "Seventh item"
    assert event.item_index == 7
    assert event.item_count == 100
    assert ProgressEvent.from_dict(event.to_dict()) == event


def test_finishing_one_collection_item_keeps_parent_downloading(tmp_path: Path) -> None:
    request = _request(tmp_path)
    job = DownloadJob(request)
    queue = DownloadQueue()
    queue.add(job)
    assert queue.claim_next(timeout=0) is job

    job.apply_progress(
        ProgressEvent(
            request_id=request.request_id,
            stage=DownloadStage.FINALIZING,
            item_id="one",
            item_title="First",
            item_index=1,
            item_count=2,
        )
    )

    assert job.state is JobState.DOWNLOADING


def test_collection_can_pause_during_item_post_processing(tmp_path: Path) -> None:
    request = _request(tmp_path)
    job = DownloadJob(request)
    job.set_collection_items(
        (
            MediaEntry("one", "First", "https://example.com/one", index=1),
            MediaEntry("two", "Second", "https://example.com/two", index=2),
        )
    )
    queue = DownloadQueue()
    queue.add(job)
    assert queue.claim_next(timeout=0) is job

    job.apply_progress(
        ProgressEvent(
            request_id=request.request_id,
            stage=DownloadStage.MERGING,
            item_id="one",
            item_title="First",
            item_index=1,
            item_count=2,
        )
    )
    assert job.state is JobState.DOWNLOADING

    queue.pause(job.job_id)
    assert job.state is JobState.PAUSED
    queue.resume(job.job_id)
    assert job.state is JobState.QUEUED


def test_single_download_can_pause_during_post_processing(tmp_path: Path) -> None:
    request = _request(tmp_path)
    queue = DownloadQueue()
    job = queue.add(request)
    assert queue.claim_next(timeout=0) is job
    job.apply_progress(ProgressEvent(request.request_id, DownloadStage.MERGING))
    assert job.state is JobState.POST_PROCESSING

    queue.pause(job.job_id)

    assert job.state is JobState.PAUSED


def test_download_option_builder_is_typed_and_side_effect_free(tmp_path: Path) -> None:
    request = _request(tmp_path)
    options = YtdlpOptionBuilder.for_download(request)
    assert options["paths"]["home"] == str(tmp_path.resolve())
    assert options["format"]
    assert options["continuedl"] is True
    assert options["overwrites"] is False


def test_download_option_builder_scopes_aria2_to_direct_transfers(tmp_path: Path) -> None:
    request = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(output_directory=tmp_path, external_downloader="aria2c.exe"),
    )

    options = YtdlpOptionBuilder.for_download(request)

    assert options["external_downloader"] == {
        "http": "aria2c.exe",
        "https": "aria2c.exe",
        "ftp": "aria2c.exe",
        "ftps": "aria2c.exe",
    }
    assert options["external_downloader_args"]["aria2c"] == [
        "--max-connection-per-server=16",
        "--split=16",
        "--min-split-size=1M",
        "--max-tries=5",
        "--retry-wait=1",
        "--connect-timeout=10",
        "--timeout=20",
        "--file-allocation=none",
        "--conditional-get=true",
        "--allow-overwrite=true",
        "--console-log-level=warn",
        "--summary-interval=1",
        "--download-result=hide",
    ]
    assert DownloadRequest.from_dict(request.to_dict()).options.external_downloader == "aria2c.exe"


def test_option_builder_enables_an_installed_node_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    node = tmp_path / "node.exe"
    node.write_bytes(b"")

    def find_executable(candidate: str) -> str | None:
        return str(node) if candidate in {"node", "node.exe"} else None

    monkeypatch.setattr("mediaforge.downloader.options.shutil.which", find_executable)

    assert detect_javascript_runtime() == ("node", str(node.resolve()))
    assert YtdlpOptionBuilder.for_analysis()["js_runtimes"] == {
        "node": {"path": str(node.resolve())}
    }


def test_proxy_validation_and_backoff() -> None:
    assert validate_proxy_url("socks5://localhost:1080") == "socks5://localhost:1080"
    with pytest.raises(ValueError):
        validate_proxy_url("file:///tmp/socket")
    backoff = ExponentialBackoff(2, 10)
    assert [backoff(attempt) for attempt in range(1, 6)] == [2.0, 4.0, 8.0, 10.0, 10.0]


def test_metadata_conversion_handles_collection_and_formats() -> None:
    metadata = metadata_from_info(
        {
            "id": "playlist-1",
            "title": "Collection",
            "extractor": "Example",
            "_type": "playlist",
            "webpage_url": "https://example.com/list",
            "entries": [
                {
                    "id": "item-1",
                    "title": "First",
                    "url": "https://example.com/1",
                    "duration": 61,
                }
            ],
            "formats": [
                {
                    "format_id": "720p",
                    "ext": "mp4",
                    "height": 720,
                    "vcodec": "h264",
                    "acodec": "aac",
                    "filesize": 1024,
                }
            ],
        },
        "https://example.com/list",
    )
    assert metadata.title == "Collection"
    assert metadata.entries[0].title == "First"
    assert metadata.formats[0].height == 720


def test_metadata_conversion_keeps_url_only_wetv_episodes() -> None:
    metadata = metadata_from_info(
        {
            "id": "series-1",
            "title": "Example series",
            "extractor_key": "WeTvSeries",
            "_type": "playlist",
            "webpage_url": "https://wetv.vip/en/play/series-1",
            "entries": [
                {
                    "_type": "url",
                    "ie_key": "WeTvEpisode",
                    "url": "https://wetv.vip/play/series-1/episode-id-1",
                },
                {
                    "_type": "url",
                    "ie_key": "WeTvEpisode",
                    "url": "https://wetv.vip/play/series-1/episode-id-2",
                },
            ],
        },
        "https://wetv.vip/en/play/series-1",
    )

    assert metadata.playlist_count == 2
    assert [entry.media_id for entry in metadata.entries] == ["episode-id-1", "episode-id-2"]
    assert [entry.title for entry in metadata.entries] == ["Episode 1", "Episode 2"]
    assert all(entry.media_type is MediaType.VIDEO for entry in metadata.entries)
