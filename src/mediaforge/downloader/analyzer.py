"""Metadata analysis through the yt-dlp Python API, with gallery-dl fallback."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol, runtime_checkable
from urllib.parse import unquote, urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from .errors import (
    DownloadCancelled,
    DownloaderError,
    ErrorCategory,
    categorize_exception,
    redact_sensitive_text,
)
from .formats import sort_formats
from .models import (
    AnalysisOptions,
    DownloadStage,
    FileSizeEstimate,
    FormatInfo,
    MediaEntry,
    MediaMetadata,
    MediaType,
    SizeAccuracy,
    ThumbnailInfo,
)
from .options import YtdlpOptionBuilder
from .progress import (
    CancellationToken,
    ProgressCallback,
    ProgressEvent,
    _optional_text,
    _safe_emit,
)
from .urls import expand_short_url, is_short_redirect_url, validate_media_url
from .kisskh import KissKHResolver, is_kisskh_url, parse_kisskh_url
from .flickreels import FlickreelsResolver, is_flickreels_url, parse_flickreels_url
from .content_types import probe_url_content_type
from .unwrapper import is_candidate_webpage_for_unwrapping, unwrap_embedded_media
from .gallery_dl_backend import (
    GalleryDlAnalyzer,
    is_gallery_dl_candidate,
    is_tiktok_short_url,
    resolve_tiktok_short_url,
    _parse_facebook_profile_url,
    _parse_instagram_profile_url,
)
from .direct_downloader import DirectFileAnalyzer, is_direct_file_candidate
from .cloud_resolvers import CloudStorageResolver, is_cloud_file_url
from .site_headers import register_dynamic_headers
from .torrent_downloader import TorrentAnalyzer, is_torrent_candidate

YdlFactory = Callable[[dict[str, Any]], AbstractContextManager[Any]]


@dataclass(frozen=True, slots=True)
class ExtractorDescriptor:
    name: str
    description: str
    working: bool


@runtime_checkable
class MediaAnalyzer(Protocol):
    def analyze(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata: ...

    async def analyze_async(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata: ...


class YtdlpAnalyzer:
    """Synchronous analyzer intended for a worker thread, with an async wrapper."""

    def __init__(
        self,
        *,
        ydl_factory: YdlFactory | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._ydl_factory = ydl_factory
        self._logger = logger or logging.getLogger(__name__)

    def analyze(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata:
        source_url = validate_media_url(url)
        token = cancellation_token or CancellationToken()
        token.raise_if_cancelled()
        request_id = _stable_analysis_request_id(source_url)
        _safe_emit(
            progress_callback,
            ProgressEvent(request_id=request_id, stage=DownloadStage.ANALYZING),
            self._logger,
        )
        if is_short_redirect_url(source_url):
            source_url = expand_short_url(source_url)
        if is_tiktok_short_url(source_url):
            source_url = resolve_tiktok_short_url(source_url)

        # Instagram & Facebook profile roots/tabs route directly to GalleryDlAnalyzer
        # without invoking yt-dlp or generic fallback.
        is_ig_profile, _ig_user = _parse_instagram_profile_url(source_url)
        is_fb_profile, _fb_id = _parse_facebook_profile_url(source_url)
        if is_ig_profile or is_fb_profile:
            return GalleryDlAnalyzer(logger=self._logger).analyze(
                source_url,
                options=options,
                cancellation_token=token,
                progress_callback=progress_callback,
            )

        # Mixed-media carousel posts (TikTok /photo/, Instagram /p/) are handled better by
        # gallery-dl first so all slides (photos + videos + audio) are returned instead of
        # yt-dlp returning only a single slide or only the background MP3 track.
        lower_source = source_url.lower()
        is_carousel_first = (
            ("tiktok.com" in lower_source and "/photo/" in lower_source)
            or ("instagram.com" in lower_source and "/p/" in lower_source)
        )
        if is_carousel_first and is_gallery_dl_candidate(source_url):
            try:
                gdl_meta = GalleryDlAnalyzer(logger=self._logger).analyze(
                    source_url,
                    options=options,
                    cancellation_token=token,
                    progress_callback=progress_callback,
                )
                return gdl_meta
            except DownloadCancelled:
                raise
            except Exception as carousel_exc:
                self._logger.debug(
                    "Carousel-first gallery-dl analyze fell back to yt-dlp for %s: %s",
                    source_url,
                    carousel_exc,
                )

        if is_torrent_candidate(source_url):
            return TorrentAnalyzer(self._logger).analyze(
                source_url,
                options=options,
                cancellation_token=token,
                progress_callback=progress_callback,
            )

        # Cloud storage / file-hosting resolvers (Google Drive, Dropbox, MediaFire, PixelDrain, OneDrive, GitHub)
        if is_cloud_file_url(source_url):
            resolved_cloud = CloudStorageResolver.resolve(source_url)
            if resolved_cloud is not None:
                register_dynamic_headers(
                    resolved_cloud.direct_url,
                    resolved_cloud.headers,
                    page_url=resolved_cloud.original_url,
                )
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=50.0,
                        message=f"Resolving {resolved_cloud.provider} file…",
                    ),
                    self._logger,
                )
                analyzer = DirectFileAnalyzer(self._logger)
                metadata = analyzer.analyze(
                    resolved_cloud.direct_url,
                    options=options,
                    cancellation_token=token,
                    progress_callback=progress_callback,
                )
                from dataclasses import replace as dc_replace

                updates: dict[str, Any] = {
                    "webpage_url": resolved_cloud.original_url,
                    "extractor": resolved_cloud.provider,
                }
                if resolved_cloud.filename:
                    updates["title"] = resolved_cloud.filename
                if resolved_cloud.filesize and not (
                    metadata.estimated_size and metadata.estimated_size.bytes
                ):
                    updates["estimated_size"] = FileSizeEstimate(
                        resolved_cloud.filesize, SizeAccuracy.EXACT
                    )
                    if metadata.formats:
                        first_fmt = metadata.formats[0]
                        ext_from_name = (
                            resolved_cloud.filename.rsplit(".", 1)[-1].lower()
                            if resolved_cloud.filename and "." in resolved_cloud.filename
                            else first_fmt.extension
                        )
                        updates["formats"] = (
                            dc_replace(
                                first_fmt,
                                filesize=resolved_cloud.filesize,
                                extension=ext_from_name,
                            ),
                        )
                elif resolved_cloud.filename and "." in resolved_cloud.filename and metadata.formats:
                    first_fmt = metadata.formats[0]
                    ext_from_name = resolved_cloud.filename.rsplit(".", 1)[-1].lower()
                    updates["formats"] = (dc_replace(first_fmt, extension=ext_from_name),)
                metadata = dc_replace(metadata, **updates)
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.FINALIZING,
                        percent=100.0,
                        message=f"{resolved_cloud.provider} file details loaded",
                    ),
                    self._logger,
                )
                return metadata

        parameters = YtdlpOptionBuilder.for_analysis(options, url=source_url)
        parameters["logger"] = _SanitizedYtdlpLogger(self._logger)

        def cancellation_filter(
            info_dict: Mapping[str, Any], *, incomplete: bool = False
        ) -> str | None:
            del info_dict, incomplete
            token.raise_if_cancelled()
            return None

        parameters["match_filter"] = cancellation_filter

        # Direct file download (PDF, ISO, ZIP, RAR, EXE, etc.)
        if is_direct_file_candidate(source_url):
            _safe_emit(
                progress_callback,
                ProgressEvent(
                    request_id=request_id,
                    stage=DownloadStage.ANALYZING,
                    percent=50.0,
                    message="Probing remote file headers…",
                ),
                self._logger,
            )
            analyzer = DirectFileAnalyzer(self._logger)
            metadata = analyzer.analyze(
                source_url,
                options=options,
                cancellation_token=token,
                progress_callback=progress_callback,
            )
            _safe_emit(
                progress_callback,
                ProgressEvent(
                    request_id=request_id,
                    stage=DownloadStage.FINALIZING,
                    percent=100.0,
                    message="File details loaded",
                ),
                self._logger,
            )
            return metadata

        original_kisskh_url: str | None = None
        if is_kisskh_url(source_url):
            domain, drama_id, episode_id, slug, ep_num = parse_kisskh_url(source_url)
            if drama_id and not episode_id:
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=50.0,
                        message="Fetching KissKH series metadata…",
                    ),
                    self._logger,
                )
                metadata = KissKHResolver.get_drama_metadata(
                    drama_id, domain=domain, original_url=source_url
                )
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.FINALIZING,
                        percent=100.0,
                        message="KissKH series loaded",
                    ),
                    self._logger,
                )
                return metadata
            elif episode_id:
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=40.0,
                        message="Resolving KissKH video stream…",
                    ),
                    self._logger,
                )
                video_url, subs = KissKHResolver.resolve_episode(
                    episode_id, drama_id=drama_id, domain=domain
                )
                original_kisskh_url = source_url
                source_url = video_url
                if slug:
                    drama_name = slug.replace("-", " ")
                    ep_str = f"Episode {ep_num}" if ep_num is not None else f"Episode {episode_id}"
                    kisskh_clean_title = f"{drama_name} - {ep_str}"
                else:
                    kisskh_clean_title = f"KissKH - Episode {ep_num or episode_id}"

        original_flickreels_url: str | None = None
        flickreels_clean_title: str | None = None
        if is_flickreels_url(source_url):
            domain, playlet_id, ep_num, slug = parse_flickreels_url(source_url)
            if playlet_id and ep_num is None:
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=50.0,
                        message="Fetching FlickReels series metadata…",
                    ),
                    self._logger,
                )
                metadata = FlickreelsResolver.get_series_metadata(
                    playlet_id, original_url=source_url, domain=domain
                )
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.FINALIZING,
                        percent=100.0,
                        message="FlickReels series loaded",
                    ),
                    self._logger,
                )
                return metadata
            elif playlet_id and ep_num is not None:
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=40.0,
                        message="Resolving FlickReels video stream…",
                    ),
                    self._logger,
                )
                video_url, extra = FlickreelsResolver.resolve_episode(
                    playlet_id, ep_num
                )
                original_flickreels_url = source_url
                source_url = video_url
                flickreels_clean_title = extra.get("chapter_title")



        try:
            factory = self._ydl_factory or _default_ydl_factory()
            with factory(parameters) as ydl:
                info = ydl.extract_info(source_url, download=False)
            token.raise_if_cancelled()
            if not isinstance(info, Mapping):
                raise DownloaderError(
                    ErrorCategory.EXTRACTOR_ERROR,
                    technical_details="yt-dlp returned no metadata",
                )
            metadata = metadata_from_info(info, source_url)
            if original_kisskh_url:
                title = kisskh_clean_title or metadata.title
                from dataclasses import replace as dc_replace
                metadata = dc_replace(metadata, webpage_url=original_kisskh_url, title=title)
            elif original_flickreels_url:
                title = flickreels_clean_title or metadata.title
                from dataclasses import replace as dc_replace
                metadata = dc_replace(metadata, webpage_url=original_flickreels_url, title=title)
            _safe_emit(
                progress_callback,
                ProgressEvent(
                    request_id=request_id,
                    stage=DownloadStage.FINALIZING,
                    percent=100.0,
                    message="Analysis complete",
                ),
                self._logger,
            )
            return metadata
        except DownloadCancelled:
            raise
        except Exception as exc:
            if token.is_cancelled:
                raise DownloadCancelled(token.reason) from exc
            details = categorize_exception(exc)

            # Auto-unwrapper: probe blog/aggregator webpages for embedded media players
            if (
                details.category in (ErrorCategory.INVALID_URL, ErrorCategory.EXTRACTOR_ERROR)
                and is_candidate_webpage_for_unwrapping(source_url)
            ):
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=50.0,
                        message="Probing page for embedded video streams…",
                    ),
                    self._logger,
                )
                try:
                    metadata = unwrap_embedded_media(
                        source_url,
                        ydl_factory=factory,
                        parameters=parameters,
                        cancellation_token=token,
                        metadata_converter=metadata_from_info,
                        logger=self._logger,
                    )
                    _safe_emit(
                        progress_callback,
                        ProgressEvent(
                            request_id=request_id,
                            stage=DownloadStage.FINALIZING,
                            percent=100.0,
                            message="Embedded video resolved",
                        ),
                        self._logger,
                    )
                    return metadata
                except Exception as unwrap_exc:
                    self._logger.debug("Auto-unwrapper probe failed: %s", unwrap_exc)

            # gallery-dl fallback: try extracting images/galleries when
            # yt-dlp fails (e.g. Instagram carousels, image-only posts).
            if is_gallery_dl_candidate(source_url):
                self._logger.info(
                    "yt-dlp failed, attempting gallery-dl fallback for %s",
                    source_url,
                )
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.ANALYZING,
                        percent=60.0,
                        message="Trying gallery-dl for image extraction…",
                    ),
                    self._logger,
                )
                try:
                    gdl_analyzer = GalleryDlAnalyzer(logger=self._logger)
                    metadata = gdl_analyzer.analyze(
                        source_url,
                        options=options,
                        cancellation_token=token,
                        progress_callback=progress_callback,
                    )
                    _safe_emit(
                        progress_callback,
                        ProgressEvent(
                            request_id=request_id,
                            stage=DownloadStage.FINALIZING,
                            percent=100.0,
                            message="Gallery images resolved via gallery-dl",
                        ),
                        self._logger,
                    )
                    return metadata
                except DownloadCancelled:
                    raise
                except Exception as gdl_fallback_exc:
                    self._logger.debug(
                        "gallery-dl fallback also failed: %s", gdl_fallback_exc
                    )

            # Direct file fallback: probe headers for generic files (PDF, ISO, ZIP, EXE, etc.)
            try:
                probe = probe_url_content_type(source_url)
                if probe.is_generic_file or (
                    probe.content_type
                    and not probe.content_type.startswith("text/html")
                    and not probe.content_type.startswith("application/json")
                ):
                    self._logger.info("yt-dlp failed, detected generic file via probe for %s", source_url)
                    metadata = DirectFileAnalyzer.metadata_from_probe(probe, source_url)
                    _safe_emit(
                        progress_callback,
                        ProgressEvent(
                            request_id=request_id,
                            stage=DownloadStage.FINALIZING,
                            percent=100.0,
                            message="Direct file resolved",
                        ),
                        self._logger,
                    )
                    return metadata
            except Exception as probe_fallback_exc:
                self._logger.debug("Direct file probe fallback failed: %s", probe_fallback_exc)

            raise DownloaderError(
                details.category,
                details.message,
                technical_details=details.technical_details,
                retryable=details.retryable,
                suggestion=details.suggestion,
            ) from exc

    async def analyze_async(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata:
        token = cancellation_token or CancellationToken()
        try:
            return await asyncio.to_thread(
                self.analyze,
                url,
                options=options,
                cancellation_token=token,
                progress_callback=progress_callback,
            )
        except asyncio.CancelledError:
            token.cancel("Analysis task cancelled")
            raise

    def list_supported_extractors(self) -> tuple[ExtractorDescriptor, ...]:
        """Query the installed yt-dlp build instead of maintaining a static site list."""

        module = _load_yt_dlp()
        descriptors: list[ExtractorDescriptor] = []
        for extractor in module.gen_extractors():
            name = str(getattr(extractor, "IE_NAME", None) or extractor.ie_key())
            description = str(getattr(extractor, "IE_DESC", None) or name)
            working_method = getattr(extractor, "is_suitable", None)
            del working_method  # Suitability is URL-specific; use the advertised status.
            descriptors.append(
                ExtractorDescriptor(
                    name=name,
                    description=description,
                    working=bool(getattr(extractor, "_WORKING", True)),
                )
            )
        return tuple(sorted(descriptors, key=lambda item: item.name.casefold()))


def metadata_from_info(info: Mapping[str, Any], source_url: str) -> MediaMetadata:
    """Convert yt-dlp's unbounded mapping into a safe, stable domain object."""

    formats = sort_formats(_formats_from_info(info.get("formats")))
    entries = tuple(_entries_from_info(info.get("entries")))
    thumbnails = tuple(_thumbnails_from_info(info.get("thumbnails")))
    extractor = _text(info.get("extractor_key") or info.get("extractor") or "generic")
    media_id = _text(info.get("id") or source_url)
    title = _text(info.get("title") or info.get("playlist_title") or media_id)
    return MediaMetadata(
        media_id=media_id,
        source_url=source_url,
        title=title,
        extractor=extractor,
        media_type=_detect_media_type(info, formats, entries),
        webpage_url=_optional_text(info.get("webpage_url") or info.get("original_url")),
        uploader=_optional_text(info.get("uploader")),
        uploader_id=_optional_text(info.get("uploader_id")),
        channel=_optional_text(info.get("channel")),
        channel_id=_optional_text(info.get("channel_id")),
        description=_optional_text(info.get("description")),
        duration_seconds=_nonnegative_float(info.get("duration")),
        upload_date=_parse_upload_date(info.get("upload_date")),
        view_count=_nonnegative_int(info.get("view_count")),
        like_count=_nonnegative_int(info.get("like_count")),
        live_status=_optional_text(info.get("live_status")),
        age_limit=_nonnegative_int(info.get("age_limit")),
        thumbnails=thumbnails,
        formats=formats,
        entries=entries,
        subtitle_languages=_language_keys(info.get("subtitles")),
        automatic_caption_languages=_language_keys(info.get("automatic_captions")),
        playlist_count=(
            _nonnegative_int(info.get("playlist_count") or info.get("n_entries"))
            or (len(entries) if entries else None)
        ),
        estimated_size=_estimate_default_size(formats),
    )


