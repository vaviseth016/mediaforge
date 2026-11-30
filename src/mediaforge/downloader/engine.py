"""Production yt-dlp download adapter with cancellation and normalized hooks."""

from __future__ import annotations

import asyncio
import glob
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from .analyzer import metadata_from_info
from .archive import ArchiveStore, archive_key
from .errors import (
    DownloadCancelled,
    DownloaderError,
    ErrorCategory,
    ErrorDetails,
    categorize_exception,
    redact_sensitive_text,
)
from .models import (
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    OverwritePolicy,
    QualityPreset,
    ResultStatus,
    VideoContainer,
    utc_now,
)
from .options import YtdlpOptionBuilder
from .paths import sanitize_filename
from .progress import (
    CancellationToken,
    ProgressCallback,
    ProgressEvent,
    _safe_emit,
    event_from_postprocessor_hook,
    event_from_progress_hook,
)
from .verification import ensure_windows_compatible_audio, verify_output_files
from .kisskh import KissKHResolver, is_kisskh_url, parse_kisskh_url
from .flickreels import FlickreelsResolver, is_flickreels_url, parse_flickreels_url
from .direct_downloader import DirectFileDownloader, is_direct_file_candidate
from .cloud_resolvers import CloudStorageResolver, is_cloud_file_url
from .site_headers import apply_site_headers, register_dynamic_headers
from .torrent_downloader import TorrentDownloader, is_torrent_candidate
from .unwrapper import is_candidate_webpage_for_unwrapping, unwrap_embedded_media
from .urls import expand_short_url, is_short_redirect_url

YdlFactory = Callable[[dict[str, Any]], AbstractContextManager[Any]]


