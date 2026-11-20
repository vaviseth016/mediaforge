from __future__ import annotations

from pathlib import Path
from typing import Any

from mediaforge.downloader.archive import InMemoryDownloadArchive
from mediaforge.downloader.engine import YtdlpDownloadEngine
from mediaforge.downloader.models import (
    DownloadMode,
    DownloadOptions,
    DownloadRequest,
    OverwritePolicy,
    QualityPreset,
    ResultStatus,
)
from mediaforge.downloader.progress import ProgressEvent


class _PartialFailureYdl:
    def __init__(self, options: dict[str, Any], output_directory: Path) -> None:
        self.options = options
        self.output_directory = output_directory

    def __enter__(self) -> _PartialFailureYdl:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def extract_info(self, _url: str, *, download: bool) -> dict[str, object]:
        assert download is True
        info = {
            "id": "video-1",
            "title": "Partial video",
            "extractor": "youtube",
            "extractor_key": "Youtube",
            "webpage_url": "https://example.com/video",
        }
        temporary = self.output_directory / "partial.webm.part"
        for hook in self.options["progress_hooks"]:
            hook(
                {
                    "status": "finished",
                    "filename": str(temporary),
                    "downloaded_bytes": 4096,
                    "total_bytes": 4096,
                    "info_dict": info,
                }
            )
        self.options["logger"].error("ERROR: unable to download video data: HTTP Error 403")
        return info


def test_partial_download_without_final_file_fails_and_is_not_archived(tmp_path: Path) -> None:
    archive = InMemoryDownloadArchive()

    def factory(options: dict[str, Any]) -> _PartialFailureYdl:
        return _PartialFailureYdl(options, tmp_path)

    engine = YtdlpDownloadEngine(archive=archive, ydl_factory=factory)
    request = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(output_directory=tmp_path),
    )

    result = engine.download(request)

    assert result.status is ResultStatus.FAILED
    assert result.error is not None
    assert "usable output file" in result.error.message
    assert not archive.contains("youtube", "video-1")


class _CollectionYdl:
    def __init__(self, options: dict[str, Any], output_directory: Path) -> None:
        self.options = options
        self.output_directory = output_directory

    def __enter__(self) -> _CollectionYdl:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def extract_info(self, _url: str, *, download: bool) -> dict[str, object]:
        assert download is True
        entries: list[dict[str, object]] = []
        streams = (("one", "First", (100, 20)), ("two", "Second", (200,)))
        for index, (item_id, title, sizes) in enumerate(streams, 1):
            info: dict[str, object] = {
                "id": item_id,
                "title": title,
                "extractor": "example",
                "extractor_key": "Example",
                "webpage_url": f"https://example.com/{item_id}",
                "playlist_index": index,
                "playlist_count": len(streams),
            }
            entries.append(info)
            for stream_index, size in enumerate(sizes, 1):
                temporary = self.output_directory / f"{item_id}-{stream_index}.part"
                for hook in self.options["progress_hooks"]:
                    hook(
                        {
                            "status": "finished",
                            "filename": str(temporary),
                            "downloaded_bytes": size,
                            "total_bytes": size,
                            "info_dict": info,
                        }
                    )
            final_path = self.output_directory / f"{item_id}.mp4"
            final_path.write_bytes(b"x" * sum(sizes))
            for hook in self.options["post_hooks"]:
                hook(str(final_path))
        return {
            "id": "collection",
            "title": "Collection",
            "extractor": "example",
            "_type": "playlist",
            "entries": entries,
        }


def test_collection_progress_aggregates_streams_per_item(tmp_path: Path) -> None:
    events: list[ProgressEvent] = []

    def factory(options: dict[str, Any]) -> _CollectionYdl:
        return _CollectionYdl(options, tmp_path)

    request = DownloadRequest(
        "https://example.com/collection",
        DownloadOptions(output_directory=tmp_path),
    )
    result = YtdlpDownloadEngine(ydl_factory=factory).download(
        request, progress_callback=events.append
    )

    first_events = [event for event in events if event.item_id == "one"]
    assert result.status is ResultStatus.COMPLETED
    assert result.bytes_downloaded == 320
    assert max(event.downloaded_bytes for event in first_events) == 120
    assert max(event.best_total_bytes or 0 for event in first_events) == 120
    assert all(event.item_count == 2 for event in first_events)