def _formats_from_info(value: object) -> Iterable[FormatInfo]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, Mapping)):
        return ()
    result: list[FormatInfo] = []
    for raw in value:
        if not isinstance(raw, Mapping) or raw.get("format_id") is None:
            continue
        try:
            result.append(
                FormatInfo(
                    format_id=_text(raw["format_id"]),
                    extension=_optional_text(raw.get("ext")),
                    description=_optional_text(
                        raw.get("format_note") or raw.get("format") or raw.get("resolution")
                    ),
                    width=_nonnegative_int(raw.get("width")),
                    height=_nonnegative_int(raw.get("height")),
                    fps=_nonnegative_float(raw.get("fps")),
                    video_codec=_optional_text(raw.get("vcodec")),
                    audio_codec=_optional_text(raw.get("acodec")),
                    video_bitrate_kbps=_nonnegative_float(raw.get("vbr")),
                    audio_bitrate_kbps=_nonnegative_float(raw.get("abr")),
                    total_bitrate_kbps=_nonnegative_float(raw.get("tbr")),
                    sample_rate_hz=_nonnegative_int(raw.get("asr")),
                    audio_channels=_nonnegative_int(raw.get("audio_channels")),
                    dynamic_range=_optional_text(raw.get("dynamic_range")),
                    protocol=_optional_text(raw.get("protocol")),
                    language=_optional_text(raw.get("language")),
                    filesize=_nonnegative_int(raw.get("filesize")),
                    filesize_approx=_nonnegative_int(raw.get("filesize_approx")),
                )
            )
        except (TypeError, ValueError, OverflowError):
            continue
    return result