@runtime_checkable
class DownloaderEngine(Protocol):
    def download(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult: ...

    async def download_async(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult: ...


class YtdlpDownloadEngine:
    """Real downloader using yt-dlp's Python API.

    ``download`` is blocking by design and belongs on a worker thread.  Callers using
    asyncio can use ``download_async``. Cancellation is cooperative at extractor,
    fragment, progress, and post-processing hook boundaries.
    """

    def __init__(
        self,
        *,
        archive: ArchiveStore | None = None,
        ydl_factory: YdlFactory | None = None,
        logger: logging.Logger | None = None,
        raise_on_error: bool = False,
        verify_with_ffprobe: bool = False,
    ) -> None:
        self._archive = archive
        self._ydl_factory = ydl_factory
        self._logger = logger or logging.getLogger(__name__)
        self._raise_on_error = raise_on_error
        self._verify_with_ffprobe = verify_with_ffprobe

    def download(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        token = cancellation_token or CancellationToken()
        started_at = utc_now()
        downloaded_by_file: dict[str, int] = {}
        downloaded_by_item: dict[str, dict[str, int]] = {}
        totals_by_item: dict[str, dict[str, int]] = {}
        final_paths: set[Path] = set()
        skipped_archive_keys: set[str] = set()
        downloaded_identities: set[tuple[str, str]] = set()
        runtime_logger = _SanitizedYtdlpLogger(self._logger)
        transfer_engine = "aria2c" if request.options.external_downloader else "yt-dlp"
        transfer_protocol: str | None = None
        connection_count = 16 if request.options.external_downloader else 1

        def emit(event: ProgressEvent) -> None:
            if event.transfer_engine is None:
                event = replace(
                    event,
                    transfer_engine=transfer_engine,
                    transfer_protocol=transfer_protocol,
                    connection_count=connection_count,
                )
            _safe_emit(progress_callback, event, self._logger)

        def with_item_totals(event: ProgressEvent, filename: str = "") -> ProgressEvent:
            if not event.item_id:
                return event
            item_downloads = downloaded_by_item.setdefault(event.item_id, {})
            item_totals = totals_by_item.setdefault(event.item_id, {})
            if filename:
                item_downloads[filename] = max(
                    item_downloads.get(filename, 0), event.downloaded_bytes
                )
                if event.best_total_bytes is not None:
                    item_totals[filename] = max(
                        item_totals.get(filename, 0), event.best_total_bytes
                    )
            downloaded = sum(item_downloads.values())
            total = sum(item_totals.values()) or None
            percent = min(100.0, downloaded * 100.0 / total) if total else event.percent
            return replace(
                event,
                downloaded_bytes=downloaded,
                total_bytes=total,
                total_bytes_estimate=None,
                percent=percent,
            )

        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.ANALYZING,
                message="Preparing download",
            )
        )

        try:
            token.raise_if_cancelled()
            _prepare_output_directory(request.options.output_directory)
            parameters = YtdlpOptionBuilder.for_download(request)
            parameters["logger"] = runtime_logger

            def progress_hook(data: Mapping[str, object]) -> None:
                nonlocal transfer_engine, transfer_protocol, connection_count
                token.raise_if_cancelled()
                event = event_from_progress_hook(request.request_id, data, request.options.mode)
                transfer_protocol = event.transfer_protocol or transfer_protocol
                transfer_engine, connection_count = _transfer_runtime_details(
                    transfer_protocol,
                    external_downloader=bool(request.options.external_downloader),
                    concurrent_fragments=request.options.concurrent_fragments,
                )
                filename = str(data.get("filename") or data.get("tmpfilename") or "")
                if filename:
                    downloaded_by_file[filename] = max(
                        downloaded_by_file.get(filename, 0), event.downloaded_bytes
                    )
                event = with_item_totals(event, filename)
                if str(data.get("status") or "").casefold() == "finished":
                    identity = _archive_identity(data.get("info_dict"))
                    if identity is not None:
                        downloaded_identities.add(identity)
                emit(event)

            def postprocessor_hook(data: Mapping[str, object]) -> None:
                token.raise_if_cancelled()
                emit(with_item_totals(event_from_postprocessor_hook(request.request_id, data)))

            def post_hook(filename: str) -> None:
                token.raise_if_cancelled()
                path = _safe_result_path(filename, request.options.output_directory)
                if path is not None:
                    final_paths.add(path)

            def match_filter(
                info_dict: Mapping[str, Any], *, incomplete: bool = False
            ) -> str | None:
                del incomplete
                token.raise_if_cancelled()
                if (
                    self._archive is None
                    or not request.options.skip_previously_downloaded
                    or _is_collection(info_dict)
                ):
                    return None
                identity = _archive_identity(info_dict)
                if identity is None:
                    return None
                try:
                    already_downloaded = self._archive.contains(*identity)
                except Exception as exc:
                    self._logger.warning(
                        "Archive lookup failed; continuing download: %s",
                        redact_sensitive_text(exc),
                    )
                    return None
                if already_downloaded:
                    skipped_archive_keys.add(archive_key(*identity))
                    skipped = event_from_progress_hook(
                        request.request_id,
                        {"status": "finished", "info_dict": info_dict},
                        request.options.mode,
                    )
                    emit(
                        replace(
                            skipped,
                            stage=DownloadStage.COMPLETED,
                            percent=100.0,
                            message="Already downloaded",
                        )
                    )
                    return "Previously downloaded (MediaForge archive)"
                return None

            parameters["progress_hooks"] = [progress_hook]
            parameters["postprocessor_hooks"] = [postprocessor_hook]
            parameters["post_hooks"] = [post_hook]
            parameters["match_filter"] = match_filter

            factory = self._ydl_factory or _default_ydl_factory()

            target_url = request.url
            if is_short_redirect_url(target_url):
                target_url = expand_short_url(target_url)

            if is_torrent_candidate(target_url):
                torrent_req = (
                    replace(request, url=target_url) if target_url != request.url else request
                )
                result = TorrentDownloader(logger_instance=self._logger).download(
                    torrent_req,
                    progress_callback=progress_callback,
                    cancellation_token=cancellation_token,
                )
                return replace(result, source_url=request.url)

            if is_cloud_file_url(target_url):
                resolved_cloud = CloudStorageResolver.resolve(target_url)
                if resolved_cloud is not None:
                    register_dynamic_headers(
                        resolved_cloud.direct_url,
                        resolved_cloud.headers,
                        page_url=resolved_cloud.original_url,
                    )
                    cloud_request = replace(
                        request,
                        url=resolved_cloud.direct_url,
                        display_title=request.display_title or resolved_cloud.filename,
                    )
                    result = DirectFileDownloader(logger_instance=self._logger).download(
                        cloud_request,
                        progress_callback=progress_callback,
                        cancellation_token=cancellation_token,
                    )
                    return replace(result, source_url=request.url)

            if is_direct_file_candidate(target_url):
                direct_req = (
                    replace(request, url=target_url) if target_url != request.url else request
                )
                result = DirectFileDownloader(logger_instance=self._logger).download(
                    direct_req,
                    progress_callback=progress_callback,
                    cancellation_token=cancellation_token,
                )
                return replace(result, source_url=request.url)

            if is_kisskh_url(target_url):
                domain, drama_id, episode_id, slug, ep_num = parse_kisskh_url(target_url)
                if episode_id:
                    emit(
                        ProgressEvent(
                            request_id=request.request_id,
                            stage=DownloadStage.ANALYZING,
                            message="Resolving KissKH video stream…",
                        )
                    )
                    stream_url, subs = KissKHResolver.resolve_episode(
                        episode_id,
                        drama_id=drama_id,
                        drama_title=request.display_title or (slug.replace("-", " ") if slug else "Drama"),
                        episode_num=ep_num or 1,
                        domain=domain,
                    )
                    target_url = stream_url
            elif is_flickreels_url(target_url):
                domain, playlet_id, ep_num, slug = parse_flickreels_url(target_url)
                if playlet_id and ep_num:
                    emit(
                        ProgressEvent(
                            request_id=request.request_id,
                            stage=DownloadStage.ANALYZING,
                            message="Resolving FlickReels video stream…",
                        )
                    )
                    stream_url, extra = FlickreelsResolver.resolve_episode(
                        playlet_id,
                        ep_num,
                    )
                    target_url = stream_url

            if request.display_title and not request.options.allow_playlist:
                # Ensure output filename uses a safe, Windows-valid display title
                clean_title = sanitize_filename(
                    request.display_title, max_length=180, fallback="download"
                )
                if clean_title:
                    dest_dir = Path(parameters.get("paths", {}).get("home", request.options.output_directory))
                    base_candidate = clean_title
                    if request.options.mode is DownloadMode.AUDIO:
                        if "[audio]" not in base_candidate.lower():
                            base_candidate = f"{base_candidate} [Audio]"
                    elif request.options.quality is not QualityPreset.BEST:
                        q_tag = f"[{request.options.quality.value}]"
                        if q_tag.lower() not in base_candidate.lower():
                            base_candidate = f"{base_candidate} {q_tag}"

                    if request.options.overwrite_policy is OverwritePolicy.RENAME:
                        # Check if any common media file with this base name already exists (including active part/temp files)
                        media_extensions = ("mp4", "mkv", "webm", "m4a", "mp3", "opus", "aac", "flac")

                        def file_collides(name: str) -> bool:
                            for ext in media_extensions:
                                if (dest_dir / f"{name}.{ext}").exists():
                                    return True
                                if (dest_dir / f"{name}.{ext}.part").exists():
                                    return True
                                if (dest_dir / f"{name}.{ext}.ytdl").exists():
                                    return True
                                if (dest_dir / f"{name}.temp.{ext}").exists():
                                    return True
                            if (dest_dir / f"{name}.temp").exists():
                                return True
                            try:
                                if any(dest_dir.glob(f"{glob.escape(name)}.fdash*")):
                                    return True
                            except Exception:
                                pass
                            return False

                        if file_collides(base_candidate):
                            idx = 1
                            while file_collides(f"{base_candidate} ({idx})"):
                                idx += 1
                            base_candidate = f"{base_candidate} ({idx})"
                    escaped_base = base_candidate.replace("%", "%%")
                    if (
                        request.options.overwrite_policy is not OverwritePolicy.RENAME
                        and "instagram.com" in str(request.url).lower()
                        and "[" not in base_candidate
                    ):
                        escaped_base = f"{escaped_base} [%(id)s]"
                    parameters["outtmpl"] = {"default": f"{escaped_base}.%(ext)s"}

            def run_download(attempt_parameters: dict[str, Any]) -> Any:
                with _aria2_live_progress_context(progress_hook, token):
                    with factory(attempt_parameters) as ydl:
                        return ydl.extract_info(target_url, download=True)

            try:
                info = run_download(parameters)
            except Exception as exc:
                if _should_retry_without_aria2(parameters, runtime_logger.errors, exc):
                    token.raise_if_cancelled()
                    info = run_download(
                        _native_fallback_parameters(parameters, runtime_logger, self._logger)
                    )
                else:
                    exc_details = categorize_exception(exc)
                    if (
                        exc_details.category in (ErrorCategory.INVALID_URL, ErrorCategory.EXTRACTOR_ERROR)
                        and is_candidate_webpage_for_unwrapping(target_url)
                    ):
                        token.raise_if_cancelled()
                        emit(
                            ProgressEvent(
                                request_id=request.request_id,
                                stage=DownloadStage.ANALYZING,
                                message="Probing webpage for embedded video streams…",
                            )
                        )
                        unwrapped = unwrap_embedded_media(
                            target_url,
                            ydl_factory=factory,
                            parameters=parameters,
                            cancellation_token=token,
                            metadata_converter=metadata_from_info,
                            logger=self._logger,
                        )
                        target_url = unwrapped.source_url
                        apply_site_headers(parameters, target_url, page_url=request.url)
                        runtime_logger._errors.clear()
                        info = run_download(parameters)
                    else:
                        raise
            else:
                # With ignoreerrors enabled yt-dlp can absorb a per-item aria2
                # failure and continue a collection. Retry the request natively;
                # existing completed files are recognized and are not transferred
                # again, while the failed partial file is resumed.
                if _should_retry_without_aria2(parameters, runtime_logger.errors):
                    token.raise_if_cancelled()
                    transfer_engine = "yt-dlp"
                    connection_count = _native_connection_count(
                        transfer_protocol, request.options.concurrent_fragments
                    )
                    info = run_download(
                        _native_fallback_parameters(parameters, runtime_logger, self._logger)
                    )
            token.raise_if_cancelled()

            if not isinstance(info, Mapping):
                if skipped_archive_keys:
                    return self._successful_result(
                        request=request,
                        status=ResultStatus.SKIPPED,
                        started_at=started_at,
                        paths=(),
                        metadata=None,
                        bytes_downloaded=sum(downloaded_by_file.values()),
                        skipped_count=len(skipped_archive_keys),
                        warnings=runtime_logger.warnings,
                        emit=emit,
                    )
                details = ErrorDetails(
                    ErrorCategory.EXTRACTOR_ERROR,
                    "yt-dlp could not retrieve downloadable media from this URL.",
                    technical_details="yt-dlp returned no result",
                )
                return self._failed_result(request, started_at, details, emit)

            metadata = metadata_from_info(info, request.url)
            final_paths.update(_collect_result_paths(info, request.options.output_directory))
            if not final_paths and (
                runtime_logger.errors or downloaded_by_file or not skipped_archive_keys
            ):
                technical_details = (
                    "; ".join(runtime_logger.errors)
                    if runtime_logger.errors
                    else "yt-dlp returned without a final output file"
                )
                details = ErrorDetails(
                    ErrorCategory.EXTRACTOR_ERROR,
                    "The download did not produce a usable output file.",
                    technical_details=technical_details,
                    retryable=True,
                    suggestion="Retry the download. Updating yt-dlp or changing the format may help.",
                )
                return self._failed_result(request, started_at, details, emit)
            verified_bytes = sum(downloaded_by_file.values())
            if final_paths:
                if (
                    request.options.mode is DownloadMode.VIDEO
                    and request.options.container is not VideoContainer.WEBM
                ):
                    for candidate_path in sorted(final_paths, key=str):
                        token.raise_if_cancelled()
                        if ensure_windows_compatible_audio(
                            candidate_path,
                            ffmpeg_location=request.options.ffmpeg_location,
                        ):
                            emit(
                                ProgressEvent(
                                    request_id=request.request_id,
                                    stage=DownloadStage.POST_PROCESSING,
                                    percent=100.0,
                                    message="Ensured Windows-compatible AAC audio",
                                )
                            )
                emit(
                    ProgressEvent(
                        request_id=request.request_id,
                        stage=DownloadStage.VERIFYING,
                        percent=100.0,
                        message="Verifying downloaded media",
                    )
                )
                verification = verify_output_files(
                    final_paths,
                    output_directory=request.options.output_directory,
                    ffmpeg_location=request.options.ffmpeg_location,
                    use_ffprobe=self._verify_with_ffprobe,
                )
                final_paths = set(verification.paths)
                verified_bytes = verification.size_bytes
            archive_warnings = self._archive_completed(
                info,
                request,
                downloaded_identities,
                skipped_archive_keys,
            )
            warnings = tuple(dict.fromkeys((*runtime_logger.warnings, *archive_warnings)))
            status = (
                ResultStatus.SKIPPED
                if skipped_archive_keys and not final_paths and not downloaded_by_file
                else ResultStatus.COMPLETED
            )
            return self._successful_result(
                request=request,
                status=status,
                started_at=started_at,
                paths=tuple(sorted(final_paths, key=str)),
                metadata=metadata,
                bytes_downloaded=verified_bytes,
                skipped_count=len(skipped_archive_keys),
                warnings=warnings,
                emit=emit,
            )
        except DownloadCancelled as exc:
            return self._cancelled_result(request, started_at, exc.details, emit)
        except Exception as exc:
            if token.is_cancelled:
                details = DownloadCancelled(token.reason).details
                return self._cancelled_result(request, started_at, details, emit)
            details = categorize_exception(exc)
            return self._failed_result(request, started_at, details, emit, cause=exc)

    async def download_async(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        token = cancellation_token or CancellationToken()
        try:
            return await asyncio.to_thread(
                self.download,
                request,
                progress_callback=progress_callback,
                cancellation_token=token,
            )
        except asyncio.CancelledError:
            token.cancel("Download task cancelled")
            raise

    def _successful_result(
        self,
        *,
        request: DownloadRequest,
        status: ResultStatus,
        started_at: datetime,
        paths: Iterable[Path],
        metadata: Any,
        bytes_downloaded: int,
        skipped_count: int,
        warnings: Iterable[str],
        emit: Callable[[ProgressEvent], None],
    ) -> DownloadResult:
        finished_at = utc_now()
        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.COMPLETED,
                downloaded_bytes=bytes_downloaded,
                percent=100.0,
                message=(
                    "Already downloaded" if status is ResultStatus.SKIPPED else "Download complete"
                ),
            )
        )
        return DownloadResult(
            request_id=request.request_id,
            source_url=request.url,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            output_files=tuple(paths),
            metadata=metadata,
            bytes_downloaded=bytes_downloaded,
            skipped_count=skipped_count,
            warnings=tuple(warnings),
        )

    def _failed_result(
        self,
        request: DownloadRequest,
        started_at: datetime,
        details: ErrorDetails,
        emit: Callable[[ProgressEvent], None],
        *,
        cause: Exception | None = None,
    ) -> DownloadResult:
        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.FAILED,
                message=details.message,
            )
        )
        if self._raise_on_error:
            error = DownloaderError(
                details.category,
                details.message,
                technical_details=details.technical_details,
                retryable=details.retryable,
                suggestion=details.suggestion,
            )
            if cause is not None:
                raise error from cause
            raise error
        return DownloadResult(
            request_id=request.request_id,
            source_url=request.url,
            status=ResultStatus.FAILED,
            started_at=started_at,
            finished_at=utc_now(),
            error=details,
        )

    def _cancelled_result(
        self,
        request: DownloadRequest,
        started_at: datetime,
        details: ErrorDetails,
        emit: Callable[[ProgressEvent], None],
    ) -> DownloadResult:
        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.CANCELLED,
                message=details.message,
            )
        )
        if self._raise_on_error:
            raise DownloadCancelled(details.message)
        return DownloadResult(
            request_id=request.request_id,
            source_url=request.url,
            status=ResultStatus.CANCELLED,
            started_at=started_at,
            finished_at=utc_now(),
            error=details,
        )

    def _archive_completed(
        self,
        info: Mapping[str, Any],
        request: DownloadRequest,
        downloaded_identities: set[tuple[str, str]],
        skipped_keys: set[str],
    ) -> tuple[str, ...]:
        if self._archive is None or not request.options.skip_previously_downloaded:
            return ()
        identities = set(downloaded_identities)
        if not _is_collection(info):
            identity = _archive_identity(info)
            if identity is not None and archive_key(*identity) not in skipped_keys:
                identities.add(identity)
        warnings: list[str] = []
        for extractor, media_id in identities:
            try:
                self._archive.add(
                    extractor,
                    media_id,
                    source_url=request.url,
                    downloaded_at=utc_now(),
                )
            except Exception as exc:
                warning = "Download succeeded, but its archive record could not be saved."
                warnings.append(warning)
                self._logger.warning("%s %s", warning, redact_sensitive_text(exc))
        return tuple(warnings)