class _AriaFallbackYdl:
    def __init__(
        self,
        options: dict[str, Any],
        output_directory: Path,
        attempts: list[dict[str, Any]],
    ) -> None:
        self.options = options
        self.output_directory = output_directory
        self.attempts = attempts

    def __enter__(self) -> _AriaFallbackYdl:
        self.attempts.append(self.options)
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def extract_info(self, _url: str, *, download: bool) -> dict[str, object]:
        assert download is True
        if "external_downloader" in self.options:
            # Collection downloads can absorb this error when ignoreerrors is on.
            self.options["logger"].error("ERROR: aria2c exited with code 1")
            return {
                "id": "collection",
                "title": "Collection",
                "extractor": "example",
                "_type": "playlist",
                "entries": [],
            }

        final_path = self.output_directory / "resumed.mp4"
        final_path.write_bytes(b"resumed")
        for hook in self.options["post_hooks"]:
            hook(str(final_path))
        return {
            "id": "resumed",
            "title": "Resumed download",
            "extractor": "example",
            "extractor_key": "Example",
            "filepath": str(final_path),
        }


def test_aria2_failure_retries_with_native_downloader(tmp_path: Path) -> None:
    attempts: list[dict[str, Any]] = []

    def factory(options: dict[str, Any]) -> _AriaFallbackYdl:
        return _AriaFallbackYdl(options, tmp_path, attempts)

    request = DownloadRequest(
        "https://example.com/collection",
        DownloadOptions(output_directory=tmp_path, external_downloader="aria2c.exe"),
    )
    result = YtdlpDownloadEngine(ydl_factory=factory).download(request)

    assert result.status is ResultStatus.COMPLETED
    assert len(attempts) == 2
    assert "external_downloader" in attempts[0]
    assert "external_downloader" not in attempts[1]
    assert any("resuming automatically" in warning for warning in result.warnings)


def test_display_title_with_quality_and_collision_renaming(tmp_path: Path) -> None:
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
            for hook in self.options["post_hooks"]:
                hook(str(out_file))
            return {
                "id": "vid1",
                "title": "My Video",
                "extractor": "youtube",
                "filepath": str(out_file),
            }

    engine = YtdlpDownloadEngine(ydl_factory=lambda opts: _MockYdl(opts))

    # 1. Download 720p: should format as "My Video [720p].%(ext)s"
    req_720 = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(
            output_directory=tmp_path,
            allow_playlist=False,
            quality=QualityPreset.HD_720P,
            overwrite_policy=OverwritePolicy.RENAME,
        ),
        display_title="My Video",
    )
    res_720 = engine.download(req_720)
    assert res_720.status is ResultStatus.COMPLETED
    assert captured_options[-1]["outtmpl"]["default"] == "My Video [720p].%(ext)s"
    assert (tmp_path / "My Video [720p].mp4").exists()

    # 2. Download 360p: should format as "My Video [360p].%(ext)s" - NO collision with 720p!
    req_360 = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(
            output_directory=tmp_path,
            allow_playlist=False,
            quality=QualityPreset.LOW_360P,
            overwrite_policy=OverwritePolicy.RENAME,
        ),
        display_title="My Video",
    )
    res_360 = engine.download(req_360)
    assert res_360.status is ResultStatus.COMPLETED
    assert captured_options[-1]["outtmpl"]["default"] == "My Video [360p].%(ext)s"
    assert (tmp_path / "My Video [360p].mp4").exists()

    # 3. Download 720p AGAIN: should detect collision with existing 720p and rename to (1)
    req_720_again = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(
            output_directory=tmp_path,
            allow_playlist=False,
            quality=QualityPreset.HD_720P,
            overwrite_policy=OverwritePolicy.RENAME,
        ),
        display_title="My Video",
    )
    res_720_again = engine.download(req_720_again)
    assert res_720_again.status is ResultStatus.COMPLETED
    assert captured_options[-1]["outtmpl"]["default"] == "My Video [720p] (1).%(ext)s"
    assert (tmp_path / "My Video [720p] (1).mp4").exists()