def _entries_from_info(value: object) -> Iterable[MediaEntry]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, Mapping)):
        return ()
    result: list[MediaEntry] = []
    for ordinal, raw in enumerate(value, start=1):
        if not isinstance(raw, Mapping):
            continue
        entry_url = _optional_text(
            raw.get("webpage_url") or raw.get("original_url") or raw.get("url")
        )
        media_id = _optional_text(raw.get("id")) or _media_id_from_entry_url(entry_url)
        if not media_id:
            continue
        extractor = _text(raw.get("ie_key") or raw.get("extractor_key") or raw.get("extractor"))
        fallback_title = f"Episode {ordinal}" if extractor.casefold() == "wetvepisode" else media_id
        title = _text(raw.get("title") or fallback_title)
        thumbnail = _optional_text(raw.get("thumbnail"))
        if not thumbnail:
            thumbnails = tuple(_thumbnails_from_info(raw.get("thumbnails")))
            if thumbnails:
                thumbnail = max(
                    thumbnails,
                    key=lambda item: (item.width or 0) * (item.height or 0),
                ).url
        media_type = _detect_media_type(raw, (), ())
        if entry_url and media_type is MediaType.UNKNOWN:
            media_type = MediaType.VIDEO
        result.append(
            MediaEntry(
                media_id=media_id,
                title=title,
                url=entry_url,
                index=_nonnegative_int(raw.get("playlist_index")) or ordinal,
                duration_seconds=_nonnegative_float(raw.get("duration")),
                thumbnail_url=thumbnail,
                uploader=_optional_text(raw.get("uploader") or raw.get("channel")),
                upload_date=_parse_upload_date(raw.get("upload_date")),
                media_type=media_type,
                availability=_optional_text(raw.get("availability")),
            )
        )
    return result