def _archive_identity(value: object) -> tuple[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    extractor = value.get("extractor_key") or value.get("extractor")
    media_id = value.get("id")
    if extractor is None or media_id is None:
        return None
    try:
        archive_key(str(extractor), str(media_id))
    except ValueError:
        return None
    return str(extractor), str(media_id)


def _is_collection(info: Mapping[str, Any]) -> bool:
    return str(info.get("_type") or "").casefold() in {"playlist", "multi_video"} or isinstance(
        info.get("entries"), (list, tuple)
    )


def _collect_result_paths(info: Mapping[str, Any], output_directory: Path) -> set[Path]:
    result: set[Path] = set()
    stack: list[Mapping[str, Any]] = [info]
    while stack:
        current = stack.pop()
        entries = current.get("entries")
        if isinstance(entries, Iterable) and not isinstance(entries, (str, bytes, Mapping)):
            stack.extend(item for item in entries if isinstance(item, Mapping))
        for key in ("filepath", "_filename"):
            path = _safe_result_path(current.get(key), output_directory)
            if path is not None and path.suffix.casefold() != ".part" and path.exists():
                result.add(path)
        requested = current.get("requested_downloads")
        if isinstance(requested, Iterable) and not isinstance(requested, (str, bytes, Mapping)):
            for item in requested:
                if isinstance(item, Mapping):
                    path = _safe_result_path(item.get("filepath"), output_directory)
                    if path is not None and path.suffix.casefold() != ".part" and path.exists():
                        result.add(path)
    return result


def _safe_result_path(value: object, output_directory: Path) -> Path | None:
    if not value:
        return None
    try:
        base = output_directory.expanduser().resolve(strict=False)
        candidate = Path(str(value)).expanduser().resolve(strict=False)
        candidate.relative_to(base)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate


def _prepare_output_directory(path: Path) -> None:
    candidate = path.expanduser().resolve(strict=False)
    if candidate.exists() and not candidate.is_dir():
        raise NotADirectoryError(candidate)
    candidate.mkdir(parents=True, exist_ok=True)
    # Opening a tiny exclusive probe catches ACL/read-only failures before yt-dlp starts.
    probe = candidate / f".mediaforge-write-test-{uuid4().hex}"
    try:
        with probe.open("x", encoding="ascii"):
            pass
    finally:
        with suppress(OSError):
            probe.unlink(missing_ok=True)


class _SanitizedYtdlpLogger:
    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._warnings: list[str] = []
        self._errors: list[str] = []

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(self._warnings)

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(self._errors)

    def debug(self, message: object) -> None:
        self._logger.debug("yt-dlp: %s", redact_sensitive_text(message))

    def info(self, message: object) -> None:
        self._logger.info("yt-dlp: %s", redact_sensitive_text(message))

    def warning(self, message: object) -> None:
        sanitized = redact_sensitive_text(message)
        self._warnings.append(sanitized)
        self._logger.warning("yt-dlp: %s", sanitized)

    def error(self, message: object) -> None:
        sanitized = redact_sensitive_text(message)
        self._errors.append(sanitized)
        self._warnings.append(sanitized)
        self._logger.error("yt-dlp: %s", sanitized)

    def discard_aria2_errors(self) -> None:
        self._errors = [item for item in self._errors if not _is_aria2_failure_text(item)]
        self._warnings = [item for item in self._warnings if not _is_aria2_failure_text(item)]


def _is_aria2_failure_text(value: object) -> bool:
    text = str(value).casefold()
    return (
        "aria2c exited with code" in text
        or "[aria2c]" in text
        or "cannot find the file specified" in text
        or "winerror 2" in text
    )


def _should_retry_without_aria2(
    parameters: Mapping[str, Any],
    errors: Iterable[str],
    exception: Exception | None = None,
) -> bool:
    if not parameters.get("external_downloader"):
        return False
    return any(_is_aria2_failure_text(item) for item in errors) or (
        exception is not None and _is_aria2_failure_text(exception)
    )


def _native_fallback_parameters(
    parameters: Mapping[str, Any],
    runtime_logger: _SanitizedYtdlpLogger,
    logger: logging.Logger,
) -> dict[str, Any]:
    fallback = dict(parameters)
    fallback.pop("external_downloader", None)
    fallback.pop("external_downloader_args", None)
    runtime_logger.discard_aria2_errors()
    message = (
        "aria2c could not finish the transfer; resuming automatically with "
        "yt-dlp's native downloader."
    )
    runtime_logger.warning(message)
    logger.info("Retrying download without aria2c")
    return fallback


def _transfer_runtime_details(
    protocol: str | None,
    *,
    external_downloader: bool,
    concurrent_fragments: int,
) -> tuple[str, int]:
    normalized = (protocol or "").casefold()
    fragmented = any(
        marker in normalized for marker in ("m3u8", "dash", "fragment", "ism", "mss")
    )
    if external_downloader and not fragmented and normalized in {"http", "https", "ftp", "ftps"}:
        return "aria2c", 16
    return "yt-dlp", concurrent_fragments if fragmented else 1


def _native_connection_count(protocol: str | None, concurrent_fragments: int) -> int:
    return _transfer_runtime_details(
        protocol,
        external_downloader=False,
        concurrent_fragments=concurrent_fragments,
    )[1]


def _default_ydl_factory() -> YdlFactory:
    try:
        import yt_dlp  # type: ignore[import-untyped]
    except ImportError as exc:
        raise DownloaderError(
            ErrorCategory.DEPENDENCY_MISSING,
            "yt-dlp is not installed. Install the project's download dependencies.",
            technical_details=exc,
        ) from exc
    factory: YdlFactory = yt_dlp.YoutubeDL
    return factory


import subprocess
import sys
import threading
import time
from contextlib import contextmanager

_ARIA2_THREAD_LOCAL = threading.local()
_ARIA2_PATCH_LOCK = threading.Lock()
_ARIA2_ORIGINAL_CALL_PROCESS: Callable[..., Any] | None = None
_ARIA2_PATCHED_CLASS: type[Any] | None = None

_ARIA2_UNIT_FACTORS: dict[str, float] = {
    "b": 1.0,
    "kib": 1024.0,
    "kb": 1000.0,
    "mib": 1024.0**2,
    "mb": 1000.0**2,
    "gib": 1024.0**3,
    "gb": 1000.0**3,
    "tib": 1024.0**4,
    "tb": 1000.0**4,
}

_ARIA2_SUMMARY_RE = re.compile(
    r"\[#[0-9a-fA-F]+\s+"
    r"(?P<dl>[0-9.]+)(?P<dl_unit>[KMGT]?i?B)/"
    r"(?P<total>[0-9.]+)(?P<total_unit>[KMGT]?i?B)"
    r"\((?P<pct>\d+)%\)"
    r"(?:.*?DL:(?P<speed>[0-9.]+)(?P<speed_unit>[KMGT]?i?B))?"
    r"(?:.*?ETA:(?P<eta>[0-9dhms]+))?"
)


def _parse_aria2_bytes(value: str | None, unit: str | None) -> int | None:
    if not value or not unit:
        return None
    try:
        factor = _ARIA2_UNIT_FACTORS.get(unit.casefold(), 1.0)
        return int(float(value) * factor)
    except (ValueError, TypeError):
        return None


def _parse_aria2_eta(eta_raw: str | None) -> int | None:
    if not eta_raw:
        return None
    total = 0
    matched = False
    for num, unit in re.findall(r"(\d+)([dhms])", eta_raw.casefold()):
        matched = True
        val = int(num)
        if unit == "d":
            total += val * 86400
        elif unit == "h":
            total += val * 3600
        elif unit == "m":
            total += val * 60
        elif unit == "s":
            total += val
    return total if matched else None


def _reset_aria2_hook() -> None:
    """Reset cached aria2c patch state so a hot-swapped yt-dlp class is re-patched."""
    global _ARIA2_ORIGINAL_CALL_PROCESS, _ARIA2_PATCHED_CLASS
    with _ARIA2_PATCH_LOCK:
        _ARIA2_ORIGINAL_CALL_PROCESS = None
        _ARIA2_PATCHED_CLASS = None


def _ensure_aria2_hook_installed() -> None:
    global _ARIA2_ORIGINAL_CALL_PROCESS, _ARIA2_PATCHED_CLASS
    with _ARIA2_PATCH_LOCK:
        try:
            from yt_dlp.downloader.external import Aria2cFD  # type: ignore[import-untyped]
        except Exception:
            return
        if (
            _ARIA2_PATCHED_CLASS is Aria2cFD
            and getattr(getattr(Aria2cFD, "_call_process", None), "__name__", "")
            == "_hooked_call_process"
        ):
            return
        orig = getattr(Aria2cFD, "_call_process", None)
        if orig is None:
            return
        _ARIA2_ORIGINAL_CALL_PROCESS = orig
        _ARIA2_PATCHED_CLASS = Aria2cFD

        def _hooked_call_process(fd_self: Any, cmd: list[str], info_dict: Mapping[str, Any]) -> tuple[str, str, int]:
            ctx = getattr(_ARIA2_THREAD_LOCAL, "active_context", None)
            if ctx is None:
                return orig(fd_self, cmd, info_dict)
            hook_fn, cancel_token = ctx
            patched_cmd = [
                "--summary-interval=1" if arg == "--summary-interval=0" else arg
                for arg in cmd
            ]
            if not any(arg.startswith("--summary-interval=") for arg in patched_cmd):
                patched_cmd.insert(1, "--summary-interval=1")
            creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                patched_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            stop_watcher = threading.Event()
            progress_tracker = {"bytes": 0, "stalled": False}
            started_monotonic = time.monotonic()

            def _watch_cancel_and_stall() -> None:
                while not stop_watcher.wait(0.25):
                    if cancel_token is not None and cancel_token.is_cancelled:
                        with suppress(Exception):
                            proc.terminate()
                        break
                    # If aria2c transfers 0 bytes for >15 seconds, abort aria2c so yt-dlp
                    # immediately falls back to its native HTTP downloader.
                    if (
                        progress_tracker["bytes"] <= 0
                        and (time.monotonic() - started_monotonic) > 15.0
                    ):
                        progress_tracker["stalled"] = True
                        with suppress(Exception):
                            proc.terminate()
                        break

            watcher = threading.Thread(target=_watch_cancel_and_stall, daemon=True)
            watcher.start()
            tail_lines: list[str] = []
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        stripped = line.strip()
                        if not stripped:
                            continue
                        tail_lines.append(stripped)
                        if len(tail_lines) > 25:
                            tail_lines.pop(0)
                        match = _ARIA2_SUMMARY_RE.search(stripped)
                        if match:
                            dl_bytes = _parse_aria2_bytes(match.group("dl"), match.group("dl_unit")) or 0
                            if dl_bytes > progress_tracker["bytes"]:
                                progress_tracker["bytes"] = dl_bytes
                            if hook_fn is not None:
                                total_bytes = _parse_aria2_bytes(match.group("total"), match.group("total_unit"))
                                speed_bps = _parse_aria2_bytes(match.group("speed"), match.group("speed_unit"))
                                eta_sec = _parse_aria2_eta(match.group("eta"))
                                with suppress(Exception):
                                    hook_fn(
                                        {
                                            "status": "downloading",
                                            "downloaded_bytes": dl_bytes,
                                            "total_bytes": total_bytes,
                                            "speed": float(speed_bps) if speed_bps is not None else None,
                                            "eta": eta_sec,
                                            "filename": str(info_dict.get("_filename") or info_dict.get("filepath") or ""),
                                            "info_dict": info_dict,
                                        }
                                    )
                proc.wait()
            finally:
                stop_watcher.set()
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            if progress_tracker["stalled"]:
                tail_lines.append("[aria2c] stalled with 0 bytes transferred; falling back to native downloader")
                return "\n".join(tail_lines), "[aria2c] stalled with 0 bytes transferred", 1
            return "\n".join(tail_lines), "", int(proc.returncode or 0)

        Aria2cFD._call_process = _hooked_call_process


@contextmanager
def _aria2_live_progress_context(
    progress_hook: Callable[[Mapping[str, object]], None] | None,
    token: CancellationToken | None,
):
    _ensure_aria2_hook_installed()
    previous = getattr(_ARIA2_THREAD_LOCAL, "active_context", None)
    _ARIA2_THREAD_LOCAL.active_context = (progress_hook, token)
    try:
        yield
    finally:
        _ARIA2_THREAD_LOCAL.active_context = previous


__all__ = ["DownloaderEngine", "YtdlpDownloadEngine"]
