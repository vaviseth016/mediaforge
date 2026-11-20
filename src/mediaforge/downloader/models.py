"""Core value objects shared by analyzer, queue, and download engines."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .cookies import CookieConfig
from .errors import ErrorDetails


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MediaType(str, Enum):
    VIDEO = "video"
    AUDIO = "audio"
    PLAYLIST = "playlist"
    CHANNEL = "channel"
    PROFILE = "profile"
    ALBUM = "album"
    COLLECTION = "collection"
    LIVESTREAM = "livestream"
    CLIP = "clip"
    POST = "post"
    IMAGE = "image"
    FILE = "file"
    UNKNOWN = "unknown"


class DownloadMode(str, Enum):
    VIDEO = "video"
    AUDIO = "audio"

    @classmethod
    def from_value(cls, value: object, default: DownloadMode | None = None) -> DownloadMode:
        fallback = default if isinstance(default, cls) else cls.VIDEO
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        s = str(value).strip().lower()
        try:
            return cls(s)
        except ValueError:
            return fallback



class QualityPreset(str, Enum):
    BEST = "best"
    UHD_2160P = "2160p"
    QHD_1440P = "1440p"
    FULL_HD_1080P = "1080p"
    HD_720P = "720p"
    SD_480P = "480p"
    LOW_360P = "360p"
    VERY_LOW_240P = "240p"
    MIN_144P = "144p"

    @property
    def max_height(self) -> int | None:
        return {
            QualityPreset.BEST: None,
            QualityPreset.UHD_2160P: 2160,
            QualityPreset.QHD_1440P: 1440,
            QualityPreset.FULL_HD_1080P: 1080,
            QualityPreset.HD_720P: 720,
            QualityPreset.SD_480P: 480,
            QualityPreset.LOW_360P: 360,
            QualityPreset.VERY_LOW_240P: 240,
            QualityPreset.MIN_144P: 144,
        }[self]

    @classmethod
    def from_value(cls, value: object) -> QualityPreset:
        """Resolve any quality string, pixel height, or enum value safely."""
        if not value:
            return cls.BEST
        if isinstance(value, cls):
            return value

        s = str(value).strip().lower()
        if s in ("best", "auto", "original", "source", "max", "audio"):
            return cls.BEST

        norm = s if s.endswith("p") else f"{s}p"
        try:
            return cls(norm)
        except ValueError:
            pass

        # Parse numeric height from string (handles e.g. "1012", "1012p", "676", "676p")
        digits = "".join(ch for ch in s if ch.isdigit())
        if digits:
            try:
                h = int(digits)
                if h >= 2000:
                    return cls.UHD_2160P
                if h >= 1300:
                    return cls.QHD_1440P
                if h >= 900:
                    return cls.FULL_HD_1080P
                if h >= 600:
                    return cls.HD_720P
                if h >= 400:
                    return cls.SD_480P
                if h >= 300:
                    return cls.LOW_360P
                if h >= 200:
                    return cls.VERY_LOW_240P
                return cls.MIN_144P
            except ValueError:
                pass

        return cls.BEST


class VideoContainer(str, Enum):
    SOURCE = "source"
    MP4 = "mp4"
    MKV = "mkv"
    WEBM = "webm"

    @classmethod
    def from_value(cls, value: object, default: VideoContainer | None = None) -> VideoContainer:
        """Resolve any container string or enum safely without raising ValueError."""
        fallback = default if isinstance(default, cls) else cls.SOURCE
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        s = str(value).strip().lower()
        if s in ("auto", "original", "best", "source", "ts", "any", "none"):
            return cls.SOURCE
        try:
            return cls(s)
        except ValueError:
            return fallback


class AudioFormat(str, Enum):
    SOURCE = "source"
    MP3 = "mp3"
    M4A = "m4a"
    AAC = "aac"
    OPUS = "opus"
    FLAC = "flac"
    WAV = "wav"

    @classmethod
    def from_value(cls, value: object, default: AudioFormat | None = None) -> AudioFormat:
        """Resolve any audio format string or enum safely without raising ValueError."""
        fallback = default if isinstance(default, cls) else cls.SOURCE
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        s = str(value).strip().lower()
        if s in ("auto", "original", "best", "source", "any", "none"):
            return cls.SOURCE
        try:
            return cls(s)
        except ValueError:
            return fallback


class CodecPreference(str, Enum):
    BEST = "best"
    MAXIMUM_COMPATIBILITY = "maximum_compatibility"
    EFFICIENT = "efficient"
    AV1 = "av1"
    VP9 = "vp9"
    H264 = "h264"

    @classmethod
    def from_value(cls, value: object, default: CodecPreference | None = None) -> CodecPreference:
        fallback = default if isinstance(default, cls) else cls.BEST
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
            if not value:
                return fallback
        s = str(value).strip().lower()
        if s in ("auto", "any", "best", "default", "source"):
            return cls.BEST
        if s in ("h264", "avc", "avc1", "h.264", "x264", "compat"):
            return cls.H264
        try:
            return cls(s)
        except ValueError:
            return fallback


class DynamicRangePreference(str, Enum):
    ANY = "any"
    PREFER_HDR = "prefer_hdr"
    PREFER_SDR = "prefer_sdr"
    REQUIRE_HDR = "require_hdr"
    REQUIRE_SDR = "require_sdr"

    @classmethod
    def from_value(
        cls, value: object, default: DynamicRangePreference | None = None
    ) -> DynamicRangePreference:
        fallback = default if isinstance(default, cls) else cls.ANY
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        s = str(value).strip().lower()
        if s in ("auto", "any", "default", "source"):
            return cls.ANY
        if s in ("sdr", "prefer_sdr"):
            return cls.PREFER_SDR
        if s in ("hdr", "hdr10", "prefer_hdr"):
            return cls.PREFER_HDR
        try:
            return cls(s)
        except ValueError:
            return fallback


class OverwritePolicy(str, Enum):
    SKIP = "skip"
    OVERWRITE = "overwrite"
    RENAME = "rename"

    @classmethod
    def from_value(cls, value: object, default: OverwritePolicy | None = None) -> OverwritePolicy:
        fallback = default if isinstance(default, cls) else cls.RENAME
        if not value:
            return fallback
        if isinstance(value, cls):
            return value
        s = str(value).strip().lower()
        try:
            return cls(s)
        except ValueError:
            return fallback


class SizeAccuracy(str, Enum):
    EXACT = "exact"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class JobState(str, Enum):
    CREATED = "created"
    ANALYZING = "analyzing"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    POST_PROCESSING = "post_processing"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DownloadStage(str, Enum):
    WAITING = "waiting"
    ANALYZING = "analyzing"
    DOWNLOADING_VIDEO = "downloading_video"
    DOWNLOADING_AUDIO = "downloading_audio"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    CONVERTING = "converting"
    EMBEDDING_METADATA = "embedding_metadata"
    EMBEDDING_SUBTITLES = "embedding_subtitles"
    EMBEDDING_THUMBNAIL = "embedding_thumbnail"
    FINALIZING = "finalizing"
    VERIFYING = "verifying"
    PAUSED = "paused"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ResultStatus(str, Enum):
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class FileSizeEstimate:
    bytes: int | None
    accuracy: SizeAccuracy = SizeAccuracy.UNKNOWN

    def __post_init__(self) -> None:
        if self.bytes is not None and self.bytes < 0:
            raise ValueError("File size cannot be negative")
        if self.bytes is None and self.accuracy is not SizeAccuracy.UNKNOWN:
            raise ValueError("A known accuracy requires a byte count")


@dataclass(frozen=True, slots=True)
class ThumbnailInfo:
    url: str
    width: int | None = None
    height: int | None = None
    identifier: str | None = None


@dataclass(frozen=True, slots=True)
class FormatInfo:
    format_id: str
    extension: str | None = None
    description: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    video_bitrate_kbps: float | None = None
    audio_bitrate_kbps: float | None = None
    total_bitrate_kbps: float | None = None
    sample_rate_hz: int | None = None
    audio_channels: int | None = None
    dynamic_range: str | None = None
    protocol: str | None = None
    language: str | None = None
    filesize: int | None = None
    filesize_approx: int | None = None

    def __post_init__(self) -> None:
        if not self.format_id.strip():
            raise ValueError("format_id cannot be blank")
        for name in (
            "width",
            "height",
            "sample_rate_hz",
            "audio_channels",
            "filesize",
            "filesize_approx",
        ):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")

    @property
    def has_video(self) -> bool:
        return bool(self.video_codec and self.video_codec != "none")

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_codec and self.audio_codec != "none")

    @property
    def resolution(self) -> str | None:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        if self.height:
            return f"{self.height}p"
        return None

    @property
    def size(self) -> FileSizeEstimate:
        if self.filesize is not None:
            return FileSizeEstimate(self.filesize, SizeAccuracy.EXACT)
        if self.filesize_approx is not None:
            return FileSizeEstimate(self.filesize_approx, SizeAccuracy.ESTIMATED)
        return FileSizeEstimate(None, SizeAccuracy.UNKNOWN)


@dataclass(frozen=True, slots=True)
class MediaEntry:
    media_id: str
    title: str
    url: str | None = None
    index: int | None = None
    duration_seconds: float | None = None
    thumbnail_url: str | None = None
    uploader: str | None = None
    upload_date: date | None = None
    media_type: MediaType = MediaType.UNKNOWN
    availability: str | None = None


@dataclass(frozen=True, slots=True)
class MediaMetadata:
    media_id: str
    source_url: str
    title: str
    extractor: str
    media_type: MediaType
    webpage_url: str | None = None
    uploader: str | None = None
    uploader_id: str | None = None
    channel: str | None = None
    channel_id: str | None = None
    description: str | None = None
    duration_seconds: float | None = None
    upload_date: date | None = None
    view_count: int | None = None
    like_count: int | None = None
    live_status: str | None = None
    age_limit: int | None = None
    thumbnails: tuple[ThumbnailInfo, ...] = ()
    formats: tuple[FormatInfo, ...] = ()
    entries: tuple[MediaEntry, ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    automatic_caption_languages: tuple[str, ...] = ()
    playlist_count: int | None = None
    estimated_size: FileSizeEstimate = field(default_factory=lambda: FileSizeEstimate(None))

    @property
    def best_thumbnail_url(self) -> str | None:
        if not self.thumbnails:
            return None
        return max(
            self.thumbnails,
            key=lambda item: ((item.width or 0) * (item.height or 0), item.width or 0),
        ).url


@dataclass(frozen=True, slots=True)
class SubtitleOptions:
    download: bool = False
    include_automatic: bool = False
    embed: bool = False
    languages: tuple[str, ...] = ()
    subtitle_format: str = "best"

    def __post_init__(self) -> None:
        languages = tuple(
            dict.fromkeys(language.strip() for language in self.languages if language.strip())
        )
        object.__setattr__(self, "languages", languages)
        if self.embed and not self.download:
            raise ValueError("Subtitles must be downloaded before they can be embedded")
        if not self.subtitle_format.strip() or any(
            character in self.subtitle_format for character in ("\0", "\r", "\n")
        ):
            raise ValueError("Invalid subtitle format")


@dataclass(frozen=True, slots=True)
class MetadataOptions:
    embed_metadata: bool = True
    write_info_json: bool = False
    write_description: bool = False
    embed_thumbnail: bool = False
    write_thumbnail: bool = False
    embed_chapters: bool = True
    preserve_timestamps: bool = True


@dataclass(frozen=True, slots=True)
class DownloadOptions:
    """Engine-neutral download settings with strict, serializable values."""

    output_directory: Path
    mode: DownloadMode = DownloadMode.VIDEO
    quality: QualityPreset = QualityPreset.BEST
    max_height: int | None = None
    container: VideoContainer = VideoContainer.SOURCE
    audio_format: AudioFormat = AudioFormat.SOURCE
    audio_bitrate_kbps: int = 192
    codec_preference: CodecPreference = CodecPreference.BEST
    dynamic_range: DynamicRangePreference = DynamicRangePreference.ANY
    selected_format_ids: tuple[str, ...] = ()
    custom_format_selector: str | None = None
    output_template: str = "%(title)s [%(id)s].%(ext)s"
    temporary_directory: Path | None = None
    ffmpeg_location: Path | None = None
    allow_playlist: bool = True
    playlist_items: tuple[int, ...] = ()
    skip_previously_downloaded: bool = True
    overwrite_policy: OverwritePolicy = OverwritePolicy.RENAME
    continue_on_item_error: bool = True
    continue_partial: bool = True
    retries: int = 5
    fragment_retries: int = 5
    file_access_retries: int = 3
    retry_backoff_seconds: float = 1.0
    retry_backoff_max_seconds: float = 30.0
    socket_timeout_seconds: float = 30.0
    concurrent_fragments: int = 8
    external_downloader: str | None = None
    rate_limit_bytes_per_second: int | None = None
    max_filesize_bytes: int | None = None
    proxy_url: str | None = None
    subtitles: SubtitleOptions = field(default_factory=SubtitleOptions)
    metadata: MetadataOptions = field(default_factory=MetadataOptions)
    cookies: CookieConfig = field(default_factory=CookieConfig.none)
    extra_ytdlp_args: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "extra_ytdlp_args",
            tuple(str(item).strip() for item in self.extra_ytdlp_args if str(item).strip()),
        )
        object.__setattr__(self, "output_directory", Path(self.output_directory).expanduser())
        object.__setattr__(self, "mode", DownloadMode.from_value(self.mode))
        object.__setattr__(self, "quality", QualityPreset.from_value(self.quality))
        object.__setattr__(self, "container", VideoContainer.from_value(self.container))
        object.__setattr__(self, "audio_format", AudioFormat.from_value(self.audio_format))
        object.__setattr__(self, "codec_preference", CodecPreference.from_value(self.codec_preference))
        object.__setattr__(self, "dynamic_range", DynamicRangePreference.from_value(self.dynamic_range))
        object.__setattr__(self, "overwrite_policy", OverwritePolicy.from_value(self.overwrite_policy))
        if self.temporary_directory is not None:
            object.__setattr__(
                self, "temporary_directory", Path(self.temporary_directory).expanduser()
            )
        if self.ffmpeg_location is not None:
            object.__setattr__(self, "ffmpeg_location", Path(self.ffmpeg_location).expanduser())

        if self.max_height is not None and not 16 <= self.max_height <= 16384:
            raise ValueError("max_height must be between 16 and 16384")
        if not 8 <= self.audio_bitrate_kbps <= 1536:
            raise ValueError("audio_bitrate_kbps must be between 8 and 1536")
        if self.selected_format_ids and self.custom_format_selector:
            raise ValueError("Selected format IDs and a custom selector are mutually exclusive")
        selected = tuple(
            dict.fromkeys(item.strip() for item in self.selected_format_ids if item.strip())
        )
        if any(not _safe_format_id(item) for item in selected):
            raise ValueError("A selected format ID contains unsupported characters")
        object.__setattr__(self, "selected_format_ids", selected)
        if self.custom_format_selector is not None:
            selector = self.custom_format_selector.strip()
            if (
                not selector
                or len(selector) > 4096
                or any(c in selector for c in ("\0", "\r", "\n"))
            ):
                raise ValueError("Invalid custom format selector")
            object.__setattr__(self, "custom_format_selector", selector)
        if not self.output_template.strip() or len(self.output_template) > 2048:
            raise ValueError("Invalid output template")
        if any(character in self.output_template for character in ("\0", "\r", "\n")):
            raise ValueError("Invalid output template")
        playlist_items = tuple(dict.fromkeys(self.playlist_items))
        if any(
            not isinstance(item, int) or isinstance(item, bool) or item < 1
            for item in playlist_items
        ):
            raise ValueError("Playlist item indexes must be positive integers")
        object.__setattr__(self, "playlist_items", playlist_items)
        for name in ("retries", "fragment_retries", "file_access_retries"):
            if not 0 <= getattr(self, name) <= 100:
                raise ValueError(f"{name} must be between 0 and 100")
        if not 0.0 <= self.retry_backoff_seconds <= 3600.0:
            raise ValueError("retry_backoff_seconds must be between 0 and 3600")
        if not self.retry_backoff_seconds <= self.retry_backoff_max_seconds <= 86400.0:
            raise ValueError("retry_backoff_max_seconds must not be below the base delay")
        if not 1.0 <= self.socket_timeout_seconds <= 3600.0:
            raise ValueError("socket_timeout_seconds must be between 1 and 3600")
        if not 1 <= self.concurrent_fragments <= 32:
            raise ValueError("concurrent_fragments must be between 1 and 32")
        if self.external_downloader is not None and (
            not self.external_downloader.strip()
            or any(character in self.external_downloader for character in ("\0", "\r", "\n"))
        ):
            raise ValueError("external_downloader must be a valid executable name or path")
        for name in ("rate_limit_bytes_per_second", "max_filesize_bytes"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")

    @property
    def effective_max_height(self) -> int | None:
        return self.max_height if self.max_height is not None else self.quality.max_height

    def to_dict(self) -> dict[str, object]:
        return {
            "output_directory": str(self.output_directory),
            "mode": self.mode.value,
            "quality": self.quality.value,
            "max_height": self.max_height,
            "container": self.container.value,
            "audio_format": self.audio_format.value,
            "audio_bitrate_kbps": self.audio_bitrate_kbps,
            "codec_preference": self.codec_preference.value,
            "dynamic_range": self.dynamic_range.value,
            "selected_format_ids": list(self.selected_format_ids),
            "custom_format_selector": self.custom_format_selector,
            "output_template": self.output_template,
            "temporary_directory": (
                str(self.temporary_directory) if self.temporary_directory is not None else None
            ),
            "ffmpeg_location": str(self.ffmpeg_location) if self.ffmpeg_location else None,
            "allow_playlist": self.allow_playlist,
            "playlist_items": list(self.playlist_items),
            "skip_previously_downloaded": self.skip_previously_downloaded,
            "overwrite_policy": self.overwrite_policy.value,
            "continue_on_item_error": self.continue_on_item_error,
            "continue_partial": self.continue_partial,
            "retries": self.retries,
            "fragment_retries": self.fragment_retries,
            "file_access_retries": self.file_access_retries,
            "retry_backoff_seconds": self.retry_backoff_seconds,
            "retry_backoff_max_seconds": self.retry_backoff_max_seconds,
            "socket_timeout_seconds": self.socket_timeout_seconds,
            "concurrent_fragments": self.concurrent_fragments,
            "external_downloader": self.external_downloader,
            "rate_limit_bytes_per_second": self.rate_limit_bytes_per_second,
            "max_filesize_bytes": self.max_filesize_bytes,
            # Proxy credentials are deliberately excluded from persistent snapshots.
            "proxy_url": _proxy_without_credentials(self.proxy_url),
            "subtitles": {
                "download": self.subtitles.download,
                "include_automatic": self.subtitles.include_automatic,
                "embed": self.subtitles.embed,
                "languages": list(self.subtitles.languages),
                "subtitle_format": self.subtitles.subtitle_format,
            },
            "metadata": {
                "embed_metadata": self.metadata.embed_metadata,
                "write_info_json": self.metadata.write_info_json,
                "write_description": self.metadata.write_description,
                "embed_thumbnail": self.metadata.embed_thumbnail,
                "write_thumbnail": self.metadata.write_thumbnail,
                "embed_chapters": self.metadata.embed_chapters,
                "preserve_timestamps": self.metadata.preserve_timestamps,
            },
            "cookies": self.cookies.to_dict(),
            "extra_ytdlp_args": list(self.extra_ytdlp_args),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> DownloadOptions:
        subtitle_value = _mapping(value.get("subtitles"))
        metadata_value = _mapping(value.get("metadata"))
        return cls(
            output_directory=Path(str(value["output_directory"])),
            mode=DownloadMode.from_value(value.get("mode", DownloadMode.VIDEO.value)),
            quality=QualityPreset.from_value(value.get("quality", QualityPreset.BEST.value)),
            max_height=_optional_int(value.get("max_height")),
            container=VideoContainer.from_value(value.get("container", VideoContainer.SOURCE.value)),
            audio_format=AudioFormat.from_value(value.get("audio_format", AudioFormat.SOURCE.value)),
            audio_bitrate_kbps=int(value.get("audio_bitrate_kbps", 192)),
            codec_preference=CodecPreference.from_value(
                value.get("codec_preference", CodecPreference.BEST.value)
            ),
            dynamic_range=DynamicRangePreference.from_value(
                value.get("dynamic_range", DynamicRangePreference.ANY.value)
            ),
            selected_format_ids=tuple(str(item) for item in value.get("selected_format_ids", ())),
            custom_format_selector=_optional_str(value.get("custom_format_selector")),
            output_template=str(value.get("output_template", "%(title)s [%(id)s].%(ext)s")),
            temporary_directory=_optional_path(value.get("temporary_directory")),
            ffmpeg_location=_optional_path(value.get("ffmpeg_location")),
            allow_playlist=bool(value.get("allow_playlist", True)),
            playlist_items=tuple(int(item) for item in value.get("playlist_items", ())),
            skip_previously_downloaded=bool(value.get("skip_previously_downloaded", True)),
            overwrite_policy=OverwritePolicy.from_value(
                value.get("overwrite_policy", OverwritePolicy.RENAME.value)
            ),
            continue_on_item_error=bool(value.get("continue_on_item_error", True)),
            continue_partial=bool(value.get("continue_partial", True)),
            retries=int(value.get("retries", 5)),
            fragment_retries=int(value.get("fragment_retries", 5)),
            file_access_retries=int(value.get("file_access_retries", 3)),
            retry_backoff_seconds=float(value.get("retry_backoff_seconds", 1.0)),
            retry_backoff_max_seconds=float(value.get("retry_backoff_max_seconds", 30.0)),
            socket_timeout_seconds=float(value.get("socket_timeout_seconds", 30.0)),
            concurrent_fragments=int(value.get("concurrent_fragments", 8)),
            external_downloader=(
                str(value["external_downloader"]) if value.get("external_downloader") else None
            ),
            rate_limit_bytes_per_second=_optional_int(value.get("rate_limit_bytes_per_second")),
            max_filesize_bytes=_optional_int(value.get("max_filesize_bytes")),
            proxy_url=_optional_str(value.get("proxy_url")),
            subtitles=SubtitleOptions(
                download=bool(subtitle_value.get("download", False)),
                include_automatic=bool(subtitle_value.get("include_automatic", False)),
                embed=bool(subtitle_value.get("embed", False)),
                languages=tuple(str(item) for item in subtitle_value.get("languages", ())),
                subtitle_format=str(subtitle_value.get("subtitle_format", "best")),
            ),
            metadata=MetadataOptions(
                embed_metadata=bool(metadata_value.get("embed_metadata", True)),
                write_info_json=bool(metadata_value.get("write_info_json", False)),
                write_description=bool(metadata_value.get("write_description", False)),
                embed_thumbnail=bool(metadata_value.get("embed_thumbnail", False)),
                write_thumbnail=bool(metadata_value.get("write_thumbnail", False)),
                embed_chapters=bool(metadata_value.get("embed_chapters", True)),
                preserve_timestamps=bool(metadata_value.get("preserve_timestamps", True)),
            ),
            cookies=CookieConfig.from_dict(dict(_mapping(value.get("cookies")))),
            extra_ytdlp_args=tuple(
                str(item) for item in value.get("extra_ytdlp_args", ()) if str(item).strip()
            ),
        )


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    url: str
    options: DownloadOptions
    request_id: UUID = field(default_factory=uuid4)
    display_title: str | None = None

    def __post_init__(self) -> None:
        from .urls import validate_media_url

        object.__setattr__(self, "url", validate_media_url(self.url))
        if self.display_title is not None:
            title = self.display_title.strip()
            object.__setattr__(self, "display_title", title or None)

    def to_dict(self) -> dict[str, object]:
        return {
            "url": self.url,
            "options": self.options.to_dict(),
            "request_id": str(self.request_id),
            "display_title": self.display_title,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> DownloadRequest:
        return cls(
            url=str(value["url"]),
            options=DownloadOptions.from_dict(_mapping(value["options"])),
            request_id=UUID(str(value["request_id"])),
            display_title=_optional_str(value.get("display_title")),
        )


@dataclass(frozen=True, slots=True)
class AnalysisOptions:
    extract_flat_playlists: bool = True
    max_playlist_entries: int | None = None
    socket_timeout_seconds: float = 30.0
    retries: int = 3
    proxy_url: str | None = None
    cookies: CookieConfig = field(default_factory=CookieConfig.none)

    def __post_init__(self) -> None:
        if self.max_playlist_entries is not None and not 1 <= self.max_playlist_entries <= 100_000:
            raise ValueError("max_playlist_entries must be between 1 and 100000")
        if not 1.0 <= self.socket_timeout_seconds <= 3600.0:
            raise ValueError("socket_timeout_seconds must be between 1 and 3600")
        if not 0 <= self.retries <= 100:
            raise ValueError("retries must be between 0 and 100")


@dataclass(frozen=True, slots=True)
class DownloadResult:
    request_id: UUID
    source_url: str
    status: ResultStatus
    started_at: datetime
    finished_at: datetime
    output_files: tuple[Path, ...] = ()
    metadata: MediaMetadata | None = None
    bytes_downloaded: int = 0
    skipped_count: int = 0
    error: ErrorDetails | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.started_at.tzinfo is None or self.finished_at.tzinfo is None:
            raise ValueError("Result timestamps must be timezone-aware")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at cannot precede started_at")
        if self.bytes_downloaded < 0 or self.skipped_count < 0:
            raise ValueError("Result counters cannot be negative")
        if self.status in (ResultStatus.FAILED, ResultStatus.CANCELLED) and self.error is None:
            raise ValueError("Failed and cancelled results require error details")
        if self.status in (ResultStatus.COMPLETED, ResultStatus.SKIPPED) and self.error is not None:
            raise ValueError("Successful and skipped results cannot include an error")

    @property
    def succeeded(self) -> bool:
        return self.status in (ResultStatus.COMPLETED, ResultStatus.SKIPPED)


def _safe_format_id(value: str) -> bool:
    return len(value) <= 256 and all(
        character.isalnum() or character in "._-" for character in value
    )


def _mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (str, bytes, bytearray, int, float)):
        return int(value)
    raise TypeError("Expected an integer-compatible value")


def _optional_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _optional_path(value: object) -> Path | None:
    return Path(str(value)) if value is not None else None


def _proxy_without_credentials(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return None if parts.username is not None or parts.password is not None else value


__all__ = [
    "AnalysisOptions",
    "AudioFormat",
    "CodecPreference",
    "DownloadMode",
    "DownloadOptions",
    "DownloadRequest",
    "DownloadResult",
    "DownloadStage",
    "DynamicRangePreference",
    "FileSizeEstimate",
    "FormatInfo",
    "JobState",
    "MediaEntry",
    "MediaMetadata",
    "MediaType",
    "MetadataOptions",
    "OverwritePolicy",
    "QualityPreset",
    "ResultStatus",
    "SizeAccuracy",
    "SubtitleOptions",
    "ThumbnailInfo",
    "VideoContainer",
    "utc_now",
]