def _media_id_from_entry_url(url: str | None) -> str | None:
    """Recover IDs from flat playlist entries that contain only a media URL."""

    if not url:
        return None
    try:
        segments = [unquote(segment).strip() for segment in urlsplit(url).path.split("/")]
    except (UnicodeError, ValueError):
        return None
    return next((segment for segment in reversed(segments) if segment), None)


def _thumbnails_from_info(value: object) -> Iterable[ThumbnailInfo]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, Mapping)):
        return ()
    result: list[ThumbnailInfo] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, Mapping):
            continue
        url = _optional_text(raw.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(
            ThumbnailInfo(
                url=url,
                width=_nonnegative_int(raw.get("width")),
                height=_nonnegative_int(raw.get("height")),
                identifier=_optional_text(raw.get("id")),
            )
        )
    return result


def _detect_media_type(
    info: Mapping[str, Any],
    formats: Iterable[FormatInfo],
    entries: Iterable[MediaEntry],
) -> MediaType:
    live_status = str(info.get("live_status") or "").casefold()
    if live_status in {"is_live", "is_upcoming", "post_live"} or info.get("is_live") is True:
        return MediaType.LIVESTREAM
    type_name = str(info.get("_type") or "").casefold()
    extractor = str(info.get("extractor_key") or info.get("extractor") or "").casefold()
    webpage = str(info.get("webpage_url") or info.get("original_url") or "").casefold()
    if entries or type_name in {"playlist", "multi_video"}:
        combined = f"{extractor} {webpage}"
        if "channel" in combined:
            return MediaType.CHANNEL
        if any(term in combined for term in ("profile", "/user/", "/@")):
            return MediaType.PROFILE
        if "album" in combined:
            return MediaType.ALBUM
        if "collection" in combined:
            return MediaType.COLLECTION
        return MediaType.PLAYLIST
    if any(term in webpage for term in ("/clip/", "/clips/")):
        return MediaType.CLIP
    if any(term in webpage for term in ("/post/", "/status/", "/p/")):
        return MediaType.POST
    format_tuple = tuple(formats)
    if (
        format_tuple
        and not any(item.has_video for item in format_tuple)
        and any(item.has_audio for item in format_tuple)
    ):
        return MediaType.AUDIO
    return MediaType.VIDEO if info.get("id") is not None else MediaType.UNKNOWN


def _estimate_default_size(formats: Iterable[FormatInfo]) -> FileSizeEstimate:
    items = tuple(formats)
    combined = [
        item.size.bytes for item in items if item.has_video and item.has_audio and item.size.bytes
    ]
    if combined:
        return FileSizeEstimate(max(combined), SizeAccuracy.ESTIMATED)
    videos = [item.size.bytes for item in items if item.has_video and item.size.bytes]
    audio = [
        item.size.bytes
        for item in items
        if item.has_audio and not item.has_video and item.size.bytes
    ]
    if videos and audio:
        return FileSizeEstimate(max(videos) + max(audio), SizeAccuracy.ESTIMATED)
    known = [item.size.bytes for item in items if item.size.bytes]
    if known:
        return FileSizeEstimate(max(known), SizeAccuracy.ESTIMATED)
    return FileSizeEstimate(None, SizeAccuracy.UNKNOWN)


def _language_keys(value: object) -> tuple[str, ...]:
    return tuple(sorted(str(key) for key in value)) if isinstance(value, Mapping) else ()


def _parse_upload_date(value: object) -> date | None:
    if not value:
        return None
    raw = str(value).strip()
    try:
        if len(raw) == 8 and raw.isdecimal():
            return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
        return date.fromisoformat(raw[:10])
    except (TypeError, ValueError):
        return None


def _text(value: object) -> str:
    return str(value).strip()


def _nonnegative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value) if isinstance(value, (str, bytes, bytearray, int, float)) else -1
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result >= 0 else None


def _nonnegative_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value) if isinstance(value, (str, bytes, bytearray, int, float)) else -1.0
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result >= 0 else None


def _stable_analysis_request_id(url: str) -> UUID:
    return uuid5(NAMESPACE_URL, url)


class _SanitizedYtdlpLogger:
    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def debug(self, message: object) -> None:
        self._logger.debug("yt-dlp: %s", redact_sensitive_text(message))

    def info(self, message: object) -> None:
        self._logger.info("yt-dlp: %s", redact_sensitive_text(message))

    def warning(self, message: object) -> None:
        self._logger.warning("yt-dlp: %s", redact_sensitive_text(message))

    def error(self, message: object) -> None:
        self._logger.error("yt-dlp: %s", redact_sensitive_text(message))


def _load_yt_dlp() -> Any:
    try:
        import yt_dlp  # type: ignore[import-untyped]
    except ImportError as exc:
        raise DownloaderError(
            ErrorCategory.DEPENDENCY_MISSING,
            "yt-dlp is not installed. Install the project's download dependencies.",
            technical_details=exc,
        ) from exc
    return yt_dlp


def _default_ydl_factory() -> YdlFactory:
    factory: YdlFactory = _load_yt_dlp().YoutubeDL
    return factory


__all__ = [
    "ExtractorDescriptor",
    "MediaAnalyzer",
    "YtdlpAnalyzer",
    "metadata_from_info",
]
